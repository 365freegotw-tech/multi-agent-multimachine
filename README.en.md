# AI Multimachine (`amm`)

**Multi-agent AI orchestrator across multiple machines with leader review gate and failover.**

[繁體中文 README](README.md) | [Leader Rules (LEADER.en.md)](docs/LEADER.en.md) | [Worker Rules (WORKER.en.md)](docs/WORKER.en.md) | [Ticket Template (TICKET-TEMPLATE.md)](docs/TICKET-TEMPLATE.md)

AI Multimachine (`amm`) is a cross-platform, multi-machine AI orchestration tool built with a zero-dependency Python core. Choose any capable AI agent (Claude Code, Codex, Gemini CLI, or Grok Build) as the **Leader**, dispatch structured tickets to local or remote (`ssh://`) AI **Workers**, and enforce institutional quality with a **Leader Review Gate**, **automatic `-r2` quota failover**, and **stall alerts**.

---

## How `amm` Differs from Typical Multi-Agent Tools

| Capability | Typical Multi-Agent Tools | AI Multimachine (`amm`) |
| :--- | :--- | :--- |
| **Multi-Machine Execution** | Usually limited to a single local machine or a single container | First-class `local` and `ssh://<host>` dispatch; orchestrate Linux servers and GPU boxes directly from a Windows desktop |
| **Leader Review Gate** | Sub-agents finish and immediately chain onward, compounding errors | Workers cannot approve their own work; local-LLM tasks lock the queue at `self_checked` until the Leader verifies and runs `amm review --approve` |
| **Quota Failover (`-r2`)** | Entire workflow fails when one provider hits credit or 429 limits | Detects `out of credits` / `429` and runs `amm failover` to create `<ticket>-r2-<worker>.md` for the next available worker |
| **Stall Alerts** | Blind background waiting when a worker hangs on a prompt or network call | `amm watch` monitors log growth and decision keywords (`needs decision`), sending Telegram or Webhook alerts if stalled past deadline |
| **Production Site Safety** | Ad-hoc hotfixes directly on live servers | Institutional rules: edit deployment source first, keep backups outside web root, bump CSS/JS `?v=`, require one-click rollback, and verify from the user's perspective |
| **Structured Ticket Archiving** | Tasks disappear into ephemeral chat transcripts | Every ticket, run record, and review note is archived under `tickets/` and `.amm/` with exact PID tracking (no `pgrep -f` infinite loops) |

---

## Supported AI Agents & Models

Rules are written once ([docs/LEADER.en.md](docs/LEADER.en.md) and [docs/WORKER.en.md](docs/WORKER.en.md)) and loaded via each agent's native entry file. Any custom CLI tool can also be added in two lines via `command` and `args` in `amm.yaml`.

| AI Agent / Model / Platform Flow | Supported Roles / Scope | Leader Entry File | Built-in Adapter | Status |
| :--- | :--- | :--- | :--- | :--- |
| **Claude Code** | Leader / Worker | `skills/ai-multimachine/SKILL.md` | `claude` | Tested (Smoke) |
| **Codex CLI** | Leader / Worker | `skills/ai-multimachine/SKILL.md` + `AGENTS.md` | `codex` | Tested (Smoke) |
| **Gemini CLI / Antigravity** | Leader / Worker | `GEMINI.md` | `gemini` | Tested (Smoke) |
| **Grok Build / OpenCode** | Leader / Worker | `AGENTS.md` | `grok` | Untested, PRs/Reports Welcome |
| **OpenAI-Compatible** (Ollama, vLLM, llama.cpp, xAI API) | Worker (with sandbox & review gate) | — | `openai-compatible` | Pending Verification |
| **Linux Local & Remote SSH Flow** | `local` / `ssh://<host>` dispatch, watch & failover | — | — | Tested (Smoke) |
| **Windows Local Flow** | `local` detached background process dispatch, watch & status | — | — | Tested (Smoke) |

---

## Quick Start

`amm` runs on Python 3.10+ using the standard library (with optional `PyYAML`) across Windows, Linux, and macOS.

### 1. Installation

#### Windows (PowerShell + OpenSSH)

Ensure Windows OpenSSH Client is enabled (check with `ssh -V` in PowerShell):

```powershell
git clone https://github.com/365freegotw-tech/multi-agent-multimachine.git
cd multi-agent-multimachine
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e .
```

#### Linux / macOS

```bash
git clone https://github.com/365freegotw-tech/multi-agent-multimachine.git
cd multi-agent-multimachine
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

### 2. Featured Setup: Windows Desktop as Leader + Linux Host as Worker

Run your Leader AI on a **Windows desktop** while dispatching backend, web, or GPU tasks to a **Linux machine** over SSH (configured as `Host linux-worker` and `Host gpu-box` in `~/.ssh/config` with key authentication):

**Step 1: Initialize Leader entry files and configuration**

```powershell
amm init --leader claude
# Or choose another leader:
# amm init --leader codex
# amm init --leader gemini
# amm init --leader grok
```

**Step 2: Configure local and remote workers in `amm.yaml`**

```yaml
leader: {name: lead, agent: claude}
workers:
  - {name: C1, agent: codex, host: local}
  - {name: C2, agent: codex, host: "ssh://linux-worker", workdir: "/srv/work/project"}
  - {name: G,  agent: gemini, host: "ssh://linux-worker", workdir: "/srv/work/project"}
  - {name: S,  agent: openai-compatible, host: "ssh://gpu-box", base_url: "http://127.0.0.1:11434/v1", model: "qwen3"}
failover: [C1, C2, G, S]
notify: {telegram: {token_env: AMM_TG_TOKEN, chat_env: AMM_TG_CHAT}}
```

**Step 3: Ping workers, dispatch tickets, and watch progress**

```powershell
# 1. Always ping workers before dispatching or reporting status
amm ping

# 2. Dispatch a ticket to remote worker C2 on Linux
amm dispatch tickets/001-build-api.md --to C2

# 3. Watch for stall (> 20 min unchanged log), quota exhaustion, or decision prompts
amm watch 001-build-api-C2 --stall-min 20

# 4. Or wait by exact PID (never uses pgrep -f loops)
amm wait 001-build-api-C2

# 5. If C2 runs out of credits, generate 001-build-api-r2-G.md and fail over to G
amm failover 001-build-api-C2
```

**Step 4: Review Gate for local-LLM workers (`S`)**

```powershell
# Dispatch a bounded micro-ticket to worker S (queue locks after self-check)
amm dispatch tickets/002-unit-test.json --to S --task-id 002-unit-test
amm wait 002-unit-test-S

# Leader verifies deliverables and approves (or --reject / --cancel) to unlock the queue
amm review 002-unit-test --approve --notes "Verified pytest output and edge cases"
```

---

## Security

- **Environment Variables for Tokens**: Never store API keys or Telegram bot tokens in `amm.yaml` (the config validator rejects hardcoded `token` fields). Always pass secrets via environment variables such as `AMM_TG_TOKEN`, `AMM_TG_CHAT`, `OPENAI_API_KEY`, or `XAI_API_KEY`.
- **SSH Key Authentication**: Remote dispatch uses `BatchMode=yes` over OpenSSH. Configure key-based authentication and host aliases in `~/.ssh/config`.
- **Bounded Sandbox for Local Models**: The `openai-compatible` worker enforces directory confinement inside `workdir`, maximum tool calls (`max_tool_calls`), and output truncation (`max_output_chars`).
- To report a security vulnerability privately, please follow [SECURITY.md](SECURITY.md) via GitHub Security Advisories.

---

## Issues & Contributing

- **Bug Reports**: When filing an issue, please use the [Bug Report Template](.github/ISSUE_TEMPLATE/bug_report.md) and include your OS, Leader and Worker types, `amm` version, and relevant log snippets.
- **Contributing**: Pull requests for new adapters, bug fixes, and documentation improvements are welcome! Please read [CONTRIBUTING.md](CONTRIBUTING.md) and run `pytest`, `ruff check`, and `python3 scripts/privacy_scan.py` before submitting.

---

## Author & License

- **Author**: **keelungIT**
- **Official Website**: [https://keelungit.com/ai-multimachine/](https://keelungit.com/ai-multimachine/)
- **License**: [MIT License](LICENSE)
