"""Automated CI guard enforcing complete separation between the OSS framework and hosted showcases.

Any PR or commit that introduces hardcoded showcase URLs/emails, private hostnames/IPs,
local workstation paths, or imports of excluded private modules into the open-source runtime
tree will fail this test immediately.
"""

from __future__ import annotations

import re
from pathlib import Path

from pzil.config import Settings

REPO_ROOT = Path(__file__).resolve().parents[1]

RUNTIME_DIRS = [
    "pzil",
    "db",
    "states",
    "connectors",
    "strategies",
    "scripts",
    "seeds",
    "deploy",
    "tests",
]
RUNTIME_FILES = [
    "docker-compose.yml",
    ".env.example",
    "pyproject.toml",
]

FORBIDDEN_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("hosted showcase domain (pzil.io)", re.compile(r"pzil\.io", re.I)),
    ("external production domain (bfcap.ai)", re.compile(r"bfcap\.ai", re.I)),
    ("legacy private brand (propraven)", re.compile(r"propraven", re.I)),
    ("private server hostname (budfox)", re.compile(r"\bbudfox\b", re.I)),
    ("hardcoded production IP", re.compile(r"135\.148\.\d+\.\d+")),
    ("hardcoded production path (/opt/pzil or /srv/pzil)", re.compile(r"/(?:opt|srv)/pzil")),
    ("private S3/systemd artifact", re.compile(r"(?:s3://propraven|systemd:propraven)", re.I)),
    ("personal email", re.compile(r"\b(?:josh|hrussell)@", re.I)),
    ("local workstation path", re.compile(r"/Users/[A-Za-z0-9_.-]+/")),
    (
        "excluded private module import",
        re.compile(r"\b(free_listings|nc_politics_overlays|nc_fec_occupations)\b"),
    ),
]


def _iter_runtime_files() -> list[Path]:
    files: list[Path] = []
    for d in RUNTIME_DIRS:
        base = REPO_ROOT / d
        if not base.exists():
            continue
        for p in sorted(base.rglob("*")):
            if p.name in {"test_oss_separation.py", "test_oss_plugins.py"}:
                continue
            if p.is_file() and "__pycache__" not in p.parts and p.suffix not in {".png", ".jpg", ".pdf", ".pyc"}:
                files.append(p)
    for rel in RUNTIME_FILES:
        p = REPO_ROOT / rel
        if p.is_file():
            files.append(p)
    return files


def test_runtime_tree_has_zero_showcase_or_private_coupling() -> None:
    violations: list[str] = []
    for fp in _iter_runtime_files():
        text = fp.read_text(encoding="utf-8", errors="ignore")
        rel = fp.relative_to(REPO_ROOT)
        for label, pat in FORBIDDEN_PATTERNS:
            for m in pat.finditer(text):
                line_no = text.count("\n", 0, m.start()) + 1
                violations.append(f"{rel}:{line_no} [{label}] -> {m.group(0)!r}")
    assert not violations, "OSS/Showcase separation violations detected:\n" + "\n".join(violations)


def test_default_settings_are_neutral_localhost_not_showcase() -> None:
    s = Settings(_env_file=None)
    assert s.public_domain == "localhost"
    assert s.public_base_url.startswith("http://localhost")
    assert "pzil.io" not in s.user_agent.lower()
    assert "pzil.io" not in s.contact_email.lower()
    assert s.public_showcase is False


def test_cli_does_not_expose_excluded_private_commands() -> None:
    from pzil.cli import main

    commands = set(main.commands.keys())
    forbidden = {
        "ingest-free-listings-nc",
        "ingest-nc-politics",
        "ingest-nc-fec",
        "ingest-voters-nc",
        "load-voters",
    }
    assert not (commands & forbidden), f"Private commands leaked into OSS CLI: {commands & forbidden}"
