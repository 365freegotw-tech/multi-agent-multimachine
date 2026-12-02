"""Pluggable AI Worker Adapters for AI Multimachine (amm)."""

from __future__ import annotations

import json
import shlex
import shutil
import socket
import subprocess
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from amm.config import WorkerConfig
from amm.monitor import detect_quota_exhausted
from amm.openai_worker import resolve_api_key
from amm.process import ssh_base_cmd

PING_PROMPT = "Reply with OK"


@dataclass
class DispatchSpec:
    cmd: list[str]
    use_stdin: bool
    result_file: str


@dataclass
class PingResult:
    worker: str
    agent: str
    host: str
    status: str  # "OK" | "逾時" | "額度用完" | "找不到指令" | "錯誤"
    detail: str = ""


class BaseAdapter:
    """Base adapter interface. Adding a new AI only requires registering a small subclass or config."""

    name: str = "generic"
    default_command: str = ""
    default_use_stdin: bool = True

    def resolve_executable(self, worker: WorkerConfig) -> str:
        if worker.command:
            return worker.command
        return self.default_command or worker.agent

    def build_ping_cmd(self, worker: WorkerConfig) -> tuple[list[str], str | None]:
        exe = self.resolve_executable(worker)
        if worker.args:
            rendered = [
                arg.replace("{prompt}", PING_PROMPT).replace("{ticket_content}", PING_PROMPT)
                for arg in worker.args
            ]
            return [exe] + rendered, None
        return [exe, "-p", PING_PROMPT], None

    def build_dispatch_spec(
        self,
        worker: WorkerConfig,
        ticket_path: Path | str,
        workdir: Path | str,
        result_file: str,
        store_root: Path | str | None = None,
        task_id: str | None = None,
        task_type: str | None = None,
    ) -> DispatchSpec:
        exe = self.resolve_executable(worker)
        if worker.args:
            rendered = [
                arg.replace("{ticket}", str(ticket_path))
                .replace("{result}", str(result_file))
                .replace("{workdir}", str(workdir))
                .replace("{model}", str(worker.model or ""))
                for arg in worker.args
            ]
            return DispatchSpec(cmd=[exe] + rendered, use_stdin=self.default_use_stdin, result_file=result_file)
        return DispatchSpec(cmd=[exe], use_stdin=self.default_use_stdin, result_file=result_file)

    def ping(
        self,
        worker: WorkerConfig,
        timeout: int = 15,
        runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    ) -> PingResult:
        cmd, stdin_text = self.build_ping_cmd(worker)
        exe = cmd[0]

        if not worker.is_remote:
            # Check executable existence on local machine
            if "/" not in exe and "\\" not in exe and shutil.which(exe) is None:
                return PingResult(
                    worker=worker.name,
                    agent=worker.agent,
                    host=worker.host,
                    status="找不到指令",
                    detail=f"Executable not found: {exe}",
                )
            try:
                res = runner(
                    cmd,
                    input=stdin_text if stdin_text is not None else "",
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                    check=False,
                )
            except FileNotFoundError:
                return PingResult(
                    worker=worker.name,
                    agent=worker.agent,
                    host=worker.host,
                    status="找不到指令",
                    detail=f"Executable not found: {exe}",
                )
            except subprocess.TimeoutExpired:
                return PingResult(
                    worker=worker.name,
                    agent=worker.agent,
                    host=worker.host,
                    status="逾時",
                    detail=f"Timed out after {timeout}s",
                )
        else:
            remote_cmd_str = " ".join(shlex.quote(part) for part in cmd)
            if stdin_text is None:
                remote_cmd_str += " < /dev/null"
            try:
                res = runner(
                    ssh_base_cmd(worker.ssh_target, connect_timeout=timeout) + [remote_cmd_str],
                    input=stdin_text if stdin_text is not None else "",
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                return PingResult(
                    worker=worker.name,
                    agent=worker.agent,
                    host=worker.host,
                    status="逾時",
                    detail=f"SSH ping timed out after {timeout}s",
                )

        combined = ((res.stdout or "") + "\n" + (res.stderr or "")).strip()
        quota = detect_quota_exhausted(combined)
        if quota:
            return PingResult(
                worker=worker.name,
                agent=worker.agent,
                host=worker.host,
                status="額度用完",
                detail=quota,
            )

        if res.returncode == 127 or "command not found" in combined.lower() or "not recognized as an internal" in combined.lower():
            return PingResult(
                worker=worker.name,
                agent=worker.agent,
                host=worker.host,
                status="找不到指令",
                detail=combined[:200] or f"Command not found: {exe}",
            )

        if res.returncode == 0:
            return PingResult(
                worker=worker.name,
                agent=worker.agent,
                host=worker.host,
                status="OK",
                detail=combined[:120] or "OK",
            )

        return PingResult(
            worker=worker.name,
            agent=worker.agent,
            host=worker.host,
            status="錯誤",
            detail=combined[:200] or f"Exit code {res.returncode}",
        )


class ClaudeAdapter(BaseAdapter):
    """Adapter for Claude Code CLI (`claude -p`)."""

    name = "claude"
    default_command = "claude"
    default_use_stdin = True

    def build_ping_cmd(self, worker: WorkerConfig) -> tuple[list[str], str | None]:
        if worker.args:
            return super().build_ping_cmd(worker)
        exe = self.resolve_executable(worker)
        cmd = [exe, "-p", PING_PROMPT]
        if worker.model:
            cmd.extend(["--model", worker.model])
        return cmd, None

    def build_dispatch_spec(
        self,
        worker: WorkerConfig,
        ticket_path: Path | str,
        workdir: Path | str,
        result_file: str,
        store_root: Path | str | None = None,
        task_id: str | None = None,
        task_type: str | None = None,
    ) -> DispatchSpec:
        if worker.args:
            return super().build_dispatch_spec(
                worker, ticket_path, workdir, result_file, store_root, task_id, task_type
            )
        exe = self.resolve_executable(worker)
        cmd = [exe, "-p", "--dangerously-skip-permissions"]
        if worker.model:
            cmd.extend(["--model", worker.model])
        return DispatchSpec(cmd=cmd, use_stdin=True, result_file=result_file)


class CodexAdapter(BaseAdapter):
    """Adapter for OpenAI Codex CLI (`codex exec --skip-git-repo-check ... -o <out> -`)."""

    name = "codex"
    default_command = "codex"
    default_use_stdin = True

    def build_ping_cmd(self, worker: WorkerConfig) -> tuple[list[str], str | None]:
        if worker.args:
            return super().build_ping_cmd(worker)
        exe = self.resolve_executable(worker)
        return [exe, "exec", "--skip-git-repo-check", PING_PROMPT], None

    def build_dispatch_spec(
        self,
        worker: WorkerConfig,
        ticket_path: Path | str,
        workdir: Path | str,
        result_file: str,
        store_root: Path | str | None = None,
        task_id: str | None = None,
        task_type: str | None = None,
    ) -> DispatchSpec:
        if worker.args:
            return super().build_dispatch_spec(
                worker, ticket_path, workdir, result_file, store_root, task_id, task_type
            )
        exe = self.resolve_executable(worker)
        cmd = [
            exe,
            "exec",
            "--skip-git-repo-check",
            "--dangerously-bypass-approvals-and-sandbox",
            "-o",
            str(result_file),
            "-",
        ]
        return DispatchSpec(cmd=cmd, use_stdin=True, result_file=result_file)


class GeminiAdapter(BaseAdapter):
    """Adapter supporting both `gemini` CLI and `agy` (Antigravity CLI)."""

    name = "gemini"
    default_command = "gemini"
    default_use_stdin = True

    def resolve_executable(self, worker: WorkerConfig) -> str:
        if worker.command:
            return worker.command
        cli_pref = str(worker.extra.get("cli", "")).strip()
        if cli_pref in ("gemini", "agy"):
            return cli_pref
        if not worker.is_remote:
            if shutil.which("gemini"):
                return "gemini"
            if shutil.which("agy"):
                return "agy"
        return "gemini"

    def build_ping_cmd(self, worker: WorkerConfig) -> tuple[list[str], str | None]:
        if worker.args:
            return super().build_ping_cmd(worker)
        exe = self.resolve_executable(worker)
        base = Path(exe).name
        if base == "agy":
            cmd = [exe, "-p", PING_PROMPT, "--output-format", "text"]
            if worker.model:
                cmd.extend(["--model", worker.model])
            return cmd, None
        cmd = [exe, "-p", PING_PROMPT]
        if worker.model:
            cmd.extend(["--model", worker.model])
        return cmd, None

    def build_dispatch_spec(
        self,
        worker: WorkerConfig,
        ticket_path: Path | str,
        workdir: Path | str,
        result_file: str,
        store_root: Path | str | None = None,
        task_id: str | None = None,
        task_type: str | None = None,
    ) -> DispatchSpec:
        if worker.args:
            return super().build_dispatch_spec(
                worker, ticket_path, workdir, result_file, store_root, task_id, task_type
            )
        exe = self.resolve_executable(worker)
        base = Path(exe).name
        if base == "agy":
            cmd = [
                exe,
                "-p",
                f"Please read and execute ticket file: {ticket_path}",
                "--dangerously-skip-permissions",
                "--output-format",
                "text",
            ]
            if worker.model:
                cmd.extend(["--model", worker.model])
            return DispatchSpec(cmd=cmd, use_stdin=True, result_file=result_file)
        cmd = [exe, "-p", f"Execute instructions from stdin (ticket {Path(ticket_path).name})"]
        if worker.model:
            cmd.extend(["--model", worker.model])
        return DispatchSpec(cmd=cmd, use_stdin=True, result_file=result_file)


class GrokAdapter(BaseAdapter):
    """Adapter for Grok Build CLI (configurable command and args; marked untested in config)."""

    name = "grok"
    default_command = "grok"
    default_use_stdin = True

    def build_ping_cmd(self, worker: WorkerConfig) -> tuple[list[str], str | None]:
        if worker.args:
            return super().build_ping_cmd(worker)
        exe = self.resolve_executable(worker)
        return [exe, "-p", PING_PROMPT], None

    def build_dispatch_spec(
        self,
        worker: WorkerConfig,
        ticket_path: Path | str,
        workdir: Path | str,
        result_file: str,
        store_root: Path | str | None = None,
        task_id: str | None = None,
        task_type: str | None = None,
    ) -> DispatchSpec:
        if worker.args:
            return super().build_dispatch_spec(
                worker, ticket_path, workdir, result_file, store_root, task_id, task_type
            )
        exe = self.resolve_executable(worker)
        cmd = [exe, "-p", "--dangerously-skip-permissions"]
        if worker.model:
            cmd.extend(["--model", worker.model])
        return DispatchSpec(cmd=cmd, use_stdin=True, result_file=result_file)


class OpenAICompatibleAdapter(BaseAdapter):
    """Adapter for /v1/chat/completions workers (Ollama, vLLM, llama.cpp, xAI API)."""

    name = "openai-compatible"
    default_command = sys.executable or "python3"
    default_use_stdin = False

    def build_dispatch_spec(
        self,
        worker: WorkerConfig,
        ticket_path: Path | str,
        workdir: Path | str,
        result_file: str,
        store_root: Path | str | None = None,
        task_id: str | None = None,
        task_type: str | None = None,
    ) -> DispatchSpec:
        if worker.command and worker.args:
            return super().build_dispatch_spec(
                worker, ticket_path, workdir, result_file, store_root, task_id, task_type
            )

        python_exe = worker.command or ("python3" if worker.is_remote else (sys.executable or "python3"))
        base_url = worker.base_url or "http://127.0.0.1:11434/v1"
        model = worker.model or "default"
        cmd = [
            python_exe,
            "-m",
            "amm.openai_worker",
            "--ticket",
            str(ticket_path),
            "--workdir",
            str(workdir),
            "--base-url",
            base_url,
            "--model",
            model,
            "--max-tool-calls",
            str(worker.max_tool_calls),
            "--max-output-chars",
            str(worker.max_output_chars),
            "--result",
            str(result_file),
        ]
        if store_root is not None and not worker.is_remote:
            cmd.extend(["--store-root", str(store_root)])
        if task_id is not None:
            cmd.extend(["--task-id", str(task_id)])
        if worker.api_key_env:
            cmd.extend(["--api-key-env", worker.api_key_env])
        if task_type:
            cmd.extend(["--task-type", task_type])
        if worker.extra.get("tools") is False:
            cmd.append("--no-tools")
        return DispatchSpec(cmd=cmd, use_stdin=False, result_file=result_file)

    def ping(
        self,
        worker: WorkerConfig,
        timeout: int = 15,
        runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    ) -> PingResult:
        if worker.command:
            return super().ping(worker, timeout=timeout, runner=runner)

        base_url = (worker.base_url or "http://127.0.0.1:11434/v1").rstrip("/")
        endpoint = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
        payload = {
            "model": worker.model or "default",
            "messages": [{"role": "user", "content": PING_PROMPT}],
            "max_tokens": 8,
            "stream": False,
        }

        if worker.is_remote:
            # Probe endpoint from the remote host via curl (reference env var remotely, never embed secret)
            body_json = json.dumps(payload)
            auth_clause = ""
            if worker.api_key_env:
                auth_clause = f'-H "Authorization: Bearer ${{{worker.api_key_env}}}" '
            remote_cmd = (
                f"curl -sS -m {int(timeout)} -H 'Content-Type: application/json' "
                f"-H 'X-Task-Type: other' {auth_clause}"
                f"-d {shlex.quote(body_json)} {shlex.quote(endpoint)}"
            )
            try:
                res = runner(
                    ssh_base_cmd(worker.ssh_target, connect_timeout=timeout) + [remote_cmd],
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                return PingResult(worker.name, worker.agent, worker.host, "逾時", f"Timed out ({timeout}s)")

            combined = ((res.stdout or "") + "\n" + (res.stderr or "")).strip()
            quota = detect_quota_exhausted(combined)
            if quota:
                return PingResult(worker.name, worker.agent, worker.host, "額度用完", quota)
            if res.returncode == 127 or "command not found" in combined.lower():
                return PingResult(worker.name, worker.agent, worker.host, "找不到指令", combined[:150])
            if res.returncode == 0 and combined:
                return PingResult(worker.name, worker.agent, worker.host, "OK", combined[:120])
            return PingResult(worker.name, worker.agent, worker.host, "錯誤", combined[:150] or f"Exit {res.returncode}")

        headers = {
            "Content-Type": "application/json",
            "User-Agent": "ai-multimachine/0.1",
            "X-Task-Type": "other",
        }
        try:
            token = resolve_api_key(api_key_env=worker.api_key_env)
        except ValueError as exc:
            return PingResult(worker.name, worker.agent, worker.host, "錯誤", str(exc))
        if token:
            headers["Authorization"] = f"Bearer {token}"

        req = urllib.request.Request(
            endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read().decode("utf-8", errors="replace")
                quota = detect_quota_exhausted(body)
                if quota:
                    return PingResult(worker.name, worker.agent, worker.host, "額度用完", quota)
                return PingResult(worker.name, worker.agent, worker.host, "OK", body[:120] or "OK")
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace") if exc.fp else str(exc)
            quota = detect_quota_exhausted(err_body) or (
                "HTTP 429 rate limit" if exc.code == 429 else None
            )
            if quota:
                return PingResult(worker.name, worker.agent, worker.host, "額度用完", quota)
            return PingResult(worker.name, worker.agent, worker.host, "錯誤", f"HTTP {exc.code}: {err_body[:150]}")
        except TimeoutError:
            return PingResult(worker.name, worker.agent, worker.host, "逾時", f"HTTP timeout after {timeout}s")
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, (TimeoutError, socket.timeout)):
                return PingResult(worker.name, worker.agent, worker.host, "逾時", f"HTTP timeout after {timeout}s")
            return PingResult(worker.name, worker.agent, worker.host, "錯誤", f"Connection error: {exc.reason}")


ADAPTER_REGISTRY: dict[str, BaseAdapter] = {
    "claude": ClaudeAdapter(),
    "codex": CodexAdapter(),
    "gemini": GeminiAdapter(),
    "grok": GrokAdapter(),
    "openai-compatible": OpenAICompatibleAdapter(),
}


def register_adapter(name: str, adapter: BaseAdapter) -> None:
    """Register a custom AI adapter at runtime without changing core logic."""
    ADAPTER_REGISTRY[name] = adapter


def get_adapter(agent_name: str) -> BaseAdapter:
    """Return a registered adapter, or fallback to BaseAdapter for two-line custom CLI agents."""
    return ADAPTER_REGISTRY.get(agent_name, BaseAdapter())
