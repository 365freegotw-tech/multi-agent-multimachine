#!/usr/bin/env python3
"""Repository privacy and PII scanner for AI Multimachine (amm).

Scans repository files for:
1. Forbidden internal hostnames, usernames, and private site names
   (stored as XOR-0x5A byte tuples so the scanner source itself stays 100% clean).
2. Tailscale / CGNAT 100.x.x.x IP addresses.
3. Email addresses.
4. Secret tokens (Telegram bot tokens, API keys, GitHub tokens).
5. Brand name placement rule: allowed ONLY in LICENSE, README*, and pyproject.toml files.
"""

from __future__ import annotations

import argparse
import fnmatch
import re
import sys
from pathlib import Path

# XOR-0x5A encoded forbidden terms (hostnames, usernames, private project/site names)
_FORBIDDEN_ENCODED: tuple[tuple[int, ...], ...] = (
    (40, 51, 57, 49, 50),
    (40, 51, 57, 49, 59, 42, 51),
    (40, 51, 57, 49, 44),
    (45, 51, 52, 46, 63, 41, 46),
    (111, 99, 51, 46),
    (41, 50, 53, 42, 63, 63, 46, 53, 53, 54),
    (45, 51, 54, 54, 99, 107, 110),
    (41, 50, 53, 42, 63, 63, 42, 57),
    (55, 35, 41, 50, 51, 42),
)

# Brand name encoded with XOR-0x5A (allowed only in LICENSE and README*)
_BRAND_ENCODED: tuple[int, ...] = (49, 63, 63, 54, 47, 52, 61, 51, 46)


def _decode(data: tuple[int, ...]) -> str:
    return "".join(chr(b ^ 0x5A) for b in data)


FORBIDDEN_TERMS: tuple[str, ...] = tuple(_decode(item) for item in _FORBIDDEN_ENCODED)
BRAND_TERM: str = _decode(_BRAND_ENCODED)

TAILSCALE_IP_RE = re.compile(r"\b100\.\d{1,3}\.\d{1,3}\.\d{1,3}\b")
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
TG_TOKEN_RE = re.compile(r"\b\d{8,11}:[A-Za-z0-9_-]{35}\b")
API_KEY_RE = re.compile(r"\b(?:sk-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{20,})\b")

IGNORED_DIRS: set[str] = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".amm",
    "build",
    "dist",
}

IGNORED_FILE_GLOBS: tuple[str, ...] = (
    "*.pyc",
    "*.pyo",
    "g-*.log",
    "g-*.md",
    "c-*.log",
    "c-*.md",
)


def _is_ignored(rel_path: Path) -> bool:
    for part in rel_path.parts:
        if part in IGNORED_DIRS or part.endswith(".egg-info"):
            return True
    name = rel_path.name
    for pat in IGNORED_FILE_GLOBS:
        if fnmatch.fnmatch(name, pat):
            return True
    return False


def _is_brand_allowed_file(rel_path: Path) -> bool:
    if len(rel_path.parts) != 1:
        return False
    name = rel_path.name.upper()
    return name in {"LICENSE", "PYPROJECT.TOML"} or name.startswith("README")


def scan_text(text: str, rel_path: Path) -> list[str]:
    """Scan a single file's text and return a list of violation descriptions."""
    violations: list[str] = []
    allow_brand = _is_brand_allowed_file(rel_path)

    for line_no, line in enumerate(text.splitlines(), start=1):
        lower_line = line.lower()

        for term in FORBIDDEN_TERMS:
            if term in lower_line:
                violations.append(
                    f"{rel_path}:{line_no}: contains forbidden private identifier"
                )

        if not allow_brand and BRAND_TERM in lower_line:
            violations.append(
                f"{rel_path}:{line_no}: brand name is only permitted in LICENSE and README files"
            )

        ip_match = TAILSCALE_IP_RE.search(line)
        if ip_match:
            violations.append(
                f"{rel_path}:{line_no}: contains forbidden 100.x IP address ({ip_match.group(0)})"
            )

        email_match = EMAIL_RE.search(line)
        if email_match:
            violations.append(
                f"{rel_path}:{line_no}: contains email address ({email_match.group(0)})"
            )

        if TG_TOKEN_RE.search(line) or API_KEY_RE.search(line):
            violations.append(
                f"{rel_path}:{line_no}: contains secret token / API key pattern"
            )

    return violations


def scan_directory(root: Path | str = ".") -> list[str]:
    """Recursively scan all non-ignored files in root for privacy violations."""
    root_path = Path(root).resolve()
    all_violations: list[str] = []

    for path in sorted(root_path.rglob("*")):
        if not path.is_file():
            continue
        rel_path = path.relative_to(root_path)
        if _is_ignored(rel_path):
            continue
        try:
            content = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        all_violations.extend(scan_text(content, rel_path))

    return all_violations


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Scan repository for private hostnames, IPs, emails, and tokens.")
    parser.add_argument("path", nargs="?", default=".", help="Repository root directory to scan")
    args = parser.parse_args(argv)

    violations = scan_directory(args.path)
    if violations:
        print(f"Privacy scan FAILED with {len(violations)} violation(s):", file=sys.stderr)
        for v in violations:
            print(f"  - {v}", file=sys.stderr)
        return 1

    print("Privacy scan passed: 0 violations found.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
