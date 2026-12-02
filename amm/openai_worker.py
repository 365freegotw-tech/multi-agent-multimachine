"""OpenAI-compatible local/remote model worker with directory bounds, tool limits, and self-check."""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import platform
import subprocess
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from amm.state import AmmStore

WORKER_SYSTEM_PROMPT = (
    "You are a bounded coding worker supervised by a Leader agent. "
    "Complete only the supplied ticket inside the allowed workspace directory. "
    "Use tools (read_file, write_file, run_command, request_clarification) when needed. "
    "Do not claim tests passed without running verification."
)

WORKER_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a UTF-8 text file within the allowed workspace.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Write a UTF-8 text file within the allowed workspace.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_command",
            "description": "Execute a shell/argv command inside the workspace for inspection or self-check.",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {
                        "type": "array",
                        "items": {"type": "string"},
                    }
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "request_clarification",
            "description": "Stop work and request clarification from the leader when essential specs are ambiguous.",
            "parameters": {
                "type": "object",
                "properties": {
                    "questions": {
                        "type": "array",
                        "items": {"type": "string"},
                    }
                },
                "required": ["questions"],
            },
        },
    },
]


class SandboxViolationError(PermissionError):
    """Raised when a tool call attempts to access paths outside allowed directories."""


class ToolLimitExceededError(RuntimeError):
    """Raised when a worker exceeds the configured max_tool_calls budget."""


def _confine_command(workdir: Path, read_dirs: list[Path], write_dirs: list[Path]) -> None:
    """Apply a Linux Landlock filesystem policy in the child before exec."""
    if platform.system() != "Linux":
        raise SandboxViolationError("Command sandbox requires Linux Landlock")

    libc = ctypes.CDLL(None, use_errno=True)

    def checked(result: int) -> int:
        if result < 0:
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err))
        return result

    abi = checked(libc.syscall(444, 0, 0, 1))
    if abi < 3:
        raise SandboxViolationError("Landlock ABI 3 or newer is required")

    access_all = (1 << (15 if abi >= 4 else 14)) - 1
    access_read = (1 << 0) | (1 << 2) | (1 << 3)

    class Ruleset(ctypes.Structure):
        _fields_ = [("handled_access_fs", ctypes.c_uint64)]

    class PathRule(ctypes.Structure):
        _pack_ = 1
        _fields_ = [("allowed_access", ctypes.c_uint64), ("parent_fd", ctypes.c_int)]

    ruleset = Ruleset(access_all)
    ruleset_fd = checked(libc.syscall(444, ctypes.byref(ruleset), ctypes.sizeof(ruleset), 0))
    try:
        paths = [(path, access_all) for path in write_dirs]
        paths += [(path, access_read) for path in read_dirs]
        paths += [(Path(path), access_read) for path in ("/usr", "/bin", "/lib", "/lib64", "/etc/alternatives")]
        paths += [(Path("/etc/ld.so.cache"), 1 << 2), (Path("/dev/null"), (1 << 1) | (1 << 2)), (Path("/dev/urandom"), 1 << 2)]
        for path, access in paths:
            if not path.exists():
                continue
            path_fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
            try:
                checked(libc.syscall(445, ruleset_fd, 1, ctypes.byref(PathRule(access, path_fd)), 0))
            finally:
                os.close(path_fd)
        checked(libc.prctl(38, 1, 0, 0, 0))  # no_new_privs
        checked(libc.syscall(446, ruleset_fd, 0))
    finally:
        os.close(ruleset_fd)


def truncate_output(text: str, max_chars: int) -> tuple[str, bool]:
    """Enforce max_output_chars limit to prevent context window overflow."""
    if max_chars <= 0:
        return "", bool(text)
    if len(text) <= max_chars:
        return text, False
    marker = f"\n...[TRUNCATED: exceeded {max_chars} chars]..."
    keep = max(0, max_chars - len(marker))
    return text[:keep] + marker, True


class BoundedToolExecutor:
    """Executes file and command tools strictly inside allowed directories with size caps."""

    def __init__(
        self,
        workdir: Path | str,
        allowed_read_dirs: list[Path | str] | None = None,
        allowed_write_dirs: list[Path | str] | None = None,
        max_tool_calls: int = 25,
        max_output_chars: int = 24000,
        command_timeout: int = 30,
    ) -> None:
        self.workdir = Path(workdir).resolve()
        self.workdir.mkdir(parents=True, exist_ok=True)
        self.read_dirs = [self.workdir] + [
            Path(d).resolve() for d in (allowed_read_dirs or [])
        ]
        self.write_dirs = [self.workdir] + [
            Path(d).resolve() for d in (allowed_write_dirs or [])
        ]
        self.max_tool_calls = int(max_tool_calls)
        self.max_output_chars = int(max_output_chars)
        self.command_timeout = int(command_timeout)
        self.tool_calls_made = 0

    def _resolve_and_check(self, raw_path: str, for_write: bool) -> Path:
        if not raw_path or not isinstance(raw_path, str):
            raise SandboxViolationError("Empty or invalid file path")
        p = Path(raw_path)
        target = p.resolve() if p.is_absolute() else (self.workdir / p).resolve()
        allowed_roots = self.write_dirs if for_write else self.read_dirs
        if not any(target == root or target.is_relative_to(root) for root in allowed_roots):
            mode_label = "write" if for_write else "read"
            raise SandboxViolationError(
                f"Path '{raw_path}' is outside allowed {mode_label} directories"
            )
        return target

    def execute_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        self.tool_calls_made += 1
        if self.tool_calls_made > self.max_tool_calls:
            raise ToolLimitExceededError(
                f"Exceeded maximum tool call limit ({self.max_tool_calls})"
            )

        if name == "read_file":
            target = self._resolve_and_check(arguments.get("path", ""), for_write=False)
            if not target.exists():
                return {"error": f"File not found: {arguments.get('path')}"}
            raw_text = target.read_text(encoding="utf-8", errors="replace")
            content, truncated = truncate_output(raw_text, self.max_output_chars)
            return {"content": content, "truncated": truncated}

        if name == "write_file":
            target = self._resolve_and_check(arguments.get("path", ""), for_write=True)
            content = str(arguments.get("content", ""))
            if len(content) > self.max_output_chars * 4:
                raise SandboxViolationError(
                    f"Write content exceeds maximum allowed size ({self.max_output_chars * 4} chars)"
                )
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            return {"written": str(target.relative_to(self.workdir) if target.is_relative_to(self.workdir) else target)}

        if name == "run_command":
            cmd = arguments.get("command")
            if not isinstance(cmd, list) or not cmd or any(not isinstance(x, str) for x in cmd):
                return {"error": "command must be a non-empty list of strings"}
            try:
                res = subprocess.run(
                    cmd,
                    cwd=str(self.workdir),
                    env=self._command_env(),
                    preexec_fn=lambda: _confine_command(self.workdir, self.read_dirs, self.write_dirs),
                    capture_output=True,
                    text=True,
                    timeout=self.command_timeout,
                    check=False,
                )
                combined = (res.stdout or "") + (res.stderr or "")
                out_text, truncated = truncate_output(combined, self.max_output_chars)
                return {
                    "returncode": res.returncode,
                    "output": out_text,
                    "truncated": truncated,
                }
            except subprocess.TimeoutExpired:
                return {"returncode": -1, "error": "Command timed out", "timed_out": True}
            except (OSError, subprocess.SubprocessError) as exc:
                return {"returncode": -1, "error": str(exc)}

        if name == "request_clarification":
            questions = arguments.get("questions") or []
            return {"status": "needs_clarification", "questions": list(questions)}

        return {"error": f"Unknown tool: {name}"}

    def run_self_check_commands(self, commands: list[list[str]]) -> dict[str, Any]:
        """Run mandatory self-check commands and report pass/fail."""
        results: list[dict[str, Any]] = []
        all_passed = True
        for cmd in commands:
            try:
                res = subprocess.run(
                    cmd,
                    cwd=str(self.workdir),
                    env=self._command_env(),
                    preexec_fn=lambda: _confine_command(self.workdir, self.read_dirs, self.write_dirs),
                    capture_output=True,
                    text=True,
                    timeout=self.command_timeout,
                    check=False,
                )
                combined = (res.stdout or "") + (res.stderr or "")
                out_text, truncated = truncate_output(combined, self.max_output_chars)
                passed = res.returncode == 0
                if not passed:
                    all_passed = False
                results.append(
                    {
                        "command": cmd,
                        "returncode": res.returncode,
                        "passed": passed,
                        "output": out_text,
                        "truncated": truncated,
                    }
                )
            except (OSError, subprocess.SubprocessError, ValueError) as exc:
                all_passed = False
                results.append(
                    {
                        "command": cmd,
                        "returncode": -1,
                        "passed": False,
                        "error": str(exc),
                    }
                )
        return {"passed": all_passed, "checks": results}

    def _command_env(self) -> dict[str, str]:
        return {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": str(self.workdir),
            "TMPDIR": str(self.workdir),
            "LANG": "C.UTF-8",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONWARNINGS": "ignore::Warning:apt",
        }


def resolve_api_key(
    api_key: str | None = None,
    api_key_env: str | None = None,
) -> str | None:
    """Resolve Bearer token from explicit value or environment variables without reading files."""
    if api_key:
        return api_key
    if api_key_env:
        val = os.environ.get(api_key_env, "").strip()
        if not val:
            raise ValueError(f"Missing required API key environment variable: {api_key_env}")
        return val
    return (os.environ.get("AMM_OPENAI_API_KEY") or os.environ.get("OPENAI_API_KEY") or "").strip() or None


def sanitize_task_type(task_type: str | None) -> str | None:
    """Normalize optional X-Task-Type header value into a single safe line."""
    if not task_type:
        return None
    cleaned = " ".join(str(task_type).replace("\r", " ").replace("\n", " ").split()).strip()
    return cleaned[:64] if cleaned else None


def _assemble_sse_chat_completion(lines: list[str]) -> dict[str, Any]:
    """Assemble OpenAI-compatible SSE stream lines into a standard chat.completion dict."""
    role = "assistant"
    content_parts: list[str] = []
    tool_calls_by_idx: dict[int, dict[str, Any]] = {}
    usage: dict[str, Any] | None = None

    for raw_line in lines:
        line = raw_line.strip()
        if not line or not line.startswith("data:"):
            continue
        data_str = line[5:].strip()
        if data_str == "[DONE]":
            break
        try:
            chunk = json.loads(data_str)
        except json.JSONDecodeError:
            continue
        if isinstance(chunk.get("usage"), dict):
            usage = chunk["usage"]
        choices = chunk.get("choices") or []
        if not choices:
            continue
        delta = choices[0].get("delta") or {}
        if delta.get("role"):
            role = str(delta["role"])
        if delta.get("content"):
            content_parts.append(str(delta["content"]))
        for tc_delta in delta.get("tool_calls") or []:
            idx = int(tc_delta.get("index", 0))
            entry = tool_calls_by_idx.setdefault(
                idx,
                {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
            )
            if tc_delta.get("id"):
                entry["id"] = str(tc_delta["id"])
            if tc_delta.get("type"):
                entry["type"] = str(tc_delta["type"])
            fn_delta = tc_delta.get("function") or {}
            if fn_delta.get("name"):
                entry["function"]["name"] += str(fn_delta["name"])
            if fn_delta.get("arguments"):
                entry["function"]["arguments"] += str(fn_delta["arguments"])

    msg: dict[str, Any] = {"role": role, "content": "".join(content_parts)}
    if tool_calls_by_idx:
        msg["tool_calls"] = [tool_calls_by_idx[i] for i in sorted(tool_calls_by_idx)]
    result: dict[str, Any] = {"choices": [{"message": msg}]}
    if usage is not None:
        result["usage"] = usage
    return result


def default_chat_completion_call(
    base_url: str,
    payload: dict[str, Any],
    api_key: str | None = None,
    api_key_env: str | None = None,
    task_type: str | None = None,
    timeout: int = 120,
) -> dict[str, Any]:
    """POST to {base_url}/chat/completions using standard library urllib (supports JSON and SSE)."""
    endpoint = base_url.rstrip("/")
    if not endpoint.endswith("/chat/completions"):
        endpoint = f"{endpoint}/chat/completions"

    headers = {
        "Content-Type": "application/json",
        "User-Agent": "ai-multimachine/0.1",
    }
    token = resolve_api_key(api_key=api_key, api_key_env=api_key_env)
    if token:
        headers["Authorization"] = f"Bearer {token}"
    clean_task_type = sanitize_task_type(task_type)
    if clean_task_type:
        headers["X-Task-Type"] = clean_task_type

    req = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            content_type = ""
            if hasattr(resp, "headers") and resp.headers is not None:
                content_type = str(resp.headers.get("Content-Type", "")).lower()
            raw_text = resp.read().decode("utf-8", errors="replace")
            if "text/event-stream" in content_type or (
                payload.get("stream") is True and raw_text.lstrip().startswith("data:")
            ):
                return _assemble_sse_chat_completion(raw_text.splitlines())
            return json.loads(raw_text)
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace") if exc.fp else str(exc)
        raise RuntimeError(f"HTTP {exc.code}: {err_body[:500]}") from exc


def parse_ticket_spec(ticket_path: Path) -> dict[str, Any]:
    """Parse either a JSON ticket spec or a Markdown ticket file."""
    raw = ticket_path.read_text(encoding="utf-8")
    stripped = raw.strip()
    if stripped.startswith("{"):
        data = json.loads(stripped)
        if isinstance(data, dict):
            return data
    spec: dict[str, Any] = {
        "id": ticket_path.stem,
        "instruction": raw,
        "self_check": [],
    }
    for line in raw.splitlines()[:10]:
        s = line.strip()
        if ":" in s:
            k, v = s.split(":", 1)
            if k.strip().lower() in ("task_type", "x-task-type") and v.strip():
                spec["task_type"] = v.strip()
                break
    return spec


def run_openai_compatible_worker(
    ticket_path: Path | str,
    workdir: Path | str,
    base_url: str,
    model: str,
    max_tool_calls: int = 25,
    max_output_chars: int = 24000,
    result_path: Path | str | None = None,
    store_root: Path | str | None = None,
    task_id: str | None = None,
    api_key_env: str | None = None,
    task_type: str | None = None,
    use_tools: bool | None = None,
    request_fn: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Execute a ticket on an OpenAI-compatible endpoint with tool bounds and self-check."""
    t_path = Path(ticket_path).resolve()
    spec = parse_ticket_spec(t_path)
    effective_task_id = task_id or str(spec.get("id") or t_path.stem)
    effective_task_type = sanitize_task_type(task_type or spec.get("task_type"))
    effective_use_tools = bool(spec.get("tools", True)) if use_tools is None else bool(use_tools)

    store: AmmStore | None = AmmStore(store_root) if store_root is not None else None
    if store is not None and store.task_path(effective_task_id).exists():
        task_rec = store.load_task(effective_task_id)
        if task_rec.status in ("queued", "rejected", "needs_clarification"):
            task_rec.transition_to("running", notes="Worker execution started")
            store.save_task(task_rec)

    executor = BoundedToolExecutor(
        workdir=workdir,
        allowed_read_dirs=spec.get("read_dirs"),
        allowed_write_dirs=spec.get("write_dirs"),
        max_tool_calls=max_tool_calls,
        max_output_chars=max_output_chars,
    )

    # Seed any initial files provided in JSON spec
    files_map = spec.get("files")
    if isinstance(files_map, dict):
        for rel_path, file_content in files_map.items():
            executor.execute_tool("write_file", {"path": rel_path, "content": str(file_content)})
        # Reset counter so seeding doesn't consume model's tool call budget
        executor.tool_calls_made = 0

    call_api = request_fn or (
        lambda url, body: default_chat_completion_call(
            url,
            body,
            api_key_env=api_key_env,
            task_type=effective_task_type,
        )
    )

    system_prompt = str(spec.get("system_prompt") or WORKER_SYSTEM_PROMPT)
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": json.dumps(spec, ensure_ascii=False)},
    ]

    final_text = ""
    clarification_questions: list[str] | None = None

    while True:
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": True,
        }
        if effective_use_tools:
            payload["tools"] = WORKER_TOOLS
        response = call_api(base_url, payload)
        choice = (response.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        messages.append(msg)

        tool_calls = msg.get("tool_calls") or []
        if not tool_calls:
            raw_content = str(msg.get("content") or "")
            final_text, _ = truncate_output(raw_content, max_output_chars)
            break

        for tc in tool_calls:
            fn = tc.get("function") or {}
            fn_name = str(fn.get("name") or "")
            raw_args = fn.get("arguments") or "{}"
            try:
                parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
            except json.JSONDecodeError:
                parsed_args = {}

            tool_out = executor.execute_tool(fn_name, parsed_args)
            if tool_out.get("status") == "needs_clarification":
                clarification_questions = tool_out.get("questions") or ["Clarification requested"]
                break

            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc.get("id", fn_name),
                    "name": fn_name,
                    "content": json.dumps(tool_out, ensure_ascii=False),
                }
            )

        if clarification_questions is not None:
            break

    if clarification_questions is not None:
        result_obj = {
            "id": effective_task_id,
            "status": "needs_clarification",
            "questions": clarification_questions,
            "tool_calls": executor.tool_calls_made,
        }
        if store is not None and store.task_path(effective_task_id).exists():
            task_rec = store.load_task(effective_task_id)
            task_rec.transition_to(
                "needs_clarification",
                notes="; ".join(clarification_questions),
            )
            store.save_task(task_rec)
    else:
        self_check_cmds = spec.get("self_check") or spec.get("verification", {}).get("commands") or []
        self_check_report = executor.run_self_check_commands(self_check_cmds)
        if not self_check_report["passed"]:
            result_obj = {
                "id": effective_task_id,
                "status": "self_check_failed",
                "output": final_text,
                "self_check": self_check_report,
                "tool_calls": executor.tool_calls_made,
            }
            if store is not None and store.task_path(effective_task_id).exists():
                task_rec = store.load_task(effective_task_id)
                task_rec.self_check_report = self_check_report
                task_rec.transition_to("rejected", notes="Self-check failed")
                store.save_task(task_rec)
        else:
            result_obj = {
                "id": effective_task_id,
                "status": "self_checked",
                "output": final_text,
                "self_check": self_check_report,
                "tool_calls": executor.tool_calls_made,
            }
            if store is not None and store.task_path(effective_task_id).exists():
                task_rec = store.load_task(effective_task_id)
                task_rec.self_check_report = self_check_report
                task_rec.transition_to("self_checked", notes="Self-check passed")
                store.save_task(task_rec)

    if result_path is not None:
        r_path = Path(result_path)
        r_path.parent.mkdir(parents=True, exist_ok=True)
        r_path.write_text(json.dumps(result_obj, ensure_ascii=False, indent=2), encoding="utf-8")

    return result_obj


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AMM OpenAI-compatible local model worker")
    parser.add_argument("--ticket", required=True, help="Path to ticket file (JSON or Markdown)")
    parser.add_argument("--workdir", required=True, help="Allowed workspace directory")
    parser.add_argument("--base-url", required=True, help="OpenAI-compatible /v1 base URL")
    parser.add_argument("--model", required=True, help="Model name")
    parser.add_argument("--max-tool-calls", type=int, default=25)
    parser.add_argument("--max-output-chars", type=int, default=24000)
    parser.add_argument("--result", required=True, help="Output result file path")
    parser.add_argument("--store-root", default=None, help="Root directory containing .amm/")
    parser.add_argument("--task-id", default=None, help="Task ID for review gate tracking")
    parser.add_argument("--api-key-env", default=None, help="Environment variable name holding Bearer API key")
    parser.add_argument("--task-type", default=None, help="Task classification sent via X-Task-Type header")
    parser.add_argument("--no-tools", action="store_true", help="Disable tool calling for pure text tasks")
    args = parser.parse_args(argv)

    try:
        res = run_openai_compatible_worker(
            ticket_path=args.ticket,
            workdir=args.workdir,
            base_url=args.base_url,
            model=args.model,
            max_tool_calls=args.max_tool_calls,
            max_output_chars=args.max_output_chars,
            result_path=args.result,
            store_root=args.store_root,
            task_id=args.task_id,
            api_key_env=args.api_key_env,
            task_type=args.task_type,
            use_tools=False if args.no_tools else None,
        )
        print(json.dumps(res, ensure_ascii=False))
        return 0 if res.get("status") == "self_checked" else 2
    except (OSError, ValueError, RuntimeError, KeyError, subprocess.SubprocessError) as exc:
        err = {"status": "failed", "error": str(exc)}
        if args.result:
            Path(args.result).write_text(json.dumps(err, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(err, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
