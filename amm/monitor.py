"""Quota detection, stall monitoring, and failover selection logic."""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from pathlib import Path

from amm.config import AmmConfig
from amm.process import ensure_result_file, is_pid_alive, read_log_tail
from amm.state import AmmStore, RunRecord

QUOTA_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"out of credits", re.IGNORECASE),
    re.compile(r"insufficient[_\s]quota", re.IGNORECASE),
    re.compile(r"quota exceeded", re.IGNORECASE),
    re.compile(r"exceeded your current quota", re.IGNORECASE),
    re.compile(r"rate[_\s]limit[_\s](exceeded|reached)", re.IGNORECASE),
    re.compile(r"too many requests", re.IGNORECASE),
    re.compile(r"credit balance is too low", re.IGNORECASE),
    re.compile(r"usage limit (reached|exceeded)", re.IGNORECASE),
    re.compile(r"billing hard limit", re.IGNORECASE),
    re.compile(r"額度用完|額度不足", re.IGNORECASE),
)

DECISION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"待決定"),
    re.compile(r"待授權"),
    re.compile(r"needs[_\s]decision", re.IGNORECASE),
    re.compile(r"needs[_\s]clarification", re.IGNORECASE),
)


def detect_quota_exhausted(text: str) -> str | None:
    """Return the matched quota/rate-limit phrase if found in text, else None."""
    if not text:
        return None
    for pat in QUOTA_PATTERNS:
        m = pat.search(text)
        if m:
            return m.group(0)
    return None


def detect_needs_decision(text: str) -> str | None:
    """Return the matched decision/authorization phrase if found in text, else None."""
    if not text:
        return None
    for pat in DECISION_PATTERNS:
        m = pat.search(text)
        if m:
            return m.group(0)
    return None


def _local_result_succeeded(run: RunRecord) -> bool:
    """A finished local worker result takes precedence over words quoted in its log."""
    if run.host != "local":
        return False
    try:
        content = Path(run.result_file).read_text(encoding="utf-8")
    except OSError:
        return False
    if not content.strip():
        return False
    try:
        result = json.loads(content)
    except ValueError:
        return True  # CLI adapters write the final answer only on successful completion.
    return isinstance(result, dict) and result.get("status") == "self_checked"


class StallDetector:
    """Tracks log file size over time using an injectable clock function."""

    def __init__(
        self,
        stall_minutes: float = 20.0,
        clock_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.stall_seconds = float(stall_minutes) * 60.0
        self.clock_fn = clock_fn
        self.last_size: int | None = None
        self.last_change_time: float = self.clock_fn()

    def observe(self, current_size: int) -> bool:
        """Record current log size and return True if stalled for >= stall_minutes."""
        now = self.clock_fn()
        if self.last_size is None or current_size != self.last_size:
            self.last_size = current_size
            self.last_change_time = now
            return False
        elapsed = now - self.last_change_time
        return elapsed >= self.stall_seconds


def wait_for_run(
    store: AmmStore,
    run_id: str,
    poll_interval: float = 1.0,
    sleep_fn: Callable[[float], None] = time.sleep,
    alive_fn: Callable[[str, int], bool] = is_pid_alive,
    log_reader: Callable[[str, str], tuple[int, str]] = read_log_tail,
) -> RunRecord:
    """Wait until the run's PID exits (local or remote), then update its status."""
    run = store.load_run(run_id)
    while alive_fn(run.host, run.pid):
        sleep_fn(poll_interval)

    if _local_result_succeeded(run):
        run.status = "completed"
        store.save_run(run)
        return run

    _, tail_text = log_reader(run.host, run.log_file)
    quota_match = detect_quota_exhausted(tail_text)
    decision_match = detect_needs_decision(tail_text)
    if quota_match:
        run.status = "out_of_credits"
        run.notes = f"Quota exhausted ({quota_match})"
    elif decision_match:
        run.status = "needs_decision"
        run.notes = f"Needs decision ({decision_match})"
    elif run.status == "running":
        run.status = "completed"
        ensure_result_file(run.host, run.log_file, run.result_file)
    store.save_run(run)
    return run


def watch_run(
    store: AmmStore,
    run_id: str,
    stall_minutes: float = 20.0,
    poll_interval: float = 2.0,
    clock_fn: Callable[[], float] = time.monotonic,
    sleep_fn: Callable[[float], None] = time.sleep,
    alive_fn: Callable[[str, int], bool] = is_pid_alive,
    log_reader: Callable[[str, str], tuple[int, str]] = read_log_tail,
    notify_cb: Callable[[str, RunRecord], None] | None = None,
) -> tuple[RunRecord, str | None]:
    """Watch a run for log stall, quota exhaustion, or decision markers.

    Returns (updated_run_record, alert_message_or_None).
    """
    run = store.load_run(run_id)
    detector = StallDetector(stall_minutes=stall_minutes, clock_fn=clock_fn)

    while True:
        size, tail_text = log_reader(run.host, run.log_file)
        if not alive_fn(run.host, run.pid):
            if _local_result_succeeded(run):
                run.status = "completed"
                store.save_run(run)
                return run, None
            # Re-check tail one final time after process exit
            _, final_tail = log_reader(run.host, run.log_file)
            q_final = detect_quota_exhausted(final_tail)
            if q_final:
                run.status = "out_of_credits"
                run.notes = f"Quota exhausted: {q_final}"
                store.save_run(run)
                msg = f"[AMM ALERT] Run {run.run_id} (worker {run.worker}) out of credits: {q_final}"
                if notify_cb:
                    notify_cb(msg, run)
                return run, msg

            d_final = detect_needs_decision(final_tail)
            if d_final:
                run.status = "needs_decision"
                run.notes = f"Needs decision: {d_final}"
                store.save_run(run)
                msg = f"[AMM ALERT] Run {run.run_id} (worker {run.worker}) needs decision: {d_final}"
                if notify_cb:
                    notify_cb(msg, run)
                return run, msg

            run.status = "completed"
            ensure_result_file(run.host, run.log_file, run.result_file)
            store.save_run(run)
            return run, None

        # CLI workers may echo a failover ticket containing quota/decision words while still running.
        if detector.observe(size):
            run.status = "stalled"
            run.notes = f"Log stalled for >= {stall_minutes} min ({size} bytes)"
            store.save_run(run)
            msg = (
                f"[AMM ALERT] Run {run.run_id} (worker {run.worker}) stalled: "
                f"log unchanged for {stall_minutes} minutes ({size} bytes)"
            )
            if notify_cb:
                notify_cb(msg, run)
            return run, msg

        sleep_fn(poll_interval)


def select_failover_worker(
    config: AmmConfig,
    failed_worker: str,
    unavailable_workers: set[str] | None = None,
    busy_workers: set[str] | None = None,
) -> str:
    """Select the next available worker from config.failover order."""
    if not config.failover:
        raise ValueError("No failover workers configured in amm.yaml")

    unavailable = set(unavailable_workers or ())
    unavailable.add(failed_worker)
    busy = set(busy_workers or ())

    order = list(config.failover)
    if failed_worker in order:
        idx = order.index(failed_worker)
        candidates = order[idx + 1:] + order[:idx]
    else:
        candidates = order

    for candidate in candidates:
        if candidate not in unavailable and candidate not in busy:
            return candidate

    raise ValueError(
        f"No available failover worker found after '{failed_worker}' "
        f"(failover={config.failover}, unavailable={sorted(unavailable)}, busy={sorted(busy)})"
    )


def build_failover_ticket_path(original_ticket: Path | str, next_worker: str) -> Path:
    """Generate <ticket>-r2-<worker>.md path next to original ticket."""
    orig = Path(original_ticket)
    suffix = orig.suffix or ".md"
    stem = orig.stem
    # Strip previous -r2-<worker> suffix if re-failing over
    m = re.match(r"^(.*)-r\d+-[A-Za-z0-9_-]+$", stem)
    base_stem = m.group(1) if m else stem
    return orig.with_name(f"{base_stem}-r2-{next_worker}{suffix}")


def create_failover_ticket(
    original_ticket: Path | str,
    next_worker: str,
    prev_worker: str,
    prev_run_id: str,
) -> Path:
    """Write <ticket>-r2-<worker>.md with a handoff preamble prepended."""
    orig_path = Path(original_ticket)
    if not orig_path.exists():
        raise FileNotFoundError(f"Original ticket not found: {orig_path}")
    original_content = orig_path.read_text(encoding="utf-8")
    new_path = build_failover_ticket_path(orig_path, next_worker)
    header = (
        f"# [Failover -r2 Handoff] 接手說明\n\n"
        f"- 前一任工人：`{prev_worker}`（Run ID: `{prev_run_id}`）因 API 配額限制中斷。\n"
        f"- 接手工人：`{next_worker}`\n"
        f"- 請先檢查工作目錄目前已完成的修改，接續完成以下原始工單內容。\n\n"
        f"---\n\n"
    )
    new_path.write_text(header + original_content, encoding="utf-8")
    return new_path
