#!/usr/bin/env python3
"""Zero-secret repository scanner for hunmar/nanopi-r3s-openwrt.

Scans repository text files (skipping .git, .worktrees, caches, and binary files)
for:
  - Private keys (PEM private key headers, WireGuard PrivateKey/PresharedKey)
  - Tokens and hardcoded passwords (GitHub/Tailscale/AWS/Slack tokens, UCI or
    key=value secret assignments)
  - Private VPN/proxy subscription URLs (vless/vmess/trojan/ss/hysteria/tuic,
    inline URL credentials, credential query parameters)
  - Hard-coded non-RFC1918 / non-documentation public WAN IPv4 addresses in
    operational files

Exits 0 when clean and 1 with actionable diagnostics when findings exist.
"""

from __future__ import annotations

import argparse
import ipaddress
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

SKIP_DIRS = frozenset(
    {
        ".git",
        ".worktrees",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        "dist",
        "build",
        "node_modules",
        ".venv",
    }
)

OPERATIONAL_TOP_DIRS = frozenset({"files", "config", "scripts", ".github"})
NON_OPERATIONAL_TOP_DIRS = frozenset({"docs", "openspec", "tests"})

ALLOWED_IPV4_NETWORKS = (
    ipaddress.IPv4Network("0.0.0.0/8"),
    ipaddress.IPv4Network("10.0.0.0/8"),
    ipaddress.IPv4Network("100.64.0.0/10"),
    ipaddress.IPv4Network("127.0.0.0/8"),
    ipaddress.IPv4Network("169.254.0.0/16"),
    ipaddress.IPv4Network("172.16.0.0/12"),
    ipaddress.IPv4Network("192.0.0.0/24"),
    ipaddress.IPv4Network("192.0.2.0/24"),
    ipaddress.IPv4Network("192.168.0.0/16"),
    ipaddress.IPv4Network("198.18.0.0/15"),
    ipaddress.IPv4Network("198.51.100.0/24"),
    ipaddress.IPv4Network("203.0.113.0/24"),
    ipaddress.IPv4Network("224.0.0.0/4"),
    ipaddress.IPv4Network("240.0.0.0/4"),
)

# Regexes assembled carefully so this scanner passes its own zero-secret scan
# without any self-exemption.
PEM_PRIVATE_KEY_RE = re.compile(r"-----BEGIN\s+[A-Z0-9 ]*PRIVATE\s+KEY-----")
WIREGUARD_KEY_RE = re.compile(
    r"^\s*(?:PrivateKey|PresharedKey)\s*=\s*[A-Za-z0-9+/]{40,}={0,2}\s*$",
    re.IGNORECASE,
)

HIGH_CONFIDENCE_TOKEN_RES = (
    ("GitHub token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b")),
    ("Tailscale auth/API key", re.compile(r"\btskey-(?:auth|api|client)-[A-Za-z0-9_-]{10,}\b")),
    ("AWS access key ID", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("Slack token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
)

GENERIC_SECRET_ASSIGN_RE = re.compile(
    r"(?:^|[\s,{])['\"]?(?:[A-Za-z0-9_]*_)?(password|passwd|secret|api_key|apikey|"
    r"api_token|auth_key|authkey|auth_token|access_token|bearer_token|private_key)['\"]?\s*[:=]\s*"
    r"(['\"]?)([^\s'\",;#}{]+)\2",
    re.IGNORECASE,
)

UCI_SECRET_RE = re.compile(
    r"^\s*option\s+(password|passwd|secret|token|auth_key|authkey|private_key|api_key)\s+"
    r"(['\"]?)([^\s'\"]*)\2",
    re.IGNORECASE,
)

VPN_SCHEME_RE = re.compile(
    r"\b(?:vless|vmess|trojan|ssr|hysteria2?|tuic)://[^\s'\"<>]{8,}",
    re.IGNORECASE,
)
SS_SCHEME_RE = re.compile(
    r"(?<![A-Za-z0-9_-])ss://[A-Za-z0-9+/=_-]{12,}",
    re.IGNORECASE,
)
URL_INLINE_CREDS_RE = re.compile(
    r"https?://[^/\s:@'\"<>]+:[^/\s@'\"<>]+@[^\s'\"<>]+",
    re.IGNORECASE,
)
SUBSCRIPTION_QUERY_RE = re.compile(
    r"https?://[^\s'\"<>]+[?&](?:token|sub|subscribe|subscription|key|secret|auth|password|uuid)=[^\s&'\"<>]{6,}",
    re.IGNORECASE,
)

IPV4_CANDIDATE_RE = re.compile(r"(?<![0-9.])([0-9]{1,3}(?:\.[0-9]{1,3}){3})(?![0-9.])")

PLACEHOLDER_PREFIXES = (
    "YOUR_",
    "CHANGE_",
    "REPLACE_",
    "PLACEHOLDER",
    "REDACTED",
    "EXAMPLE_",
)
IGNORED_LITERAL_VALUES = frozenset({"true", "false", "null", "none", "empty"})


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    rule: str
    detail: str


def is_operational_file(rel_path: Path) -> bool:
    """Return True if hard-coded public WAN IPv4 addresses are forbidden in this file."""
    parts = rel_path.parts
    if not parts:
        return False
    top = parts[0]
    if top in OPERATIONAL_TOP_DIRS:
        return True
    if top in NON_OPERATIONAL_TOP_DIRS:
        return False
    if rel_path.suffix.lower() == ".md":
        return False
    return True


def is_allowed_ipv4(ip_text: str) -> bool:
    """Return True if ip_text is RFC1918, loopback, CGNAT, documentation, or special-use."""
    try:
        addr = ipaddress.IPv4Address(ip_text)
    except ValueError:
        return True
    return any(addr in net for net in ALLOWED_IPV4_NETWORKS)


def _is_non_secret_value(value: str) -> bool:
    if len(value) < 6:
        return True
    stripped = value.strip()
    if stripped.lower() in IGNORED_LITERAL_VALUES:
        return True
    if stripped.startswith(("$", "<", "{", "[")):
        return True
    if stripped.startswith("http://") or stripped.startswith("https://"):
        return True
    if any(ch in stripped for ch in ("(", ")", "[", "]", "\\")):
        return True
    if any(prefix in stripped for prefix in ("secrets.", "os.environ", "env.", "args.", "self.")):
        return True
    upper = stripped.upper()
    if any(upper.startswith(prefix) for prefix in PLACEHOLDER_PREFIXES):
        return True
    return False


def _is_binary_bytes(sample: bytes) -> bool:
    return b"\x00" in sample


def scan_file(file_path: Path, rel_path: Path) -> list[Finding]:
    """Scan a single text file and return any zero-secret violations."""
    try:
        raw_bytes = file_path.read_bytes()
    except OSError:
        return []

    if _is_binary_bytes(raw_bytes[:8192]):
        return []

    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        text = raw_bytes.decode("latin-1")

    rel_str = rel_path.as_posix()
    operational = is_operational_file(rel_path)
    findings: list[Finding] = []

    for line_no, line in enumerate(text.splitlines(), start=1):
        # 1. Private keys
        if PEM_PRIVATE_KEY_RE.search(line):
            findings.append(Finding(rel_str, line_no, "private_key", "PEM private key header detected"))
        elif WIREGUARD_KEY_RE.search(line):
            findings.append(Finding(rel_str, line_no, "private_key", "WireGuard private/preshared key detected"))

        # 2. High-confidence tokens
        token_matched = False
        for label, pattern in HIGH_CONFIDENCE_TOKEN_RES:
            if pattern.search(line):
                findings.append(Finding(rel_str, line_no, "token_or_password", f"{label} detected"))
                token_matched = True

        # 3. Hardcoded password/secret assignments (UCI and generic key=value)
        if not token_matched:
            uci_match = UCI_SECRET_RE.search(line)
            if uci_match and not _is_non_secret_value(uci_match.group(3)):
                findings.append(
                    Finding(
                        rel_str,
                        line_no,
                        "token_or_password",
                        f"Hardcoded UCI secret in 'option {uci_match.group(1)}'",
                    )
                )
            else:
                for match in GENERIC_SECRET_ASSIGN_RE.finditer(line):
                    key_name = match.group(1)
                    val = match.group(3)
                    if not _is_non_secret_value(val):
                        findings.append(
                            Finding(
                                rel_str,
                                line_no,
                                "token_or_password",
                                f"Hardcoded secret assignment for '{key_name}'",
                            )
                        )
                        break

        # 4. Private subscription / proxy URLs
        if VPN_SCHEME_RE.search(line) or SS_SCHEME_RE.search(line):
            findings.append(Finding(rel_str, line_no, "subscription_url", "VPN/proxy URI detected"))
        elif URL_INLINE_CREDS_RE.search(line):
            findings.append(Finding(rel_str, line_no, "subscription_url", "URL with inline credentials detected"))
        elif SUBSCRIPTION_QUERY_RE.search(line):
            findings.append(
                Finding(rel_str, line_no, "subscription_url", "URL with secret/subscription query parameter detected")
            )

        # 5. Public WAN IPv4 addresses in operational files
        if operational:
            for ip_match in IPV4_CANDIDATE_RE.finditer(line):
                ip_str = ip_match.group(1)
                if not is_allowed_ipv4(ip_str):
                    findings.append(
                        Finding(
                            rel_str,
                            line_no,
                            "public_wan_ip",
                            f"Hard-coded public IPv4 address '{ip_str}' in operational file",
                        )
                    )

    return findings


def scan_repository(root: Path) -> list[Finding]:
    """Walk `root` (skipping .git, .worktrees, caches) and return all findings."""
    root = root.resolve()
    findings: list[Finding] = []

    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        current_dir = Path(dirpath)
        for filename in sorted(filenames):
            full_path = current_dir / filename
            if full_path.is_symlink():
                continue
            rel_path = full_path.relative_to(root)
            findings.extend(scan_file(full_path, rel_path))

    return findings


def main(argv: list[str] | None = None) -> int:
    default_root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(description="Scan repository for secrets, tokens, private URLs, and WAN IPs.")
    parser.add_argument(
        "root",
        nargs="?",
        type=Path,
        default=default_root,
        help="Directory to scan (default: repository root)",
    )
    args = parser.parse_args(argv)

    if not args.root.is_dir():
        print(f"error: scan root does not exist or is not a directory: {args.root}", file=sys.stderr)
        return 2

    findings = scan_repository(args.root)
    if findings:
        print(f"Secret scan FAILED: {len(findings)} finding(s) detected:", file=sys.stderr)
        for finding in findings:
            print(f"  {finding.path}:{finding.line}: [{finding.rule}] {finding.detail}", file=sys.stderr)
        return 1

    print(f"Secret scan PASSED: 0 findings under {args.root.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
