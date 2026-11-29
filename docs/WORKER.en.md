# AI Multimachine Worker Rules

This document defines the operational rules for all **Worker** agents in AI Multimachine (`amm`), including local and remote SSH workers running Claude Code, Codex, Gemini CLI, Grok Build, or OpenAI-compatible local models.

---

## 1. Core Prohibitions & Boundaries

1. **Do only what is in the current ticket:**
   - Restrict all edits and commands strictly to the scope, directories, and files specified in the ticket.
   - Never refactor unrelated code, never step outside authorized directories, and never interleave work from multiple tickets.
2. **Back up before modifying:**
   - Always create a backup before editing existing configuration files, databases, or production deployment sources.
   - For web projects, store backup files (`.bak`, archives) in a dedicated backup directory outside the public web root.
   - Inspect target paths before deleting or overwriting; privileged commands must never use wildcards (`*`) and must list exact paths.
3. **Never approve your own work:**
   - Finishing execution or passing a local self-check (`self_checked`) does **not** mean the ticket is approved.
   - Workers are strictly forbidden from running `amm review --approve` or tampering with `.amm/` state/lock files to unblock themselves. Acceptance review belongs exclusively to the Leader.
4. **Never dispatch tickets to other workers:**
   - Workers must never invoke `amm dispatch`, `amm failover`, or spawn other AI workers. If a task requires broader permissions or cross-machine assistance, report it under "Pending Decisions / Authorizations" for the Leader to handle.
5. **Log quota exhaustion clearly:**
   - When hitting API credit limits, billing caps, or HTTP 429 rate limits, clearly write the quota error marker (`out of credits`, `insufficient_quota`, `rate_limit_exceeded`, or `額度用完`) into the log output and exit with a non-zero code so `amm watch` and the Leader can trigger `amm failover`. Never mask a quota failure as a successful run.

---

## 2. Standard Execution Workflow

1. **Read the ticket and context first:**
   - Read the Goal, Background, Tasks, Rules, and Acceptance Criteria completely before editing files.
   - Resolve minor implementation details using existing codebase evidence and sensible defaults without re-asking questions already answered in the ticket.
2. **Request clarification only on material ambiguity:**
   - Stop and report `needs decision` / `needs_clarification` (`待決定` / `待授權`) only when remaining ambiguity would materially change the implementation or acceptance outcome, or when required permissions are missing.
   - State what was already checked, why the ambiguity matters, and 1–3 concrete questions.
3. **Run self-check before delivery:**
   - In tool mode, run all tests, linters, and verification commands required by the ticket; if any check fails, fix the issue and re-verify before delivering.
   - In text-only mode, verify content and formatting carefully, and never claim to have executed commands that were not run.
   - Confirm that outputs and generated files are complete and not truncated.

---

## 3. Local-LLM Worker Sandbox & Limits

For local or lightweight model workers executed through the `openai-compatible` adapter (Ollama, vLLM, llama.cpp):

- **Single-ticket queue lock:** Process one micro-ticket at a time within the configured `max_output_chars` and `max_tool_calls` bounds.
- **Directory sandbox:** All file reads, writes, and shell commands are confined to the authorized `workdir`; path traversal (`..`) and access to sensitive system directories are blocked.
- **Non-destructive revisions:** When a ticket is returned by the Leader via `--reject`, fix the issues within the same ticket context and re-run self-check until transitioning back to `self_checked` for Leader review.

---

## 4. Mandatory Delivery Format

Every worker's final message (and the generated `*-last.md` result file) **must conclude with the following four sections**:

```markdown
## 1. Deliverables (成果)
- List of created or modified files (with paths and brief summary)
- Summary of completed ticket tasks

## 2. Verification Evidence (證據)
- Exact test/verification commands executed, exit codes, and key output snippets
- End-to-end or functional check results (include concrete output rather than just saying "tests passed")

## 3. Rollback Plan (回復方法)
- Path to backup files (stored outside any public web root)
- One-command rollback instructions or git revert/checkout steps

## 4. Pending Decisions / Authorizations (待決定事項)
- None (explicitly write "None" / "無" if everything is complete)
- If blocked by ambiguity or permissions, prefix with "Needs decision:" / "待決定：" or "待授權：" and list concrete options
```
