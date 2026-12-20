from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_script_module(module_name: str, rel_path: str) -> Any:
    script_path = REPO_ROOT / rel_path
    assert script_path.is_file(), f"{rel_path} must exist"
    spec = importlib.util.spec_from_file_location(module_name, script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def _parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.partition("=")
        assert sep == "=", f"Malformed env line: {raw_line!r}"
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def _parse_packages_file(path: Path) -> list[str]:
    packages: list[str] = []
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        packages.append(line)
    return packages


def test_build_env_defines_required_nanopi_r3s_settings() -> None:
    env_path = REPO_ROOT / "config" / "build.env"
    assert env_path.is_file(), "config/build.env must exist"
    env = _parse_env_file(env_path)

    expected = {
        "OPENWRT_SERIES": "25.12",
        "TARGET": "rockchip",
        "SUBTARGET": "armv8",
        "PROFILE": "friendlyarm_nanopi-r3s",
        "BOARD_NAME": "friendlyarm,nanopi-r3s",
        "ROOTFS_TYPE": "ext4",
        "ROOTFS_PARTSIZE_MB": "1024",
        "FIRMWARE_REPO": "hunmar/nanopi-r3s-openwrt",
    }
    for key, expected_value in expected.items():
        assert env.get(key) == expected_value, f"{key}: expected {expected_value!r}, got {env.get(key)!r}"

    # Verify config/build.env is directly sourceable by POSIX sh
    proc = subprocess.run(
        ["sh", "-ec", f'. "{env_path}" && printf "%s|%s|%s" "$OPENWRT_SERIES" "$PROFILE" "$ROOTFS_PARTSIZE_MB"'],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"sh source failed: {proc.stderr}"
    assert proc.stdout == "25.12|friendlyarm_nanopi-r3s|1024"


def test_packages_txt_has_minimal_clean_package_set() -> None:
    pkg_path = REPO_ROOT / "config" / "packages.txt"
    assert pkg_path.is_file(), "config/packages.txt must exist"
    packages = _parse_packages_file(pkg_path)

    assert len(packages) == len(set(packages)), "config/packages.txt must not contain duplicate entries"

    required_packages = {
        "-dnsmasq",
        "dnsmasq-full",
        "nikki",
        "luci-app-nikki",
        "luci-theme-argon",
        "tailscale",
        "luci",
        "luci-app-upnp",
        "miniupnpd-nftables",
        "openssh-sftp-server",
        "curl",
        "bash",
        "htop",
        "nano",
        "ethtool",
        "mtr-json",
        "tcpdump-mini",
        "ip-full",
        "kmod-tun",
        "ca-bundle",
    }
    missing = required_packages - set(packages)
    assert not missing, f"Missing required packages: {sorted(missing)}"

    forbidden_packages = {
        "dnsmasq",
        "luci-app-cpufreq",
        "gcc",
        "make",
        "git",
        "parted",
        "resize2fs",
        "losetup",
    }
    present_forbidden = forbidden_packages & set(packages)
    assert not present_forbidden, f"Forbidden packages present: {sorted(present_forbidden)}"


def test_feeds_json_defines_only_nikki_and_argon_without_immortalwrt() -> None:
    feeds_path = REPO_ROOT / "config" / "feeds.json"
    assert feeds_path.is_file(), "config/feeds.json must exist"
    raw = feeds_path.read_text(encoding="utf-8")
    assert "immortalwrt" not in raw.lower(), "ImmortalWrt feeds must never be referenced"

    data = json.loads(raw)
    assert data["openwrt_series"] == "25.12"

    apk_feeds = data["apk_feeds"]
    assert len(apk_feeds) == 1, "Only the signed openwrt-25.12 Nikki apk feed is permitted"
    nikki = apk_feeds[0]
    assert nikki["name"] == "nikki"
    assert nikki["url"] == "https://nikkinikki.pages.dev/openwrt-25.12/aarch64_generic/nikki"
    assert nikki["key_url"] == "https://nikkinikki.pages.dev/openwrt-25.12/public-key.pem"

    gh_assets = data["github_apk_assets"]
    assert len(gh_assets) == 1
    argon = gh_assets[0]
    assert argon["name"] == "luci-theme-argon"
    assert argon["repo"] == "jerrykuku/luci-theme-argon"
    assert argon["release_api_url"] == "https://api.github.com/repos/jerrykuku/luci-theme-argon/releases/latest"
    assert argon["asset_glob"] == "luci-theme-argon-*.apk"


# --- Upstream 25.12.x version resolver tests ---


def test_resolve_upstream_selects_latest_numeric_minor_and_ignores_rc() -> None:
    mod = _load_script_module("resolve_upstream", "scripts/resolve_upstream.py")
    versions_data = {
        "stable_version": "25.12.10",
        "oldstable_version": "24.10.8",
        "versions_list": [
            "25.12.11-rc1",
            "25.12.9",
            "25.12.10",
            "25.12.6",
            "25.12.0-rc5",
            "25.12.0",
            "24.10.8",
        ],
    }
    verified_urls: list[str] = []

    def fake_verifier(url: str) -> None:
        verified_urls.append(url)

    result = mod.resolve_release(
        versions_data=versions_data,
        series="25.12",
        target="rockchip",
        subtarget="armv8",
        verify_network=True,
        verifier=fake_verifier,
    )

    assert result["openwrt_series"] == "25.12"
    assert result["openwrt_version"] == "25.12.10"
    assert result["imagebuilder_filename"] == (
        "openwrt-imagebuilder-25.12.10-rockchip-armv8.Linux-x86_64.tar.zst"
    )
    assert result["imagebuilder_url"] == (
        "https://downloads.openwrt.org/releases/25.12.10/targets/rockchip/armv8/"
        "openwrt-imagebuilder-25.12.10-rockchip-armv8.Linux-x86_64.tar.zst"
    )
    assert result["sha256sums_url"] == (
        "https://downloads.openwrt.org/releases/25.12.10/targets/rockchip/armv8/sha256sums"
    )
    assert result["verified"] is True
    assert result["major_update_available"] is False
    assert result["newer_major_version"] is None
    assert verified_urls == [result["imagebuilder_url"]]


def test_resolve_upstream_major_branch_guard_detects_newer_major_without_jumping() -> None:
    mod = _load_script_module("resolve_upstream", "scripts/resolve_upstream.py")
    versions_data = {
        "stable_version": "26.05.1",
        "oldstable_version": "25.12.7",
        "versions_list": [
            "26.05.1",
            "26.05.0",
            "26.05.0-rc2",
            "25.12.7",
            "25.12.6",
            "24.10.8",
        ],
    }

    result = mod.resolve_release(
        versions_data=versions_data,
        series="25.12",
        target="rockchip",
        subtarget="armv8",
        verify_network=False,
    )

    assert result["openwrt_version"] == "25.12.7"
    assert result["major_update_available"] is True
    assert result["newer_major_version"] == "26.05.1"
    assert result["verified"] is False


def test_resolve_upstream_respects_custom_series_override() -> None:
    mod = _load_script_module("resolve_upstream", "scripts/resolve_upstream.py")
    versions_data = {
        "stable_version": "25.12.6",
        "oldstable_version": "24.10.8",
        "versions_list": ["25.12.6", "24.10.8", "24.10.7"],
    }

    result = mod.resolve_release(
        versions_data=versions_data,
        series="24.10",
        target="rockchip",
        subtarget="armv8",
        verify_network=False,
    )

    assert result["openwrt_series"] == "24.10"
    assert result["openwrt_version"] == "24.10.8"
    assert result["major_update_available"] is True
    assert result["newer_major_version"] == "25.12.6"


def test_resolve_upstream_ignores_prerelease_of_newer_major_series() -> None:
    mod = _load_script_module("resolve_upstream", "scripts/resolve_upstream.py")
    versions_data = {
        "stable_version": "25.12.6",
        "upcoming_version": "26.05.0-rc1",
        "versions_list": [
            "26.05.0-rc1",
            "25.12.6",
            "24.10.8",
        ],
    }

    result = mod.resolve_release(
        versions_data=versions_data,
        series="25.12",
        target="rockchip",
        subtarget="armv8",
        verify_network=False,
    )

    assert result["openwrt_version"] == "25.12.6"
    assert result["major_update_available"] is False
    assert result["newer_major_version"] is None


def test_resolve_upstream_raises_when_archive_verification_fails() -> None:
    mod = _load_script_module("resolve_upstream", "scripts/resolve_upstream.py")
    versions_data = {"versions_list": ["25.12.6"]}

    def failing_verifier(url: str) -> None:
        raise RuntimeError(f"HTTP 404 for {url}")

    with pytest.raises(RuntimeError, match="404"):
        mod.resolve_release(
            versions_data=versions_data,
            series="25.12",
            target="rockchip",
            subtarget="armv8",
            verify_network=True,
            verifier=failing_verifier,
        )


@pytest.mark.parametrize(
    "bad_payload",
    [
        [],
        "not-a-dict",
        {},
        {"versions_list": "25.12.6"},
        {"versions_list": []},
        {"versions_list": ["25.12.0-rc1", "24.10.8"]},
        {"versions_list": ["26.05.0"]},
    ],
)
def test_resolve_upstream_rejects_malformed_or_missing_series_payloads(bad_payload: Any) -> None:
    mod = _load_script_module("resolve_upstream", "scripts/resolve_upstream.py")
    with pytest.raises(ValueError):
        mod.resolve_release(
            versions_data=bad_payload,
            series="25.12",
            target="rockchip",
            subtarget="armv8",
            verify_network=False,
        )


def test_resolve_upstream_rejects_invalid_series_format() -> None:
    mod = _load_script_module("resolve_upstream", "scripts/resolve_upstream.py")
    with pytest.raises(ValueError, match="series"):
        mod.resolve_release(
            versions_data={"versions_list": ["25.12.6"]},
            series="25.12.6",
            target="rockchip",
            subtarget="armv8",
            verify_network=False,
        )


def test_resolve_upstream_cli_outputs_json_and_github_output(tmp_path: Path) -> None:
    fixture = tmp_path / "versions.json"
    fixture.write_text(
        json.dumps(
            {
                "stable_version": "26.05.0",
                "oldstable_version": "25.12.6",
                "versions_list": ["26.05.0", "25.12.6", "25.12.5", "24.10.8"],
            }
        ),
        encoding="utf-8",
    )
    gh_out = tmp_path / "github_output.txt"

    proc = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "resolve_upstream.py"),
            "--versions-file",
            str(fixture),
            "--no-network-verify",
            "--github-output",
            str(gh_out),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"stderr: {proc.stderr}"

    payload = json.loads(proc.stdout)
    assert payload["openwrt_version"] == "25.12.6"
    assert payload["major_update_available"] is True
    assert payload["newer_major_version"] == "26.05.0"
    assert payload["verified"] is False

    gh_lines = dict(
        line.split("=", 1)
        for line in gh_out.read_text(encoding="utf-8").splitlines()
        if "=" in line
    )
    assert gh_lines["openwrt_series"] == "25.12"
    assert gh_lines["openwrt_version"] == "25.12.6"
    assert gh_lines["major_update_available"] == "true"
    assert gh_lines["newer_major_version"] == "26.05.0"
    assert gh_lines["verified"] == "false"
    assert gh_lines["imagebuilder_filename"] == (
        "openwrt-imagebuilder-25.12.6-rockchip-armv8.Linux-x86_64.tar.zst"
    )


def test_resolve_upstream_cli_fails_on_invalid_json_file(tmp_path: Path) -> None:
    bad_file = tmp_path / "bad.json"
    bad_file.write_text("{not valid json", encoding="utf-8")

    proc = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "resolve_upstream.py"),
            "--versions-file",
            str(bad_file),
            "--no-network-verify",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0
    assert "invalid json" in proc.stderr.lower()


# --- Zero-secret repository scanner tests ---


def test_check_secrets_detects_private_keys(tmp_path: Path) -> None:
    mod = _load_script_module("check_secrets", "scripts/check_secrets.py")

    ssh_key = tmp_path / "files" / "etc" / "dropbear" / "id_ed25519"
    ssh_key.parent.mkdir(parents=True)
    ssh_key.write_text(
        "-----BEGIN " + "OPENSSH PRIVATE KEY-----\n" + "A" * 48 + "\n-----END OPENSSH PRIVATE KEY-----\n",
        encoding="utf-8",
    )

    wg_conf = tmp_path / "files" / "etc" / "wireguard" / "wg0.conf"
    wg_conf.parent.mkdir(parents=True)
    wg_conf.write_text(
        "[Interface]\n" + "Private" + "Key = " + "Q" * 43 + "=\n",
        encoding="utf-8",
    )

    findings = mod.scan_repository(tmp_path)
    rules_by_file = {(f.path, f.rule) for f in findings}
    assert ("files/etc/dropbear/id_ed25519", "private_key") in rules_by_file
    assert ("files/etc/wireguard/wg0.conf", "private_key") in rules_by_file


def test_check_secrets_detects_tokens_and_passwords(tmp_path: Path) -> None:
    mod = _load_script_module("check_secrets", "scripts/check_secrets.py")

    cfg = tmp_path / "config" / "leaked.env"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(
        "\n".join(
            [
                "GH_TOKEN=" + "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8",
                "GH_FINE=" + "github_pat_" + "11ABCDEFG0123456789_abcdefghijklmnop",
                "TS_KEY=" + "tskey-" + "auth-" + "k9999999999CNTRL-abcdefghijkl",
                "ADMIN_" + "PASSWORD=" + "NotASafeVal99!",
                "api_" + "token: " + '"SecretApiTok9988"',
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    uci = tmp_path / "files" / "etc" / "config" / "service"
    uci.parent.mkdir(parents=True)
    uci.write_text("config main\n\toption " + "password 'RealSecretPass42'\n", encoding="utf-8")

    findings = mod.scan_repository(tmp_path)
    assert len(findings) >= 6
    files_flagged = {f.path for f in findings}
    assert "config/leaked.env" in files_flagged
    assert "files/etc/config/service" in files_flagged


def test_check_secrets_detects_private_subscription_urls(tmp_path: Path) -> None:
    mod = _load_script_module("check_secrets", "scripts/check_secrets.py")

    sub_file = tmp_path / "files" / "etc" / "nikki" / "profiles" / "profile.yaml"
    sub_file.parent.mkdir(parents=True)
    sub_file.write_text(
        "\n".join(
            [
                "node: " + "vless" + "://11111111-2222-3333-4444-555555555555@node.example.invalid:443",
                "auth_url: https://" + "alice:s3cr3tpass" + "@sub.example.invalid/clash.yaml",
                "sub_url: https://sub.example.invalid/api/v1/client/subscribe?" + "token=abc123def456",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    findings = mod.scan_repository(tmp_path)
    sub_rules = [f for f in findings if f.path == "files/etc/nikki/profiles/profile.yaml"]
    assert len(sub_rules) >= 3
    assert all(f.rule == "subscription_url" for f in sub_rules)


def test_check_secrets_detects_public_wan_ip_in_operational_files_only(tmp_path: Path) -> None:
    mod = _load_script_module("check_secrets", "scripts/check_secrets.py")

    public_ip = ".".join(["93", "184", "216", "34"])

    op_file = tmp_path / "files" / "etc" / "config" / "network"
    op_file.parent.mkdir(parents=True)
    op_file.write_text(f"config interface 'wan'\n\toption ipaddr '{public_ip}'\n", encoding="utf-8")

    script_file = tmp_path / "scripts" / "deploy.sh"
    script_file.parent.mkdir(parents=True)
    script_file.write_text(f"#!/bin/sh\nping -c 1 {public_ip}\n", encoding="utf-8")

    doc_file = tmp_path / "docs" / "notes.md"
    doc_file.parent.mkdir(parents=True)
    doc_file.write_text(f"Example documentation note mentioning {public_ip}.\n", encoding="utf-8")

    findings = mod.scan_repository(tmp_path)
    wan_findings = [f for f in findings if f.rule == "public_wan_ip"]
    flagged_paths = {f.path for f in wan_findings}
    assert "files/etc/config/network" in flagged_paths
    assert "scripts/deploy.sh" in flagged_paths
    assert "docs/notes.md" not in flagged_paths


def test_check_secrets_allows_rfc1918_cgnat_doc_ips_and_var_refs(tmp_path: Path) -> None:
    mod = _load_script_module("check_secrets", "scripts/check_secrets.py")

    op_file = tmp_path / "files" / "etc" / "init.d" / "tailscale"
    op_file.parent.mkdir(parents=True)
    op_file.write_text(
        "\n".join(
            [
                "#!/bin/sh /etc/rc.common",
                'NO_PROXY="127.0.0.1,localhost,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,100.64.0.0/10"',
                "LAN_IP=192.168.1.1",
                "MASK=255.255.255.0",
                "DOC_IPS='192.0.2.10 198.51.100.20 203.0.113.30'",
                "TOKEN=${GITHUB_TOKEN}",
                "PASSWORD=$ROUTER_PASS",
                "option password ''",
                "URL=https://downloads.openwrt.org/releases/25.12.6/targets/rockchip/armv8/",
                "KEY_URL=https://nikkinikki.pages.dev/openwrt-25.12/public-key.pem",
                "# -----BEGIN PUBLIC KEY-----",
                "GITHUB_TOKEN=${{ secrets.GITHUB_TOKEN }}",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    findings = mod.scan_repository(tmp_path)
    assert findings == [], f"Unexpected findings: {findings}"


def test_check_secrets_skips_git_and_worktrees_directories(tmp_path: Path) -> None:
    mod = _load_script_module("check_secrets", "scripts/check_secrets.py")

    for skipped_dir in (".git", ".worktrees/branch-a"):
        leak = tmp_path / skipped_dir / "leak.txt"
        leak.parent.mkdir(parents=True)
        leak.write_text("ghp_" + "Z" * 36 + "\n", encoding="utf-8")

    findings = mod.scan_repository(tmp_path)
    assert findings == []


def test_check_secrets_cli_exits_nonzero_with_diagnostics(tmp_path: Path) -> None:
    leak = tmp_path / "config" / "bad.env"
    leak.parent.mkdir(parents=True)
    leak.write_text("TOKEN=" + "ghp_" + "X" * 36 + "\n", encoding="utf-8")

    proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "check_secrets.py"), str(tmp_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0
    combined = proc.stdout + proc.stderr
    assert "config/bad.env" in combined
    assert "token_or_password" in combined


def test_check_secrets_passes_cleanly_on_repo_root() -> None:
    proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "check_secrets.py")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Repo secret check failed:\n{proc.stdout}\n{proc.stderr}"
