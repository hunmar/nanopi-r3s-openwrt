#!/usr/bin/env python3
"""Generate `/etc/firmware-release`, `release-manifest.json`, and `sha256sums.txt`.

Supports:
  - `--stamp-release <path>`: write POSIX-sh-sourceable `/etc/firmware-release`
    with `FIRMWARE_REPO`, `FIRMWARE_TAG`, `OPENWRT_VERSION`, `BUILD_DATE`,
    `BUILD_SHA`, `TARGET_PROFILE`, `BOARD_NAME`, `ROOTFS_TYPE`.
  - `--manifest-out <path>`: write `release-manifest.json` matching the schema
    expected by `luci-gh-updater`.
  - `--sha256sums <path>`: write GNU `sha256sum`-compatible checksums
    (`<sha256>  <filename>`).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shlex
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")

FIRMWARE_RELEASE_KEYS = (
    "FIRMWARE_REPO",
    "FIRMWARE_TAG",
    "OPENWRT_VERSION",
    "BUILD_DATE",
    "BUILD_SHA",
    "TARGET_PROFILE",
    "BOARD_NAME",
    "ROOTFS_TYPE",
)

MANIFEST_REQUIRED_KEYS = (
    "schema_version",
    "repo",
    "tag",
    "openwrt_version",
    "build_date",
    "build_sha",
    "target",
    "subtarget",
    "profile",
    "board_name",
    "rootfs_type",
    "image_name",
    "image_url",
    "image_sha256",
    "image_size",
    "packages_count",
    "release_notes",
)


def load_build_env(env_path: Path) -> dict[str, str]:
    """Load KEY=VALUE pairs from config/build.env."""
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


def compute_sha256(path: Path) -> str:
    """Compute lowercase hexadecimal SHA256 digest of a file."""
    hasher = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def count_packages_manifest(path: Path) -> int:
    """Count non-empty, non-comment package entries in a manifest file."""
    count = 0
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        count += 1
    return count


def _escape_double_quoted(value: str) -> str:
    if "\n" in value or "\r" in value:
        raise ValueError(f"Release metadata value must be single-line: {value!r}")
    return (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("$", "\\$")
        .replace("`", "\\`")
    )


def format_firmware_release(metadata: dict[str, str]) -> str:
    """Format `/etc/firmware-release` in POSIX-sh-sourceable KEY=\"VALUE\" lines."""
    lines: list[str] = []
    for key in FIRMWARE_RELEASE_KEYS:
        val = metadata.get(key, "")
        if not isinstance(val, str) or not val.strip():
            raise ValueError(f"Missing required firmware-release field: {key}")
        lines.append(f'{key}="{_escape_double_quoted(val.strip())}"')
    return "\n".join(lines) + "\n"


def write_firmware_release(path: Path, metadata: dict[str, str]) -> None:
    """Write `/etc/firmware-release`, creating parent directories as needed."""
    content = format_firmware_release(metadata)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def parse_firmware_release(path: Path) -> dict[str, str]:
    """Parse KEY=VALUE lines from an `/etc/firmware-release` file."""
    parsed: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, raw_val = line.partition("=")
        tokens = shlex.split(raw_val)
        parsed[key.strip()] = tokens[0] if tokens else ""
    return parsed


def validate_release_manifest(manifest: dict[str, Any]) -> None:
    """Validate `release-manifest.json` against the `luci-gh-updater` contract."""
    if not isinstance(manifest, dict):
        raise ValueError("Manifest must be a JSON object")

    missing = [key for key in MANIFEST_REQUIRED_KEYS if key not in manifest]
    extra = [key for key in manifest if key not in MANIFEST_REQUIRED_KEYS]
    if missing:
        raise ValueError(f"Manifest missing required keys: {', '.join(missing)}")
    if extra:
        raise ValueError(f"Manifest contains unexpected keys: {', '.join(extra)}")

    if manifest["schema_version"] != SCHEMA_VERSION or isinstance(manifest["schema_version"], bool):
        raise ValueError(f"schema_version must be integer {SCHEMA_VERSION}")

    string_non_empty = (
        "repo",
        "tag",
        "openwrt_version",
        "build_date",
        "build_sha",
        "target",
        "subtarget",
        "profile",
        "board_name",
        "rootfs_type",
        "image_name",
        "image_url",
    )
    for key in string_non_empty:
        val = manifest[key]
        if not isinstance(val, str) or not val.strip():
            raise ValueError(f"Manifest field '{key}' must be a non-empty string")

    if not manifest["image_url"].startswith("https://"):
        raise ValueError(f"image_url must use https://, got: {manifest['image_url']!r}")

    sha = manifest["image_sha256"]
    if not isinstance(sha, str) or not SHA256_HEX_RE.fullmatch(sha):
        raise ValueError(f"image_sha256 must be 64 lowercase hex characters, got: {sha!r}")

    size = manifest["image_size"]
    if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
        raise ValueError(f"image_size must be a positive integer, got: {size!r}")

    pkg_count = manifest["packages_count"]
    if isinstance(pkg_count, bool) or not isinstance(pkg_count, int) or pkg_count < 0:
        raise ValueError(f"packages_count must be a non-negative integer, got: {pkg_count!r}")

    if not isinstance(manifest["release_notes"], str):
        raise ValueError("release_notes must be a string")


def build_release_manifest(
    *,
    image_path: Path,
    repo: str,
    tag: str,
    openwrt_version: str,
    build_date: str,
    build_sha: str,
    target: str,
    subtarget: str,
    profile: str,
    board_name: str,
    rootfs_type: str,
    packages_count: int,
    release_notes: str,
    image_url: str | None = None,
    image_sha256: str | None = None,
) -> dict[str, Any]:
    """Construct and validate a `release-manifest.json` dictionary."""
    if not image_path.is_file():
        raise FileNotFoundError(f"Firmware image not found: {image_path}")

    digest = image_sha256 if image_sha256 is not None else compute_sha256(image_path)
    image_size = image_path.stat().st_size
    image_name = image_path.name
    resolved_url = (
        image_url.strip()
        if image_url and image_url.strip()
        else f"https://github.com/{repo}/releases/download/{tag}/{image_name}"
    )

    manifest: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "repo": repo,
        "tag": tag,
        "openwrt_version": openwrt_version,
        "build_date": build_date,
        "build_sha": build_sha,
        "target": target,
        "subtarget": subtarget,
        "profile": profile,
        "board_name": board_name,
        "rootfs_type": rootfs_type,
        "image_name": image_name,
        "image_url": resolved_url,
        "image_sha256": digest,
        "image_size": image_size,
        "packages_count": packages_count,
        "release_notes": release_notes,
    }
    validate_release_manifest(manifest)
    return manifest


def write_sha256sums(path: Path, files: list[Path], precomputed: dict[Path, str] | None = None) -> dict[str, str]:
    """Write GNU `sha256sum`-format lines (`<sha256>  <filename>`) for `files`."""
    if not files:
        raise ValueError("At least one file is required to generate sha256sums.txt")

    cache = {p.resolve(): digest for p, digest in (precomputed or {}).items()}
    seen: set[Path] = set()
    lines: list[str] = []
    digests_by_name: dict[str, str] = {}

    for item in files:
        resolved = item.resolve()
        if resolved in seen:
            continue
        if not resolved.is_file():
            raise FileNotFoundError(f"File to checksum does not exist: {item}")
        seen.add(resolved)
        digest = cache.get(resolved) or compute_sha256(resolved)
        lines.append(f"{digest}  {item.name}")
        digests_by_name[item.name] = digest

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return digests_by_name


def _default_build_date() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _require_non_empty(value: str | None, flag_name: str) -> str:
    if value is None or not value.strip():
        raise ValueError(f"Missing required argument: {flag_name}")
    return value.strip()


def build_parser(defaults: dict[str, str]) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Stamp /etc/firmware-release and generate release-manifest.json + sha256sums.txt."
    )
    parser.add_argument(
        "--env-file",
        type=Path,
        default=None,
        help="Optional path to config/build.env for default values",
    )
    parser.add_argument(
        "--stamp-release",
        type=Path,
        default=None,
        help="Write /etc/firmware-release metadata file to this path",
    )
    parser.add_argument(
        "--image",
        type=Path,
        default=None,
        help="Path to the built *-ext4-sysupgrade.img.gz firmware image",
    )
    parser.add_argument(
        "--manifest-out",
        type=Path,
        default=None,
        help="Output path for release-manifest.json",
    )
    parser.add_argument(
        "--sha256sums",
        type=Path,
        default=None,
        help="Output path for sha256sums.txt",
    )
    parser.add_argument(
        "--checksum-file",
        type=Path,
        action="append",
        default=[],
        help="Additional file(s) to include in sha256sums.txt (repeatable)",
    )
    parser.add_argument(
        "--packages-manifest",
        type=Path,
        default=None,
        help="Path to packages-manifest.txt used to compute packages_count",
    )
    parser.add_argument(
        "--packages-count",
        type=int,
        default=None,
        help="Explicit installed packages count (overrides --packages-manifest counting)",
    )
    parser.add_argument(
        "--repo",
        default=defaults.get("FIRMWARE_REPO", ""),
        help="GitHub repository slug OWNER/REPO (default from config/build.env)",
    )
    parser.add_argument(
        "--tag",
        default="",
        help="Release tag (e.g. r3s-25.12.6-20261220)",
    )
    parser.add_argument(
        "--openwrt-version",
        default="",
        help="OpenWrt release version (e.g. 25.12.6)",
    )
    parser.add_argument(
        "--build-date",
        default=_default_build_date(),
        help="UTC ISO-8601 build timestamp (default: current UTC time)",
    )
    parser.add_argument(
        "--build-sha",
        default="local",
        help="Git commit SHA for the build (default: local)",
    )
    parser.add_argument(
        "--target",
        default=defaults.get("TARGET", ""),
        help="OpenWrt target (default from config/build.env)",
    )
    parser.add_argument(
        "--subtarget",
        default=defaults.get("SUBTARGET", ""),
        help="OpenWrt subtarget (default from config/build.env)",
    )
    parser.add_argument(
        "--profile",
        default=defaults.get("PROFILE", ""),
        help="OpenWrt ImageBuilder profile (default from config/build.env)",
    )
    parser.add_argument(
        "--board-name",
        default=defaults.get("BOARD_NAME", ""),
        help="OpenWrt /tmp/sysinfo/board_name value (default from config/build.env)",
    )
    parser.add_argument(
        "--rootfs-type",
        default=defaults.get("ROOTFS_TYPE", ""),
        help="Root filesystem type (default from config/build.env)",
    )
    parser.add_argument(
        "--image-url",
        default=None,
        help="Explicit HTTPS download URL for image_url (default: GitHub release download URL)",
    )
    parser.add_argument(
        "--release-notes",
        default=None,
        help="Inline release notes string",
    )
    parser.add_argument(
        "--release-notes-file",
        type=Path,
        default=None,
        help="Read release notes text from a file",
    )
    parser.add_argument(
        "--validate-manifest",
        type=Path,
        default=None,
        help="Validate an existing release-manifest.json file and exit",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    repo_root = Path(__file__).resolve().parent.parent
    # Pre-scan --env-file so build.env defaults apply before full argument parsing
    pre_parser = argparse.ArgumentParser(add_help=False)
    pre_parser.add_argument("--env-file", type=Path, default=None)
    pre_args, _ = pre_parser.parse_known_args(argv)
    env_path = pre_args.env_file if pre_args.env_file is not None else (repo_root / "config" / "build.env")
    defaults = load_build_env(env_path)

    args = build_parser(defaults).parse_args(argv)

    try:
        if args.validate_manifest is not None:
            raw = json.loads(args.validate_manifest.read_text(encoding="utf-8"))
            validate_release_manifest(raw)
            print(f"Manifest VALID: {args.validate_manifest}")
            return 0

        if args.stamp_release is None and args.manifest_out is None and args.sha256sums is None:
            raise ValueError(
                "At least one of --stamp-release, --manifest-out, --sha256sums, or --validate-manifest is required"
            )

        precomputed_hashes: dict[Path, str] = {}

        if args.stamp_release is not None:
            release_meta = {
                "FIRMWARE_REPO": _require_non_empty(args.repo, "--repo"),
                "FIRMWARE_TAG": _require_non_empty(args.tag, "--tag"),
                "OPENWRT_VERSION": _require_non_empty(args.openwrt_version, "--openwrt-version"),
                "BUILD_DATE": _require_non_empty(args.build_date, "--build-date"),
                "BUILD_SHA": _require_non_empty(args.build_sha, "--build-sha"),
                "TARGET_PROFILE": _require_non_empty(args.profile, "--profile"),
                "BOARD_NAME": _require_non_empty(args.board_name, "--board-name"),
                "ROOTFS_TYPE": _require_non_empty(args.rootfs_type, "--rootfs-type"),
            }
            write_firmware_release(args.stamp_release, release_meta)

        if args.manifest_out is not None:
            if args.image is None:
                raise ValueError("--image is required when --manifest-out is specified")
            if not args.image.is_file():
                raise FileNotFoundError(f"Firmware image does not exist: {args.image}")

            repo = _require_non_empty(args.repo, "--repo")
            tag = _require_non_empty(args.tag, "--tag")
            openwrt_version = _require_non_empty(args.openwrt_version, "--openwrt-version")
            build_date = _require_non_empty(args.build_date, "--build-date")
            build_sha = _require_non_empty(args.build_sha, "--build-sha")
            target = _require_non_empty(args.target, "--target")
            subtarget = _require_non_empty(args.subtarget, "--subtarget")
            profile = _require_non_empty(args.profile, "--profile")
            board_name = _require_non_empty(args.board_name, "--board-name")
            rootfs_type = _require_non_empty(args.rootfs_type, "--rootfs-type")

            if args.packages_count is not None:
                packages_count = args.packages_count
            elif args.packages_manifest is not None:
                if not args.packages_manifest.is_file():
                    raise FileNotFoundError(f"Packages manifest does not exist: {args.packages_manifest}")
                packages_count = count_packages_manifest(args.packages_manifest)
            else:
                packages_count = 0

            if args.release_notes_file is not None:
                if not args.release_notes_file.is_file():
                    raise FileNotFoundError(f"Release notes file does not exist: {args.release_notes_file}")
                release_notes = args.release_notes_file.read_text(encoding="utf-8").strip()
            elif args.release_notes is not None:
                release_notes = args.release_notes.strip()
            else:
                release_notes = (
                    f"OpenWrt {openwrt_version} ({target}/{subtarget}, {profile}, {rootfs_type}) "
                    f"built on {build_date}."
                )

            image_sha256 = compute_sha256(args.image)
            precomputed_hashes[args.image.resolve()] = image_sha256

            manifest = build_release_manifest(
                image_path=args.image,
                repo=repo,
                tag=tag,
                openwrt_version=openwrt_version,
                build_date=build_date,
                build_sha=build_sha,
                target=target,
                subtarget=subtarget,
                profile=profile,
                board_name=board_name,
                rootfs_type=rootfs_type,
                packages_count=packages_count,
                release_notes=release_notes,
                image_url=args.image_url,
                image_sha256=image_sha256,
            )
            args.manifest_out.parent.mkdir(parents=True, exist_ok=True)
            args.manifest_out.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

        if args.sha256sums is not None:
            checksum_targets: list[Path] = []
            if args.image is not None:
                checksum_targets.append(args.image)
            checksum_targets.extend(args.checksum_file)
            if not checksum_targets:
                raise ValueError("--image or --checksum-file is required when --sha256sums is specified")
            write_sha256sums(args.sha256sums, checksum_targets, precomputed=precomputed_hashes)

        return 0
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
