"""Regression tests for Wave 2 hardening additions (async download, getent shim, R3S tuning)."""

from __future__ import annotations

import base64
import hashlib
import os
import stat
import subprocess
import time
from pathlib import Path

from test_gh_sysupgrade import Sandbox

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_async_download_start_and_status_with_release_assets_host(tmp_path: Path) -> None:
    sb = Sandbox(tmp_path)
    img_bytes = b"OPENWRT_ASYNC_FIRMWARE_IMAGE_" * 128
    sha = hashlib.sha256(img_bytes).hexdigest()
    url = "https://release-assets.githubusercontent.com/github-production-release-asset/12345/r3s.img.gz"
    sb.set_curl_routes({url: {"body_b64": base64.b64encode(img_bytes).decode("ascii")}})
    sb.extra_env["STUB_DF_AVAIL_KB"] = "524288"

    rc, start_res, err = sb.run(
        "call", "download_start",
        stdin_obj={"url": url, "sha256": sha, "size": len(img_bytes)},
    )
    assert rc == 0, err
    assert start_res["ok"] is True
    assert start_res["started"] is True

    final = None
    for _ in range(40):
        rc, st, err = sb.run("call", "download_status")
        assert rc == 0, err
        if st["state"] in ("ready", "error"):
            final = st
            break
        time.sleep(0.1)

    assert final is not None
    assert final["ok"] is True, final
    assert final["state"] == "ready"
    assert final["verified"] is True
    assert final["sha256"] == sha
    assert final["downloaded_bytes"] == len(img_bytes)


def test_stale_pid_lock_is_reclaimed(tmp_path: Path) -> None:
    sb = Sandbox(tmp_path)
    lock_dir = sb.tmp / "gh-sysupgrade.lock"
    lock_dir.mkdir(parents=True)
    (lock_dir / "pid").write_text("999999\n", encoding="utf-8")

    img_bytes = b"STALE_LOCK_RECOVERY_" * 64
    sha = hashlib.sha256(img_bytes).hexdigest()
    url = "https://github.com/hunmar/nanopi-r3s-openwrt/releases/download/v2/r3s.img.gz"
    sb.set_curl_routes({url: {"body_b64": base64.b64encode(img_bytes).decode("ascii")}})
    sb.extra_env["STUB_DF_AVAIL_KB"] = "524288"

    rc, res, err = sb.run(
        "call", "download",
        stdin_obj={"url": url, "sha256": sha, "size": len(img_bytes)},
    )
    assert rc == 0, err
    assert res["ok"] is True
    assert res["verified"] is True


def test_getent_shim_is_executable_and_resolves_root() -> None:
    getent = REPO_ROOT / "files" / "usr" / "bin" / "getent"
    assert getent.is_file()
    assert os.stat(getent).st_mode & stat.S_IXUSR
    res = subprocess.run([str(getent), "passwd", "root"], capture_output=True, text=True)
    assert res.returncode == 0
    assert res.stdout.startswith("root:")
    miss = subprocess.run([str(getent), "passwd", "nonexistent_user_xyz_999"], capture_output=True, text=True)
    assert miss.returncode == 2


def test_r3s_perf_sysctl_and_hotplug_tuning_present_and_valid() -> None:
    sysctl = REPO_ROOT / "files" / "etc" / "sysctl.d" / "99-r3s-perf.conf"
    hotplug = REPO_ROOT / "files" / "etc" / "hotplug.d" / "iface" / "95-r3s-net-tuning"
    assert sysctl.is_file()
    txt = sysctl.read_text(encoding="utf-8")
    assert "net.core.rmem_max = 8388608" in txt
    assert "net.ipv4.tcp_congestion_control = bbr" in txt
    assert "net.netfilter.nf_conntrack_max = 131072" in txt

    assert hotplug.is_file()
    assert os.stat(hotplug).st_mode & stat.S_IXUSR
    res = subprocess.run(["sh", "-n", str(hotplug)], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
