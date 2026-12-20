# router-overlay Specification

## Purpose

Maintain a minimal secret-free router rootfs overlay (Tailscale recovery proxy, sysctl forwarding, clean sysupgrade.conf) and safe 24.10 -> 25.12 migration runbook.

## Requirements

### Requirement: Minimal Secret-Free Router System Overlay
The repository SHALL maintain a minimal `files/` overlay containing only genuinely active router customizations without embedding any secrets, credentials, or obsolete host scripts.

#### Scenario: Clean sysupgrade preservation contract
- **WHEN** a router running this image performs `sysupgrade` with keep-settings enabled
- **THEN** `/etc/sysupgrade.conf` preserves `/etc/tailscale-proxy/`, `/etc/nikki/mixin.yaml`, `/etc/nikki/profiles/`, and `/etc/nikki/local-providers/`
- **AND** `/etc/sysupgrade.conf` MUST NOT contain duplicate lines, `/etc/init.d/nikki`, `wan-1g-guard`, `home-ops-nikki-update`, `subscription-fetch`, or `root*-resize` entries

#### Scenario: Active Tailscale recovery services and sysctl embedded cleanly
- **WHEN** the image is built from `files/`
- **THEN** `/etc/init.d/tailscale-proxy` (procd service running `/usr/bin/mihomo -d /etc/tailscale-proxy` at `START=79`) is embedded with executable permissions
- **AND** `/etc/init.d/tailscale` (`START=80`) reads optional UCI `settings.proxy` and `settings.no_proxy` (defaulting `NO_PROXY` to `127.0.0.1,localhost,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,100.64.0.0/10`) without hard-coding private LAN subnets
- **AND** `/etc/sysctl.d/99-tailscale-exit-node.conf` enables IPv4 and IPv6 forwarding (`net.ipv4.ip_forward=1`, `net.ipv6.conf.all.forwarding=1`)
- **AND** `/etc/config/gh_sysupgrade` provides default repository settings pointing to `hunmar/nanopi-r3s-openwrt`
- **AND** obsolete legacy scripts (`wan-1g-guard`, `70-rootpt-resize`, `80-rootfs-resize`, `home-ops-nikki-update`, `40-clash_rules`) MUST NOT exist in `files/`

### Requirement: Safe Migration Runbook from 24.10.1 (opkg) to 25.12.x (apk)
The repository SHALL include a documented, verifiable migration checklist for the one-time jump from OpenWrt `24.10.1` (`opkg`) to `25.12.x` (`apk`).

#### Scenario: Operator executes pre-flight backup and cleanup before first flash
- **WHEN** the operator follows `docs/migration-24.10-to-25.12.md`
- **THEN** it creates a full `sysupgrade -b` archive plus explicit off-router backup of `/etc/tailscale-proxy/`, `/etc/nikki/`, `/etc/config/`, `/etc/tailscale/`, and `/etc/dropbear/`
- **AND** replaces the live `24.10.1` router's `/etc/sysupgrade.conf` with the clean preservation list (adding `/etc/tailscale-proxy/` and removing `/etc/init.d/nikki`, `wan-1g-guard`, `home-ops-nikki-update`, `subscription-fetch*`, and duplicate `root*-resize` entries) before flashing
- **AND** defines post-flash verification checks (WAN 1G link, Nikki transparent proxy, Tailscale + `tailscale-proxy`, DNS `api.eu-pet.com`, LuCI `GitHub Sysupgrade` status)
