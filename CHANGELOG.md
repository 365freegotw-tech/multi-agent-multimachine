# Changelog

All notable changes to AI Multimachine are documented here.

## [0.2.0] - 2026-12-03

### Added

- Support `api_key_env` on `openai-compatible` workers so `amm ping` and `amm dispatch` read Bearer credentials from an environment variable and send `Authorization: Bearer <token>`, while rejecting plaintext `api_key` or `token` fields in `amm.yaml`.
- Support task classification via `amm dispatch --task-type <type>` (and `task_type` in JSON or Markdown tickets), sent as the `X-Task-Type` HTTP header; `amm ping` sends `X-Task-Type: other`.
- Support `"tools": false` (and `--no-tools`) on `openai-compatible` workers for plain-text tickets without tool definitions.
- Document connecting to remote OpenAI-compatible endpoints with `api_key_env` in `README.md` and `README.en.md`.

### Changed

- Stream `openai-compatible` `/chat/completions` requests with Server-Sent Events (`stream: true`) and assemble content, tool calls, and usage from chunks (while remaining compatible with standard JSON responses) to avoid first-byte timeouts on gateways.
- Include HTTP error response bodies in `openai-compatible` worker error messages for clearer troubleshooting.

## [0.1.1] - 2026-11-30

### Fixed

- Confined local OpenAI-compatible AI `run_command` and self-check commands with Linux Landlock. They cannot write outside the assigned workdir; commands are refused when the sandbox is unavailable.
- Stopped `amm watch` from treating quoted “out of credits” text in a ticket as an actual quota alert.

### Changed

- Reworked the Traditional Chinese and English READMEs around the Boss, AI leader, and resident AI agent workflow, with installation, supported AI status, and safety guidance.
- Added `amm --version` so an installed copy reports its release version.

## [0.1.0] - 2026-11-29

- Initial public release.

[0.2.0]: https://github.com/365freegotw-tech/multi-agent-multimachine/compare/v0.1.1...v0.2.0
[0.1.1]: https://github.com/365freegotw-tech/multi-agent-multimachine/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/365freegotw-tech/multi-agent-multimachine/releases/tag/v0.1.0
