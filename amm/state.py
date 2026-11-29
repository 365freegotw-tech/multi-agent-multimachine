"""Run metadata persistence and local-LLM review gate state machine."""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from amm.config import AmmConfig

_configured_timezone: str | None = None


def configure_timezone(tz_name: str | None) -> None:
    """Set the active IANA timezone name from config (or None for system local timezone)."""
    global _configured_timezone
    _configured_timezone = tz_name.strip() if tz_name and tz_name.strip() else None


def now_iso(tz_name: str | None = None) -> str:
    """Return current timestamp in ISO-8601 format with timezone offset.

    Defaults to system local timezone (`datetime.now().astimezone()`).
    If `tz_name` (or configured timezone) is set to an IANA name (e.g. "Asia/Taipei"),
    uses `zoneinfo.ZoneInfo`. When `tzdata` is missing on Windows or the zone cannot be
    loaded, falls back to system local timezone and prints a warning to stderr.
    """
    effective_tz = tz_name if tz_name is not None else _configured_timezone
    if effective_tz:
        try:
            tz = ZoneInfo(effective_tz)
            return datetime.now(tz).isoformat(timespec="seconds")
        except (ZoneInfoNotFoundError, KeyError, ValueError) as exc:
            print(
                f"[amm] Warning: unable to load timezone '{effective_tz}' ({exc}); "
                "on Windows install 'tzdata' (pip install tzdata). Falling back to system local timezone.",
                file=sys.stderr,
            )
    return datetime.now().astimezone().isoformat(timespec="seconds")


class StateError(ValueError):
    """Base error for run or task state operations."""


class InvalidTransitionError(StateError):
    """Raised when a task state transition violates the review gate state machine."""


class GateBlockedError(StateError):
    """Raised when dispatching to a worker whose previous task is not approved/cancelled."""


class ReviewPermissionError(PermissionError):
    """Raised when a non-leader or worker attempts to review a task."""


TASK_STATES = (
    "queued",
    "running",
    "self_checked",
    "approved",
    "rejected",
    "needs_clarification",
    "cancelled",
)

TERMINAL_TASK_STATES = ("approved", "cancelled")

VALID_TRANSITIONS: dict[str, set[str]] = {
    "queued": {"running", "cancelled"},
    "running": {"self_checked", "needs_clarification", "rejected"},
    "self_checked": {"approved", "rejected", "needs_clarification", "cancelled"},
    "rejected": {"queued", "running", "cancelled"},
    "needs_clarification": {"queued", "running", "rejected", "cancelled"},
    "approved": set(),
    "cancelled": set(),
}


@dataclass
class TaskRecord:
    task_id: str
    worker: str
    ticket: str
    status: str = "queued"
    attempt: int = 1
    notes: str = ""
    self_check_report: dict[str, Any] = field(default_factory=dict)
    history: list[dict[str, Any]] = field(default_factory=list)
    updated_at: str = field(default_factory=now_iso)

    def transition_to(self, new_status: str, notes: str = "", actor: str = "") -> None:
        if new_status not in TASK_STATES:
            raise InvalidTransitionError(f"Unknown task state: {new_status}")
        allowed = VALID_TRANSITIONS.get(self.status, set())
        # Special case: leader running --clarify on a task already in needs_clarification
        if self.status == "needs_clarification" and new_status == "needs_clarification":
            pass
        elif new_status not in allowed:
            raise InvalidTransitionError(
                f"Invalid state transition for task '{self.task_id}': {self.status} -> {new_status}"
            )
        prev = self.status
        self.status = new_status
        if notes:
            self.notes = notes
        self.updated_at = now_iso()
        self.history.append(
            {
                "from": prev,
                "to": new_status,
                "notes": notes,
                "actor": actor,
                "attempt": self.attempt,
                "at": self.updated_at,
            }
        )


@dataclass
class RunRecord:
    run_id: str
    worker: str
    agent: str
    host: str
    pid: int
    ticket: str
    workdir: str
    log_file: str
    result_file: str
    started_at: str
    started_epoch: float
    status: str = "running"
    task_id: str | None = None
    notes: str = ""


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    with tmp_path.open("w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    tmp_path.replace(path)


class AmmStore:
    """Manages .amm/runs/<id>.json and .amm/tasks/<task_id>.json."""

    def __init__(self, root: Path | str = ".") -> None:
        self.root = Path(root).resolve()
        self.amm_dir = self.root / ".amm"
        self.runs_dir = self.amm_dir / "runs"
        self.tasks_dir = self.amm_dir / "tasks"

    def ensure_dirs(self) -> None:
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self.tasks_dir.mkdir(parents=True, exist_ok=True)

    # --- Run records ---

    def run_path(self, run_id: str) -> Path:
        return self.runs_dir / f"{run_id}.json"

    def save_run(self, record: RunRecord) -> Path:
        self.ensure_dirs()
        path = self.run_path(record.run_id)
        _atomic_write_json(path, asdict(record))
        return path

    def load_run(self, run_id: str) -> RunRecord:
        path = self.run_path(run_id)
        if not path.exists():
            raise StateError(f"Run ID not found: {run_id}")
        data = json.loads(path.read_text(encoding="utf-8"))
        return RunRecord(**data)

    def list_runs(self) -> list[RunRecord]:
        if not self.runs_dir.exists():
            return []
        runs: list[RunRecord] = []
        for p in sorted(self.runs_dir.glob("*.json")):
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                runs.append(RunRecord(**data))
            except (OSError, ValueError, TypeError, KeyError):
                continue
        runs.sort(key=lambda r: (r.started_epoch, r.run_id))
        return runs

    def get_active_runs_for_worker(
        self,
        worker_name: str,
        is_alive_fn: Callable[[RunRecord], bool] | None = None,
    ) -> list[RunRecord]:
        active: list[RunRecord] = []
        for run in self.list_runs():
            if run.worker != worker_name:
                continue
            if run.status == "running":
                if is_alive_fn is not None and not is_alive_fn(run):
                    run.status = "completed"
                    self.save_run(run)
                    continue
                active.append(run)
        return active

    # --- Task review gate records ---

    def task_path(self, task_id: str) -> Path:
        return self.tasks_dir / f"{task_id}.json"

    def save_task(self, task: TaskRecord) -> Path:
        self.ensure_dirs()
        path = self.task_path(task.task_id)
        _atomic_write_json(path, asdict(task))
        return path

    def load_task(self, task_id: str) -> TaskRecord:
        path = self.task_path(task_id)
        if not path.exists():
            raise StateError(f"Task ID not found: {task_id}")
        data = json.loads(path.read_text(encoding="utf-8"))
        return TaskRecord(**data)

    def list_tasks(self, worker_name: str | None = None) -> list[TaskRecord]:
        if not self.tasks_dir.exists():
            return []
        tasks: list[TaskRecord] = []
        for p in sorted(self.tasks_dir.glob("*.json")):
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                rec = TaskRecord(**data)
                if worker_name is None or rec.worker == worker_name:
                    tasks.append(rec)
            except (OSError, ValueError, TypeError, KeyError):
                continue
        return tasks

    def check_worker_review_gate(self, worker_name: str, task_id: str) -> TaskRecord:
        """Ensure previous task for this local-LLM worker is approved or cancelled.

        Returns an existing TaskRecord if re-running a rejected/clarified/queued task,
        or a newly created queued TaskRecord if the queue is clear.
        """
        existing_tasks = self.list_tasks(worker_name=worker_name)
        for t in existing_tasks:
            if t.status not in TERMINAL_TASK_STATES:
                if t.task_id == task_id and t.status in ("queued", "rejected", "needs_clarification"):
                    if t.status != "queued":
                        t.attempt += 1
                        t.transition_to("queued", notes="Re-queued for revision")
                        self.save_task(t)
                    return t
                raise GateBlockedError(
                    f"Worker '{worker_name}' is blocked by unapproved task '{t.task_id}' "
                    f"(status: {t.status}). Approve or cancel it before dispatching '{task_id}'."
                )

        # Check if task_id was already completed (approved/cancelled)
        if self.task_path(task_id).exists():
            old = self.load_task(task_id)
            if old.status in TERMINAL_TASK_STATES:
                raise GateBlockedError(
                    f"Task '{task_id}' is already {old.status}; use a new task ID (e.g. {task_id}-r2)."
                )

        new_task = TaskRecord(task_id=task_id, worker=worker_name, ticket=task_id, status="queued")
        self.save_task(new_task)
        return new_task

    def review_task(
        self,
        config: AmmConfig,
        task_id: str,
        decision: str,
        notes: str,
        actor: str | None = None,
    ) -> TaskRecord:
        """Execute a leader review decision (--approve, --reject, --clarify, --cancel)."""
        configure_timezone(config.timezone)
        effective_actor = (actor or os.environ.get("AMM_ACTOR") or config.leader.name).strip()

        # Verify leader and worker are not the same identity
        if config.leader.name in config.workers:
            raise ReviewPermissionError(
                f"Leader '{config.leader.name}' cannot share identity with a worker"
            )
        if effective_actor != config.leader.name or effective_actor in config.workers:
            raise ReviewPermissionError(
                f"Review can only be executed by leader '{config.leader.name}', "
                f"not '{effective_actor}' (workers cannot approve themselves)"
            )

        if not notes or not notes.strip():
            raise StateError("Review notes (--notes) are required")

        task = self.load_task(task_id)
        if task.worker == effective_actor or task.worker == config.leader.name:
            raise ReviewPermissionError(
                f"Worker '{task.worker}' cannot review its own task '{task_id}'"
            )

        clean_notes = notes.strip()
        if decision == "approve":
            if task.status != "self_checked":
                raise InvalidTransitionError(
                    f"Task '{task_id}' cannot be approved from status '{task.status}' "
                    "(must be 'self_checked')"
                )
            task.transition_to("approved", notes=clean_notes, actor=effective_actor)
        elif decision == "reject":
            task.transition_to("rejected", notes=clean_notes, actor=effective_actor)
        elif decision == "clarify":
            task.transition_to("needs_clarification", notes=clean_notes, actor=effective_actor)
        elif decision == "cancel":
            if task.status == "running":
                raise InvalidTransitionError(
                    f"Task '{task_id}' is currently running and cannot be cancelled until stopped"
                )
            task.transition_to("cancelled", notes=clean_notes, actor=effective_actor)
        else:
            raise StateError(f"Unknown review decision: {decision}")

        self.save_task(task)
        return task
