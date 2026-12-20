"""Unit and integration tests for native LuCI GitHub Sysupgrade updater (Task 1.4)."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
RPCD_SCRIPT = REPO_ROOT / "files" / "usr" / "libexec" / "rpcd" / "gh_sysupgrade"
ACL_FILE = (
    REPO_ROOT / "files" / "usr" / "share" / "rpcd" / "acl.d" / "luci-app-gh-sysupgrade.json"
)
MENU_FILE = (
    REPO_ROOT / "files" / "usr" / "share" / "luci" / "menu.d" / "luci-app-gh-sysupgrade.json"
)
JS_VIEW_FILE = (
    REPO_ROOT
    / "files"
    / "www"
    / "luci-static"
    / "resources"
    / "view"
    / "system"
    / "gh-sysupgrade.js"
)

PY = sys.executable

JSONFILTER_STUB = f"""#!{PY}
import json
import re
import sys

def resolve_expr(data, expr):
    if not expr.startswith("@"):
        return []
    rest = expr[1:]
    current = [data]
    token_re = re.compile(r'\\.([A-Za-z0-9_]+)|\\[@\\.([A-Za-z0-9_]+)="([^"]*)"\\]|\\[(\\d+)\\]')
    pos = 0
    while pos < len(rest):
        m = token_re.match(rest, pos)
        if not m:
            sys.exit(1)
        pos = m.end()
        field, filter_key, filter_val, idx = m.groups()
        nxt = []
        for item in current:
            if field is not None:
                if isinstance(item, dict) and field in item:
                    nxt.append(item[field])
            elif filter_key is not None:
                if isinstance(item, list):
                    for elem in item:
                        if isinstance(elem, dict) and elem.get(filter_key) == filter_val:
                            nxt.append(elem)
            elif idx is not None:
                i = int(idx)
                if isinstance(item, list) and 0 <= i < len(item):
                    nxt.append(item[i])
        current = nxt
    return current

def main():
    args = sys.argv[1:]
    input_file = None
    input_str = None
    expr = None
    i = 0
    while i < len(args):
        if args[i] == "-i" and i + 1 < len(args):
            input_file = args[i + 1]
            i += 2
        elif args[i] == "-s" and i + 1 < len(args):
            input_str = args[i + 1]
            i += 2
        elif args[i] == "-e" and i + 1 < len(args):
            expr = args[i + 1]
            i += 2
        else:
            i += 1
    if input_file is not None:
        raw = open(input_file, "r", encoding="utf-8").read()
    elif input_str is not None:
        raw = input_str
    else:
        raw = sys.stdin.read()
    try:
        data = json.loads(raw)
    except Exception:
        sys.exit(1)
    if expr is None:
        sys.exit(0)
    results = resolve_expr(data, expr)
    if not results:
        sys.exit(1)
    for val in results:
        if val is None:
            continue
        if isinstance(val, bool):
            print("true" if val else "false")
        elif isinstance(val, (dict, list)):
            print(json.dumps(val))
        else:
            print(str(val))

if __name__ == "__main__":
    main()
"""

UCI_STUB = f"""#!{PY}
import os
import sys

args = [a for a in sys.argv[1:] if a != "-q"]
if len(args) >= 2 and args[0] == "get":
    key = args[1]
    repo = os.environ.get("STUB_UCI_REPO", "")
    match_key = os.environ.get("STUB_UCI_KEY", "gh_sysupgrade.main.repo")
    if repo and key == match_key:
        print(repo)
        sys.exit(0)
sys.exit(1)
"""

CURL_STUB = f"""#!{PY}
import base64
import json
import os
import sys

args = sys.argv[1:]
out_file = None
url = None
i = 0
while i < len(args):
    a = args[i]
    if a in ("-o", "--output") and i + 1 < len(args):
        out_file = args[i + 1]
        i += 2
    elif a in ("-H", "--header", "--connect-timeout", "--max-time", "--proto", "--proto-redir", "-A", "--user-agent") and i + 1 < len(args):
        i += 2
    elif a.startswith("-"):
        i += 1
    else:
        url = a
        i += 1

log_path = os.environ.get("STUB_CURL_LOG")
if log_path:
    with open(log_path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({{"url": url, "out": out_file, "args": args}}) + "\\n")

cfg_path = os.environ.get("STUB_CURL_CONFIG")
if not cfg_path or not os.path.exists(cfg_path):
    sys.stderr.write("stub curl: no config\\n")
    sys.exit(22)

routes = json.loads(open(cfg_path, "r", encoding="utf-8").read())
entry = routes.get(url)
if entry is None:
    sys.stderr.write(f"stub curl: unconfigured url {{url}}\\n")
    sys.exit(22)

if entry.get("write_partial") and out_file:
    with open(out_file, "wb") as fh:
        fh.write(b"partial-corrupt-data")

if entry.get("fail"):
    sys.stderr.write(entry.get("stderr", "curl failed") + "\\n")
    sys.exit(int(entry.get("exit_code", 22)))

if "body_b64" in entry:
    payload = base64.b64decode(entry["body_b64"])
elif "body" in entry:
    body = entry["body"]
    payload = body.encode("utf-8") if isinstance(body, str) else json.dumps(body).encode("utf-8")
else:
    payload = b""

if out_file:
    with open(out_file, "wb") as fh:
        fh.write(payload)
else:
    sys.stdout.buffer.write(payload)
"""

SYSUPGRADE_STUB = f"""#!{PY}
import json
import os
import sys

args = sys.argv[1:]
log_path = os.environ.get("STUB_SYSUPGRADE_LOG")
if log_path:
    with open(log_path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({{"args": args}}) + "\\n")

if "-T" in args:
    code = int(os.environ.get("STUB_SYSUPGRADE_TEST_EXIT", "0"))
    msg = os.environ.get("STUB_SYSUPGRADE_TEST_OUTPUT", "")
    if msg:
        stream = sys.stdout if code == 0 else sys.stderr
        stream.write(msg + "\\n")
    sys.exit(code)

sys.exit(0)
"""

DF_STUB = f"""#!{PY}
import os
import subprocess
import sys

avail_kb = os.environ.get("STUB_DF_AVAIL_KB")
if avail_kb is not None:
    total = int(avail_kb) + 1024
    print("Filesystem           1K-blocks      Used Available Use% Mounted on")
    print(f"tmpfs                {{total}}      1024 {{avail_kb}}   1% /tmp")
    sys.exit(0)

res = subprocess.run(["/usr/bin/df"] + sys.argv[1:])
sys.exit(res.returncode)
"""


def _write_exec(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)


class Sandbox:
    """Isolated test environment for executing the real POSIX sh rpcd backend."""

    def __init__(self, tmp_path: Path) -> None:
        self.base = tmp_path
        self.root = tmp_path / "root"
        self.tmp = tmp_path / "tmp"
        self.bin = tmp_path / "bin"
        self.curl_cfg = tmp_path / "curl_routes.json"
        self.curl_log = tmp_path / "curl.log"
        self.sysupgrade_log = tmp_path / "sysupgrade.log"

        for d in (
            self.root / "etc",
            self.root / "tmp" / "sysinfo",
            self.root / "proc",
            self.tmp,
            self.bin,
        ):
            d.mkdir(parents=True, exist_ok=True)

        _write_exec(self.bin / "jsonfilter", JSONFILTER_STUB)
        _write_exec(self.bin / "uci", UCI_STUB)
        _write_exec(self.bin / "curl", CURL_STUB)
        _write_exec(self.bin / "sysupgrade", SYSUPGRADE_STUB)
        _write_exec(self.bin / "df", DF_STUB)

        self.set_firmware_release()
        self.set_openwrt_release()
        self.set_board_name("friendlyarm,nanopi-r3s")
        self.set_mounts("rootfs / rootfs rw 0 0\n/dev/root / ext4 rw,noatime 0 0\n")
        self.set_curl_routes({})

        self.extra_env: dict[str, str] = {
            "STUB_UCI_REPO": "hunmar/nanopi-r3s-openwrt",
            "GH_SYSUPGRADE_FLASH_DELAY": "0",
        }

    def set_firmware_release(self, content: str | None = None) -> None:
        p = self.root / "etc" / "firmware-release"
        if content is None:
            content = textwrap.dedent(
                """\
                FIRMWARE_REPO="hunmar/nanopi-r3s-openwrt"
                FIRMWARE_TAG="r3s-25.12.5-20261201"
                OPENWRT_VERSION="25.12.5"
                BUILD_DATE="2026-12-01T03:00:00Z"
                BUILD_SHA="abcdef1234567890"
                TARGET_PROFILE="friendlyarm_nanopi-r3s"
                ROOTFS_TYPE="ext4"
                """
            )
        p.write_text(content, encoding="utf-8")

    def set_openwrt_release(self, content: str | None = None) -> None:
        p = self.root / "etc" / "openwrt_release"
        if content is None:
            content = textwrap.dedent(
                """\
                DISTRIB_ID='OpenWrt'
                DISTRIB_RELEASE='25.12.5'
                DISTRIB_REVISION='r28500-1234567890'
                DISTRIB_TARGET='rockchip/armv8'
                DISTRIB_ARCH='aarch64_generic'
                DISTRIB_DESCRIPTION='OpenWrt 25.12.5 r28500-1234567890'
                """
            )
        p.write_text(content, encoding="utf-8")

    def set_board_name(self, name: str) -> None:
        (self.root / "tmp" / "sysinfo" / "board_name").write_text(f"{name}\n", encoding="utf-8")

    def set_mounts(self, content: str) -> None:
        (self.root / "proc" / "mounts").write_text(content, encoding="utf-8")

    def set_curl_routes(self, routes: dict[str, Any]) -> None:
        self.curl_cfg.write_text(json.dumps(routes), encoding="utf-8")

    def run(
        self, *args: str, stdin_obj: dict[str, Any] | None = None, check_json: bool = True
    ) -> tuple[int, Any, str]:
        env = os.environ.copy()
        env["PATH"] = f"{self.bin}:{env.get('PATH', '/usr/bin:/bin')}"
        env["GH_SYSUPGRADE_ROOT"] = str(self.root)
        env["GH_SYSUPGRADE_TMP"] = str(self.tmp)
        env["GH_SYSUPGRADE_API_BASE"] = "https://api.github.com"
        env["STUB_CURL_CONFIG"] = str(self.curl_cfg)
        env["STUB_CURL_LOG"] = str(self.curl_log)
        env["STUB_SYSUPGRADE_LOG"] = str(self.sysupgrade_log)
        env.update(self.extra_env)

        stdin_data = json.dumps(stdin_obj) if stdin_obj is not None else ""
        proc = subprocess.run(
            [str(RPCD_SCRIPT), *args],
            input=stdin_data,
            text=True,
            capture_output=True,
            env=env,
            timeout=15,
        )
        if check_json:
            parsed = json.loads(proc.stdout)
            return proc.returncode, parsed, proc.stderr
        return proc.returncode, proc.stdout, proc.stderr


@pytest.fixture()
def sandbox(tmp_path: Path) -> Sandbox:
    return Sandbox(tmp_path)


# --- Static & Packaging Checks ---


def test_rpcd_script_exists_executable_and_valid_posix_sh() -> None:
    assert RPCD_SCRIPT.is_file(), f"Missing {RPCD_SCRIPT}"
    mode = RPCD_SCRIPT.stat().st_mode
    assert mode & stat.S_IXUSR, "rpcd script must be executable (0755)"
    assert mode & stat.S_IXGRP, "rpcd script must be group-executable (0755)"
    assert mode & stat.S_IXOTH, "rpcd script must be world-executable (0755)"

    first_line = RPCD_SCRIPT.read_text(encoding="utf-8").splitlines()[0]
    assert first_line == "#!/bin/sh", f"Expected #!/bin/sh shebang, got {first_line!r}"

    res = subprocess.run(["sh", "-n", str(RPCD_SCRIPT)], capture_output=True, text=True)
    assert res.returncode == 0, f"sh -n failed: {res.stderr}"


def test_acl_json_valid_and_grants_admin_ubus_permissions() -> None:
    assert ACL_FILE.is_file(), f"Missing {ACL_FILE}"
    data = json.loads(ACL_FILE.read_text(encoding="utf-8"))
    assert "luci-app-gh-sysupgrade" in data
    entry = data["luci-app-gh-sysupgrade"]
    assert entry.get("description")
    read_methods = set(entry["read"]["ubus"]["gh_sysupgrade"])
    write_methods = set(entry["write"]["ubus"]["gh_sysupgrade"])
    assert read_methods == {"status", "check", "download_status"}
    assert write_methods == {"download", "download_start", "flash"}


def test_menu_json_valid_and_registers_system_view() -> None:
    assert MENU_FILE.is_file(), f"Missing {MENU_FILE}"
    data = json.loads(MENU_FILE.read_text(encoding="utf-8"))
    assert "admin/system/gh-sysupgrade" in data
    item = data["admin/system/gh-sysupgrade"]
    assert item["title"] == "GitHub Sysupgrade"
    assert item["order"] == 75
    assert item["action"] == {"type": "view", "path": "system/gh-sysupgrade"}
    assert item["depends"]["acl"] == ["luci-app-gh-sysupgrade"]


def test_luci_js_view_valid_syntax_and_required_contracts() -> None:
    assert JS_VIEW_FILE.is_file(), f"Missing {JS_VIEW_FILE}"
    text = JS_VIEW_FILE.read_text(encoding="utf-8")
    for req in (
        "'use strict';",
        "'require view';",
        "'require rpc';",
        "'require ui';",
        "'require dom';",
        "gh_sysupgrade",
        "keep_settings",
    ):
        assert req in text, f"Expected {req!r} in LuCI JS view"

    res = subprocess.run(["node", "--check", str(JS_VIEW_FILE)], capture_output=True, text=True)
    assert res.returncode == 0, f"node --check failed: {res.stderr}"


# --- rpcd list & status ---


def test_rpcd_list_declares_all_methods(sandbox: Sandbox) -> None:
    rc, data, err = sandbox.run("list")
    assert rc == 0, err
    assert set(data.keys()) == {"status", "check", "download", "download_start", "download_status", "flash"}
    assert data["status"] == {}
    assert data["check"] == {}
    assert set(data["download"].keys()) == {"url", "sha256", "size"}
    assert set(data["download_start"].keys()) == {"url", "sha256", "size"}
    assert data["download_status"] == {}
    assert "keep_settings" in data["flash"]


def test_status_returns_installed_metadata_and_board_info(sandbox: Sandbox) -> None:
    rc, data, err = sandbox.run("call", "status")
    assert rc == 0, err
    assert data["ok"] is True
    assert data["repo"] == "hunmar/nanopi-r3s-openwrt"
    assert data["board_name"] == "friendlyarm,nanopi-r3s"
    assert data["rootfs_type"] == "ext4"
    assert data["staged"] is False
    assert data["installed"]["firmware_tag"] == "r3s-25.12.5-20261201"
    assert data["installed"]["openwrt_version"] == "25.12.5"
    assert data["installed"]["build_date"] == "2026-12-01T03:00:00Z"
    assert data["installed"]["build_sha"] == "abcdef1234567890"
    assert data["installed"]["distrib_release"] == "25.12.5"
    assert data["installed"]["distrib_target"] == "rockchip/armv8"


def test_status_rootfs_falls_back_to_firmware_release_when_proc_mounts_missing(
    sandbox: Sandbox,
) -> None:
    (sandbox.root / "proc" / "mounts").unlink()
    rc, data, err = sandbox.run("call", "status")
    assert rc == 0, err
    assert data["rootfs_type"] == "ext4"


def test_status_reports_staged_verified_image_and_detects_tampering(sandbox: Sandbox) -> None:
    img = sandbox.tmp / "gh-sysupgrade.img.gz"
    marker = sandbox.tmp / "gh-sysupgrade.verified"
    payload = b"valid-firmware-image-bytes"
    digest = hashlib.sha256(payload).hexdigest()
    img.write_bytes(payload)
    marker.write_text(f"{digest}\n", encoding="utf-8")

    rc, data, _ = sandbox.run("call", "status")
    assert rc == 0
    assert data["staged"] is True
    assert data["staged_sha256"] == digest

    # Tamper with image -> status must report staged=False
    img.write_bytes(b"tampered-image-bytes")
    rc, data2, _ = sandbox.run("call", "status")
    assert rc == 0
    assert data2["staged"] is False


# --- rpcd check ---


def _configure_release_routes(
    sandbox: Sandbox,
    *,
    tag: str = "r3s-25.12.6-20261220",
    openwrt_version: str = "25.12.6",
    board_name: str = "friendlyarm,nanopi-r3s",
    rootfs_type: str = "ext4",
    image_name: str = "openwrt-25.12.6-rockchip-armv8-friendlyarm_nanopi-r3s-ext4-sysupgrade.img.gz",
    image_url: str | None = None,
    image_sha256: str = "a" * 64,
    image_size: int = 35_000_000,
    release_notes: str = '## Changes\n- Bump to "25.12.6"\n- Path: C:\\test\\ok',
    include_manifest_asset: bool = True,
    manifest_fetch_fail: bool = False,
    api_fail: bool = False,
) -> tuple[str, str]:
    repo = sandbox.extra_env.get("STUB_UCI_REPO", "hunmar/nanopi-r3s-openwrt")
    api_url = f"https://api.github.com/repos/{repo}/releases/latest"
    manifest_url = f"https://github.com/{repo}/releases/download/{tag}/release-manifest.json"
    if image_url is None:
        image_url = f"https://github.com/{repo}/releases/download/{tag}/{image_name}"

    assets = []
    if include_manifest_asset:
        assets.append({"name": "release-manifest.json", "browser_download_url": manifest_url})

    manifest = {
        "tag": tag,
        "openwrt_version": openwrt_version,
        "build_date": "2026-12-20T03:00:00Z",
        "image_name": image_name,
        "image_url": image_url,
        "image_sha256": image_sha256,
        "image_size": image_size,
        "board_name": board_name,
        "rootfs_type": rootfs_type,
    }

    routes: dict[str, Any] = {}
    if api_fail:
        routes[api_url] = {"fail": True, "exit_code": 6, "stderr": "Could not resolve host"}
    else:
        routes[api_url] = {
            "body": {
                "tag_name": tag,
                "name": f"NanoPi R3S {tag}",
                "published_at": "2026-12-20T03:05:00Z",
                "body": release_notes,
                "html_url": f"https://github.com/{repo}/releases/tag/{tag}",
                "assets": assets,
            }
        }

    if manifest_fetch_fail:
        routes[manifest_url] = {"fail": True, "exit_code": 22, "stderr": "HTTP 404"}
    else:
        routes[manifest_url] = {"body": manifest}

    sandbox.set_curl_routes(routes)
    return api_url, image_url


def test_check_update_available_and_parses_manifest_and_notes(sandbox: Sandbox) -> None:
    _, image_url = _configure_release_routes(sandbox, tag="r3s-25.12.6-20261220")
    rc, data, err = sandbox.run("call", "check")
    assert rc == 0, err
    assert data["ok"] is True
    assert data["compatible"] is True
    assert data["update_available"] is True
    assert data["latest_tag"] == "r3s-25.12.6-20261220"
    assert data["installed_tag"] == "r3s-25.12.5-20261201"
    assert data["openwrt_version"] == "25.12.6"
    assert data["image_url"] == image_url
    assert data["image_sha256"] == "a" * 64
    assert data["image_size"] == 35_000_000
    assert '"25.12.6"' in data["release_notes"]
    assert "C:\\test\\ok" in data["release_notes"]
    assert data["error"] == ""
    assert (sandbox.tmp / "gh-sysupgrade.manifest.json").is_file()


def test_check_up_to_date_when_tags_match(sandbox: Sandbox) -> None:
    _configure_release_routes(sandbox, tag="r3s-25.12.5-20261201", openwrt_version="25.12.5")
    rc, data, err = sandbox.run("call", "check")
    assert rc == 0, err
    assert data["ok"] is True
    assert data["compatible"] is True
    assert data["update_available"] is False
    assert data["error"] == ""


def test_check_rejects_board_mismatch_and_clears_cache(sandbox: Sandbox) -> None:
    (sandbox.tmp / "gh-sysupgrade.manifest.json").write_text('{"stale":true}', encoding="utf-8")
    _configure_release_routes(sandbox, board_name="friendlyarm,nanopi-r5s")
    rc, data, err = sandbox.run("call", "check")
    assert rc == 0, err
    assert data["ok"] is False
    assert data["compatible"] is False
    assert data["update_available"] is False
    assert "board" in data["error"].lower()
    assert not (sandbox.tmp / "gh-sysupgrade.manifest.json").exists()


def test_check_rejects_rootfs_mismatch(sandbox: Sandbox) -> None:
    _configure_release_routes(sandbox, rootfs_type="squashfs")
    rc, data, err = sandbox.run("call", "check")
    assert rc == 0, err
    assert data["ok"] is False
    assert data["compatible"] is False
    assert data["update_available"] is False
    assert "rootfs" in data["error"].lower()


def test_check_handles_network_failure(sandbox: Sandbox) -> None:
    _configure_release_routes(sandbox, api_fail=True)
    rc, data, err = sandbox.run("call", "check")
    assert rc == 0, err
    assert data["ok"] is False
    assert data["compatible"] is False
    assert data["error"]


def test_check_handles_missing_manifest_asset(sandbox: Sandbox) -> None:
    _configure_release_routes(sandbox, include_manifest_asset=False)
    rc, data, err = sandbox.run("call", "check")
    assert rc == 0, err
    assert data["ok"] is False
    assert data["compatible"] is False
    assert "release-manifest.json" in data["error"]


def test_check_rejects_disallowed_manifest_image_url(sandbox: Sandbox) -> None:
    _configure_release_routes(sandbox, image_url="https://evil.example.com/firmware.img.gz")
    rc, data, err = sandbox.run("call", "check")
    assert rc == 0, err
    assert data["ok"] is False
    assert data["compatible"] is False
    assert "url" in data["error"].lower()


# --- rpcd download ---


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_download_happy_path_verifies_sha256_and_sysupgrade_t(sandbox: Sandbox) -> None:
    import base64

    payload = b"fake-ext4-sysupgrade-image-content" * 128
    digest = hashlib.sha256(payload).hexdigest()
    url = "https://github.com/hunmar/nanopi-r3s-openwrt/releases/download/r3s-25.12.6/img.gz"
    sandbox.set_curl_routes({url: {"body_b64": base64.b64encode(payload).decode("ascii")}})
    sandbox.extra_env["STUB_DF_AVAIL_KB"] = "524288"  # 512 MiB

    rc, data, err = sandbox.run(
        "call",
        "download",
        stdin_obj={"url": url, "sha256": digest, "size": len(payload)},
    )
    assert rc == 0, err
    assert data["ok"] is True
    assert data["verified"] is True
    assert data["sha256"] == digest
    assert (sandbox.tmp / "gh-sysupgrade.img.gz").read_bytes() == payload
    assert (sandbox.tmp / "gh-sysupgrade.verified").read_text(encoding="utf-8").strip() == digest
    assert not (sandbox.tmp / "gh-sysupgrade.lock").exists()

    su_calls = _read_jsonl(sandbox.sysupgrade_log)
    assert len(su_calls) == 1
    assert su_calls[0]["args"] == ["-T", str(sandbox.tmp / "gh-sysupgrade.img.gz")]


def test_download_accepts_objects_githubusercontent_and_cached_manifest(sandbox: Sandbox) -> None:
    import base64

    payload = b"objects-cdn-firmware-bytes" * 64
    digest = hashlib.sha256(payload).hexdigest()
    cdn_url = (
        "https://objects.githubusercontent.com/github-production-release-asset-2e65be/"
        "12345/img.gz?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Signature=abc123"
    )
    _configure_release_routes(
        sandbox,
        image_url=cdn_url,
        image_sha256=digest,
        image_size=len(payload),
    )
    routes = json.loads(sandbox.curl_cfg.read_text(encoding="utf-8"))
    routes[cdn_url] = {"body_b64": base64.b64encode(payload).decode("ascii")}
    sandbox.set_curl_routes(routes)
    sandbox.extra_env["STUB_DF_AVAIL_KB"] = "524288"

    rc_chk, chk, _ = sandbox.run("call", "check")
    assert rc_chk == 0 and chk["ok"] is True

    # Download with empty JSON object -> must use cached manifest
    rc_dl, dl, err = sandbox.run("call", "download", stdin_obj={})
    assert rc_dl == 0, err
    assert dl["ok"] is True
    assert dl["verified"] is True
    assert dl["sha256"] == digest


@pytest.mark.parametrize(
    "bad_url",
    [
        "https://evil.example.com/firmware.img.gz",
        "http://github.com/hunmar/nanopi-r3s-openwrt/releases/download/v1/img.gz",
        "https://github.com/otheruser/nanopi-r3s-openwrt/releases/download/v1/img.gz",
        "https://github.com/hunmar/nanopi-r3s-openwrt/releases/download/v1/../../evil",
        "https://github.com/hunmar/nanopi-r3s-openwrt/releases/download.evil.com/img.gz",
        "https://objects.githubusercontent.com.evil.com/img.gz",
        r"https://github.com/hunmar/nanopi-r3s-openwrt/releases/download/v1/img\evil.gz",
        r"https://objects.githubusercontent.com/path\evil/img.gz",
    ],
)
def test_download_rejects_disallowed_urls(sandbox: Sandbox, bad_url: str) -> None:
    sandbox.extra_env["STUB_DF_AVAIL_KB"] = "524288"
    rc, data, err = sandbox.run(
        "call",
        "download",
        stdin_obj={"url": bad_url, "sha256": "b" * 64, "size": 1024},
    )
    assert rc == 0, err
    assert data["ok"] is False
    assert "url" in data["error"].lower() or "allow" in data["error"].lower()
    assert _read_jsonl(sandbox.curl_log) == []
    assert not (sandbox.tmp / "gh-sysupgrade.img.gz").exists()
    assert not (sandbox.tmp / "gh-sysupgrade.lock").exists()


def test_download_rejects_low_tmp_space(sandbox: Sandbox) -> None:
    size = 40 * 1024 * 1024  # 40 MiB -> needs 2*40 + 32 = 112 MiB
    url = "https://github.com/hunmar/nanopi-r3s-openwrt/releases/download/r3s/img.gz"
    sandbox.extra_env["STUB_DF_AVAIL_KB"] = str(100 * 1024)  # only 100 MiB free

    rc, data, err = sandbox.run(
        "call",
        "download",
        stdin_obj={"url": url, "sha256": "c" * 64, "size": size},
    )
    assert rc == 0, err
    assert data["ok"] is False
    assert "space" in data["error"].lower()
    assert _read_jsonl(sandbox.curl_log) == []
    assert not (sandbox.tmp / "gh-sysupgrade.lock").exists()


def test_download_sha256_mismatch_deletes_image_and_releases_lock(sandbox: Sandbox) -> None:
    import base64

    payload = b"corrupted-or-wrong-payload"
    url = "https://github.com/hunmar/nanopi-r3s-openwrt/releases/download/r3s/img.gz"
    sandbox.set_curl_routes({url: {"body_b64": base64.b64encode(payload).decode("ascii")}})
    sandbox.extra_env["STUB_DF_AVAIL_KB"] = "524288"

    rc, data, err = sandbox.run(
        "call",
        "download",
        stdin_obj={"url": url, "sha256": "0" * 64, "size": len(payload)},
    )
    assert rc == 0, err
    assert data["ok"] is False
    assert "sha256" in data["error"].lower()
    assert not (sandbox.tmp / "gh-sysupgrade.img.gz").exists()
    assert not (sandbox.tmp / "gh-sysupgrade.verified").exists()
    assert not (sandbox.tmp / "gh-sysupgrade.lock").exists()
    assert _read_jsonl(sandbox.sysupgrade_log) == []


def test_download_sysupgrade_t_failure_deletes_image_and_releases_lock(sandbox: Sandbox) -> None:
    import base64

    payload = b"invalid-openwrt-image-format"
    digest = hashlib.sha256(payload).hexdigest()
    url = "https://github.com/hunmar/nanopi-r3s-openwrt/releases/download/r3s/img.gz"
    sandbox.set_curl_routes({url: {"body_b64": base64.b64encode(payload).decode("ascii")}})
    sandbox.extra_env["STUB_DF_AVAIL_KB"] = "524288"
    sandbox.extra_env["STUB_SYSUPGRADE_TEST_EXIT"] = "1"
    sandbox.extra_env["STUB_SYSUPGRADE_TEST_OUTPUT"] = "Image check failed: invalid header"

    rc, data, err = sandbox.run(
        "call",
        "download",
        stdin_obj={"url": url, "sha256": digest, "size": len(payload)},
    )
    assert rc == 0, err
    assert data["ok"] is False
    assert "sysupgrade" in data["error"].lower() or "validation" in data["error"].lower()
    assert not (sandbox.tmp / "gh-sysupgrade.img.gz").exists()
    assert not (sandbox.tmp / "gh-sysupgrade.verified").exists()
    assert not (sandbox.tmp / "gh-sysupgrade.lock").exists()


def test_download_network_failure_deletes_partial_file_and_releases_lock(sandbox: Sandbox) -> None:
    url = "https://github.com/hunmar/nanopi-r3s-openwrt/releases/download/r3s/img.gz"
    sandbox.set_curl_routes(
        {url: {"fail": True, "exit_code": 28, "write_partial": True, "stderr": "Operation timed out"}}
    )
    sandbox.extra_env["STUB_DF_AVAIL_KB"] = "524288"

    rc, data, err = sandbox.run(
        "call",
        "download",
        stdin_obj={"url": url, "sha256": "d" * 64, "size": 1024},
    )
    assert rc == 0, err
    assert data["ok"] is False
    assert not (sandbox.tmp / "gh-sysupgrade.img.gz").exists()
    assert not (sandbox.tmp / "gh-sysupgrade.verified").exists()
    assert not (sandbox.tmp / "gh-sysupgrade.lock").exists()


def test_download_rejects_concurrent_lock_without_removing_it(sandbox: Sandbox) -> None:
    lock_dir = sandbox.tmp / "gh-sysupgrade.lock"
    lock_dir.mkdir()
    url = "https://github.com/hunmar/nanopi-r3s-openwrt/releases/download/r3s/img.gz"
    sandbox.extra_env["STUB_DF_AVAIL_KB"] = "524288"

    rc, data, err = sandbox.run(
        "call",
        "download",
        stdin_obj={"url": url, "sha256": "e" * 64, "size": 1024},
    )
    assert rc == 0, err
    assert data["ok"] is False
    assert "progress" in data["error"].lower() or "lock" in data["error"].lower()
    assert lock_dir.is_dir(), "Existing lock held by another worker must NOT be removed"


# --- rpcd flash ---


def _stage_verified_image(sandbox: Sandbox, payload: bytes = b"verified-image-data") -> tuple[Path, str]:
    img = sandbox.tmp / "gh-sysupgrade.img.gz"
    marker = sandbox.tmp / "gh-sysupgrade.verified"
    digest = hashlib.sha256(payload).hexdigest()
    img.write_bytes(payload)
    marker.write_text(f"{digest}\n", encoding="utf-8")
    return img, digest


def _wait_for_sysupgrade_calls(log_path: Path, expected_count: int = 1, timeout: float = 3.0) -> list[dict[str, Any]]:
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        calls = _read_jsonl(log_path)
        if len(calls) >= expected_count:
            return calls
        time.sleep(0.05)
    return _read_jsonl(log_path)


def test_flash_defaults_to_keep_settings_true(sandbox: Sandbox) -> None:
    img, _ = _stage_verified_image(sandbox)
    rc, data, err = sandbox.run("call", "flash", stdin_obj={})
    assert rc == 0, err
    assert data["ok"] is True
    assert data["started"] is True
    assert data["keep_settings"] is True

    calls = _wait_for_sysupgrade_calls(sandbox.sysupgrade_log, 1)
    assert len(calls) == 1
    assert calls[0]["args"] == [str(img)]


def test_flash_explicit_keep_settings_true(sandbox: Sandbox) -> None:
    img, _ = _stage_verified_image(sandbox)
    rc, data, err = sandbox.run("call", "flash", stdin_obj={"keep_settings": True})
    assert rc == 0, err
    assert data["ok"] is True
    assert data["started"] is True
    assert data["keep_settings"] is True

    calls = _wait_for_sysupgrade_calls(sandbox.sysupgrade_log, 1)
    assert len(calls) == 1
    assert calls[0]["args"] == [str(img)]


def test_flash_keep_settings_false_passes_minus_n(sandbox: Sandbox) -> None:
    img, _ = _stage_verified_image(sandbox)
    rc, data, err = sandbox.run("call", "flash", stdin_obj={"keep_settings": False})
    assert rc == 0, err
    assert data["ok"] is True
    assert data["started"] is True
    assert data["keep_settings"] is False

    calls = _wait_for_sysupgrade_calls(sandbox.sysupgrade_log, 1)
    assert len(calls) == 1
    assert calls[0]["args"] == ["-n", str(img)]


def test_flash_refuses_missing_image(sandbox: Sandbox) -> None:
    rc, data, err = sandbox.run("call", "flash", stdin_obj={"keep_settings": True})
    assert rc == 0, err
    assert data["ok"] is False
    assert data["started"] is False
    assert data["error"]
    assert _read_jsonl(sandbox.sysupgrade_log) == []


def test_flash_refuses_unverified_image_without_marker(sandbox: Sandbox) -> None:
    (sandbox.tmp / "gh-sysupgrade.img.gz").write_bytes(b"unverified-image")
    rc, data, err = sandbox.run("call", "flash", stdin_obj={"keep_settings": True})
    assert rc == 0, err
    assert data["ok"] is False
    assert data["started"] is False
    assert _read_jsonl(sandbox.sysupgrade_log) == []


def test_flash_refuses_tampered_image(sandbox: Sandbox) -> None:
    img, _ = _stage_verified_image(sandbox, b"original-good-image")
    img.write_bytes(b"tampered-evil-image")

    rc, data, err = sandbox.run("call", "flash", stdin_obj={"keep_settings": True})
    assert rc == 0, err
    assert data["ok"] is False
    assert data["started"] is False
    assert "verif" in data["error"].lower() or "integrity" in data["error"].lower()
    assert _read_jsonl(sandbox.sysupgrade_log) == []


def test_flash_refuses_when_lock_held(sandbox: Sandbox) -> None:
    _stage_verified_image(sandbox)
    lock_dir = sandbox.tmp / "gh-sysupgrade.lock"
    lock_dir.mkdir()

    rc, data, err = sandbox.run("call", "flash", stdin_obj={"keep_settings": True})
    assert rc == 0, err
    assert data["ok"] is False
    assert data["started"] is False
    assert lock_dir.is_dir()
    assert _read_jsonl(sandbox.sysupgrade_log) == []


def test_end_to_end_check_download_status_flash_flow(sandbox: Sandbox) -> None:
    import base64

    payload = b"complete-end-to-end-sysupgrade-image" * 256
    digest = hashlib.sha256(payload).hexdigest()
    _, img_url = _configure_release_routes(
        sandbox,
        tag="r3s-25.12.6-20261220",
        image_sha256=digest,
        image_size=len(payload),
    )
    routes = json.loads(sandbox.curl_cfg.read_text(encoding="utf-8"))
    routes[img_url] = {"body_b64": base64.b64encode(payload).decode("ascii")}
    sandbox.set_curl_routes(routes)
    sandbox.extra_env["STUB_DF_AVAIL_KB"] = "524288"

    rc, chk, _ = sandbox.run("call", "check")
    assert rc == 0 and chk["ok"] is True and chk["update_available"] is True

    rc, dl, _ = sandbox.run(
        "call",
        "download",
        stdin_obj={"url": chk["image_url"], "sha256": chk["image_sha256"], "size": chk["image_size"]},
    )
    assert rc == 0 and dl["ok"] is True and dl["verified"] is True

    rc, st, _ = sandbox.run("call", "status")
    assert rc == 0 and st["staged"] is True and st["staged_sha256"] == digest

    rc, fl, _ = sandbox.run("call", "flash", stdin_obj={"keep_settings": True})
    assert rc == 0 and fl["ok"] is True and fl["started"] is True

    calls = _wait_for_sysupgrade_calls(sandbox.sysupgrade_log, 2)
    assert calls[0]["args"] == ["-T", str(sandbox.tmp / "gh-sysupgrade.img.gz")]
    assert calls[1]["args"] == [str(sandbox.tmp / "gh-sysupgrade.img.gz")]


# --- Edge Cases & Hardening ---


def test_download_rejects_newline_injection_in_url(sandbox: Sandbox) -> None:
    sandbox.extra_env["STUB_DF_AVAIL_KB"] = "524288"
    bad_url = (
        "https://github.com/hunmar/nanopi-r3s-openwrt/releases/download/v1/img.gz\n"
        "https://evil.example.com/payload"
    )
    rc, data, err = sandbox.run(
        "call",
        "download",
        stdin_obj={"url": bad_url, "sha256": "a" * 64, "size": 1024},
    )
    assert rc == 0, err
    assert data["ok"] is False
    assert _read_jsonl(sandbox.curl_log) == []


def test_status_handles_missing_firmware_release_and_uci_fallback(sandbox: Sandbox) -> None:
    (sandbox.root / "etc" / "firmware-release").unlink()
    sandbox.extra_env["STUB_UCI_REPO"] = ""
    rc, data, err = sandbox.run("call", "status")
    assert rc == 0, err
    assert data["ok"] is True
    assert data["repo"] == "hunmar/nanopi-r3s-openwrt"
    assert data["installed"]["firmware_tag"] == ""
    assert data["installed"]["openwrt_version"] == "25.12.5"


def test_check_handles_manifest_download_failure(sandbox: Sandbox) -> None:
    _configure_release_routes(sandbox, manifest_fetch_fail=True)
    rc, data, err = sandbox.run("call", "check")
    assert rc == 0, err
    assert data["ok"] is False
    assert data["compatible"] is False
    assert "release-manifest.json" in data["error"]


def test_busybox_toolchain_end_to_end_check_download_flash(tmp_path: Path) -> None:
    """Regression test: run full status/check/download/flash under BusyBox sh/awk/sed/wc/head/sha256sum."""
    import base64

    busybox = shutil.which("busybox")
    if busybox is None:
        pytest.skip("busybox not installed on test host")
        return

    sb = Sandbox(tmp_path)
    bb_dir = tmp_path / "busybox-bin"
    bb_dir.mkdir()
    for applet in ("sh", "awk", "sed", "wc", "head", "sha256sum"):
        (bb_dir / applet).symlink_to(busybox)

    def run_busybox(
        *args: str, stdin_obj: dict[str, Any] | None = None
    ) -> tuple[int, Any, str]:
        env = os.environ.copy()
        env["PATH"] = f"{sb.bin}:{bb_dir}:{env.get('PATH', '/usr/bin:/bin')}"
        env["GH_SYSUPGRADE_ROOT"] = str(sb.root)
        env["GH_SYSUPGRADE_TMP"] = str(sb.tmp)
        env["GH_SYSUPGRADE_API_BASE"] = "https://api.github.com"
        env["STUB_CURL_CONFIG"] = str(sb.curl_cfg)
        env["STUB_CURL_LOG"] = str(sb.curl_log)
        env["STUB_SYSUPGRADE_LOG"] = str(sb.sysupgrade_log)
        env.update(sb.extra_env)

        stdin_data = json.dumps(stdin_obj) if stdin_obj is not None else ""
        proc = subprocess.run(
            [str(bb_dir / "sh"), str(RPCD_SCRIPT), *args],
            input=stdin_data,
            text=True,
            capture_output=True,
            env=env,
            timeout=15,
        )
        return proc.returncode, json.loads(proc.stdout), proc.stderr

    payload = b"busybox-verified-sysupgrade-image" * 128
    digest = hashlib.sha256(payload).hexdigest()
    _, img_url = _configure_release_routes(
        sb,
        tag="r3s-25.12.6-20261220",
        image_sha256=digest,
        image_size=len(payload),
    )
    routes = json.loads(sb.curl_cfg.read_text(encoding="utf-8"))
    routes[img_url] = {"body_b64": base64.b64encode(payload).decode("ascii")}
    sb.set_curl_routes(routes)
    sb.extra_env["STUB_DF_AVAIL_KB"] = "524288"

    # 1. status under BusyBox
    rc, st0, err = run_busybox("call", "status")
    assert rc == 0, err
    assert st0["ok"] is True
    assert st0["board_name"] == "friendlyarm,nanopi-r3s"
    assert st0["rootfs_type"] == "ext4"

    # 2. check under BusyBox must accept valid GitHub release URLs
    rc, chk, err = run_busybox("call", "check")
    assert rc == 0, err
    assert chk["ok"] is True, f"BusyBox check failed: {chk}"
    assert chk["compatible"] is True
    assert chk["update_available"] is True
    assert chk["image_url"] == img_url

    # 3. download must reject backslash and path traversal URLs under BusyBox awk
    for bad_url in (
        r"https://github.com/hunmar/nanopi-r3s-openwrt/releases/download/r3s-25.12.6/img\evil.gz",
        "https://github.com/hunmar/nanopi-r3s-openwrt/releases/download/r3s-25.12.6/../../evil.gz",
    ):
        rc, bad_dl, err = run_busybox(
            "call",
            "download",
            stdin_obj={"url": bad_url, "sha256": digest, "size": len(payload)},
        )
        assert rc == 0, err
        assert bad_dl["ok"] is False, f"Expected rejection for {bad_url}"

    # 4. download happy path under BusyBox
    rc, dl, err = run_busybox(
        "call",
        "download",
        stdin_obj={"url": chk["image_url"], "sha256": chk["image_sha256"], "size": chk["image_size"]},
    )
    assert rc == 0, err
    assert dl["ok"] is True, f"BusyBox download failed: {dl}"
    assert dl["verified"] is True
    assert dl["sha256"] == digest

    # 5. status reports staged image under BusyBox
    rc, st1, err = run_busybox("call", "status")
    assert rc == 0, err
    assert st1["staged"] is True
    assert st1["staged_sha256"] == digest

    # 6. flash under BusyBox
    rc, fl, err = run_busybox("call", "flash", stdin_obj={"keep_settings": True})
    assert rc == 0, err
    assert fl["ok"] is True
    assert fl["started"] is True
    assert fl["keep_settings"] is True

    calls = _wait_for_sysupgrade_calls(sb.sysupgrade_log, 2)
    assert calls[0]["args"] == ["-T", str(sb.tmp / "gh-sysupgrade.img.gz")]
    assert calls[1]["args"] == [str(sb.tmp / "gh-sysupgrade.img.gz")]


def test_luci_js_view_distinguishes_check_failure_from_incompatibility() -> None:
    """Regression test: network/API check errors must render 'Check failed' / 'Error: ', not 'Incompatible'."""
    harness = textwrap.dedent(
        """\
        const fs = require('fs');
        const src = fs.readFileSync(process.argv[1], 'utf8')
            .replace(/^'require [^']+';\\s*$/gm, '');

        String.prototype.format = function(...args) {
            let i = 0;
            return this.replace(/%s/g, () => String(args[i++] ?? ''));
        };

        function E(tag, attrs, children) {
            return { tag, attrs: attrs || {}, children: Array.isArray(children) ? children : (children != null ? [children] : []) };
        }
        function _(s) { return s; }
        function textOf(node) {
            if (node == null) return '';
            if (typeof node === 'string' || typeof node === 'number') return String(node);
            return (node.children || []).map(textOf).join('');
        }
        function findButtons(node, out = []) {
            if (!node || typeof node !== 'object') return out;
            if (node.tag === 'button') out.push(node);
            for (const c of (node.children || [])) findButtons(c, out);
            return out;
        }

        const view = { extend: (obj) => obj };
        const rpc = { declare: (spec) => () => Promise.resolve(spec) };
        const ui = { createHandlerFn: () => () => {}, showModal: () => {}, hideModal: () => {}, addNotification: () => {} };
        const dom = { content: () => {} };

        const fn = new Function('view', 'rpc', 'ui', 'dom', 'E', '_', src);
        const inst = fn(view, rpc, ui, dom, E, _);

        const netErr = {
            ok: false,
            compatible: false,
            update_available: false,
            error: 'Failed to fetch latest release from GitHub API (https://api.github.com/repos/hunmar/nanopi-r3s-openwrt/releases/latest)'
        };
        const compatErr = {
            ok: false,
            compatible: false,
            update_available: false,
            latest_tag: 'r5s-25.12.6',
            image_name: 'openwrt-r5s.img.gz',
            image_url: 'https://github.com/hunmar/nanopi-r3s-openwrt/releases/download/r5s-25.12.6/openwrt-r5s.img.gz',
            image_sha256: 'a'.repeat(64),
            image_size: 35000000,
            manifest_board_name: 'friendlyarm,nanopi-r5s',
            manifest_rootfs_type: 'ext4',
            error: "Incompatible board: manifest is for 'friendlyarm,nanopi-r5s', router is 'friendlyarm,nanopi-r3s'"
        };
        const urlCompatErr = {
            ok: false,
            compatible: false,
            update_available: false,
            latest_tag: 'r3s-25.12.6',
            image_name: 'openwrt-r3s.img.gz',
            image_url: 'https://evil.example.com/firmware.img.gz',
            image_sha256: 'a'.repeat(64),
            image_size: 35000000,
            manifest_board_name: 'friendlyarm,nanopi-r3s',
            manifest_rootfs_type: 'ext4',
            error: 'Image URL is not from an allowlisted GitHub host'
        };
        const updateOk = {
            ok: true,
            compatible: true,
            update_available: true,
            latest_tag: 'r3s-25.12.6',
            image_name: 'openwrt-r3s.img.gz',
            image_url: 'https://github.com/hunmar/nanopi-r3s-openwrt/releases/download/r3s-25.12.6/openwrt-r3s.img.gz',
            image_sha256: 'a'.repeat(64),
            image_size: 35000000,
            manifest_board_name: 'friendlyarm,nanopi-r3s',
            manifest_rootfs_type: 'ext4',
            error: ''
        };
        const upToDateOk = Object.assign({}, updateOk, { update_available: false });

        function flashDisabled(checkObj) {
            const btns = findButtons(inst.renderActionsSection(checkObj));
            const flashBtn = btns.find((b) => textOf(b).includes('Flash'));
            return Boolean(flashBtn && flashBtn.attrs && flashBtn.attrs.disabled);
        }

        const out = {
            netBadge: textOf(inst.renderStatusBadge(netErr)),
            netSection: textOf(inst.renderLatestSection(netErr)),
            netFlashDisabled: flashDisabled(netErr),
            compatBadge: textOf(inst.renderStatusBadge(compatErr)),
            compatSection: textOf(inst.renderLatestSection(compatErr)),
            compatFlashDisabled: flashDisabled(compatErr),
            urlCompatBadge: textOf(inst.renderStatusBadge(urlCompatErr)),
            urlCompatSection: textOf(inst.renderLatestSection(urlCompatErr)),
            updateBadge: textOf(inst.renderStatusBadge(updateOk)),
            updateFlashDisabled: flashDisabled(updateOk),
            upToDateBadge: textOf(inst.renderStatusBadge(upToDateOk)),
        };
        process.stdout.write(JSON.stringify(out));
        """
    )

    res = subprocess.run(
        ["node", "-e", harness, str(JS_VIEW_FILE)],
        capture_output=True,
        text=True,
        check=True,
    )
    out = json.loads(res.stdout)

    # Network/API error -> Check failed + Error: (NOT Incompatible / Safety Check Failed)
    assert out["netBadge"] == "Check failed"
    assert "Error: Failed to fetch latest release" in out["netSection"]
    assert "Safety Check Failed" not in out["netSection"]
    assert out["netFlashDisabled"] is True

    # Manifest board mismatch -> Incompatible + Safety Check Failed
    assert out["compatBadge"] == "Incompatible"
    assert "Safety Check Failed: Incompatible board" in out["compatSection"]
    assert out["compatFlashDisabled"] is True

    # Manifest disallowed URL -> Incompatible + Safety Check Failed
    assert out["urlCompatBadge"] == "Incompatible"
    assert "Safety Check Failed: Image URL is not from an allowlisted GitHub host" in out["urlCompatSection"]

    # Compatible states
    assert out["updateBadge"] == "Update available"
    assert out["updateFlashDisabled"] is False
    assert out["upToDateBadge"] == "Up to date"





