# AI Multimachine (`amm`)

**One AI isn't enough? Let multiple AIs split the work — you just collect the results.**

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE) [![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-blue.svg)](pyproject.toml) [![Release](https://img.shields.io/github/v/release/365freegotw-tech/multi-agent-multimachine)](https://github.com/365freegotw-tech/multi-agent-multimachine/releases/latest) [![Platforms](https://img.shields.io/badge/Platforms-Windows%20%7C%20Linux%20%7C%20macOS-555.svg)](#manual-installation)

[繁體中文](README.md) · [Official website](https://keelungit.com/ai-multimachine/) · [Report an issue](https://github.com/365freegotw-tech/multi-agent-multimachine/issues)

You are the **Boss**: tell an **AI leader** what you want once. It can split the work among **resident AI agents** on your machines, check their results, and report back to you. A resident AI agent can be Claude, Codex, Gemini, or a **local open-source AI** running on your own computer. Start with one machine; add SSH-connected machines when you need them.

## Why use it?

| Before | Now |
| --- | --- |
| Give several jobs to one AI and wait for each in turn. | Send independent jobs to different resident AI agents at the same time. |
| When one AI runs out of quota, wait or explain the job again elsewhere. | The AI leader chooses another configured agent and keeps the original instructions; make sure that agent can access existing files. |
| Copy requests between AI windows, chase progress, and check each result yourself. | Tell the AI leader once; it checks the work, sends back failures, and collects the results. |
| Allocate each AI account's quota yourself, even for simple jobs. | The AI leader assigns suitable agents; a local open-source AI can handle simpler work. |
| Switch machines and move files to reach the right tools. | Run work on the machine with the resources; data can stay local when all processing uses local AI. |

“Multiple agents in one tool” below means one account on one computer. Individual tools may offer different capabilities.

| Question | One AI | Multiple agents in one tool | AI Multimachine |
| --- | --- | --- | --- |
| Quota | One account's quota | Shared account quota | Each resident AI agent can use its own account and quota |
| Multiple machines | Current window | Same computer | Work can go to several configured machines |
| Different AIs | Currently selected AI | Depends on the tool | Mix providers and local open-source AI |
| Quota runs out | Wait or switch manually | Shared accounts may all be affected | AI leader selects the next configured agent and keeps the job description |
| Who checks completion? | You | Depends on the tool; you confirm | AI leader checks and reports to the Boss |

## How it works

```mermaid
flowchart TD
    B["Boss<br/>Sets the goal, receives the results"] --> L["AI leader<br/>Plans, assigns, checks"]
    L --> A["Resident AI agent A<br/>Your computer"]
    L --> C["Resident AI agent B<br/>Website host"]
    L --> D["Resident AI agent C<br/>Compute machine"]
    A --> L
    C --> L
    D --> L
    L --> B
```

### A day in practice

In the morning, the Boss gives the AI leader three independent jobs: fix code, update a web page, and organize data. The AI leader records the jobs and assigns them to resident AI agents on different machines. If one agent runs out of quota, the AI leader follows the configured handoff rules; the next agent reads the original instructions and any accessible results. The AI leader checks every delivery, sends back work that needs fixing, then reports the results and unresolved items to the Boss once.

## Installation

### Ask your AI to install it

Paste this into Claude, Codex, or Gemini when it can operate your computer:

```text
Please go to https://github.com/365freegotw-tech/multi-agent-multimachine, install AI Multimachine following the README, and set yourself up as the AI leader. Check the machines, AI accounts, handoff order, and connections; run a small trial and report the result. Before a cross-machine handoff, confirm the next agent can access existing files.
```

The tool does not move files automatically or increase an account's quota or subscription benefits. Local open-source AI needs your own computer and electricity. Decide what data a cloud AI may receive before sending it for review.

### Manual installation

Prepare Git, Python 3.10+, and the AI CLI you want to use. The core uses the Python standard library; PyYAML is optional. On Windows, check `ssh -V` before using remote machines to confirm OpenSSH Client is available.

**Windows (PowerShell)**

```powershell
git clone https://github.com/365freegotw-tech/multi-agent-multimachine.git
cd multi-agent-multimachine
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e .
```

**Linux / macOS**

```bash
git clone https://github.com/365freegotw-tech/multi-agent-multimachine.git
cd multi-agent-multimachine
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

Initialize the AI leader in the project you want to coordinate. Replace `claude` with `codex`, `gemini`, or `grok` if appropriate:

```bash
amm init --leader claude
```

Edit the generated `amm.yaml`. The host alias and paths below are examples. Set up SSH key authentication for remote machines and ensure the next agent can access the job files.

```yaml
leader: {name: lead, agent: claude}
workers:
  - {name: C1, agent: codex, host: local}
  - {name: C2, agent: codex, host: "ssh://example-host", workdir: "/workspace/project"}
  - {name: S, agent: openai-compatible, host: local, workdir: "/workspace/local-ai", base_url: "http://localhost:8080/v1", model: "your-model"}
failover: [C1, C2, S]
```

```bash
amm ping
```

`amm ping` probes actual availability. Then create a job using the [ticket template](docs/TICKET-TEMPLATE.md) and run `amm dispatch tickets/example.md --to C1`. `amm watch <run-id> --stall-min 20` detects stalls, exhausted quota, and requests for decisions and sends notifications; the monitor **does not perform the handoff itself**. After checking, the AI leader runs `amm failover <run-id>` to create a continuation ticket and dispatch it to the next agent. See the [AI leader guide](docs/LEADER.en.md) for notification channels and advanced settings.

### Connecting to a remote OpenAI-compatible endpoint

An `agent: openai-compatible` worker can connect to either a local server or a remote OpenAI-compatible endpoint that requires Bearer authentication. Store the API key in an environment variable and reference only the variable name via `api_key_env` in `amm.yaml` (plaintext `api_key` and `token` fields are rejected):

```yaml
leader: {name: lead, agent: claude}
workers:
  - {name: remote, agent: openai-compatible, host: local, base_url: "https://api.example.com/v1", model: "your-model", api_key_env: "AMM_OPENAI_API_KEY"}
failover: []
```

Export the key before running `amm` (`export AMM_OPENAI_API_KEY="<your-key>"` on Linux/macOS, or `$env:AMM_OPENAI_API_KEY = "<your-key>"` in Windows PowerShell), then probe and dispatch:

```bash
amm ping remote
amm dispatch tickets/example.md --to remote --task-id t1 --task-type summarize
```

- Both `amm ping` and `amm dispatch` send `Authorization: Bearer <value-from-env>`.
- Pass `--task-type` on `amm dispatch` (or set `task_type` in a JSON/Markdown ticket) to send the `X-Task-Type` header for gateway categorization; `amm ping` sends `X-Task-Type: other`.
- `/chat/completions` requests stream responses via SSE (`stream: true`) and assemble chunks automatically, while remaining compatible with standard JSON responses. Plain-text JSON tickets can set `"tools": false` to omit tool schemas.

## Supported AIs

| AI | Role | Current status |
| --- | --- | --- |
| Claude Code | AI leader / resident AI agent | Basic flow tested |
| Codex | AI leader / resident AI agent | Basic flow tested |
| Gemini / Antigravity | AI leader / resident AI agent | Basic flow tested |
| Grok Build / OpenCode | AI leader / resident AI agent | Not yet tested; reports welcome |
| Local open-source AI or remote endpoint (OpenAI-compatible API, e.g. llama.cpp or Bearer-authenticated gateway) | Resident AI agent; self-check, then AI leader review | Tested on Linux |
| Local AI on Windows or remote machines | Resident AI agent | Reports welcome |

## Security

- A resident AI agent cannot approve its own work. After a local open-source AI passes its self-check, its task stays at `self_checked` until the AI leader tests the result and runs `amm review <task-id> --approve --notes "Verified result"` to release the next job.
- By default, the local open-source AI's file tools can read and write only inside its assigned `workdir`. `run_command` and self-check commands are also confined by Linux Landlock and cannot write outside that directory. If Landlock is unavailable, command execution is refused. This command sandbox currently requires Linux.
- Keep credentials in environment variables. SSH dispatch uses key authentication and `BatchMode=yes`. Report vulnerabilities privately through [SECURITY.md](SECURITY.md).

## FAQ

**I already have an AI chatbot. Why install this?** For a single question, your current chat tool is convenient. For several jobs, AI accounts, or machines, the AI leader can assign, check, and report the work together.

**What do the Boss, AI leader, and resident AI agents do?** The Boss sets the goal and confirms the final result. The AI leader plans, assigns, and checks. Resident AI agents execute, self-check, and deliver.

**Can I use a local open-source AI?** Yes. It is useful for clearly scoped jobs. The AI leader still checks its results. Data can stay on your machine if all processing is local.

**What happens when an AI runs out of quota?** `amm watch` can detect and notify. The AI leader then follows the configured handoff. The job description is retained; arrange access to existing files beforehand.

**How many machines do I need? Must Claude be the AI leader?** One machine is enough. Claude, Codex, or Gemini can be the AI leader. Grok has not yet been tested.

**Is it free?** AI Multimachine is free and open source under MIT. Cloud AI subscriptions and usage may cost extra; local open-source AI still needs a computer and electricity.

## Contributing and reporting issues

Open a [GitHub Issue](https://github.com/365freegotw-tech/multi-agent-multimachine/issues) with your operating system, AI leader and resident AI agent types, `amm --version`, and relevant error messages. Documentation fixes and pull requests are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md) and run `pytest`, `ruff check`, and `python3 scripts/privacy_scan.py` first.

## License

Published by [keelungIT](https://keelungit.com/ai-multimachine/) under the [MIT License](LICENSE). See [CHANGELOG.md](CHANGELOG.md) for version history.
