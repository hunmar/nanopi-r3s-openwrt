from __future__ import annotations

import functools
import hashlib
import http.server
import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
GENERATE_MANIFEST = REPO_ROOT / "scripts" / "generate_manifest.py"
BUILD_IMAGE = REPO_ROOT / "scripts" / "build_image.sh"


def _load_script_module(module_name: str, rel_path: str) -> Any:
    script_path = REPO_ROOT / rel_path
    assert script_path.is_file(), f"{rel_path} must exist"
    spec = importlib.util.spec_from_file_location(module_name, script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def _run_bash_lib(snippet: str, env_overrides: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["BUILD_IMAGE_LIB_ONLY"] = "1"
    if env_overrides:
        env.update(env_overrides)
    cmd = f'set -euo pipefail\nsource "{BUILD_IMAGE}"\n{snippet}\n'
    return subprocess.run(
        ["bash", "-c", cmd],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


# --- Slice 1: scripts/generate_manifest.py ---


def test_generate_manifest_stamp_release_writes_all_required_keys_and_is_sh_sourceable(
    tmp_path: Path,
) -> None:
    release_file = tmp_path / "staged" / "etc" / "firmware-release"

    proc = subprocess.run(
        [
            sys.executable,
            str(GENERATE_MANIFEST),
            "--stamp-release",
            str(release_file),
            "--repo",
            "hunmar/nanopi-r3s-openwrt",
            "--tag",
            "r3s-25.12.6-20261220",
            "--openwrt-version",
            "25.12.6",
            "--build-date",
            "2026-12-20T03:00:00Z",
            "--build-sha",
            "abc123def456",
            "--profile",
            "friendlyarm_nanopi-r3s",
            "--board-name",
            "friendlyarm,nanopi-r3s",
            "--rootfs-type",
            "ext4",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"stderr: {proc.stderr}"
    assert release_file.is_file()

    sh_proc = subprocess.run(
        [
            "sh",
            "-ec",
            (
                f'. "{release_file}" && printf "%s|%s|%s|%s|%s|%s|%s|%s" '
                '"$FIRMWARE_REPO" "$FIRMWARE_TAG" "$OPENWRT_VERSION" '
                '"$BUILD_DATE" "$BUILD_SHA" "$TARGET_PROFILE" "$BOARD_NAME" "$ROOTFS_TYPE"'
            ),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert sh_proc.returncode == 0, f"POSIX sh sourcing failed: {sh_proc.stderr}"
    assert sh_proc.stdout == (
        "hunmar/nanopi-r3s-openwrt|r3s-25.12.6-20261220|25.12.6|"
        "2026-12-20T03:00:00Z|abc123def456|friendlyarm_nanopi-r3s|"
        "friendlyarm,nanopi-r3s|ext4"
    )


def test_generate_manifest_emits_exact_schema_sha256_size_and_sha256sums(
    tmp_path: Path,
) -> None:
    image_path = (
        tmp_path
        / "openwrt-25.12.6-r3s-25.12.6-20261220-rockchip-armv8-friendlyarm_nanopi-r3s-ext4-sysupgrade.img.gz"
    )
    image_bytes = b"\x1f\x8b\x08\x00nanopi-r3s-test-image-payload" * 128
    image_path.write_bytes(image_bytes)
    expected_sha256 = hashlib.sha256(image_bytes).hexdigest()
    expected_size = len(image_bytes)

    pkg_manifest = tmp_path / "packages-manifest.txt"
    pkg_manifest.write_text(
        "\n".join(
            [
                "# installed packages",
                "base-files - 1660~abc",
                "dnsmasq-full - 2.91-r1",
                "luci - 25.300-r1",
                "",
                "nikki - 2026.12.12-r1",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    manifest_out = tmp_path / "release-manifest.json"
    sha256sums_out = tmp_path / "sha256sums.txt"
    release_file = tmp_path / "etc" / "firmware-release"

    proc = subprocess.run(
        [
            sys.executable,
            str(GENERATE_MANIFEST),
            "--image",
            str(image_path),
            "--manifest-out",
            str(manifest_out),
            "--sha256sums",
            str(sha256sums_out),
            "--stamp-release",
            str(release_file),
            "--packages-manifest",
            str(pkg_manifest),
            "--tag",
            "r3s-25.12.6-20261220",
            "--openwrt-version",
            "25.12.6",
            "--build-date",
            "2026-12-20T03:00:00Z",
            "--build-sha",
            "deadbeef1234",
            "--release-notes",
            "Automated OpenWrt 25.12.6 build for NanoPi R3S.",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"stderr: {proc.stderr}"

    manifest = json.loads(manifest_out.read_text(encoding="utf-8"))
    expected_keys = {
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
    }
    assert set(manifest.keys()) == expected_keys
    assert manifest["schema_version"] == 1
    assert manifest["repo"] == "hunmar/nanopi-r3s-openwrt"
    assert manifest["tag"] == "r3s-25.12.6-20261220"
    assert manifest["openwrt_version"] == "25.12.6"
    assert manifest["build_date"] == "2026-12-20T03:00:00Z"
    assert manifest["build_sha"] == "deadbeef1234"
    assert manifest["target"] == "rockchip"
    assert manifest["subtarget"] == "armv8"
    assert manifest["profile"] == "friendlyarm_nanopi-r3s"
    assert manifest["board_name"] == "friendlyarm,nanopi-r3s"
    assert manifest["rootfs_type"] == "ext4"
    assert manifest["image_name"] == image_path.name
    assert manifest["image_url"] == (
        f"https://github.com/hunmar/nanopi-r3s-openwrt/releases/download/"
        f"r3s-25.12.6-20261220/{image_path.name}"
    )
    assert manifest["image_sha256"] == expected_sha256
    assert manifest["image_size"] == expected_size
    assert manifest["packages_count"] == 4
    assert manifest["release_notes"] == "Automated OpenWrt 25.12.6 build for NanoPi R3S."

    # Verify --validate-manifest accepts the generated file
    val_proc = subprocess.run(
        [sys.executable, str(GENERATE_MANIFEST), "--validate-manifest", str(manifest_out)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert val_proc.returncode == 0, f"stderr: {val_proc.stderr}"

    # Verify sha256sums.txt matches GNU sha256sum format and verifies cleanly
    sums_text = sha256sums_out.read_text(encoding="utf-8")
    assert sums_text.splitlines()[0] == f"{expected_sha256}  {image_path.name}"
    verify_proc = subprocess.run(
        ["sha256sum", "-c", str(sha256sums_out)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert verify_proc.returncode == 0, f"sha256sum -c failed: {verify_proc.stderr}"

    # Verify /etc/firmware-release values match release-manifest.json
    mod = _load_script_module("generate_manifest", "scripts/generate_manifest.py")
    stamped = mod.parse_firmware_release(release_file)
    assert stamped["FIRMWARE_REPO"] == manifest["repo"]
    assert stamped["FIRMWARE_TAG"] == manifest["tag"]
    assert stamped["OPENWRT_VERSION"] == manifest["openwrt_version"]
    assert stamped["BUILD_DATE"] == manifest["build_date"]
    assert stamped["BUILD_SHA"] == manifest["build_sha"]
    assert stamped["TARGET_PROFILE"] == manifest["profile"]
    assert stamped["BOARD_NAME"] == manifest["board_name"]
    assert stamped["ROOTFS_TYPE"] == manifest["rootfs_type"]


def test_generate_manifest_supports_release_notes_file_and_extra_checksum_files(
    tmp_path: Path,
) -> None:
    image_path = tmp_path / "firmware-ext4-sysupgrade.img.gz"
    image_path.write_bytes(b"firmware-bytes")
    pkg_manifest = tmp_path / "packages-manifest.txt"
    pkg_manifest.write_text("base-files - 1\nnikki - 2\n", encoding="utf-8")
    notes_file = tmp_path / "notes.md"
    notes_file.write_text("## Release Notes\n- Updated to 25.12.6\n", encoding="utf-8")

    manifest_out = tmp_path / "release-manifest.json"
    sha256sums_out = tmp_path / "sha256sums.txt"

    proc = subprocess.run(
        [
            sys.executable,
            str(GENERATE_MANIFEST),
            "--image",
            str(image_path),
            "--manifest-out",
            str(manifest_out),
            "--sha256sums",
            str(sha256sums_out),
            "--checksum-file",
            str(pkg_manifest),
            "--packages-manifest",
            str(pkg_manifest),
            "--release-notes-file",
            str(notes_file),
            "--tag",
            "r3s-25.12.6-20261220",
            "--openwrt-version",
            "25.12.6",
            "--build-date",
            "2026-12-20T03:00:00Z",
            "--build-sha",
            "112233445566",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"stderr: {proc.stderr}"

    manifest = json.loads(manifest_out.read_text(encoding="utf-8"))
    assert manifest["release_notes"] == "## Release Notes\n- Updated to 25.12.6"
    assert manifest["packages_count"] == 2

    lines = sha256sums_out.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert lines[0].endswith(f"  {image_path.name}")
    assert lines[1].endswith(f"  {pkg_manifest.name}")

    verify_proc = subprocess.run(
        ["sha256sum", "-c", str(sha256sums_out)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert verify_proc.returncode == 0, f"sha256sum -c failed: {verify_proc.stderr}"


def test_generate_manifest_fails_when_required_inputs_are_missing_or_invalid(
    tmp_path: Path,
) -> None:
    # 1. Missing --image when --manifest-out is requested
    proc_no_img = subprocess.run(
        [
            sys.executable,
            str(GENERATE_MANIFEST),
            "--manifest-out",
            str(tmp_path / "release-manifest.json"),
            "--tag",
            "r3s-25.12.6-20261220",
            "--openwrt-version",
            "25.12.6",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_no_img.returncode != 0
    assert "error:" in proc_no_img.stderr
    assert "--image" in proc_no_img.stderr

    # 2. Nonexistent --image file
    proc_missing_img = subprocess.run(
        [
            sys.executable,
            str(GENERATE_MANIFEST),
            "--image",
            str(tmp_path / "does-not-exist.img.gz"),
            "--manifest-out",
            str(tmp_path / "release-manifest.json"),
            "--tag",
            "r3s-25.12.6-20261220",
            "--openwrt-version",
            "25.12.6",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_missing_img.returncode != 0
    assert "error:" in proc_missing_img.stderr

    # 3. Non-HTTPS image_url rejected
    img = tmp_path / "fw.img.gz"
    img.write_bytes(b"abc")
    proc_http_url = subprocess.run(
        [
            sys.executable,
            str(GENERATE_MANIFEST),
            "--image",
            str(img),
            "--manifest-out",
            str(tmp_path / "release-manifest.json"),
            "--tag",
            "r3s-25.12.6-20261220",
            "--openwrt-version",
            "25.12.6",
            "--image-url",
            "http://insecure.example/fw.img.gz",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_http_url.returncode != 0
    assert "https://" in proc_http_url.stderr

    # 4. No output target specified
    proc_no_action = subprocess.run(
        [
            sys.executable,
            str(GENERATE_MANIFEST),
            "--tag",
            "r3s-25.12.6-20261220",
            "--openwrt-version",
            "25.12.6",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_no_action.returncode != 0
    assert "error:" in proc_no_action.stderr


# --- Slice 2: scripts/build_image.sh ---


def test_build_image_script_syntax_permissions_and_strict_mode() -> None:
    assert BUILD_IMAGE.is_file(), "scripts/build_image.sh must exist"
    assert os.access(BUILD_IMAGE, os.X_OK), "scripts/build_image.sh must be executable"

    text = BUILD_IMAGE.read_text(encoding="utf-8")
    assert text.startswith("#!/usr/bin/env bash\n")
    assert "set -euo pipefail" in text
    assert "/etc/init.d/nikki" not in text, "Must not patch /etc/init.d/nikki"

    proc = subprocess.run(
        ["bash", "-n", str(BUILD_IMAGE)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"bash -n failed: {proc.stderr}"


def test_build_image_parse_packages_file_strips_comments_and_blanks(tmp_path: Path) -> None:
    proc = _run_bash_lib(f'parse_packages_file "{REPO_ROOT / "config" / "packages.txt"}"')
    assert proc.returncode == 0, f"stderr: {proc.stderr}"
    pkgs = proc.stdout.strip().split()
    assert "-dnsmasq" in pkgs
    assert "dnsmasq-full" in pkgs
    assert "nikki" in pkgs
    assert "luci-app-nikki" in pkgs
    assert "luci-theme-argon" in pkgs
    assert "tailscale" in pkgs
    assert all(not p.startswith("#") for p in pkgs)

    custom = tmp_path / "packages.txt"
    custom.write_text(
        "\n  # comment line\n\n  -dnsmasq  \n  dnsmasq-full  # trailing comment\n  curl\n",
        encoding="utf-8",
    )
    proc_custom = _run_bash_lib(f'parse_packages_file "{custom}"')
    assert proc_custom.returncode == 0, f"stderr: {proc_custom.stderr}"
    assert proc_custom.stdout.strip() == "-dnsmasq dnsmasq-full curl"


def test_build_image_set_rootfs_partsize_updates_and_appends_config(tmp_path: Path) -> None:
    # Case 1: existing numeric value
    cfg1 = tmp_path / "config1"
    cfg1.write_text("CONFIG_FOO=y\nCONFIG_TARGET_ROOTFS_PARTSIZE=104\nCONFIG_BAR=y\n", encoding="utf-8")
    proc1 = _run_bash_lib(f'set_rootfs_partsize "{cfg1}" 1024')
    assert proc1.returncode == 0, f"stderr: {proc1.stderr}"
    lines1 = cfg1.read_text(encoding="utf-8").splitlines()
    assert lines1.count("CONFIG_TARGET_ROOTFS_PARTSIZE=1024") == 1
    assert "CONFIG_TARGET_ROOTFS_PARTSIZE=104" not in lines1

    # Case 2: commented "is not set" line
    cfg2 = tmp_path / "config2"
    cfg2.write_text("# CONFIG_TARGET_ROOTFS_PARTSIZE is not set\n", encoding="utf-8")
    proc2 = _run_bash_lib(f'set_rootfs_partsize "{cfg2}" 1024')
    assert proc2.returncode == 0, f"stderr: {proc2.stderr}"
    lines2 = cfg2.read_text(encoding="utf-8").splitlines()
    assert lines2 == ["CONFIG_TARGET_ROOTFS_PARTSIZE=1024"]

    # Case 3: missing from .config -> appended
    cfg3 = tmp_path / "config3"
    cfg3.write_text("CONFIG_FOO=y\n", encoding="utf-8")
    proc3 = _run_bash_lib(f'set_rootfs_partsize "{cfg3}" 1024')
    assert proc3.returncode == 0, f"stderr: {proc3.stderr}"
    lines3 = cfg3.read_text(encoding="utf-8").splitlines()
    assert lines3 == ["CONFIG_FOO=y", "CONFIG_TARGET_ROOTFS_PARTSIZE=1024"]


def test_build_image_verify_archive_sha256_valid_mismatch_and_missing(tmp_path: Path) -> None:
    archive = tmp_path / "openwrt-imagebuilder-25.12.6-rockchip-armv8.Linux-x86_64.tar.zst"
    archive.write_bytes(b"mock-archive-content")
    digest = hashlib.sha256(b"mock-archive-content").hexdigest()

    # OpenWrt upstream uses binary mode asterisk `<sha256> *<filename>`
    sums = tmp_path / "sha256sums"
    sums.write_text(f"{digest} *{archive.name}\n", encoding="utf-8")
    proc_ok = _run_bash_lib(f'verify_archive_sha256 "{archive}" "{sums}"')
    assert proc_ok.returncode == 0, f"stderr: {proc_ok.stderr}"

    # Two-space format also works
    sums.write_text(f"{digest}  {archive.name}\n", encoding="utf-8")
    proc_ok2 = _run_bash_lib(f'verify_archive_sha256 "{archive}" "{sums}"')
    assert proc_ok2.returncode == 0, f"stderr: {proc_ok2.stderr}"

    # Wrong digest must fail
    bad_sums = tmp_path / "sha256sums.bad"
    bad_sums.write_text(f"{'0' * 64} *{archive.name}\n", encoding="utf-8")
    proc_bad = _run_bash_lib(f'verify_archive_sha256 "{archive}" "{bad_sums}"')
    assert proc_bad.returncode != 0

    # Missing archive entry must fail
    missing_sums = tmp_path / "sha256sums.missing"
    missing_sums.write_text(f"{digest} *some-other-file.tar.zst\n", encoding="utf-8")
    proc_missing = _run_bash_lib(f'verify_archive_sha256 "{archive}" "{missing_sums}"')
    assert proc_missing.returncode != 0


def test_build_image_validate_feeds_and_pem_key_guards(tmp_path: Path) -> None:
    # Real repo feeds.json must pass
    proc_ok = _run_bash_lib(f'validate_feeds_json "{REPO_ROOT / "config" / "feeds.json"}"')
    assert proc_ok.returncode == 0, f"stderr: {proc_ok.stderr}"

    # ImmortalWrt feed must be rejected
    bad_feeds = tmp_path / "feeds.json"
    bad_feeds.write_text(
        json.dumps(
            {
                "apk_feeds": [
                    {
                        "name": "bad",
                        "url": "https://downloads.immortalwrt.org/releases/25.12.0/packages",
                        "key_url": "https://example.invalid/key.pem",
                    }
                ],
                "github_apk_assets": [],
            }
        ),
        encoding="utf-8",
    )
    proc_bad_feed = _run_bash_lib(f'validate_feeds_json "{bad_feeds}"')
    assert proc_bad_feed.returncode != 0

    # Valid PEM public key passes; HTML fallback rejected
    valid_pem = tmp_path / "nikki.pem"
    valid_pem.write_text("-----BEGIN PUBLIC KEY-----\nMFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE\n-----END PUBLIC KEY-----\n", encoding="utf-8")
    proc_pem_ok = _run_bash_lib(f'validate_pem_public_key "{valid_pem}"')
    assert proc_pem_ok.returncode == 0, f"stderr: {proc_pem_ok.stderr}"

    html_fallback = tmp_path / "html.pem"
    html_fallback.write_text("<!doctype html><html><body>Not a key</body></html>\n", encoding="utf-8")
    proc_pem_bad = _run_bash_lib(f'validate_pem_public_key "{html_fallback}"')
    assert proc_pem_bad.returncode != 0


def test_build_image_stage_overlay_preserves_permissions_and_stamps_release(tmp_path: Path) -> None:
    src_files = tmp_path / "files"
    init_script = src_files / "etc" / "init.d" / "tailscale-proxy"
    init_script.parent.mkdir(parents=True)
    init_script.write_text("#!/bin/sh /etc/rc.common\nSTART=79\n", encoding="utf-8")
    init_script.chmod(0o755)

    cfg_file = src_files / "etc" / "sysupgrade.conf"
    cfg_file.write_text("/etc/tailscale-proxy/\n", encoding="utf-8")
    cfg_file.chmod(0o644)

    staged = tmp_path / "staged"
    snippet = f"""
REPO_ROOT="{REPO_ROOT}"
PYTHON_BIN="{sys.executable}"
FIRMWARE_REPO="hunmar/nanopi-r3s-openwrt"
FIRMWARE_TAG="r3s-25.12.6-20261220"
OPENWRT_VERSION="25.12.6"
BUILD_DATE="2026-12-20T03:00:00Z"
BUILD_SHA="abcdef123456"
PROFILE="friendlyarm_nanopi-r3s"
BOARD_NAME="friendlyarm,nanopi-r3s"
ROOTFS_TYPE="ext4"
stage_overlay_files "{src_files}" "{staged}"
"""
    proc = _run_bash_lib(snippet)
    assert proc.returncode == 0, f"stderr: {proc.stderr}"

    staged_init = staged / "etc" / "init.d" / "tailscale-proxy"
    assert staged_init.is_file()
    assert stat.S_IMODE(staged_init.stat().st_mode) & 0o111 == 0o111

    staged_cfg = staged / "etc" / "sysupgrade.conf"
    assert staged_cfg.read_text(encoding="utf-8") == "/etc/tailscale-proxy/\n"

    stamped = staged / "etc" / "firmware-release"
    assert stamped.is_file()
    mod = _load_script_module("generate_manifest", "scripts/generate_manifest.py")
    meta = mod.parse_firmware_release(stamped)
    assert meta["FIRMWARE_TAG"] == "r3s-25.12.6-20261220"
    assert meta["OPENWRT_VERSION"] == "25.12.6"
    assert meta["BOARD_NAME"] == "friendlyarm,nanopi-r3s"

    # Also works cleanly when files/ does not exist yet
    staged_empty = tmp_path / "staged-empty"
    proc_empty = _run_bash_lib(snippet.replace(f'"{src_files}" "{staged}"', f'"{tmp_path / "no-such-files"}" "{staged_empty}"'))
    assert proc_empty.returncode == 0, f"stderr: {proc_empty.stderr}"
    assert (staged_empty / "etc" / "firmware-release").is_file()


def test_build_image_dry_run_validates_and_rejects_series_mismatch(tmp_path: Path) -> None:
    out_dir = tmp_path / "dist"
    proc = subprocess.run(
        [
            str(BUILD_IMAGE),
            "--dry-run",
            "--openwrt-version",
            "25.12.6",
            "--tag",
            "r3s-25.12.6-20261220",
            "--out-dir",
            str(out_dir),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert "OPENWRT_VERSION=25.12.6" in proc.stdout
    assert "PROFILE=friendlyarm_nanopi-r3s" in proc.stdout
    assert "ROOTFS_PARTSIZE_MB=1024" in proc.stdout
    assert "openwrt-imagebuilder-25.12.6-rockchip-armv8.Linux-x86_64.tar.zst" in proc.stdout
    assert "nikkinikki.pages.dev" in proc.stdout
    assert "jerrykuku/luci-theme-argon" in proc.stdout

    # Major series mismatch must fail
    proc_bad_series = subprocess.run(
        [
            str(BUILD_IMAGE),
            "--dry-run",
            "--openwrt-version",
            "26.05.0",
            "--tag",
            "r3s-26.05.0-20261220",
            "--out-dir",
            str(out_dir),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_bad_series.returncode != 0


def test_build_image_aborts_when_secret_scan_fails(tmp_path: Path) -> None:
    fake_repo = tmp_path / "repo"
    shutil.copytree(REPO_ROOT / "config", fake_repo / "config")
    shutil.copytree(REPO_ROOT / "scripts", fake_repo / "scripts")
    leak = fake_repo / "config" / "leaked.env"
    leak.write_text("TOKEN=" + "ghp_" + "A" * 36 + "\n", encoding="utf-8")

    proc = subprocess.run(
        [
            str(fake_repo / "scripts" / "build_image.sh"),
            "--dry-run",
            "--openwrt-version",
            "25.12.6",
            "--tag",
            "r3s-25.12.6-20261220",
            "--out-dir",
            str(tmp_path / "dist"),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0
    assert "secret" in (proc.stdout + proc.stderr).lower()


def test_build_image_end_to_end_with_mock_imagebuilder_and_http_server(tmp_path: Path) -> None:
    http_root = tmp_path / "http"
    ib_name = "openwrt-imagebuilder-25.12.6-rockchip-armv8.Linux-x86_64"
    ib_src = tmp_path / "ib_src" / ib_name
    (ib_src / "keys").mkdir(parents=True)
    (ib_src / "packages").mkdir(parents=True)

    (ib_src / ".config").write_text(
        "CONFIG_TARGET_ROOTFS_EXT4FS=y\nCONFIG_TARGET_ROOTFS_PARTSIZE=104\n",
        encoding="utf-8",
    )
    (ib_src / "repositories").write_text(
        "https://downloads.openwrt.org/releases/25.12.6/packages/aarch64_generic/base/packages.adb\n",
        encoding="utf-8",
    )
    (ib_src / "keys" / "openwrt-25.12.pem").write_text(
        "-----BEGIN PUBLIC KEY-----\nOPENWRTKEY\n-----END PUBLIC KEY-----\n",
        encoding="utf-8",
    )
    (ib_src / "packages" / "README.md").write_text("# local packages\n", encoding="utf-8")

    # Mock ImageBuilder Makefile that asserts every contract and writes fake artifacts
    mock_makefile = r"""
.PHONY: image
image:
	@test "$(PROFILE)" = "friendlyarm_nanopi-r3s"
	@test "$(ROOTFS_PARTSIZE)" = "1024"
	@grep -q '^CONFIG_TARGET_ROOTFS_PARTSIZE=1024$$' .config
	@grep -q 'nikki/packages.adb' repositories
	@! grep -qi 'immortalwrt' repositories
	@grep -q 'BEGIN PUBLIC KEY' keys/nikki.pem
	@test -s packages/luci-theme-argon-3.2.2-r1.apk
	@test -f "$(FILES)/etc/firmware-release"
	@grep -q 'FIRMWARE_TAG="r3s-25.12.6-20261220"' "$(FILES)/etc/firmware-release"
	@grep -q 'OPENWRT_VERSION="25.12.6"' "$(FILES)/etc/firmware-release"
	@echo "$(PACKAGES)" | grep -q -- '-dnsmasq'
	@echo "$(PACKAGES)" | grep -q 'dnsmasq-full'
	@echo "$(PACKAGES)" | grep -q 'nikki'
	@echo "$(PACKAGES)" | grep -q 'luci-app-nikki'
	@echo "$(PACKAGES)" | grep -q 'luci-theme-argon'
	@mkdir -p "$(BIN_DIR)"
	@printf 'ext4-sysupgrade-image-bytes-1024MiB' > "$(BIN_DIR)/openwrt-25.12.6-$(EXTRA_IMAGE_NAME)-rockchip-armv8-friendlyarm_nanopi-r3s-ext4-sysupgrade.img.gz"
	@printf 'squashfs-should-not-be-copied' > "$(BIN_DIR)/openwrt-25.12.6-$(EXTRA_IMAGE_NAME)-rockchip-armv8-friendlyarm_nanopi-r3s-squashfs-sysupgrade.img.gz"
	@printf 'base-files - 1660\ndnsmasq-full - 2.91-r1\nluc-theme-argon - 3.2.2-r1\nnikki - 2026.12.12-r1\n' > "$(BIN_DIR)/openwrt-25.12.6-$(EXTRA_IMAGE_NAME)-rockchip-armv8-friendlyarm_nanopi-r3s.manifest"
"""
    (ib_src / "Makefile").write_text(mock_makefile.lstrip(), encoding="utf-8")

    # Package mock ImageBuilder as a real .tar.zst archive
    rel_dir = http_root / "releases" / "25.12.6" / "targets" / "rockchip" / "armv8"
    rel_dir.mkdir(parents=True)
    archive_name = f"{ib_name}.tar.zst"
    archive_path = rel_dir / archive_name
    tar_proc = subprocess.run(
        ["tar", "--zstd", "-cf", str(archive_path), "-C", str(tmp_path / "ib_src"), ib_name],
        capture_output=True,
        text=True,
        check=False,
    )
    assert tar_proc.returncode == 0, f"tar --zstd failed: {tar_proc.stderr}"

    archive_sha = hashlib.sha256(archive_path.read_bytes()).hexdigest()
    (rel_dir / "sha256sums").write_text(f"{archive_sha} *{archive_name}\n", encoding="utf-8")

    # Nikki key & Argon release mock assets
    nikki_dir = http_root / "nikki"
    nikki_dir.mkdir(parents=True)
    (nikki_dir / "public-key.pem").write_text(
        "-----BEGIN PUBLIC KEY-----\nMFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE\n-----END PUBLIC KEY-----\n",
        encoding="utf-8",
    )

    gh_dl_dir = http_root / "github" / "download"
    gh_dl_dir.mkdir(parents=True)
    (gh_dl_dir / "luci-theme-argon-3.2.2-r1.apk").write_bytes(b"mock-argon-apk-binary")

    class QuietHandler(http.server.SimpleHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            pass

    quiet_handler = functools.partial(QuietHandler, directory=str(http_root))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), quiet_handler)
    port = server.server_address[1]
    base_url = f"http://127.0.0.1:{port}"

    gh_api_dir = http_root / "github" / "repos" / "jerrykuku" / "luci-theme-argon" / "releases"
    gh_api_dir.mkdir(parents=True)
    (gh_api_dir / "latest").write_text(
        json.dumps(
            {
                "tag_name": "v3.2.2",
                "assets": [
                    {
                        "name": "luci-theme-argon-3.2.2-r1.apk",
                        "browser_download_url": f"{base_url}/github/download/luci-theme-argon-3.2.2-r1.apk",
                    },
                    {
                        "name": "luci-theme-argon_3.2.2_all.ipk",
                        "browser_download_url": f"{base_url}/github/download/luci-theme-argon_3.2.2_all.ipk",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    mock_feeds = tmp_path / "feeds.json"
    mock_feeds.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "openwrt_series": "25.12",
                "apk_feeds": [
                    {
                        "name": "nikki",
                        "url": f"{base_url}/openwrt-25.12/aarch64_generic/nikki",
                        "index_url": f"{base_url}/openwrt-25.12/aarch64_generic/nikki/packages.adb",
                        "key_url": f"{base_url}/nikki/public-key.pem",
                        "key_filename": "nikki.pem",
                        "packages": ["nikki", "luci-app-nikki"],
                    }
                ],
                "github_apk_assets": [
                    {
                        "name": "luci-theme-argon",
                        "repo": "jerrykuku/luci-theme-argon",
                        "release_api_url": f"{base_url}/github/repos/jerrykuku/luci-theme-argon/releases/latest",
                        "asset_glob": "luci-theme-argon-*.apk",
                        "asset_regex": r"^luci-theme-argon-[0-9].*\.apk$",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        out_dir = tmp_path / "dist"
        env = os.environ.copy()
        env["OPENWRT_RELEASES_BASE_URL"] = f"{base_url}/releases"
        env["FEEDS_FILE"] = str(mock_feeds)
        env["ALLOW_LOCAL_HTTP_URLS"] = "1"
        env["PYTHON_BIN"] = sys.executable

        proc = subprocess.run(
            [
                str(BUILD_IMAGE),
                "--openwrt-version",
                "25.12.6",
                "--tag",
                "r3s-25.12.6-20261220",
                "--build-date",
                "2026-12-20T03:00:00Z",
                "--build-sha",
                "feedface1234",
                "--out-dir",
                str(out_dir),
            ],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"

        # Exactly one *-ext4-sysupgrade.img.gz copied; zero squashfs artifacts
        ext4_imgs = list(out_dir.glob("*-ext4-sysupgrade.img.gz"))
        assert len(ext4_imgs) == 1
        assert list(out_dir.glob("*squashfs*")) == []

        img = ext4_imgs[0]
        assert img.read_bytes() == b"ext4-sysupgrade-image-bytes-1024MiB"

        # packages-manifest.txt, sha256sums.txt, release-manifest.json all present
        pkg_manifest = out_dir / "packages-manifest.txt"
        sha_file = out_dir / "sha256sums.txt"
        rel_manifest = out_dir / "release-manifest.json"
        assert pkg_manifest.is_file()
        assert sha_file.is_file()
        assert rel_manifest.is_file()

        verify_sha = subprocess.run(
            ["sha256sum", "-c", str(sha_file)],
            cwd=out_dir,
            capture_output=True,
            text=True,
            check=False,
        )
        assert verify_sha.returncode == 0, f"sha256sum -c failed: {verify_sha.stderr}"

        manifest = json.loads(rel_manifest.read_text(encoding="utf-8"))
        mod = _load_script_module("generate_manifest", "scripts/generate_manifest.py")
        mod.validate_release_manifest(manifest)
        assert manifest["schema_version"] == 1
        assert manifest["repo"] == "hunmar/nanopi-r3s-openwrt"
        assert manifest["tag"] == "r3s-25.12.6-20261220"
        assert manifest["openwrt_version"] == "25.12.6"
        assert manifest["build_date"] == "2026-12-20T03:00:00Z"
        assert manifest["build_sha"] == "feedface1234"
        assert manifest["profile"] == "friendlyarm_nanopi-r3s"
        assert manifest["board_name"] == "friendlyarm,nanopi-r3s"
        assert manifest["rootfs_type"] == "ext4"
        assert manifest["image_name"] == img.name
        assert manifest["image_sha256"] == hashlib.sha256(img.read_bytes()).hexdigest()
        assert manifest["image_size"] == len(img.read_bytes())
        assert manifest["packages_count"] == 4
    finally:
        server.shutdown()
        server.server_close()
