# Changelog

All notable changes to AI Multimachine are documented here.

## [0.1.1] - 2026-11-30

### Fixed

- Confined local OpenAI-compatible AI `run_command` and self-check commands with Linux Landlock. They cannot write outside the assigned workdir; commands are refused when the sandbox is unavailable.
- Stopped `amm watch` from treating quoted “out of credits” text in a ticket as an actual quota alert.

### Changed

- Reworked the Traditional Chinese and English READMEs around the Boss, AI leader, and resident AI agent workflow, with installation, supported AI status, and safety guidance.
- Added `amm --version` so an installed copy reports its release version.

## [0.1.0] - 2026-11-29

- Initial public release.

[0.1.1]: https://github.com/365freegotw-tech/multi-agent-multimachine/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/365freegotw-tech/multi-agent-multimachine/releases/tag/v0.1.0
