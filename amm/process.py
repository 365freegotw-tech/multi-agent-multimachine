"""Cross-platform local process management and OpenSSH remote execution."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from collections.abc import Callable
from contextlib import ExitStack
from pathlib import Path
from typing import Any

WINDOWS_CREATE_NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
WINDOWS_DETACHED_PROCESS = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)


class ProcessError(RuntimeError):
    """Raised when local or remote process invocation fails."""


def build_popen_kwargs(
    workdir: Path | str,
    platform_name: str | None = None,
) -> dict[str, Any]:
    """Build cross-platform subprocess.Popen keyword arguments for background detachment.

    - POSIX ('posix'): uses start_new_session=True
    - Windows ('nt'): uses creationflags = CREATE_NEW_PROCESS_GROUP | DETACHED_PROCESS
    """
    plat = platform_name if platform_name is not None else os.name
    kwargs: dict[str, Any] = {
        "cwd": str(workdir),
    }
    if plat == "nt":
        kwargs["creationflags"] = WINDOWS_CREATE_NEW_PROCESS_GROUP | WINDOWS_DETACHED_PROCESS
    else:
        kwargs["start_new_session"] = True
    return kwargs


def spawn_local_background(
    cmd: list[str],
    workdir: Path | str,
    log_path: Path | str,
    stdin_path: Path | str | None = None,
    env: dict[str, str] | None = None,
    platform_name: str | None = None,
    popen_factory: Callable[..., Any] = subprocess.Popen,
) -> int:
    """Start a detached background process locally and return its PID."""
    workdir_path = Path(workdir).resolve()
    workdir_path.mkdir(parents=True, exist_ok=True)
    log_file_path = Path(log_path).resolve()
    log_file_path.parent.mkdir(parents=True, exist_ok=True)

    kwargs = build_popen_kwargs(workdir_path, platform_name=platform_name)
    if env is not None:
        merged_env = os.environ.copy()
        merged_env.update(env)
        kwargs["env"] = merged_env

    with ExitStack() as stack:
        if stdin_path is not None:
            kwargs["stdin"] = stack.enter_context(Path(stdin_path).open("rb"))
        else:
            kwargs["stdin"] = subprocess.DEVNULL

        log_handle = stack.enter_context(log_file_path.open("ab"))
        kwargs["stdout"] = log_handle
        kwargs["stderr"] = subprocess.STDOUT

        try:
            proc = popen_factory(cmd, **kwargs)
            return int(proc.pid)
        except FileNotFoundError:
            log_handle.write(f"Executable not found: {cmd[0]}\n".encode())
            log_handle.flush()
            return 0


def ssh_base_cmd(ssh_target: str, connect_timeout: int = 15) -> list[str]:
    return [
        "ssh",
        "-o",
        "BatchMode=yes",
        "-o",
        f"ConnectTimeout={connect_timeout}",
        ssh_target,
    ]


def scp_base_cmd(connect_timeout: int = 15) -> list[str]:
    return [
        "scp",
        "-q",
        "-o",
        "BatchMode=yes",
        "-o",
        f"ConnectTimeout={connect_timeout}",
    ]


def spawn_remote_background(
    ssh_target: str,
    remote_cmd: list[str],
    local_ticket: Path | str,
    remote_workdir: str,
    remote_ticket_name: str,
    remote_log_name: str,
    use_stdin: bool = False,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> int:
    """Copy ticket to remote host via OpenSSH and start background job with setsid nohup."""
    local_ticket_path = Path(local_ticket).resolve()
    if not local_ticket_path.exists():
        raise ProcessError(f"Ticket file does not exist: {local_ticket_path}")

    q_workdir = shlex.quote(remote_workdir)
    mkdir_res = runner(
        ssh_base_cmd(ssh_target) + [f"mkdir -p {q_workdir}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if mkdir_res.returncode != 0:
        raise ProcessError(
            f"Failed to create remote workdir on {ssh_target}: {mkdir_res.stderr.strip()}"
        )

    remote_dest = f"{ssh_target}:{remote_workdir}/{remote_ticket_name}"
    scp_res = runner(
        scp_base_cmd() + [str(local_ticket_path), remote_dest],
        capture_output=True,
        text=True,
        check=False,
    )
    if scp_res.returncode != 0:
        raise ProcessError(
            f"Failed to scp ticket to {remote_dest}: {scp_res.stderr.strip()}"
        )

    cmd_str = " ".join(shlex.quote(part) for part in remote_cmd)
    q_log = shlex.quote(remote_log_name)
    q_ticket = shlex.quote(remote_ticket_name)
    stdin_redir = f" < {q_ticket}" if use_stdin else " < /dev/null"

    # Use ';' before setsid nohup so '&' backgrounding applies strictly to the command
    remote_script = (
        f"cd {q_workdir} || exit 1; "
        f"setsid nohup {cmd_str} > {q_log} 2>&1{stdin_redir} & echo $!"
    )
    launch_res = runner(
        ssh_base_cmd(ssh_target) + [remote_script],
        capture_output=True,
        text=True,
        check=False,
    )
    if launch_res.returncode != 0:
        raise ProcessError(
            f"Failed to launch remote command on {ssh_target}: {launch_res.stderr.strip()}"
        )

    lines = [line.strip() for line in launch_res.stdout.splitlines() if line.strip()]
    if not lines:
        raise ProcessError(f"Remote host {ssh_target} did not return a PID")
    try:
        return int(lines[-1])
    except ValueError as exc:
        raise ProcessError(f"Invalid PID returned from {ssh_target}: {lines[-1]!r}") from exc


def is_local_pid_alive(pid: int, platform_name: str | None = None) -> bool:
    """Check if a local PID is still running WITHOUT using pgrep -f."""
    if pid <= 0:
        return False
    plat = platform_name if platform_name is not None else os.name
    if plat == "nt":
        try:
            res = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                capture_output=True,
                text=True,
                check=False,
            )
            return str(pid) in res.stdout
        except OSError:
            return False

    # Reap zombie if it happens to be a direct child of the current process
    try:
        waited_pid, _ = os.waitpid(pid, os.WNOHANG)
        if waited_pid == pid:
            return False
    except ChildProcessError:
        pass
    except OSError:
        pass

    # Check /proc/<pid>/stat on Linux to treat Zombie ('Z') processes as dead
    proc_stat = Path(f"/proc/{pid}/stat")
    if proc_stat.exists():
        try:
            stat_text = proc_stat.read_text(encoding="utf-8", errors="replace")
            rparen = stat_text.rfind(")")
            if rparen != -1 and len(stat_text) > rparen + 2:
                state_char = stat_text[rparen + 2]
                if state_char == "Z":
                    return False
        except OSError:
            pass

    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def is_remote_pid_alive(
    ssh_target: str,
    pid: int,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> bool:
    """Check if a remote PID is running using 'kill -0 <pid>' over SSH (never pgrep -f)."""
    if pid <= 0:
        return False
    res = runner(
        ssh_base_cmd(ssh_target, connect_timeout=10) + [f"kill -0 {int(pid)} 2>/dev/null"],
        capture_output=True,
        text=True,
        check=False,
    )
    return res.returncode == 0


def is_pid_alive(
    host: str,
    pid: int,
    platform_name: str | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> bool:
    """Unified PID alive check for local or ssh://<host>."""
    if host == "local" or not host.startswith("ssh://"):
        return is_local_pid_alive(pid, platform_name=platform_name)
    ssh_target = host[len("ssh://"):].strip("/")
    return is_remote_pid_alive(ssh_target, pid, runner=runner)


def read_log_tail(
    host: str,
    log_path: str,
    max_bytes: int = 4096,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> tuple[int, str]:
    """Return (file_size_bytes, tail_text) for a local or remote log file."""
    if host == "local" or not host.startswith("ssh://"):
        p = Path(log_path)
        if not p.exists():
            return 0, ""
        try:
            size = p.stat().st_size
            with p.open("rb") as f:
                if size > max_bytes:
                    f.seek(size - max_bytes)
                data = f.read()
            return size, data.decode("utf-8", errors="replace")
        except OSError:
            return 0, ""

    ssh_target = host[len("ssh://"):].strip("/")
    q_log = shlex.quote(log_path)
    sep = "---AMM_LOG_SEP---"
    remote_cmd = (
        f"if [ -f {q_log} ]; then "
        f"wc -c < {q_log}; echo '{sep}'; tail -c {int(max_bytes)} {q_log}; "
        f"else echo 0; echo '{sep}'; fi"
    )
    res = runner(
        ssh_base_cmd(ssh_target, connect_timeout=15) + [remote_cmd],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0 or sep not in res.stdout:
        return 0, ""
    size_part, tail_part = res.stdout.split(sep, 1)
    try:
        size = int(size_part.strip().splitlines()[-1])
    except (ValueError, IndexError):
        size = 0
    return size, tail_part.lstrip("\r\n")


def ensure_result_file(
    host: str,
    log_path: str,
    result_path: str,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> None:
    """Populate result_path from log_path if the worker CLI did not write result_path directly."""
    if not log_path or not result_path:
        return
    if host == "local" or not host.startswith("ssh://"):
        res_p = Path(result_path)
        log_p = Path(log_path)
        if not res_p.exists() and log_p.exists():
            try:
                shutil.copyfile(log_p, res_p)
            except OSError:
                pass
        return

    ssh_target = host[len("ssh://"):].strip("/")
    q_log = shlex.quote(log_path)
    q_res = shlex.quote(result_path)
    remote_cmd = f"if [ ! -f {q_res} ] && [ -f {q_log} ]; then cp {q_log} {q_res}; fi"
    runner(
        ssh_base_cmd(ssh_target, connect_timeout=15) + [remote_cmd],
        capture_output=True,
        text=True,
        check=False,
    )
