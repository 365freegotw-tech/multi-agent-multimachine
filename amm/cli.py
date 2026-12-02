"""Command-line interface for AI Multimachine (amm)."""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from amm import __version__
from amm.adapters import PingResult, get_adapter
from amm.config import DEFAULT_AMM_YAML, AmmConfig, ConfigError, load_config
from amm.monitor import (
    create_failover_ticket,
    select_failover_worker,
    wait_for_run,
    watch_run,
)
from amm.notifier import Notifier
from amm.process import (
    ProcessError,
    ensure_result_file,
    is_pid_alive,
    spawn_local_background,
    spawn_remote_background,
)
from amm.state import (
    AmmStore,
    GateBlockedError,
    RunRecord,
    StateError,
    configure_timezone,
    now_iso,
)

LEADER_ENTRY_FILES: dict[str, tuple[str, ...]] = {
    "claude": ("skills/ai-multimachine/SKILL.md",),
    "codex": ("skills/ai-multimachine/SKILL.md", "AGENTS.md"),
    "gemini": ("GEMINI.md",),
    "grok": ("AGENTS.md",),
}

_PACKAGE_REPO_ROOT = Path(__file__).resolve().parent.parent

_FALLBACK_Templates: dict[str, str] = {
    "skills/ai-multimachine/SKILL.md": (
        "---\n"
        "name: ai-multimachine\n"
        "description: 跨多台主機與多種 AI 模型的總指揮協作技能。當使用者要求擔任總指揮（Leader）、"
        "拆解與派發工單、跨機 SSH 調度工人、監看背景工單、處理額度耗盡改派（-r2 failover）或執行審查閘門（review gate）驗收時觸發。\n"
        "---\n\n"
        "# AI Multimachine (amm) 總指揮技能入口\n\n"
        "請先閱讀並遵守 [docs/LEADER.md](../../docs/LEADER.md)、[docs/WORKER.md](../../docs/WORKER.md) "
        "與 [docs/TICKET-TEMPLATE.md](../../docs/TICKET-TEMPLATE.md)。\n\n"
        "## amm 指令\n"
        "- `amm init --leader claude|codex|gemini|grok`\n"
        "- `amm ping [worker...]`\n"
        "- `amm dispatch <ticket.md> --to <worker>`\n"
        "- `amm watch <run-id> --stall-min 20`\n"
        "- `amm wait <run-id>`\n"
        "- `amm status`\n"
        "- `amm failover <run-id>`\n"
        "- `amm review <task-id> --approve|--reject|--clarify|--cancel --notes \"...\"`\n"
    ),
    "GEMINI.md": (
        "# AI Multimachine (amm) — Gemini CLI 總指揮入口\n\n"
        "擔任總指揮（Leader）時，請先閱讀並遵守 [docs/LEADER.md](docs/LEADER.md)、"
        "[docs/WORKER.md](docs/WORKER.md) 與 [docs/TICKET-TEMPLATE.md](docs/TICKET-TEMPLATE.md)。\n\n"
        "## amm 指令\n"
        "- `amm init --leader gemini`\n"
        "- `amm ping [worker...]`\n"
        "- `amm dispatch <ticket.md> --to <worker>`\n"
        "- `amm watch <run-id> --stall-min 20`\n"
        "- `amm wait <run-id>`\n"
        "- `amm status`\n"
        "- `amm failover <run-id>`\n"
        "- `amm review <task-id> --approve|--reject|--clarify|--cancel --notes \"...\"`\n"
    ),
    "AGENTS.md": (
        "# AI Multimachine (amm) — Agent Orchestration Instructions (AGENTS.md)\n\n"
        "擔任總指揮（Leader）時，請先閱讀並遵守 [docs/LEADER.md](docs/LEADER.md)、"
        "[docs/WORKER.md](docs/WORKER.md) 與 [docs/TICKET-TEMPLATE.md](docs/TICKET-TEMPLATE.md)。\n\n"
        "## amm 指令\n"
        "- `amm init --leader codex|grok`\n"
        "- `amm ping [worker...]`\n"
        "- `amm dispatch <ticket.md> --to <worker>`\n"
        "- `amm watch <run-id> --stall-min 20`\n"
        "- `amm wait <run-id>`\n"
        "- `amm status`\n"
        "- `amm failover <run-id>`\n"
        "- `amm review <task-id> --approve|--reject|--clarify|--cancel --notes \"...\"`\n"
    ),
    "docs/LEADER.md": (
        "# AI Multimachine 總指揮制度規範（Leader Rules）\n\n"
        "Leader 負責規劃、派單（`amm dispatch`）、監看（`amm watch` / `amm wait`）與驗收（`amm review`）。\n"
    ),
}

_DOC_REL_PATHS: tuple[str, ...] = (
    "docs/LEADER.md",
    "docs/LEADER.en.md",
    "docs/WORKER.md",
    "docs/WORKER.en.md",
    "docs/TICKET-TEMPLATE.md",
)


def _read_template_text(rel_path: str) -> str:
    src = _PACKAGE_REPO_ROOT / rel_path
    if src.is_file():
        return src.read_text(encoding="utf-8")
    return _FALLBACK_Templates.get(rel_path, "")


class WorkerBusyError(StateError):
    """Raised when dispatching to a worker that already has a running job without --force."""


def init_project(
    root: Path | str = ".",
    leader_agent: str = "claude",
) -> dict[str, Any]:
    """Initialize amm.yaml, tickets/ directory, docs/, and leader entry file(s)."""
    if leader_agent not in LEADER_ENTRY_FILES:
        raise ValueError(f"Unsupported leader agent: {leader_agent}")

    root_path = Path(root).resolve()
    root_path.mkdir(parents=True, exist_ok=True)

    tickets_dir = root_path / "tickets"
    tickets_dir.mkdir(parents=True, exist_ok=True)

    docs_dir = root_path / "docs"
    docs_dir.mkdir(parents=True, exist_ok=True)
    for doc_rel in _DOC_REL_PATHS:
        target_doc = root_path / doc_rel
        if not target_doc.exists():
            text = _read_template_text(doc_rel)
            if text:
                target_doc.parent.mkdir(parents=True, exist_ok=True)
                target_doc.write_text(text, encoding="utf-8")

    leader_doc = docs_dir / "LEADER.md"

    config_path = root_path / "amm.yaml"
    yaml_text = DEFAULT_AMM_YAML.replace(
        "leader: {name: lead, agent: claude}",
        f"leader: {{name: lead, agent: {leader_agent}}}",
    )
    if not config_path.exists():
        config_path.write_text(yaml_text, encoding="utf-8")

    entry_files: list[Path] = []
    for entry_rel in LEADER_ENTRY_FILES[leader_agent]:
        entry_path = root_path / entry_rel
        entry_path.parent.mkdir(parents=True, exist_ok=True)
        template_text = _read_template_text(entry_rel)
        if not entry_path.exists():
            entry_path.write_text(template_text, encoding="utf-8")
        elif entry_rel == "AGENTS.md":
            existing = entry_path.read_text(encoding="utf-8")
            if "docs/LEADER.md" not in existing:
                sep = "\n\n" if existing and not existing.endswith("\n\n") else ""
                entry_path.write_text(existing + sep + template_text, encoding="utf-8")
        entry_files.append(entry_path)

    return {
        "config": config_path,
        "tickets_dir": tickets_dir,
        "leader_doc": leader_doc,
        "entry_file": entry_files[0],
        "entry_files": entry_files,
    }


def ping_workers(
    config: AmmConfig,
    worker_names: list[str] | None = None,
    timeout: int = 15,
) -> list[PingResult]:
    """Ping specified workers (or all configured workers) with a short prompt."""
    names = worker_names if worker_names else list(config.workers.keys())
    results: list[PingResult] = []
    for name in names:
        worker = config.get_worker(name)
        adapter = get_adapter(worker.agent)
        res = adapter.ping(worker, timeout=timeout)
        results.append(res)
    return results


def _allocate_run_id(store: AmmStore, ticket_stem: str, worker_name: str) -> str:
    base_id = f"{ticket_stem}-{worker_name}"
    if not store.run_path(base_id).exists():
        return base_id
    idx = 2
    while store.run_path(f"{base_id}-{idx}").exists():
        idx += 1
    return f"{base_id}-{idx}"


def dispatch_ticket(
    config: AmmConfig,
    store: AmmStore,
    ticket_path: Path | str,
    worker_name: str,
    workdir: Path | str | None = None,
    force: bool = False,
    task_id: str | None = None,
    task_type: str | None = None,
    alive_fn: Callable[[str, int], bool] = is_pid_alive,
) -> RunRecord:
    """Dispatch a ticket to a local or remote worker and record metadata in .amm/runs/<id>.json."""
    worker = config.get_worker(worker_name)
    configure_timezone(config.timezone)
    t_path = Path(ticket_path).resolve()
    if not t_path.exists():
        raise FileNotFoundError(f"Ticket file not found: {t_path}")

    # 1. Check active runs for this worker
    active_runs = store.get_active_runs_for_worker(
        worker.name,
        is_alive_fn=lambda r: alive_fn(r.host, r.pid),
    )
    if active_runs and not force:
        active_ids = ", ".join(r.run_id for r in active_runs)
        raise WorkerBusyError(
            f"Worker '{worker.name}' already has running job(s): {active_ids}. "
            "Refusing duplicate dispatch (use --force to override)."
        )

    # 2. Check local-LLM review gate if applicable
    effective_task_id: str | None = task_id
    if worker.requires_review_gate:
        effective_task_id = effective_task_id or t_path.stem
        task_rec = store.check_worker_review_gate(worker.name, effective_task_id)
        task_rec.ticket = str(t_path)
        task_rec.transition_to("running", notes=f"Dispatched to {worker.name}")
        store.save_task(task_rec)

    run_id = _allocate_run_id(store, t_path.stem, worker.name)
    adapter = get_adapter(worker.agent)

    if not worker.is_remote:
        local_workdir = Path(workdir or worker.workdir or store.root).resolve()
        local_workdir.mkdir(parents=True, exist_ok=True)
        retry_suffix = run_id.removeprefix(f"{t_path.stem}-{worker.name}")
        log_file = str(local_workdir / f"{worker.name.lower()}-{t_path.stem}{retry_suffix}.log")
        result_file = str(local_workdir / f"{worker.name.lower()}-{t_path.stem}{retry_suffix}-last.md")
        spec = adapter.build_dispatch_spec(
            worker=worker,
            ticket_path=t_path,
            workdir=local_workdir,
            result_file=result_file,
            store_root=store.root,
            task_id=effective_task_id,
            task_type=task_type,
        )
        pid = spawn_local_background(
            cmd=spec.cmd,
            workdir=local_workdir,
            log_path=log_file,
            stdin_path=t_path if spec.use_stdin else None,
        )
        effective_workdir = str(local_workdir)
    else:
        remote_workdir = str(workdir or worker.workdir or f"/tmp/amm-work/{run_id}")
        remote_ticket_name = t_path.name
        remote_log_name = f"{worker.name.lower()}-{t_path.stem}.log"
        remote_result_name = f"{worker.name.lower()}-{t_path.stem}-last.md"
        log_file = f"{remote_workdir}/{remote_log_name}"
        result_file = f"{remote_workdir}/{remote_result_name}"
        spec = adapter.build_dispatch_spec(
            worker=worker,
            ticket_path=f"{remote_workdir}/{remote_ticket_name}",
            workdir=remote_workdir,
            result_file=result_file,
            store_root=None,
            task_id=effective_task_id,
            task_type=task_type,
        )
        pid = spawn_remote_background(
            ssh_target=worker.ssh_target,
            remote_cmd=spec.cmd,
            local_ticket=t_path,
            remote_workdir=remote_workdir,
            remote_ticket_name=remote_ticket_name,
            remote_log_name=remote_log_name,
            use_stdin=spec.use_stdin,
        )
        effective_workdir = remote_workdir

    record = RunRecord(
        run_id=run_id,
        worker=worker.name,
        agent=worker.agent,
        host=worker.host,
        pid=pid,
        ticket=str(t_path),
        workdir=effective_workdir,
        log_file=log_file,
        result_file=result_file,
        started_at=now_iso(config.timezone),
        started_epoch=time.time(),
        status="running",
        task_id=effective_task_id,
    )
    store.save_run(record)
    return record


def failover_run(
    config: AmmConfig,
    store: AmmStore,
    run_id: str,
    alive_fn: Callable[[str, int], bool] = is_pid_alive,
) -> tuple[Path, RunRecord]:
    """Handle quota failover for an interrupted run: create <ticket>-r2-<worker>.md and dispatch."""
    old_run = store.load_run(run_id)

    # Determine busy workers and out-of-credits workers
    busy_workers: set[str] = set()
    exhausted_workers: set[str] = {old_run.worker}
    for r in store.list_runs():
        if r.status == "out_of_credits":
            exhausted_workers.add(r.worker)
        elif r.status == "running" and r.run_id != old_run.run_id and alive_fn(r.host, r.pid):
            busy_workers.add(r.worker)

    next_worker = select_failover_worker(
        config=config,
        failed_worker=old_run.worker,
        unavailable_workers=exhausted_workers,
        busy_workers=busy_workers,
    )

    new_ticket_path = create_failover_ticket(
        original_ticket=old_run.ticket,
        next_worker=next_worker,
        prev_worker=old_run.worker,
        prev_run_id=old_run.run_id,
    )

    old_run.status = "out_of_credits"
    old_run.notes = f"Failed over to {next_worker} via {new_ticket_path.name}"
    store.save_run(old_run)

    next_worker_cfg = config.get_worker(next_worker)
    next_workdir = old_run.workdir if not next_worker_cfg.is_remote and old_run.host == "local" else None
    new_run = dispatch_ticket(
        config=config,
        store=store,
        ticket_path=new_ticket_path,
        worker_name=next_worker,
        workdir=next_workdir,
        alive_fn=alive_fn,
    )
    return new_ticket_path, new_run


def refresh_runs_status(
    store: AmmStore,
    alive_fn: Callable[[str, int], bool] = is_pid_alive,
) -> list[RunRecord]:
    """List all runs and refresh status of any 'running' records whose PID has exited."""
    runs = store.list_runs()
    for r in runs:
        if r.status == "running" and not alive_fn(r.host, r.pid):
            r.status = "completed"
            ensure_result_file(r.host, r.log_file, r.result_file)
            store.save_run(r)
    return runs


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="amm",
        description="AI Multimachine (amm) - Cross-platform multi-agent AI orchestrator across multiple machines.",
    )
    parser.add_argument(
        "-c",
        "--config",
        default="amm.yaml",
        help="Path to amm.yaml configuration file (default: amm.yaml)",
    )
    parser.add_argument("--version", action="version", version=f"amm {__version__}")
    sub = parser.add_subparsers(dest="subcommand", required=True)

    # 1. amm init
    p_init = sub.add_parser("init", help="Initialize amm.yaml, tickets/, and leader entry file")
    p_init.add_argument(
        "--leader",
        choices=["claude", "codex", "gemini", "grok"],
        default="claude",
        help="Leader AI agent type (default: claude)",
    )

    # 2. amm ping
    p_ping = sub.add_parser("ping", help="Ping workers with a minimal prompt to verify availability")
    p_ping.add_argument("workers", nargs="*", help="Worker names to ping (default: all)")
    p_ping.add_argument("--timeout", type=int, default=15, help="Ping timeout in seconds")

    # 3. amm dispatch
    p_dispatch = sub.add_parser("dispatch", help="Dispatch a ticket to a local or remote worker")
    p_dispatch.add_argument("ticket", help="Path to ticket file (e.g. tickets/001.md)")
    p_dispatch.add_argument("--to", required=True, dest="worker", help="Target worker name")
    p_dispatch.add_argument("--workdir", default=None, help="Working directory (local or remote)")
    p_dispatch.add_argument(
        "--force",
        action="store_true",
        help="Force dispatch even if the target worker already has a running job",
    )
    p_dispatch.add_argument("--task-id", default=None, help="Task ID for local-LLM review gate")
    p_dispatch.add_argument(
        "--task-type",
        default=None,
        help="Task type sent via X-Task-Type header for OpenAI-compatible workers (e.g. summarize, translate, extract, code-small, other)",
    )

    # 4. amm wait
    p_wait = sub.add_parser("wait", help="Wait for a run's PID to finish (local or remote, no pgrep -f)")
    p_wait.add_argument("run_id", help="Run ID to wait for")
    p_wait.add_argument("--interval", type=float, default=1.0, help="Poll interval in seconds")

    # 5. amm watch
    p_watch = sub.add_parser(
        "watch",
        help="Monitor a run for stall, quota exhaustion, or decision prompts and send notification",
    )
    p_watch.add_argument("run_id", help="Run ID to watch")
    p_watch.add_argument(
        "--stall-min",
        type=float,
        default=20.0,
        help="Minutes of unchanged log before triggering a stall alert (default: 20)",
    )
    p_watch.add_argument("--interval", type=float, default=2.0, help="Poll interval in seconds")

    # 6. amm status
    sub.add_parser("status", help="List status of all recorded runs")

    # 7. amm failover
    p_failover = sub.add_parser(
        "failover",
        help="Failover an interrupted/out-of-credits run to the next available worker with a -r2 ticket",
    )
    p_failover.add_argument("run_id", help="Run ID to failover")

    # 8. amm review
    p_review = sub.add_parser(
        "review",
        help="Leader review gate for local-LLM worker tasks (--approve/--reject/--clarify/--cancel)",
    )
    p_review.add_argument("task_id", help="Task ID to review")
    decision_group = p_review.add_mutually_exclusive_group(required=True)
    decision_group.add_argument("--approve", action="store_true", help="Approve a self_checked task")
    decision_group.add_argument("--reject", action="store_true", help="Reject a task for revision")
    decision_group.add_argument("--clarify", action="store_true", help="Provide clarification notes")
    decision_group.add_argument("--cancel", action="store_true", help="Cancel a stopped task")
    p_review.add_argument("--notes", required=True, help="Mandatory leader review notes")
    p_review.add_argument("--actor", default=None, help="Identity executing the review (must be leader)")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    cfg_path = Path(args.config)
    root_dir = cfg_path.resolve().parent if cfg_path.parent != Path("") else Path.cwd()

    try:
        if args.subcommand == "init":
            created = init_project(root=root_dir, leader_agent=args.leader)
            entries_str = ", ".join(str(p) for p in created["entry_files"])
            print(
                f"Initialized AI Multimachine (leader={args.leader}):\n"
                f"  config: {created['config']}\n"
                f"  tickets: {created['tickets_dir']}\n"
                f"  entry: {entries_str}\n"
                f"  docs: {created['leader_doc']}"
            )
            return 0

        config = load_config(cfg_path)
        configure_timezone(config.timezone)
        store = AmmStore(root_dir)

        if args.subcommand == "ping":
            results = ping_workers(config, args.workers, timeout=args.timeout)
            for r in results:
                print(f"{r.worker} ({r.agent} @ {r.host}): {r.status}" + (f" - {r.detail}" if r.detail else ""))
            return 0

        if args.subcommand == "dispatch":
            rec = dispatch_ticket(
                config=config,
                store=store,
                ticket_path=args.ticket,
                worker_name=args.worker,
                workdir=args.workdir,
                force=args.force,
                task_id=args.task_id,
                task_type=args.task_type,
            )
            print(
                f"Dispatched {rec.run_id}: worker={rec.worker} host={rec.host} "
                f"PID={rec.pid} log={rec.log_file} result={rec.result_file}"
            )
            return 0

        if args.subcommand == "wait":
            rec = wait_for_run(store, args.run_id, poll_interval=args.interval)
            print(f"Run {rec.run_id} finished: status={rec.status} PID={rec.pid}")
            return 0

        if args.subcommand == "watch":
            notifier = Notifier(config.notify)
            rec, alert = watch_run(
                store=store,
                run_id=args.run_id,
                stall_minutes=args.stall_min,
                poll_interval=args.interval,
                notify_cb=lambda msg, r: notifier.notify(msg, {"run_id": r.run_id, "status": r.status}),
            )
            if alert is None:
                print(f"Run {rec.run_id} completed normally (status={rec.status}).")
                return 0
            return 2

        if args.subcommand == "status":
            runs = refresh_runs_status(store)
            if not runs:
                print("No runs recorded.")
                return 0
            for r in runs:
                print(
                    f"{r.run_id}\tworker={r.worker}\thost={r.host}\tpid={r.pid}\t"
                    f"status={r.status}\tstarted={r.started_at}"
                )
            return 0

        if args.subcommand == "failover":
            new_ticket, new_run = failover_run(config, store, args.run_id)
            print(
                f"Failover ticket {new_ticket.name} dispatched as {new_run.run_id} "
                f"to worker {new_run.worker} (PID={new_run.pid})"
            )
            return 0

        if args.subcommand == "review":
            decision = (
                "approve"
                if args.approve
                else "reject"
                if args.reject
                else "clarify"
                if args.clarify
                else "cancel"
            )
            task = store.review_task(
                config=config,
                task_id=args.task_id,
                decision=decision,
                notes=args.notes,
                actor=args.actor,
            )
            print(json.dumps({"task_id": task.task_id, "status": task.status, "notes": task.notes}, ensure_ascii=False))
            return 0

    except (ConfigError, StateError, GateBlockedError, ProcessError, FileNotFoundError, PermissionError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
