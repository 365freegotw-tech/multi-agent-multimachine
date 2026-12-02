"""Configuration loading and validation for AI Multimachine (amm)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class ConfigError(ValueError):
    """Raised when amm.yaml is invalid or violates orchestration rules."""


DEFAULT_AMM_YAML = """leader: {name: lead, agent: claude}
workers:
  - {name: C1, agent: codex, host: local}
  - {name: C2, agent: codex, host: "ssh://web-server"}
  - {name: G,  agent: gemini, host: local}
  - {name: S,  agent: openai-compatible, host: "ssh://gpu-box", base_url: "http://127.0.0.1:11434/v1", model: "qwen3"}
  # 待實測（Untested）：Grok Build CLI，指令名稱與參數皆可自訂
  # - {name: K,  agent: grok, host: local, command: "grok", args: ["-p", "{prompt}"]}
failover: [C1, G, S]
notify: {telegram: {token_env: AMM_TG_TOKEN, chat_env: AMM_TG_CHAT}}
"""


@dataclass
class LeaderConfig:
    name: str
    agent: str


@dataclass
class WorkerConfig:
    name: str
    agent: str
    host: str = "local"
    base_url: str | None = None
    model: str | None = None
    api_key_env: str | None = None
    command: str | None = None
    args: list[str] | None = None
    workdir: str | None = None
    max_tool_calls: int = 25
    max_output_chars: int = 24000
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def is_remote(self) -> bool:
        return self.host != "local" and self.host.startswith("ssh://")

    @property
    def ssh_target(self) -> str:
        if not self.is_remote:
            return "local"
        return self.host[len("ssh://"):].strip("/")

    @property
    def requires_review_gate(self) -> bool:
        return self.agent == "openai-compatible" or bool(self.extra.get("review_gate", False))


@dataclass
class TelegramNotifyConfig:
    token_env: str = "AMM_TG_TOKEN"
    chat_env: str = "AMM_TG_CHAT"


@dataclass
class NotifyConfig:
    stdout: bool = True
    telegram: TelegramNotifyConfig | None = None
    webhook_url: str | None = None
    webhook_env: str | None = None


@dataclass
class AmmConfig:
    leader: LeaderConfig
    workers: dict[str, WorkerConfig]
    failover: list[str]
    notify: NotifyConfig
    timezone: str | None = None

    def get_worker(self, name: str) -> WorkerConfig:
        if name not in self.workers:
            raise ConfigError(f"Unknown worker: {name}")
        return self.workers[name]


def _parse_scalar(val: str) -> Any:
    val = val.strip()
    if not val:
        return ""
    if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
        return val[1:-1]
    if val.lower() == "true":
        return True
    if val.lower() == "false":
        return False
    if val.lower() in ("null", "none", "~"):
        return None
    try:
        if "." in val:
            return float(val)
        return int(val)
    except ValueError:
        return val


def _split_top_level(text: str, sep: str = ",") -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    depth = 0
    in_quote: str | None = None
    for ch in text:
        if in_quote:
            buf.append(ch)
            if ch == in_quote:
                in_quote = None
        else:
            if ch in ('"', "'"):
                in_quote = ch
                buf.append(ch)
            elif ch in ("{", "["):
                depth += 1
                buf.append(ch)
            elif ch in ("}", "]"):
                depth -= 1
                buf.append(ch)
            elif ch == sep and depth == 0:
                parts.append("".join(buf).strip())
                buf = []
            else:
                buf.append(ch)
    if buf:
        parts.append("".join(buf).strip())
    return [p for p in parts if p]


def _parse_flow_value(text: str) -> Any:
    text = text.strip()
    if text.startswith("{") and text.endswith("}"):
        inner = text[1:-1].strip()
        if not inner:
            return {}
        result: dict[str, Any] = {}
        for item in _split_top_level(inner, ","):
            if ":" not in item:
                raise ConfigError(f"Invalid mapping item: {item}")
            k, v = item.split(":", 1)
            result[str(_parse_scalar(k))] = _parse_flow_value(v)
        return result
    if text.startswith("[") and text.endswith("]"):
        inner = text[1:-1].strip()
        if not inner:
            return []
        return [_parse_flow_value(x) for x in _split_top_level(inner, ",")]
    return _parse_scalar(text)


def _fallback_yaml_load(content: str) -> dict[str, Any]:
    """Minimal fallback parser supporting JSON and the amm.yaml subset without PyYAML."""
    stripped = content.strip()
    if not stripped:
        return {}
    if stripped.startswith("{"):
        return json.loads(stripped)

    data: dict[str, Any] = {}
    current_list_key: str | None = None
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        # Remove inline comment if not inside quotes
        if line.startswith("- "):
            if current_list_key is None:
                raise ConfigError(f"Unexpected list item in config: {raw_line}")
            item_text = line[2:].strip()
            data[current_list_key].append(_parse_flow_value(item_text))
            continue
        if ":" in line:
            key, rest = line.split(":", 1)
            key = key.strip()
            rest = rest.strip()
            if not rest:
                data[key] = []
                current_list_key = key
            else:
                current_list_key = None
                data[key] = _parse_flow_value(rest)
        else:
            raise ConfigError(f"Cannot parse config line: {raw_line}")
    return data


def load_raw_config(text: str) -> dict[str, Any]:
    """Load YAML or JSON text into a dictionary (stripping UTF-8 BOM if present on Windows)."""
    text = text.lstrip("\ufeff")
    try:
        import yaml  # type: ignore
        loaded = yaml.safe_load(text)
        if loaded is None:
            return {}
        if not isinstance(loaded, dict):
            raise ConfigError("Root configuration must be a mapping/dictionary")
        return loaded
    except ImportError:
        return _fallback_yaml_load(text)
    except Exception as exc:
        if isinstance(exc, ConfigError):
            raise
        raise ConfigError(f"Failed to parse configuration: {exc}") from exc


def parse_config(raw: dict[str, Any]) -> AmmConfig:
    """Validate raw configuration dictionary and return an AmmConfig instance."""
    if not isinstance(raw, dict):
        raise ConfigError("Configuration must be a dictionary")

    leader_raw = raw.get("leader")
    if not isinstance(leader_raw, dict):
        raise ConfigError("Missing or invalid 'leader' section")
    leader_name = str(leader_raw.get("name", "")).strip()
    leader_agent = str(leader_raw.get("agent", "")).strip()
    if not leader_name or not leader_agent:
        raise ConfigError("Leader requires both 'name' and 'agent'")
    leader = LeaderConfig(name=leader_name, agent=leader_agent)

    workers_raw = raw.get("workers")
    if not isinstance(workers_raw, list) or not workers_raw:
        raise ConfigError("'workers' must be a non-empty list")

    workers: dict[str, WorkerConfig] = {}
    for item in workers_raw:
        if not isinstance(item, dict):
            raise ConfigError("Each worker entry must be a dictionary")
        w_name = str(item.get("name", "")).strip()
        w_agent = str(item.get("agent", "")).strip()
        if not w_name or not w_agent:
            raise ConfigError("Each worker requires both 'name' and 'agent'")
        if w_name == leader.name:
            raise ConfigError(
                f"Leader '{leader.name}' and worker '{w_name}' cannot share the same identity/name"
            )
        if w_name in workers:
            raise ConfigError(f"Duplicate worker name: '{w_name}'")

        if "api_key" in item or "token" in item:
            raise ConfigError(
                f"Worker '{w_name}' API key must be read from environment variable (api_key_env), not stored in config"
            )

        known_keys = {
            "name",
            "agent",
            "host",
            "base_url",
            "model",
            "api_key_env",
            "command",
            "args",
            "workdir",
            "max_tool_calls",
            "max_output_chars",
        }
        extra = {k: v for k, v in item.items() if k not in known_keys}
        args_val = item.get("args")
        if args_val is not None and not isinstance(args_val, list):
            raise ConfigError(f"Worker '{w_name}' args must be a list of strings")

        api_key_env_raw = item.get("api_key_env")
        api_key_env: str | None = None
        if api_key_env_raw is not None:
            if not isinstance(api_key_env_raw, str) or not api_key_env_raw.strip():
                raise ConfigError(f"Worker '{w_name}' api_key_env must be a non-empty environment variable name")
            api_key_env = api_key_env_raw.strip()

        workers[w_name] = WorkerConfig(
            name=w_name,
            agent=w_agent,
            host=str(item.get("host", "local")).strip() or "local",
            base_url=item.get("base_url"),
            model=item.get("model"),
            api_key_env=api_key_env,
            command=item.get("command"),
            args=[str(a) for a in args_val] if args_val is not None else None,
            workdir=item.get("workdir"),
            max_tool_calls=int(item.get("max_tool_calls", 25)),
            max_output_chars=int(item.get("max_output_chars", 24000)),
            extra=extra,
        )

    failover_raw = raw.get("failover", [])
    if not isinstance(failover_raw, list):
        raise ConfigError("'failover' must be a list of worker names")
    failover: list[str] = []
    for f_name in failover_raw:
        f_str = str(f_name).strip()
        if f_str not in workers:
            raise ConfigError(f"Failover worker '{f_str}' is not defined in workers")
        if f_str == leader.name:
            raise ConfigError(f"Leader '{leader.name}' cannot be in failover worker list")
        failover.append(f_str)

    notify_raw = raw.get("notify") or {}
    if not isinstance(notify_raw, dict):
        raise ConfigError("'notify' must be a dictionary")
    tg_raw = notify_raw.get("telegram")
    tg_cfg: TelegramNotifyConfig | None = None
    if isinstance(tg_raw, dict):
        if "token" in tg_raw or "bot_token" in tg_raw:
            raise ConfigError("Telegram token must be read from environment variable (token_env), not stored in config")
        tg_cfg = TelegramNotifyConfig(
            token_env=str(tg_raw.get("token_env", "AMM_TG_TOKEN")),
            chat_env=str(tg_raw.get("chat_env", "AMM_TG_CHAT")),
        )
    webhook_raw = notify_raw.get("webhook")
    webhook_url: str | None = None
    webhook_env: str | None = None
    if isinstance(webhook_raw, str):
        webhook_url = webhook_raw
    elif isinstance(webhook_raw, dict):
        webhook_url = webhook_raw.get("url")
        webhook_env = webhook_raw.get("url_env")

    notify = NotifyConfig(
        stdout=bool(notify_raw.get("stdout", True)),
        telegram=tg_cfg,
        webhook_url=webhook_url,
        webhook_env=webhook_env,
    )

    tz_raw = raw.get("timezone")
    timezone_val: str | None = None
    if tz_raw is not None:
        if not isinstance(tz_raw, str):
            raise ConfigError("'timezone' must be an IANA timezone string (e.g. 'Asia/Taipei')")
        timezone_val = tz_raw.strip() or None

    return AmmConfig(
        leader=leader,
        workers=workers,
        failover=failover,
        notify=notify,
        timezone=timezone_val,
    )


def load_config(path: Path | str = "amm.yaml") -> AmmConfig:
    """Load and validate an amm.yaml file."""
    cfg_path = Path(path)
    if not cfg_path.exists():
        raise ConfigError(f"Configuration file not found: {cfg_path}")
    return parse_config(load_raw_config(cfg_path.read_text(encoding="utf-8-sig")))
