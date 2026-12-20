from pathlib import Path
import re
import stat
import subprocess


REPO_ROOT = Path(__file__).resolve().parent.parent
FILES_DIR = REPO_ROOT / "files"
SYSUPGRADE_CONF = FILES_DIR / "etc" / "sysupgrade.conf"
TAILSCALE_PROXY_INIT = FILES_DIR / "etc" / "init.d" / "tailscale-proxy"
TAILSCALE_INIT = FILES_DIR / "etc" / "init.d" / "tailscale"
SYSCTL_CONF = FILES_DIR / "etc" / "sysctl.d" / "99-tailscale-exit-node.conf"
GH_SYSUPGRADE_UCI = FILES_DIR / "etc" / "config" / "gh_sysupgrade"
MIGRATION_DOC = REPO_ROOT / "docs" / "migration-24.10-to-25.12.md"
DEFAULT_NO_PROXY = (
    "127.0.0.1,localhost,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,100.64.0.0/10"
)

PYTEST_HELPER_SH = "/bin/sh"


def _run_sh_syntax_check(script: Path) -> None:
    result = subprocess.run(
        [PYTEST_HELPER_SH, "-n", str(script)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"sh -n failed for {script}: {result.stderr}"


def _file_mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def _non_comment_lines(path: Path) -> list[str]:
    lines: list[str] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        stripped = raw.strip()
        if stripped and not stripped.startswith("#"):
            lines.append(stripped)
    return lines


class TestSysupgradeConf:
    def test_sysupgrade_conf_preserves_required_paths(self) -> None:
        assert SYSUPGRADE_CONF.is_file(), "files/etc/sysupgrade.conf must exist"
        entries = _non_comment_lines(SYSUPGRADE_CONF)
        required = [
            "/etc/tailscale-proxy/",
            "/etc/nikki/mixin.yaml",
            "/etc/nikki/profiles/",
            "/etc/nikki/local-providers/",
        ]
        for path in required:
            assert path in entries, f"Missing required preservation entry: {path}"

    def test_sysupgrade_conf_has_no_duplicates(self) -> None:
        entries = _non_comment_lines(SYSUPGRADE_CONF)
        assert len(entries) == len(set(entries)), (
            f"Duplicate entries in sysupgrade.conf: {entries}"
        )

    def test_sysupgrade_conf_has_no_forbidden_legacy_entries(self) -> None:
        content = SYSUPGRADE_CONF.read_text(encoding="utf-8")
        forbidden_substrings = [
            "/etc/init.d/nikki",
            "wan-1g-guard",
            "home-ops-nikki-update",
            "subscription-fetch",
            "rootpt-resize",
            "rootfs-resize",
            "root-resize",
        ]
        for token in forbidden_substrings:
            assert token not in content, (
                f"Forbidden legacy entry {token!r} found in sysupgrade.conf"
            )


class TestTailscaleProxyInit:
    def test_exists_executable_and_valid_shell(self) -> None:
        assert TAILSCALE_PROXY_INIT.is_file(), "files/etc/init.d/tailscale-proxy must exist"
        assert _file_mode(TAILSCALE_PROXY_INIT) == 0o755, (
            f"Expected 0755 permissions, got {oct(_file_mode(TAILSCALE_PROXY_INIT))}"
        )
        _run_sh_syntax_check(TAILSCALE_PROXY_INIT)

    def test_procd_header_and_command_directives(self) -> None:
        content = TAILSCALE_PROXY_INIT.read_text(encoding="utf-8")
        lines = content.splitlines()
        assert lines[0] == "#!/bin/sh /etc/rc.common"
        assert "USE_PROCD=1" in lines
        assert "START=79" in lines
        assert "STOP=11" in lines
        assert "/usr/bin/mihomo" in content
        assert "/etc/tailscale-proxy" in content
        assert "config.yaml" in content
        assert "procd_set_param respawn" in content
        assert "procd_set_param file" in content

    def test_skips_cleanly_when_config_missing(self, tmp_path: Path) -> None:
        fake_bin = tmp_path / "mihomo"
        fake_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        fake_bin.chmod(0o755)
        empty_dir = tmp_path / "tailscale-proxy"
        empty_dir.mkdir()

        harness = f"""
set -eu
procd_open_instance() {{ echo "OPEN"; }}
procd_set_param() {{ echo "SET:$*"; }}
procd_append_param() {{ echo "APPEND:$*"; }}
procd_close_instance() {{ echo "CLOSE"; }}
procd_add_reload_trigger() {{ echo "TRIGGER:$*"; }}
. "{TAILSCALE_PROXY_INIT}"
PROG="{fake_bin}"
WORK_DIR="{empty_dir}"
CONFIG_FILE="{empty_dir}/config.yaml"
start_service
"""
        result = subprocess.run(
            [PYTEST_HELPER_SH, "-c", harness],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert "OPEN" not in result.stdout, (
            f"Must not spawn procd instance when config.yaml is missing; got: {result.stdout}"
        )

    def test_starts_procd_instance_when_config_exists(self, tmp_path: Path) -> None:
        fake_bin = tmp_path / "mihomo"
        fake_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        fake_bin.chmod(0o755)
        cfg_dir = tmp_path / "tailscale-proxy"
        cfg_dir.mkdir()
        cfg_file = cfg_dir / "config.yaml"
        cfg_file.write_text("mixed-port: 7890\n", encoding="utf-8")

        harness = f"""
set -eu
procd_open_instance() {{ echo "OPEN"; }}
procd_set_param() {{ echo "SET:$*"; }}
procd_append_param() {{ echo "APPEND:$*"; }}
procd_close_instance() {{ echo "CLOSE"; }}
procd_add_reload_trigger() {{ echo "TRIGGER:$*"; }}
. "{TAILSCALE_PROXY_INIT}"
PROG="{fake_bin}"
WORK_DIR="{cfg_dir}"
CONFIG_FILE="{cfg_file}"
start_service
"""
        result = subprocess.run(
            [PYTEST_HELPER_SH, "-c", harness],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        out = result.stdout
        assert "OPEN" in out
        assert f"SET:command {fake_bin} -d {cfg_dir}" in out
        assert f"SET:file {cfg_file}" in out
        assert "SET:respawn" in out
        assert "CLOSE" in out


class TestTailscaleInit:
    def _run_start_service(self, tmp_path: Path, uci_values: dict[str, str]) -> str:
        fake_bin = tmp_path / "tailscaled"
        fake_bin.write_text("#!/bin/sh\necho \"TAILSCALED:$*\"\n", encoding="utf-8")
        fake_bin.chmod(0o755)

        cases = "\n".join(
            f'        "{key}") eval "$var=\\"{val}\\""; return 0 ;;'
            for key, val in uci_values.items()
        )
        harness = f"""
set -eu
config_load() {{ :; }}
config_get_bool() {{
    var="$1"; sec="$2"; opt="$3"; def="${{4:-0}}"
    case "$sec.$opt" in
{cases}
        *) eval "$var=\\"$def\\"" ;;
    esac
}}
config_get() {{
    var="$1"; sec="$2"; opt="$3"; def="${{4:-}}"
    case "$sec.$opt" in
{cases}
        *) eval "$var=\\"$def\\"" ;;
    esac
}}
procd_open_instance() {{ echo "OPEN"; }}
procd_set_param() {{
    kind="$1"; shift
    for arg in "$@"; do echo "SET:$kind:$arg"; done
}}
procd_append_param() {{
    kind="$1"; shift
    for arg in "$@"; do echo "APPEND:$kind:$arg"; done
}}
procd_close_instance() {{ echo "CLOSE"; }}
procd_add_reload_trigger() {{ echo "TRIGGER:$*"; }}
. "{TAILSCALE_INIT}"
PROG="{fake_bin}"
start_service
"""
        result = subprocess.run(
            [PYTEST_HELPER_SH, "-c", harness],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        return result.stdout

    def test_exists_executable_and_valid_shell(self) -> None:
        assert TAILSCALE_INIT.is_file(), "files/etc/init.d/tailscale must exist"
        assert _file_mode(TAILSCALE_INIT) == 0o755, (
            f"Expected 0755 permissions, got {oct(_file_mode(TAILSCALE_INIT))}"
        )
        _run_sh_syntax_check(TAILSCALE_INIT)

    def test_procd_header_and_no_hardcoded_private_lan(self) -> None:
        content = TAILSCALE_INIT.read_text(encoding="utf-8")
        lines = content.splitlines()
        assert lines[0] == "#!/bin/sh /etc/rc.common"
        assert "USE_PROCD=1" in lines
        assert "START=80" in lines
        assert DEFAULT_NO_PROXY in content
        assert "TS_DEBUG_FIREWALL_MODE" in content
        assert "10.13.37" not in content

    def test_default_without_proxy_sets_nftables_and_no_proxy_env(
        self, tmp_path: Path
    ) -> None:
        out = self._run_start_service(
            tmp_path,
            {"settings.state_file": str(tmp_path / "state" / "tailscaled.state")},
        )
        assert "OPEN" in out
        assert "SET:env:TS_DEBUG_FIREWALL_MODE=nftables" in out
        assert "HTTP_PROXY=" not in out
        assert "HTTPS_PROXY=" not in out
        assert "ALL_PROXY=" not in out
        assert "CLOSE" in out

    def test_proxy_enabled_uses_default_no_proxy_and_exports_env(
        self, tmp_path: Path
    ) -> None:
        proxy_url = "socks5://127.0.0.1:7891"
        out = self._run_start_service(
            tmp_path,
            {
                "settings.state_file": str(tmp_path / "state" / "tailscaled.state"),
                "settings.proxy": proxy_url,
            },
        )
        assert "SET:env:TS_DEBUG_FIREWALL_MODE=nftables" in out
        for var in (
            "HTTP_PROXY",
            "HTTPS_PROXY",
            "ALL_PROXY",
            "http_proxy",
            "https_proxy",
            "all_proxy",
        ):
            assert f"APPEND:env:{var}={proxy_url}" in out
        assert f"APPEND:env:NO_PROXY={DEFAULT_NO_PROXY}" in out
        assert f"APPEND:env:no_proxy={DEFAULT_NO_PROXY}" in out

    def test_custom_no_proxy_and_fw_mode_respected(self, tmp_path: Path) -> None:
        proxy_url = "http://127.0.0.1:7890"
        custom_no_proxy = "127.0.0.1,localhost,100.64.0.0/10"
        out = self._run_start_service(
            tmp_path,
            {
                "settings.state_file": str(tmp_path / "state" / "tailscaled.state"),
                "settings.proxy": proxy_url,
                "settings.no_proxy": custom_no_proxy,
                "settings.fw_mode": "iptables",
            },
        )
        assert "SET:env:TS_DEBUG_FIREWALL_MODE=iptables" in out
        assert f"APPEND:env:NO_PROXY={custom_no_proxy}" in out
        assert f"APPEND:env:no_proxy={custom_no_proxy}" in out


class TestSysctlAndUciAndOverlayHygiene:
    def test_sysctl_enables_ipv4_and_ipv6_forwarding(self) -> None:
        assert SYSCTL_CONF.is_file(), (
            "files/etc/sysctl.d/99-tailscale-exit-node.conf must exist"
        )
        entries = _non_comment_lines(SYSCTL_CONF)
        assert "net.ipv4.ip_forward=1" in entries
        assert "net.ipv6.conf.all.forwarding=1" in entries

    def test_gh_sysupgrade_uci_default_config(self) -> None:
        assert GH_SYSUPGRADE_UCI.is_file(), "files/etc/config/gh_sysupgrade must exist"
        lines = _non_comment_lines(GH_SYSUPGRADE_UCI)
        assert any(
            line.startswith("config ") for line in lines
        ), f"Expected a UCI config section in {GH_SYSUPGRADE_UCI}"
        assert "option repo 'hunmar/nanopi-r3s-openwrt'" in lines
        assert "option keep_settings '1'" in lines

    def test_no_legacy_cruft_files_under_files_dir(self) -> None:
        forbidden_names = {
            "wan-1g-guard",
            "70-rootpt-resize",
            "80-rootfs-resize",
            "home-ops-nikki-update",
            "40-clash_rules",
        }
        found = [
            p.relative_to(REPO_ROOT).as_posix()
            for p in FILES_DIR.rglob("*")
            if p.name in forbidden_names
            or any(token in p.name for token in forbidden_names)
        ]
        assert not found, f"Legacy cruft files found under files/: {found}"

    def test_all_shell_scripts_under_files_pass_sh_syntax_check(self) -> None:
        checked = 0
        for path in FILES_DIR.rglob("*"):
            if not path.is_file():
                continue
            first_line = path.read_text(encoding="utf-8", errors="ignore").splitlines()[:1]
            if first_line and first_line[0].startswith("#!/bin/sh"):
                _run_sh_syntax_check(path)
                checked += 1
        assert checked >= 2, "Expected at least 2 shell scripts under files/"


class TestMigrationRunbook:
    def test_runbook_exists_and_has_required_backup_steps(self) -> None:
        assert MIGRATION_DOC.is_file(), "docs/migration-24.10-to-25.12.md must exist"
        content = MIGRATION_DOC.read_text(encoding="utf-8")
        for token in (
            "sysupgrade -b",
            "/etc/tailscale-proxy/",
            "/etc/nikki/",
            "/etc/config/",
            "/etc/tailscale/",
            "/etc/dropbear/",
        ):
            assert token in content, f"Runbook missing backup item: {token}"

    def test_runbook_covers_sysupgrade_conf_cleanup_and_flash(self) -> None:
        content = MIGRATION_DOC.read_text(encoding="utf-8")
        for token in (
            "/etc/sysupgrade.conf",
            "/etc/nikki/mixin.yaml",
            "/etc/nikki/profiles/",
            "/etc/nikki/local-providers/",
            "/etc/init.d/nikki",
            "wan-1g-guard",
            "home-ops-nikki-update",
            "subscription-fetch",
            "rootpt-resize",
            "rootfs-resize",
            "sha256sum",
            "sysupgrade -T",
            "25.12",
        ):
            assert token in content, f"Runbook missing cleanup/flash step token: {token}"

    def test_runbook_covers_post_flash_verification_and_rollback(self) -> None:
        content = MIGRATION_DOC.read_text(encoding="utf-8")
        lower = content.lower()
        assert "1000mb/s" in lower or "ethtool" in lower
        assert "nikki" in lower
        assert "tailscale-proxy" in content
        assert "tailscale status" in content
        assert "api.eu-pet.com" in content
        assert "GitHub Sysupgrade" in content
        assert "rollback" in lower or "recovery" in lower

    def test_overlay_and_runbook_contain_no_secrets_or_real_wan_ips(self) -> None:
        targets = [MIGRATION_DOC, *sorted(p for p in FILES_DIR.rglob("*") if p.is_file())]
        secret_patterns = [
            re.compile(r"BEGIN [A-Z ]*PRIVATE KEY"),
            re.compile(r"tskey-[a-zA-Z0-9-]+"),
            re.compile(r"gh[pousr]_[A-Za-z0-9_]{20,}"),
            re.compile(r"10\.13\.37\."),
        ]
        ipv4_re = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
        allowed_prefixes = (
            "127.",
            "10.0.0.",
            "172.16.0.",
            "192.168.",
            "100.64.0.",
            "192.0.2.",
            "198.51.100.",
            "203.0.113.",
            "0.0.0.",
        )
        for path in targets:
            text = path.read_text(encoding="utf-8")
            for pat in secret_patterns:
                assert not pat.search(text), f"Forbidden secret pattern {pat.pattern} in {path}"
            for ip in ipv4_re.findall(text):
                assert ip.startswith(allowed_prefixes), (
                    f"Unexpected non-RFC1918/non-doc IP {ip} in {path}"
                )
