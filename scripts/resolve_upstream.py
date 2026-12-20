#!/usr/bin/env python3
"""Resolve the latest stable OpenWrt release within a pinned major.minor series.

Queries OpenWrt's `.versions.json` (or a local JSON fixture), selects the latest
stable release matching `^<OPENWRT_SERIES>.[0-9]+$`, optionally verifies that the
target ImageBuilder archive exists upstream, and reports whether a newer stable
major OpenWrt series is available without jumping out of the pinned series.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

DEFAULT_VERSIONS_URL = "https://downloads.openwrt.org/.versions.json"
DEFAULT_RELEASES_BASE_URL = "https://downloads.openwrt.org/releases"
DEFAULT_TIMEOUT_SECONDS = 20
USER_AGENT = "nanopi-r3s-openwrt-resolver/1.0"

SERIES_RE = re.compile(r"^([0-9]+)\.([0-9]+)$")
STABLE_VERSION_RE = re.compile(r"^([0-9]+)\.([0-9]+)\.([0-9]+)$")


def load_build_env(env_path: Path) -> dict[str, str]:
    """Load simple KEY=VALUE pairs from config/build.env."""
    values: dict[str, str] = {}
    if not env_path.is_file():
        return values
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def fetch_versions_json(url: str, timeout: int = DEFAULT_TIMEOUT_SECONDS) -> Any:
    """Fetch and decode OpenWrt `.versions.json` over HTTPS."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status < 200 or resp.status >= 300:
                raise RuntimeError(f"Unexpected HTTP {resp.status} fetching {url}")
            body = resp.read().decode("utf-8")
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Failed to fetch versions metadata from {url}: {exc}") from exc

    try:
        return json.loads(body)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON from {url}: {exc}") from exc


def verify_archive_url(url: str, timeout: int = DEFAULT_TIMEOUT_SECONDS) -> None:
    """Verify the ImageBuilder archive URL exists using HTTP HEAD (fallback GET range)."""
    head_req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(head_req, timeout=timeout) as resp:
            if resp.status in (200, 206):
                return
            raise RuntimeError(f"ImageBuilder archive returned HTTP {resp.status}: {url}")
    except urllib.error.HTTPError as exc:
        if exc.code != 405:
            raise RuntimeError(f"ImageBuilder archive check failed (HTTP {exc.code}): {url}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"ImageBuilder archive check failed for {url}: {exc}") from exc

    range_req = urllib.request.Request(
        url,
        method="GET",
        headers={"User-Agent": USER_AGENT, "Range": "bytes=0-0"},
    )
    try:
        with urllib.request.urlopen(range_req, timeout=timeout) as resp:
            if resp.status in (200, 206):
                return
            raise RuntimeError(f"ImageBuilder archive returned HTTP {resp.status}: {url}")
    except (urllib.error.HTTPError, urllib.error.URLError) as exc:
        raise RuntimeError(f"ImageBuilder archive check failed for {url}: {exc}") from exc


def _parse_series(series: str) -> tuple[int, int]:
    match = SERIES_RE.fullmatch(series.strip())
    if not match:
        raise ValueError(f"Invalid OpenWrt series format {series!r}; expected '<major>.<minor>' (e.g. '25.12')")
    return int(match.group(1)), int(match.group(2))


def _collect_candidate_versions(versions_data: Any) -> list[str]:
    if not isinstance(versions_data, dict):
        raise ValueError("Versions payload must be a JSON object")

    versions_list = versions_data.get("versions_list")
    if not isinstance(versions_list, list):
        raise ValueError("Versions payload must contain a 'versions_list' array")

    candidates: list[str] = []
    for entry in versions_list:
        if isinstance(entry, str):
            candidates.append(entry.strip())

    for key in ("stable_version", "oldstable_version"):
        val = versions_data.get(key)
        if isinstance(val, str) and val.strip():
            candidates.append(val.strip())

    return candidates


def resolve_release(
    versions_data: Any,
    series: str = "25.12",
    target: str = "rockchip",
    subtarget: str = "armv8",
    verify_network: bool = True,
    verifier: Callable[[str], None] | None = None,
    releases_base_url: str = DEFAULT_RELEASES_BASE_URL,
) -> dict[str, Any]:
    """Resolve latest minor release within `series` and detect any newer stable major series."""
    pinned_major, pinned_minor = _parse_series(series)
    candidates = _collect_candidate_versions(versions_data)

    pinned_pattern = re.compile(rf"^{re.escape(series)}\.([0-9]+)$")
    pinned_matches: list[tuple[int, str]] = []
    newer_major_matches: list[tuple[tuple[int, int, int], str]] = []

    for ver in candidates:
        pinned_match = pinned_pattern.fullmatch(ver)
        if pinned_match:
            pinned_matches.append((int(pinned_match.group(1)), ver))

        stable_match = STABLE_VERSION_RE.fullmatch(ver)
        if stable_match:
            maj, minor, patch = (
                int(stable_match.group(1)),
                int(stable_match.group(2)),
                int(stable_match.group(3)),
            )
            if (maj, minor) > (pinned_major, pinned_minor):
                newer_major_matches.append(((maj, minor, patch), ver))

    if not pinned_matches:
        raise ValueError(f"No stable OpenWrt release matching ^{re.escape(series)}.[0-9]+$ found in versions metadata")

    pinned_matches.sort(key=lambda item: item[0])
    selected_version = pinned_matches[-1][1]

    newer_major_version: str | None = None
    if newer_major_matches:
        newer_major_matches.sort(key=lambda item: item[0])
        newer_major_version = newer_major_matches[-1][1]

    base_url = f"{releases_base_url.rstrip('/')}/{selected_version}/targets/{target}/{subtarget}"
    imagebuilder_filename = (
        f"openwrt-imagebuilder-{selected_version}-{target}-{subtarget}.Linux-x86_64.tar.zst"
    )
    imagebuilder_url = f"{base_url}/{imagebuilder_filename}"
    sha256sums_url = f"{base_url}/sha256sums"

    verified = False
    if verify_network:
        verify_fn = verifier if verifier is not None else verify_archive_url
        verify_fn(imagebuilder_url)
        verified = True

    return {
        "openwrt_series": series,
        "openwrt_version": selected_version,
        "target": target,
        "subtarget": subtarget,
        "imagebuilder_filename": imagebuilder_filename,
        "imagebuilder_url": imagebuilder_url,
        "sha256sums_url": sha256sums_url,
        "verified": verified,
        "major_update_available": newer_major_version is not None,
        "newer_major_version": newer_major_version,
    }


def _format_github_output_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    text = str(value)
    if "\n" in text or "\r" in text:
        raise ValueError(f"GitHub output value must be single-line: {text!r}")
    return text


def write_github_output(path: Path, result: dict[str, Any]) -> None:
    """Append resolved fields to a GitHub Actions GITHUB_OUTPUT file."""
    lines = [f"{key}={_format_github_output_value(value)}\n" for key, value in result.items()]
    with path.open("a", encoding="utf-8") as fh:
        fh.writelines(lines)


def build_parser(defaults: dict[str, str]) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Resolve latest OpenWrt minor version within the pinned series."
    )
    parser.add_argument(
        "--series",
        default=defaults.get("OPENWRT_SERIES", "25.12"),
        help="Pinned OpenWrt major.minor series (default: %(default)s)",
    )
    parser.add_argument(
        "--target",
        default=defaults.get("TARGET", "rockchip"),
        help="OpenWrt target (default: %(default)s)",
    )
    parser.add_argument(
        "--subtarget",
        default=defaults.get("SUBTARGET", "armv8"),
        help="OpenWrt subtarget (default: %(default)s)",
    )
    parser.add_argument(
        "--versions-url",
        default=DEFAULT_VERSIONS_URL,
        help="URL to OpenWrt .versions.json (default: %(default)s)",
    )
    parser.add_argument(
        "--versions-file",
        type=Path,
        default=None,
        help="Read versions JSON from a local file instead of fetching over HTTPS",
    )
    parser.add_argument(
        "--no-network-verify",
        action="store_true",
        help="Skip HTTP verification of the ImageBuilder archive URL",
    )
    parser.add_argument(
        "--github-output",
        type=Path,
        default=None,
        help="Optional path to append GitHub Actions key=value outputs",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=DEFAULT_TIMEOUT_SECONDS,
        help="HTTP timeout in seconds (default: %(default)s)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    repo_root = Path(__file__).resolve().parent.parent
    defaults = load_build_env(repo_root / "config" / "build.env")
    args = build_parser(defaults).parse_args(argv)

    try:
        if args.versions_file is not None:
            raw = args.versions_file.read_text(encoding="utf-8")
            try:
                versions_data = json.loads(raw)
            except json.JSONDecodeError as exc:
                raise ValueError(f"Invalid JSON in {args.versions_file}: {exc}") from exc
        else:
            versions_data = fetch_versions_json(args.versions_url, timeout=args.timeout)

        verifier = None
        if not args.no_network_verify:
            verifier = lambda url: verify_archive_url(url, timeout=args.timeout)

        result = resolve_release(
            versions_data=versions_data,
            series=args.series,
            target=args.target,
            subtarget=args.subtarget,
            verify_network=not args.no_network_verify,
            verifier=verifier,
        )

        if args.github_output is not None:
            write_github_output(args.github_output, result)

        print(json.dumps(result, indent=2))
        return 0
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
