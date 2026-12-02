"""Unit and integration tests for AI Multimachine (amm)."""

from __future__ import annotations

import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr
from datetime import datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfoNotFoundError

from amm.adapters import (
    ClaudeAdapter,
    CodexAdapter,
    GeminiAdapter,
    GrokAdapter,
    OpenAICompatibleAdapter,
    get_adapter,
)
from amm.cli import (
    WorkerBusyError,
    dispatch_ticket,
    failover_run,
    refresh_runs_status,
)
from amm.cli import (
    main as cli_main,
)
from amm.config import DEFAULT_AMM_YAML, ConfigError, load_raw_config, parse_config
from amm.monitor import (
    StallDetector,
    build_failover_ticket_path,
    create_failover_ticket,
    detect_needs_decision,
    detect_quota_exhausted,
    select_failover_worker,
    wait_for_run,
    watch_run,
)
from amm.notifier import Notifier
from amm.openai_worker import (
    BoundedToolExecutor,
    SandboxViolationError,
    ToolLimitExceededError,
    default_chat_completion_call,
    parse_ticket_spec,
    run_openai_compatible_worker,
    truncate_output,
)
from amm.process import (
    WINDOWS_CREATE_NEW_PROCESS_GROUP,
    WINDOWS_DETACHED_PROCESS,
    build_popen_kwargs,
    spawn_local_background,
    ssh_base_cmd,
)
from amm.state import (
    AmmStore,
    GateBlockedError,
    InvalidTransitionError,
    ReviewPermissionError,
    RunRecord,
    configure_timezone,
    now_iso,
)
from scripts.privacy_scan import BRAND_TERM, FORBIDDEN_TERMS, scan_directory


class FakeClock:
    """Deterministic fake clock for testing StallDetector and watch_run."""

    def __init__(self, initial: float = 1000.0) -> None:
        self.current = initial

    def __call__(self) -> float:
        return self.current

    def advance(self, seconds: float) -> None:
        self.current += seconds


class TestConfigValidation(unittest.TestCase):
    def test_valid_default_config(self) -> None:
        raw = load_raw_config(DEFAULT_AMM_YAML)
        cfg = parse_config(raw)
        self.assertEqual(cfg.leader.name, "lead")
        self.assertEqual(cfg.leader.agent, "claude")
        self.assertIn("C1", cfg.workers)
        self.assertIn("C2", cfg.workers)
        self.assertIn("G", cfg.workers)
        self.assertIn("S", cfg.workers)
        self.assertEqual(cfg.failover, ["C1", "G", "S"])
        self.assertIsNotNone(cfg.notify.telegram)
        assert cfg.notify.telegram is not None
        self.assertEqual(cfg.notify.telegram.token_env, "AMM_TG_TOKEN")

        # Verify Windows PowerShell UTF-8 BOM (\ufeff) in amm.yaml is handled cleanly
        bom_raw = load_raw_config("\ufeff" + DEFAULT_AMM_YAML)
        bom_cfg = parse_config(bom_raw)
        self.assertEqual(bom_cfg.leader.name, "lead")

    def test_reject_leader_and_worker_same_identity(self) -> None:
        bad_yaml = """
leader: {name: C1, agent: claude}
workers:
  - {name: C1, agent: codex, host: local}
  - {name: G, agent: gemini, host: local}
failover: [C1, G]
"""
        raw = load_raw_config(bad_yaml)
        with self.assertRaises(ConfigError) as ctx:
            parse_config(raw)
        self.assertIn("cannot share the same identity", str(ctx.exception))

    def test_reject_duplicate_worker_names(self) -> None:
        bad_yaml = """
leader: {name: lead, agent: claude}
workers:
  - {name: W1, agent: codex, host: local}
  - {name: W1, agent: gemini, host: local}
"""
        with self.assertRaises(ConfigError):
            parse_config(load_raw_config(bad_yaml))

    def test_reject_hardcoded_telegram_token_in_config(self) -> None:
        bad_yaml = """
leader: {name: lead, agent: claude}
workers:
  - {name: C1, agent: codex, host: local}
notify: {telegram: {token: "secret", chat_env: AMM_TG_CHAT}}
"""
        with self.assertRaises(ConfigError) as ctx:
            parse_config(load_raw_config(bad_yaml))
        self.assertIn("token_env", str(ctx.exception))

    def test_timezone_default_and_iana_and_missing_tzdata_fallback(self) -> None:
        try:
            # 1. Default uses system local timezone
            configure_timezone(None)
            default_ts = now_iso()
            parsed_default = datetime.fromisoformat(default_ts)
            self.assertIsNotNone(parsed_default.tzinfo)
            expected_local_offset = datetime.now().astimezone().utcoffset()
            self.assertEqual(parsed_default.utcoffset(), expected_local_offset)

            # 2. Config with IANA timezone (e.g. Asia/Taipei and Asia/Tokyo)
            yaml_with_tz = DEFAULT_AMM_YAML + 'timezone: "Asia/Tokyo"\n'
            cfg = parse_config(load_raw_config(yaml_with_tz))
            self.assertEqual(cfg.timezone, "Asia/Tokyo")
            configure_timezone(cfg.timezone)
            tokyo_ts = now_iso()
            self.assertTrue(tokyo_ts.endswith("+09:00"), f"Expected +09:00 in {tokyo_ts}")
            taipei_ts = now_iso("Asia/Taipei")
            self.assertTrue(taipei_ts.endswith("+08:00"), f"Expected +08:00 in {taipei_ts}")

            # 3. Simulate Windows without tzdata (ZoneInfoNotFoundError) -> fallback + warning
            err_buf = io.StringIO()
            with (
                mock.patch("amm.state.ZoneInfo", side_effect=ZoneInfoNotFoundError("No time zone found")),
                redirect_stderr(err_buf),
            ):
                fallback_ts = now_iso("Asia/Taipei")
            parsed_fb = datetime.fromisoformat(fallback_ts)
            self.assertIsNotNone(parsed_fb.tzinfo)
            self.assertIn("tzdata", err_buf.getvalue())
            self.assertIn("Falling back to system local timezone", err_buf.getvalue())
        finally:
            configure_timezone(None)


class TestReviewGateStateMachine(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = AmmStore(self.root)
        self.cfg = parse_config(load_raw_config(DEFAULT_AMM_YAML))

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_full_state_machine_and_queue_blocking(self) -> None:
        # 1. Queue task-1 for local-LLM worker S
        t1 = self.store.check_worker_review_gate("S", "task-1")
        self.assertEqual(t1.status, "queued")

        # Dispatching task-2 while task-1 is queued must be blocked
        with self.assertRaises(GateBlockedError):
            self.store.check_worker_review_gate("S", "task-2")

        # 2. Transition task-1: queued -> running
        t1.transition_to("running", notes="Started execution")
        self.store.save_task(t1)

        # Cannot approve while still running (not self_checked)
        with self.assertRaises(InvalidTransitionError):
            self.store.review_task(self.cfg, "task-1", "approve", notes="Premature approve")

        # Cannot cancel while running
        with self.assertRaises(InvalidTransitionError):
            self.store.review_task(self.cfg, "task-1", "cancel", notes="Cancel while running")

        # 3. Transition task-1: running -> self_checked
        t1.transition_to("self_checked", notes="Self-check passed")
        self.store.save_task(t1)

        # Still blocked for task-2 before leader approves task-1
        with self.assertRaises(GateBlockedError):
            self.store.check_worker_review_gate("S", "task-2")

        # 4. Worker cannot approve itself
        with self.assertRaises(ReviewPermissionError):
            self.store.review_task(self.cfg, "task-1", "approve", notes="Self approve", actor="S")

        # Non-leader actor cannot review
        with self.assertRaises(ReviewPermissionError):
            self.store.review_task(self.cfg, "task-1", "approve", notes="Other worker", actor="C1")

        # 5. Leader rejects task-1 -> rejected
        t1_rej = self.store.review_task(self.cfg, "task-1", "reject", notes="Fix edge case", actor="lead")
        self.assertEqual(t1_rej.status, "rejected")

        # Task-2 is still blocked because task-1 is rejected (not approved/cancelled)
        with self.assertRaises(GateBlockedError):
            self.store.check_worker_review_gate("S", "task-2")

        # Re-running task-1 itself is allowed and increments attempt
        t1_retry = self.store.check_worker_review_gate("S", "task-1")
        self.assertEqual(t1_retry.status, "queued")
        self.assertEqual(t1_retry.attempt, 2)
        t1_retry.transition_to("running")
        t1_retry.transition_to("self_checked")
        self.store.save_task(t1_retry)

        # 6. Leader approves task-1 -> approved
        t1_app = self.store.review_task(self.cfg, "task-1", "approve", notes="LGTM verified", actor="lead")
        self.assertEqual(t1_app.status, "approved")

        # 7. Now task-2 can be queued for worker S!
        t2 = self.store.check_worker_review_gate("S", "task-2")
        self.assertEqual(t2.status, "queued")
        t2.transition_to("running")
        t2.transition_to("needs_clarification", notes="Ambiguous spec")
        self.store.save_task(t2)

        # Leader can clarify or cancel a stopped task
        t2_clar = self.store.review_task(self.cfg, "task-2", "clarify", notes="Use UTF-8", actor="lead")
        self.assertEqual(t2_clar.status, "needs_clarification")

        t2_can = self.store.review_task(self.cfg, "task-2", "cancel", notes="Paused task-2", actor="lead")
        self.assertEqual(t2_can.status, "cancelled")

        # After cancel, task-3 is unblocked
        t3 = self.store.check_worker_review_gate("S", "task-3")
        self.assertEqual(t3.status, "queued")


class TestFailoverAndQuotaAndStall(unittest.TestCase):
    def test_failover_selection_and_r2_filename(self) -> None:
        cfg = parse_config(load_raw_config(DEFAULT_AMM_YAML))
        # Failover order is [C1, G, S]
        nxt = select_failover_worker(cfg, failed_worker="C1")
        self.assertEqual(nxt, "G")

        # If G is also busy or unavailable, picks S
        nxt2 = select_failover_worker(cfg, failed_worker="C1", busy_workers={"G"})
        self.assertEqual(nxt2, "S")

        # Verify -r2 filename generation: <ticket>-r2-<worker>.md
        p = build_failover_ticket_path(Path("/tmp/tickets/101-feature.md"), "G")
        self.assertEqual(p.name, "101-feature-r2-G.md")

        # Re-failover from an -r2 ticket produces clean <base>-r2-<next>.md
        p2 = build_failover_ticket_path(p, "S")
        self.assertEqual(p2.name, "101-feature-r2-S.md")

        with tempfile.TemporaryDirectory() as td:
            orig = Path(td) / "101-auth.md"
            orig.write_text("# 101 Auth Ticket\nDo work.", encoding="utf-8")
            created = create_failover_ticket(orig, next_worker="G", prev_worker="C1", prev_run_id="101-auth-C1")
            self.assertEqual(created.name, "101-auth-r2-G.md")
            content = created.read_text(encoding="utf-8")
            self.assertIn("Failover -r2 Handoff", content)
            self.assertIn("C1", content)
            self.assertIn("G", content)
            self.assertIn("# 101 Auth Ticket", content)
            self.assertIsNone(detect_quota_exhausted(content))

    def test_watch_ignores_quota_words_echoed_while_worker_runs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = AmmStore(td)
            run = RunRecord(
                run_id="handoff-C1", worker="C1", agent="codex", host="local", pid=123,
                ticket="ticket.md", workdir=td, log_file=str(Path(td) / "run.log"),
                result_file=str(Path(td) / "result.md"), started_at=now_iso(), started_epoch=0,
            )
            store.save_run(run)
            alive = iter([True, False])
            logs = iter([(100, "ticket says out of credits"), (200, "completed"), (200, "completed")])
            watched, alert = watch_run(
                store, run.run_id, alive_fn=lambda *_: next(alive),
                log_reader=lambda *_: next(logs), sleep_fn=lambda _: None,
            )
            self.assertIsNone(alert)
            self.assertEqual(watched.status, "completed")

    def test_finished_result_overrides_quoted_quota_log(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = AmmStore(td)
            result = Path(td) / "result.md"
            result.write_text("Completed the requested file.\n", encoding="utf-8")
            run = RunRecord(
                run_id="handoff-C1", worker="C1", agent="codex", host="local", pid=123,
                ticket="ticket.md", workdir=td, log_file=str(Path(td) / "run.log"),
                result_file=str(result), started_at=now_iso(), started_epoch=0,
            )
            store.save_run(run)
            watched, alert = watch_run(
                store, run.run_id, alive_fn=lambda *_: False,
                log_reader=lambda *_: (100, "HTTP 429: out of credits"),
            )
            self.assertIsNone(alert)
            self.assertEqual(watched.status, "completed")
            waited = wait_for_run(
                store, run.run_id, alive_fn=lambda *_: False,
                log_reader=lambda *_: (100, "HTTP 429: out of credits"),
            )
            self.assertEqual(waited.status, "completed")

    def test_quota_and_decision_detection(self) -> None:
        self.assertIsNotNone(detect_quota_exhausted("Error: You are out of credits for this billing period."))
        self.assertIsNotNone(detect_quota_exhausted("HTTP 429: rate_limit_exceeded"))
        self.assertIsNotNone(detect_quota_exhausted("insufficient_quota: check plan"))
        self.assertIsNotNone(detect_quota_exhausted("錯誤：額度用完，請切換工人"))
        self.assertIsNone(detect_quota_exhausted("All tests passed successfully."))

        self.assertIsNotNone(detect_needs_decision("此處規格有歧義，待決定：是否保留舊 API？"))
        self.assertIsNotNone(detect_needs_decision("操作需要額外權限，待授權。"))
        self.assertIsNotNone(detect_needs_decision("Status: needs decision from supervisor"))
        self.assertIsNone(detect_needs_decision("Normal log output line"))

    def test_stall_detection_with_fake_clock(self) -> None:
        clock = FakeClock(initial=0.0)
        detector = StallDetector(stall_minutes=20.0, clock_fn=clock)

        # Initial observation at t=0, size=100
        self.assertFalse(detector.observe(100))

        # Advance 10 minutes (600s), size still 100 -> not stalled yet
        clock.advance(600.0)
        self.assertFalse(detector.observe(100))

        # Advance another 9 minutes (total 19 min = 1140s), size still 100 -> not stalled yet
        clock.advance(540.0)
        self.assertFalse(detector.observe(100))

        # Log grows to 250 bytes at t=1140s -> timer resets!
        self.assertFalse(detector.observe(250))

        # Advance 15 minutes (900s) at size=250 -> not stalled
        clock.advance(900.0)
        self.assertFalse(detector.observe(250))

        # Advance another 5 minutes (total 20 min = 1200s since last growth) -> STALLED!
        clock.advance(300.0)
        self.assertTrue(detector.observe(250))


class TestCrossPlatformProcessSpawn(unittest.TestCase):
    def test_posix_and_windows_popen_branches_with_mock(self) -> None:
        # 1. Verify kwargs builder directly
        posix_kw = build_popen_kwargs("/tmp/work", platform_name="posix")
        self.assertTrue(posix_kw.get("start_new_session"))
        self.assertNotIn("creationflags", posix_kw)

        win_kw = build_popen_kwargs("C:/work", platform_name="nt")
        self.assertNotIn("start_new_session", win_kw)
        expected_flags = WINDOWS_CREATE_NEW_PROCESS_GROUP | WINDOWS_DETACHED_PROCESS
        self.assertEqual(win_kw.get("creationflags"), expected_flags)

        # 2. Verify spawn_local_background with mocked Popen for both POSIX and Windows
        with tempfile.TemporaryDirectory() as td:
            t_dir = Path(td)
            log_file = t_dir / "worker.log"
            ticket_file = t_dir / "ticket.md"
            ticket_file.write_text("hello", encoding="utf-8")

            mock_popen_posix = mock.MagicMock()
            mock_popen_posix.return_value.pid = 4321
            pid_posix = spawn_local_background(
                cmd=["codex", "exec"],
                workdir=t_dir,
                log_path=log_file,
                stdin_path=ticket_file,
                platform_name="posix",
                popen_factory=mock_popen_posix,
            )
            self.assertEqual(pid_posix, 4321)
            _, posix_call_kwargs = mock_popen_posix.call_args
            self.assertTrue(posix_call_kwargs.get("start_new_session"))
            self.assertNotIn("creationflags", posix_call_kwargs)

            mock_popen_win = mock.MagicMock()
            mock_popen_win.return_value.pid = 8765
            pid_win = spawn_local_background(
                cmd=["codex", "exec"],
                workdir=t_dir,
                log_path=log_file,
                stdin_path=ticket_file,
                platform_name="nt",
                popen_factory=mock_popen_win,
            )
            self.assertEqual(pid_win, 8765)
            _, win_call_kwargs = mock_popen_win.call_args
            self.assertEqual(win_call_kwargs.get("creationflags"), expected_flags)
            self.assertNotIn("start_new_session", win_call_kwargs)


class TestAdaptersAndOpenAIWorker(unittest.TestCase):
    def test_adapters_dispatch_and_ping(self) -> None:
        cfg = parse_config(load_raw_config(DEFAULT_AMM_YAML))
        c1 = cfg.get_worker("C1")
        spec_c = CodexAdapter().build_dispatch_spec(c1, "t.md", "/tmp", "out.md")
        self.assertEqual(spec_c.cmd[:3], ["codex", "exec", "--skip-git-repo-check"])
        self.assertIn("-o", spec_c.cmd)
        self.assertTrue(spec_c.use_stdin)

        g_worker = cfg.get_worker("G")
        g_worker.command = "agy"
        spec_g_agy = GeminiAdapter().build_dispatch_spec(g_worker, "t.md", "/tmp", "out.md")
        self.assertEqual(spec_g_agy.cmd[0], "agy")
        g_worker.command = "gemini"
        spec_g_gem = GeminiAdapter().build_dispatch_spec(g_worker, "t.md", "/tmp", "out.md")
        self.assertEqual(spec_g_gem.cmd[0], "gemini")

        claude_w = cfg.get_worker("C1")
        claude_w.agent = "claude"
        claude_w.command = "claude"
        spec_cl = ClaudeAdapter().build_dispatch_spec(claude_w, "t.md", "/tmp", "out.md")
        self.assertEqual(spec_cl.cmd[:2], ["claude", "-p"])

        grok_w = cfg.get_worker("C1")
        grok_w.agent = "grok"
        grok_w.command = "grok-cli"
        grok_w.args = ["run", "--prompt", "{ticket}"]
        spec_gr = GrokAdapter().build_dispatch_spec(grok_w, "my_ticket.md", "/tmp", "out.md")
        self.assertEqual(spec_gr.cmd, ["grok-cli", "run", "--prompt", "my_ticket.md"])

        # Test ping outcomes: OK, out_of_credits, timeout, command_not_found
        adapter = get_adapter("codex")
        c1.command = "sh"
        res_ok = adapter.ping(
            c1,
            runner=lambda *a, **k: subprocess.CompletedProcess(a[0], 0, stdout="OK\n", stderr=""),
        )
        self.assertEqual(res_ok.status, "OK")

        res_quota = adapter.ping(
            c1,
            runner=lambda *a, **k: subprocess.CompletedProcess(a[0], 1, stdout="", stderr="Error: out of credits"),
        )
        self.assertEqual(res_quota.status, "額度用完")

        def raise_timeout(*a: object, **k: object) -> subprocess.CompletedProcess[str]:
            raise subprocess.TimeoutExpired(cmd="codex", timeout=5)

        res_timeout = adapter.ping(c1, runner=raise_timeout)
        self.assertEqual(res_timeout.status, "逾時")

        c1.command = "nonexistent_binary_xyz_999"
        res_not_found = adapter.ping(c1)
        self.assertEqual(res_not_found.status, "找不到指令")

    def test_openai_compatible_worker_bounds_and_self_check(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            workdir = root / "work"
            store = AmmStore(root)
            store.check_worker_review_gate("S", "task-local-1")

            # 1. Test directory sandbox bounds and tool call limit
            executor = BoundedToolExecutor(workdir=workdir, max_tool_calls=3, max_output_chars=50)
            with self.assertRaises(SandboxViolationError):
                executor.execute_tool("read_file", {"path": "../outside.txt"})
            with self.assertRaises(SandboxViolationError):
                executor.execute_tool("write_file", {"path": "/etc/passwd", "content": "x"})

            # Within bounds works (3rd call) and 4th call exceeds max_tool_calls=3
            executor.execute_tool("write_file", {"path": "a.txt", "content": "hello world"})
            with self.assertRaises(ToolLimitExceededError):
                executor.execute_tool("read_file", {"path": "a.txt"})

            # Output truncation check
            trunc_text, was_trunc = truncate_output("x" * 200, 60)
            self.assertTrue(was_trunc)
            self.assertLessEqual(len(trunc_text), 60)

            # 2. Test full OpenAI-compatible worker loop with self-check -> self_checked
            ticket_json = root / "task-local-1.json"
            ticket_json.write_text(
                json.dumps(
                    {
                        "id": "task-local-1",
                        "instruction": "Create answer.py printing 42",
                        "self_check": [["python3", "answer.py"]],
                    }
                ),
                encoding="utf-8",
            )

            responses = [
                {
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "tool_calls": [
                                    {
                                        "id": "call_1",
                                        "function": {
                                            "name": "write_file",
                                            "arguments": json.dumps(
                                                {"path": "answer.py", "content": "print(42)\n"}
                                            ),
                                        },
                                    }
                                ],
                            }
                        }
                    ]
                },
                {
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": "Created answer.py and verified.",
                            }
                        }
                    ]
                },
            ]
            call_idx = 0

            def fake_api(url: str, payload: dict[str, object]) -> dict[str, object]:
                nonlocal call_idx
                resp = responses[call_idx]
                call_idx += 1
                return resp

            result_path = root / "result.json"
            res = run_openai_compatible_worker(
                ticket_path=ticket_json,
                workdir=workdir,
                base_url="http://127.0.0.1:11434/v1",
                model="qwen3",
                result_path=result_path,
                store_root=root,
                task_id="task-local-1",
                request_fn=fake_api,
            )
            self.assertEqual(res["status"], "self_checked")
            self.assertTrue(res["self_check"]["passed"])
            task_after = store.load_task("task-local-1")
            self.assertEqual(task_after.status, "self_checked")

    def test_openai_command_sandbox_blocks_parent_directory(self) -> None:
        if sys.platform != "linux":
            self.skipTest("Landlock command sandbox is Linux-only")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            executor = BoundedToolExecutor(root / "work")
            inside = executor.execute_tool("run_command", {
                "command": ["python3", "-c", "from pathlib import Path; Path('ok.txt').write_text('ok')"]
            })
            self.assertEqual(inside["returncode"], 0, inside)
            self.assertEqual((root / "work" / "ok.txt").read_text(), "ok")

            outside = executor.execute_tool("run_command", {
                "command": ["python3", "-c", "from pathlib import Path; Path('../escape.txt').write_text('bad')"]
            })
            self.assertNotEqual(outside["returncode"], 0, outside)
            self.assertFalse((root / "escape.txt").exists())

            check = executor.run_self_check_commands([
                ["python3", "-c", "from pathlib import Path; Path('../escape2.txt').write_text('bad')"]
            ])
            self.assertFalse(check["passed"])
            self.assertFalse((root / "escape2.txt").exists())


class TestIntegrationLocalAndSSH(unittest.TestCase):
    def test_retry_has_separate_local_log_and_result(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            worker = root / "worker.sh"
            worker.write_text("#!/bin/sh\necho done\n", encoding="utf-8")
            worker.chmod(worker.stat().st_mode | stat.S_IEXEC)
            cfg = parse_config({
                "leader": {"name": "lead", "agent": "codex"},
                "workers": [{"name": "C1", "agent": "codex", "host": "local", "command": str(worker)}],
                "failover": ["C1"],
            })
            store = AmmStore(root)
            ticket = root / "retry.md"
            ticket.write_text("retry", encoding="utf-8")
            first = dispatch_ticket(cfg, store, ticket, "C1")
            wait_for_run(store, first.run_id, poll_interval=0.01)
            second = dispatch_ticket(cfg, store, ticket, "C1")
            wait_for_run(store, second.run_id, poll_interval=0.01)
            self.assertNotEqual(first.log_file, second.log_file)
            self.assertNotEqual(first.result_file, second.result_file)
            self.assertTrue(Path(first.result_file).exists())
            self.assertTrue(Path(second.result_file).exists())

    def test_init_all_four_leaders(self) -> None:
        expected_entries: dict[str, list[str]] = {
            "claude": ["skills/ai-multimachine/SKILL.md"],
            "codex": ["skills/ai-multimachine/SKILL.md", "AGENTS.md"],
            "gemini": ["GEMINI.md"],
            "grok": ["AGENTS.md"],
        }
        required_commands = (
            "amm init",
            "amm ping",
            "amm dispatch",
            "amm watch",
            "amm wait",
            "amm status",
            "amm failover",
            "amm review",
        )
        for leader, rel_entries in expected_entries.items():
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                rc = cli_main(["-c", str(root / "amm.yaml"), "init", "--leader", leader])
                self.assertEqual(rc, 0)
                self.assertTrue((root / "amm.yaml").is_file())
                self.assertTrue((root / "tickets").is_dir())
                self.assertTrue((root / "docs" / "LEADER.md").is_file())
                self.assertTrue((root / "docs" / "WORKER.md").is_file())
                self.assertTrue((root / "docs" / "TICKET-TEMPLATE.md").is_file())

                cfg = parse_config(load_raw_config((root / "amm.yaml").read_text(encoding="utf-8")))
                self.assertEqual(cfg.leader.agent, leader)

                for rel in rel_entries:
                    entry_file = root / rel
                    self.assertTrue(entry_file.is_file(), f"Missing {rel} for leader={leader}")
                    text = entry_file.read_text(encoding="utf-8")
                    self.assertIn("LEADER.md", text)
                    for cmd in required_commands:
                        self.assertIn(cmd, text, f"Missing '{cmd}' in {rel} for leader={leader}")
                    if rel.endswith("SKILL.md"):
                        self.assertTrue(text.startswith("---\n"), "SKILL.md must start with YAML frontmatter")
                        self.assertIn("name: ai-multimachine", text)
                        self.assertIn("description:", text)

        # Verify codex init appends AGENTS.md snippet if AGENTS.md already exists without LEADER.md
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            existing_agents = root / "AGENTS.md"
            existing_agents.write_text("# Existing Project Instructions\nKeep existing rules.\n", encoding="utf-8")
            rc = cli_main(["-c", str(root / "amm.yaml"), "init", "--leader", "codex"])
            self.assertEqual(rc, 0)
            merged = existing_agents.read_text(encoding="utf-8")
            self.assertIn("# Existing Project Instructions", merged)
            self.assertIn("docs/LEADER.md", merged)
            self.assertTrue((root / "skills" / "ai-multimachine" / "SKILL.md").is_file())

    def test_local_end_to_end_dispatch_watch_wait_status_and_failover(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # 1. amm init --leader claude
            rc = cli_main(["-c", str(root / "amm.yaml"), "init", "--leader", "claude"])
            self.assertEqual(rc, 0)
            self.assertTrue((root / "amm.yaml").exists())
            self.assertTrue((root / "tickets").is_dir())
            self.assertTrue((root / "skills" / "ai-multimachine" / "SKILL.md").exists())
            self.assertTrue((root / "docs" / "LEADER.md").exists())

            # 2. Create a fake worker shell script
            fake_worker = root / "fake_worker.sh"
            fake_worker.write_text(
                "#!/bin/sh\n"
                "cat > /dev/null\n"
                "echo 'Worker processing ticket...'\n"
                "sleep 0.4\n"
                "echo 'Task completed OK'\n",
                encoding="utf-8",
            )
            fake_worker.chmod(fake_worker.stat().st_mode | stat.S_IEXEC)

            # Write config using fake_worker.sh
            cfg_file = root / "amm.yaml"
            cfg_file.write_text(
                f"""leader: {{name: lead, agent: claude}}
workers:
  - {{name: C1, agent: codex, host: local, command: "{fake_worker}", args: ["{{ticket}}"]}}
  - {{name: G,  agent: gemini, host: local, command: "{fake_worker}", args: ["{{ticket}}"]}}
failover: [C1, G]
notify: {{stdout: true}}
""",
                encoding="utf-8",
            )

            ticket = root / "tickets" / "001-demo.md"
            ticket.write_text("# Demo Ticket 001\nRun test.", encoding="utf-8")

            cfg = parse_config(load_raw_config(cfg_file.read_text(encoding="utf-8")))
            store = AmmStore(root)

            # 3. Dispatch to C1
            run_rec = dispatch_ticket(cfg, store, ticket, worker_name="C1", workdir=root)
            self.assertEqual(run_rec.run_id, "001-demo-C1")
            self.assertEqual(run_rec.status, "running")
            self.assertGreater(run_rec.pid, 0)

            # Duplicate dispatch to C1 while running must be rejected unless --force
            with self.assertRaises(WorkerBusyError):
                dispatch_ticket(cfg, store, ticket, worker_name="C1", workdir=root, force=False)

            # 4. Watch and wait for completion
            watched_rec, alert = watch_run(store, run_rec.run_id, stall_minutes=1.0, poll_interval=0.1)
            self.assertIsNone(alert)
            self.assertEqual(watched_rec.status, "completed")

            waited_rec = wait_for_run(store, run_rec.run_id, poll_interval=0.05)
            self.assertEqual(waited_rec.status, "completed")

            # 5. Status check
            runs = refresh_runs_status(store)
            self.assertEqual(len(runs), 1)
            self.assertEqual(runs[0].status, "completed")

            # 6. Simulate out of credits on C1 and test failover to G
            quota_worker = root / "quota_worker.sh"
            quota_worker.write_text(
                "#!/bin/sh\necho 'Error: out of credits'\nexit 1\n",
                encoding="utf-8",
            )
            quota_worker.chmod(quota_worker.stat().st_mode | stat.S_IEXEC)
            cfg.workers["C1"].command = str(quota_worker)

            ticket2 = root / "tickets" / "002-quota.md"
            ticket2.write_text("# Ticket 002\nNeeds failover.", encoding="utf-8")
            run2 = dispatch_ticket(cfg, store, ticket2, worker_name="C1", workdir=root)
            watched2, alert2 = watch_run(store, run2.run_id, stall_minutes=1.0, poll_interval=0.05)
            self.assertIsNotNone(alert2)
            self.assertEqual(watched2.status, "out_of_credits")

            r2_ticket, run_g = failover_run(cfg, store, run2.run_id)
            self.assertEqual(r2_ticket.name, "002-quota-r2-G.md")
            self.assertEqual(run_g.worker, "G")
            wait_for_run(store, run_g.run_id, poll_interval=0.05)
            self.assertEqual(store.load_run(run_g.run_id).status, "completed")

    def test_remote_ssh_dispatch_and_wait(self) -> None:
        ssh_host = os.environ.get("AMM_TEST_SSH_HOST", "").strip()
        if not ssh_host:
            # Probe if localhost ssh works passwordlessly
            probe = subprocess.run(
                ssh_base_cmd("localhost", connect_timeout=3) + ["echo ok"],
                capture_output=True,
                text=True,
                check=False,
            )
            if probe.returncode == 0 and "ok" in probe.stdout:
                ssh_host = "localhost"
            else:
                self.skipTest("AMM_TEST_SSH_HOST not set and localhost SSH unavailable")

        remote_tmp_dir = f"/tmp/amm-integration-test-{int(time.time())}-{os.getpid()}"
        try:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                cfg_yaml = f"""leader: {{name: lead, agent: claude}}
workers:
  - {{name: R1, agent: codex, host: "ssh://{ssh_host}", command: "sh", args: ["-c", "sleep 0.3; echo REMOTE_WORKER_DONE > {remote_tmp_dir}/r1-003-remote-last.md; echo REMOTE_LOG_OK"]}}
failover: [R1]
"""
                cfg = parse_config(load_raw_config(cfg_yaml))
                store = AmmStore(root)
                ticket = root / "003-remote.md"
                ticket.write_text("# Remote SSH test ticket\n", encoding="utf-8")

                rec = dispatch_ticket(
                    config=cfg,
                    store=store,
                    ticket_path=ticket,
                    worker_name="R1",
                    workdir=remote_tmp_dir,
                )
                self.assertEqual(rec.host, f"ssh://{ssh_host}")
                self.assertGreater(rec.pid, 0)

                finished = wait_for_run(store, rec.run_id, poll_interval=0.2)
                self.assertEqual(finished.status, "completed")

                # Verify remote log & result exist on remote host
                check_res = subprocess.run(
                    ssh_base_cmd(ssh_host) + [f"cat {remote_tmp_dir}/r1-003-remote.log"],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(check_res.returncode, 0)
                self.assertIn("REMOTE_LOG_OK", check_res.stdout)
        finally:
            subprocess.run(
                ssh_base_cmd(ssh_host) + [f"rm -rf {remote_tmp_dir}"],
                capture_output=True,
                text=True,
                check=False,
            )


class TestNotifierAndPrivacyScan(unittest.TestCase):
    def test_notifier_channels(self) -> None:
        cfg = parse_config(load_raw_config(DEFAULT_AMM_YAML))
        cfg.notify.stdout = False
        cfg.notify.webhook_url = "https://example.com/hook"
        sent_requests: list[str] = []

        def fake_sender(req: object, timeout: int = 15) -> bytes:
            url = getattr(req, "full_url", "")
            sent_requests.append(url)
            return b'{"ok": true}'

        notifier = Notifier(cfg.notify, http_sender=fake_sender)
        with mock.patch.dict(os.environ, {"AMM_TG_TOKEN": "123456:DummyTokenForUnitTest", "AMM_TG_CHAT": "999"}):
            res = notifier.notify("Test alert")
            self.assertTrue(res.get("telegram"))
            self.assertTrue(res.get("webhook"))
            self.assertEqual(len(sent_requests), 2)

    def test_repository_privacy_scan_passes(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        violations = scan_directory(repo_root)
        self.assertEqual(violations, [], f"Privacy scan found violations: {violations}")

    def test_privacy_scanner_catches_forbidden_items(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bad_file = root / "leak.txt"
            # Dynamically use decoded term from scanner without writing literal in test source
            forbidden_sample = FORBIDDEN_TERMS[0]
            octets = (100, 101, 102, 103)
            sample_tailscale_ip = f"{octets[0]}.{octets[1]}.{octets[2]}.{octets[3]}"
            bad_file.write_text(
                f"Host is {forbidden_sample}\n"
                f"IP is {sample_tailscale_ip}\n"
                f"Brand is {BRAND_TERM}\n",
                encoding="utf-8",
            )
            violations = scan_directory(root)
            self.assertGreaterEqual(len(violations), 3)

            # Brand in LICENSE and README.md is allowed
            bad_file.unlink()
            (root / "LICENSE").write_text(f"Copyright {BRAND_TERM}\n", encoding="utf-8")
            (root / "README.md").write_text(f"By {BRAND_TERM}\n", encoding="utf-8")
            self.assertEqual(scan_directory(root), [])


class TestRemoteOpenAIBearerAndTaskType(unittest.TestCase):
    def test_reject_hardcoded_worker_api_key(self) -> None:
        bad_yaml = """
leader: {name: lead, agent: claude}
workers:
  - {name: trial, agent: openai-compatible, host: local, base_url: "https://example.com/v1", model: "demo", api_key: "demo-secret"}
"""
        with self.assertRaises(ConfigError) as ctx:
            parse_config(load_raw_config(bad_yaml))
        self.assertIn("api_key_env", str(ctx.exception))

    def test_api_key_env_dispatch_ping_and_task_type(self) -> None:
        yaml_text = """
leader: {name: lead, agent: claude}
workers:
  - {name: trial, agent: openai-compatible, host: local, base_url: "https://example.com/v1", model: "demo-model", api_key_env: "DEMO_TRIAL_KEY"}
failover: []
"""
        cfg = parse_config(load_raw_config(yaml_text))
        worker = cfg.get_worker("trial")
        self.assertEqual(worker.api_key_env, "DEMO_TRIAL_KEY")

        adapter = OpenAICompatibleAdapter()
        spec = adapter.build_dispatch_spec(
            worker=worker,
            ticket_path="tickets/001.md",
            workdir="/tmp/w",
            result_file="/tmp/w/out.md",
            task_id="001",
            task_type="summarize",
        )
        self.assertIn("--api-key-env", spec.cmd)
        self.assertIn("DEMO_TRIAL_KEY", spec.cmd)
        self.assertIn("--task-type", spec.cmd)
        self.assertIn("summarize", spec.cmd)

        # Missing env var yields a clear ping error
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("DEMO_TRIAL_KEY", None)
            missing_res = adapter.ping(worker)
            self.assertEqual(missing_res.status, "錯誤")
            self.assertIn("DEMO_TRIAL_KEY", missing_res.detail)

        # Present env var sends Authorization Bearer and X-Task-Type: other
        captured_headers: dict[str, str] = {}

        class _FakeResp:
            def __enter__(self) -> object:
                return self

            def __exit__(self, *args: object) -> None:
                return None

            def read(self) -> bytes:
                return b'{"choices":[{"message":{"content":"OK"}}]}'

        def fake_urlopen(req: object, timeout: int = 15) -> _FakeResp:
            captured_headers.clear()
            for k, v in req.header_items():  # type: ignore[attr-defined]
                captured_headers[k.lower()] = v
            return _FakeResp()

        with (
            mock.patch.dict(os.environ, {"DEMO_TRIAL_KEY": "demo-bearer-token"}),
            mock.patch("urllib.request.urlopen", side_effect=fake_urlopen),
        ):
            ok_res = adapter.ping(worker)
            self.assertEqual(ok_res.status, "OK")
            self.assertEqual(captured_headers.get("authorization"), "Bearer demo-bearer-token")
            self.assertEqual(captured_headers.get("x-task-type"), "other")

            # Also verify default_chat_completion_call sends Bearer and X-Task-Type
            resp = default_chat_completion_call(
                "https://example.com/v1",
                {"model": "demo-model", "messages": [{"role": "user", "content": "hi"}]},
                api_key_env="DEMO_TRIAL_KEY",
                task_type="translate",
            )
            self.assertIn("choices", resp)
            self.assertEqual(captured_headers.get("authorization"), "Bearer demo-bearer-token")
            self.assertEqual(captured_headers.get("x-task-type"), "translate")

    def test_markdown_ticket_task_type_parsing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            md = Path(td) / "001-extract.md"
            md.write_text("task_type: extract\n\nPlease extract fields.\n", encoding="utf-8")
            spec = parse_ticket_spec(md)
            self.assertEqual(spec.get("task_type"), "extract")

    def test_sse_stream_assembly_content_and_tool_calls(self) -> None:
        sse_body = (
            'data: {"choices":[{"delta":{"role":"assistant","content":"你好"}}]}\n\n'
            'data: {"choices":[{"delta":{"content":"世界"}}]}\n\n'
            'data: {"choices":[],"usage":{"prompt_tokens":10,"completion_tokens":4,"total_tokens":14}}\n\n'
            "data: [DONE]\n"
        ).encode()

        class _FakeSSEResp:
            def __init__(self) -> None:
                self.headers = {"Content-Type": "text/event-stream; charset=utf-8"}

            def __enter__(self) -> object:
                return self

            def __exit__(self, *args: object) -> None:
                return None

            def read(self) -> bytes:
                return sse_body

        with (
            mock.patch.dict(os.environ, {"DEMO_TRIAL_KEY": "demo-bearer-token"}),
            mock.patch("urllib.request.urlopen", return_value=_FakeSSEResp()),
        ):
            assembled = default_chat_completion_call(
                "https://example.com/v1",
                {"model": "demo-model", "messages": [{"role": "user", "content": "hi"}], "stream": True},
                api_key_env="DEMO_TRIAL_KEY",
                task_type="summarize",
            )
            self.assertEqual(assembled["choices"][0]["message"]["content"], "你好世界")
            self.assertEqual(assembled["usage"]["total_tokens"], 14)


if __name__ == "__main__":
    unittest.main()
