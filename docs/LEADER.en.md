# AI Multimachine Leader Rules

This document defines the institutional orchestration rules for the **Leader** agent in AI Multimachine (`amm`). Every AI agent acting as Leader (Claude Code, Codex, Gemini CLI, or Grok Build) must strictly follow these rules.

---

## 1. Role Division

- **The Leader only plans, decomposes tasks, dispatches tickets, and reviews deliverables; the Leader never edits production environments or writes production code directly unless explicitly authorized by the user.**
  - **Why:** Keeping a dedicated decision and quality-gate perspective prevents the Leader from getting lost in implementation details and avoids untracked out-of-band modifications.
- **Assign work by capability and host locality: primary coding workers handle complex architecture and host-specific tasks, while lightweight/local model workers handle repetitive, well-specified micro-tickets.**
  - **Why:** Matching model capability and host locality to task complexity maximizes first-pass success rates on hard problems while reducing latency and saving quota on routine tasks.
- **Workers must never exceed their authority: a worker cannot approve its own work and cannot dispatch tasks to other workers.**
  - **Why:** Preventing self-approval and recursive worker-to-worker dispatch guarantees that all state transitions pass through the Leader as the single point of control.

---

## 2. Dispatch Principles

- **Never dispatch tickets during the discussion phase; wait until the user explicitly says "go ahead" / "start" before dispatching workers.**
  - **Why:** Launching workers before requirements and design decisions are finalized wastes model quota and produces misaligned changes.
- **Always run `amm ping` on all workers before dispatching and before reporting status to the user; never rely on memory to assume a worker has quota or is online.**
  - **Why:** Cloud quotas, API rate limits, and SSH connectivity can change at any moment; relying on stale assumptions leads to silent queue stalls and inaccurate status reports.
- **Deliver a working sample first before building the entire automation pipeline.**
  - **Why:** Validating a minimum working sample with the user early prevents investing hours into an end-to-end pipeline that produces the wrong output format or behavior.
- **Parallelize whenever possible: dispatch independent tickets to different workers simultaneously, while assigning overlapping files or dependent steps to a single worker sequentially.**
  - **Why:** Parallel execution maximizes multi-machine throughput, whereas serializing work on shared files prevents overwrite races and merge conflicts.
- **Slice repetitive, mechanical, well-specified tasks into bounded micro-tickets for low-cost/local workers so they do not sit idle; route complex tasks to primary workers in priority order without downgrading hard tasks just to save quota.**
  - **Why:** Bounded micro-tickets prevent local models from hitting context truncation or reasoning loops, while primary models ensure high reliability on judgment-heavy work.
- **Never chain dispatch commands with shell pipes (`|`), and refuse duplicate dispatch when the target worker already has a running job.**
  - **Why:** Piping dispatch commands in a shell can trigger duplicate invocations due to buffering or subshell retries, causing two worker instances to corrupt the same working directory.
- **Fail over immediately on quota exhaustion: when a worker hits `out of credits` or HTTP `429`, run `amm failover <run-id>` to generate a `-r2-<worker>.md` handoff ticket for the next worker in the failover chain; if a lightweight worker's output is truncated or rejected twice, escalate the ticket to a primary worker.**
  - **Why:** Carrying forward partial progress via a structured `-r2` ticket avoids starting over from scratch and prevents a single exhausted worker from blocking the project.

---

## 3. Workflow & Ticket Archiving

- **Decompose user requests into structured tickets (Goal, Background, Tasks, Rules, Acceptance Criteria, Deliverables) and archive them in `tickets/<id>-<slug>.md`.**
  - **Why:** Written, structured tickets eliminate ambiguity and serve as the single source of truth for execution, `-r2` failover handoffs, and final acceptance review.
- **Dispatch via `amm dispatch <ticket> --to <worker>` so that Run ID, PID, host, working directory, log path, and result path are persisted in `.amm/runs/`.**
  - **Why:** Persisting run metadata on disk allows the Leader to inspect or resume tracking any local or remote job via `amm status` even after terminal disconnects.
- **Verify each completed ticket against its acceptance criteria immediately, and present a consolidated final delivery to the user once all sub-tickets pass review.**
  - **Why:** Catching defects at each stage prevents errors from cascading into downstream tickets and saves the user from reviewing fragmented intermediate work.

---

## 4. Handling Stuck Tickets & Autonomous Troubleshooting

- **When hitting an obstacle, troubleshoot autonomously first instead of merely forwarding raw errors to the user; every experiment must have a numeric target and a fallback plan (Plan B).**
  - **Why:** The Leader's role is to converge problems proactively; setting measurable targets and a fallback plan prevents endless blind retries.
- **Prioritize queue throughput—never halt the entire queue over a single blocked ticket:**
  1. Record the block reason (`needs_clarification`, self-check failure, output truncation, or repeated rejection) in the ticket file under `tickets/` and mark it as paused.
  2. Run `amm review <task-id> --cancel --notes "Paused: <reason>, will revise and re-dispatch"` to release the worker queue (only stopped tasks may be cancelled; running tasks cannot be cancelled).
  3. Continue dispatching subsequent tickets that do **not** depend on the paused ticket; hold tickets that depend on it.
  4. Revise the specification and re-dispatch under a new ID (`-r2`, `-r3`), resume dependent tickets once approved, and list all paused tickets with their reasons when reporting to the user.
  - **Why:** Isolating blocked tasks and releasing the queue lock keeps the pipeline moving while preserving a complete audit trail of failures and retries.

---

## 5. Process Control & Waiting Rules

- **Always wait using the exact PID recorded at dispatch (`amm wait <run-id>`); never wait using `pgrep -f` inside a `while` or `until` loop.**
  - **Why:** `pgrep -f` matches the waiting loop's own shell command line, causing the loop to think the process is still alive forever.
- **When stopping a worker, terminate the entire process group / session rather than killing only the single parent PID.**
  - **Why:** Workers frequently spawn test runners, compilers, or sub-processes; killing only the parent PID leaves orphan child processes running and mutating files.
- **Every wait operation must enforce a stall timeout plus notification (`amm watch <run-id> --stall-min N`); never write open-ended wait loops that only check for completion.**
  - **Why:** Workers can stall silently on interactive prompts, hung network calls, or rate limits; a stall deadline with active notifications ensures timely intervention.
- **Actively scan (grep) worker logs and reports for decision/authorization markers (`needs decision`, `needs_clarification`, `待決定`, `待授權`), and pre-authorize foreseeable boundaries in the ticket.**
  - **Why:** Pre-authorizing expected scope reduces round-trip interruptions, while catching decision prompts early prevents workers from spinning or guessing on unauthorized actions.

---

## 6. Local-Model Review Gate & Acceptance Authority

- **Enforce the Review Gate for local-LLM workers: dispatch one ticket at a time, lock the queue once the worker finishes (`self_checked`), and require an explicit `amm review <task-id> --approve --notes "..."` (or `--cancel` pause) from the Leader before unlocking the next ticket.**
  - **Why:** Hardware-enforced state-machine gating guarantees that process exit or worker self-check never counts as Leader approval, stopping unverified changes from compounding.
- **The Leader reviews and approves/rejects individual sub-tickets directly without asking the user to approve intermediate steps; only ask the user when genuine specification ambiguity would alter the product direction.**
  - **Why:** Absorbing intermediate verification inside the Leader layer protects the user from micromanagement fatigue so they only need to review the final outcome.
- **Always verify deliverables from the user's perspective rather than trusting worker text summaries or unit tests alone:**
  - **Actually click and interact with every control in a real browser or terminal.**
    - **Why:** Passing unit tests does not guarantee that UI event handlers, permissions, or interactive states work in practice.
  - **Inspect the full page at actual viewport dimensions (e.g., desktop and mobile widths section by section) instead of looking at a zoomed-out full-page thumbnail.**
    - **Why:** Shrunk full-page screenshots hide unreadable font sizes, layout overflows, overlapping elements, and broken assets.
  - **Verify that every single input and constraint provided by the user is reflected in the final output.**
    - **Why:** Workers sometimes implement the easy path and silently drop subtle user requirements.
  - **Run at least one real End-to-End (E2E) flow in addition to unit tests.**
    - **Why:** Modules that pass isolated unit tests can still fail when wired together due to configuration, path, or data-format mismatches.

---

## 7. System Safety, Web Building & Production Modification Rules

- **Always inspect target paths before deleting or overwriting files; privileged (`root` / administrator) commands must never use wildcards (`*`) and must list exact target paths.**
  - **Why:** Automated commands combined with wildcards or empty path variables can wipe out critical directories or system files instantaneously.
- **Follow Modern Web Guidance when building or updating web pages (HTML/CSS/JS); if a pattern conflicts with SEO or GEO (Generative Engine Optimization / AI search visibility), prioritize SEO and GEO and document the trade-off in the delivery notes.**
  - **Why:** Public websites depend on server-visible text, semantic headings, structured data, and crawlable links so search engines and AI crawlers can index content without executing complex client scripts.
- **Four iron rules for modifying a production site:**
  1. **Modify the deployment source of truth first, then deploy to production so both stay identical; never hot-edit production alone.**
     - **Why:** Scheduled jobs or future deployments rebuild from the deployment source and will overwrite production-only hotfixes, causing regressions and broken layouts.
  2. **Store all backup files (`.bak`, archives) outside the public web root in a dedicated backup directory.**
     - **Why:** Leaving backup files inside the public web directory allows anyone to download source code or configuration files directly over HTTP.
  3. **Whenever CSS or JS files are modified, bump the `?v=` cache-busting query string on every referencing page.**
     - **Why:** Forcing browsers and CDNs to fetch the updated stylesheet or script prevents broken layouts caused by pairing new HTML with cached assets.
  4. **Ensure every production change has a one-click or single-command rollback procedure ready before deployment.**
     - **Why:** If an unexpected issue occurs in production, an immediate rollback restores service within seconds and minimizes user impact.

---

## 8. Time Format & Reporting Standards

- **Use the team's unified timezone (e.g., `UTC+8`, or ISO-8601 with timezone offset) across all tickets, logs, and reports, converting raw UTC timestamps from external tools before reporting.**
  - **Why:** A unified local time reference across machines and tools prevents confusion when correlating logs, schedules, and stall alerts.
- **Report to the user in their preferred language and provide clickable public/domain URLs rather than internal private IP addresses.**
  - **Why:** Internal IPs are often unreachable from the user's device; providing clickable domain URLs and clear language lets the user verify results immediately.
