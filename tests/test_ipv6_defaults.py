"""Regression tests for dual-stack IPv6 overlay defaults and documentation."""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_r3s_sysctl_enables_wan_accept_ra_2_for_forwarding() -> None:
    sysctl = REPO_ROOT / "files" / "etc" / "sysctl.d" / "99-r3s-perf.conf"
    assert sysctl.is_file()
    txt = sysctl.read_text(encoding="utf-8")
    assert "net.ipv6.conf.eth0.accept_ra = 2" in txt
    assert "net.ipv6.conf.br-lan.accept_ra" not in txt


def test_ipv6_runbook_exists_and_documents_safety_gates() -> None:
    doc = REPO_ROOT / "docs" / "ipv6-dual-stack.md"
    assert doc.is_file()
    txt = doc.read_text(encoding="utf-8")
    assert "accept_ra = 2" in txt
    assert "Block-LAN-DoH-IPs6" in txt
    assert "no `masq6`" in txt
    assert "Rollback" in txt
    assert "dns_ipv6" in txt
