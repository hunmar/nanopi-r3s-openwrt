# Design: NanoPi R3S OpenWrt 25.12.x Firmware Pipeline & LuCI Updater

## 1. Architecture Overview

```
downloads.openwrt.org/.versions.json ──┐
nikkinikki.pages.dev/openwrt-25.12  ───┼──► GitHub Actions (weekly + manual)
jerrykuku/luci-theme-argon releases ───┘        │
                                                ▼
                                        OpenWrt 25.12.x ImageBuilder
                                        (1024 MiB ext4 rootfs, pure OpenWrt + nikki + argon)
                                        + minimal files/ overlay + LuCI updater
                                                │
                                                ▼
                                        GitHub Release (public repo)
                                        - sysupgrade.img.gz
                                        - release-manifest.json
                                        - sha256sums.txt
                                        - packages-manifest.txt
                                                ▲
                                                │ HTTPS (no token, no proxy server)
                                        NanoPi R3S (LuCI → System → GitHub Sysupgrade)
                                        - rpcd ubus backend (`gh_sysupgrade`)
                                        - download -> sha256 -> sysupgrade -T -> flash
```

## 2. Repository Layout & Disjoint File Ownership

To allow parallel implementation in isolated Kanban worktrees with zero merge conflicts, file ownership is partitioned cleanly across tasks:

- **Task 1.1 (`config/` + `scripts/resolve_upstream.py` + `scripts/check_secrets.py` + `tests/test_upstream_and_secrets.py`):**
  - `config/build.env` (`OPENWRT_SERIES=25.12`, `TARGET=rockchip`, `SUBTARGET=armv8`, `PROFILE=friendlyarm_nanopi-r3s`, `ROOTFS_TYPE=ext4`, `ROOTFS_PARTSIZE_MB=1024`, `FIRMWARE_REPO=hunmar/nanopi-r3s-openwrt`)
  - `config/packages.txt` (curated minimal package list with `-dnsmasq` and `+dnsmasq-full`, zero ImmortalWrt packages, no `gcc`/`make`/`git`/`parted`/`resize2fs`/`losetup`)
  - `config/feeds.json` (Nikki `openwrt-25.12` signed feed + Jerrykuku `luci-theme-argon` latest `.apk` release metadata)
  - `scripts/resolve_upstream.py` — resolves latest `25.12.x` from `.versions.json`, checks ImageBuilder URL, detects newer major series.
  - `scripts/check_secrets.py` — scans tracked files & overlay for forbidden secret patterns / private domains / WAN IPs.
- **Task 1.2 (`scripts/build_image.sh` + `scripts/generate_manifest.py` + `tests/test_build_scripts.py`):**
  - Downloads and verifies ImageBuilder `tar.zst` against upstream `sha256sums`.
  - Configures the signed `nikki` `openwrt-25.12` `apk` repository + public key and downloads `luci-theme-argon` `.apk` into ImageBuilder's local packages directory.
  - Stages `files/` into a temporary overlay and stamps `/etc/firmware-release` (stock `nikki` init script remains completely unmodified).
  - Invokes `make image PROFILE=friendlyarm_nanopi-r3s PACKAGES=... FILES=... ROOTFS_PARTSIZE=1024` (and sets `CONFIG_TARGET_ROOTFS_PARTSIZE=1024` in `.config` so the generated `ext4-sysupgrade.img.gz` has 1 GiB rootfs immediately).
  - Emits `release-manifest.json`, `sha256sums.txt`, and `packages-manifest.txt`.
- **Task 1.3 (`files/` minimal router overlay + `docs/migration-24.10-to-25.12.md` + `tests/test_overlay.py`):**
  - `files/etc/sysupgrade.conf` (clean, deduplicated: `/etc/tailscale-proxy/`, `/etc/nikki/mixin.yaml`, `/etc/nikki/profiles/`, `/etc/nikki/local-providers/`).
  - `files/etc/init.d/tailscale-proxy` (procd service `START=79` running `/usr/bin/mihomo -d /etc/tailscale-proxy`).
  - `files/etc/init.d/tailscale` (`START=80`, supports optional UCI `settings.proxy` and `settings.no_proxy` with RFC1918 + CGNAT default `NO_PROXY`, keeping Tailscale independent of Nikki).
  - `files/etc/sysctl.d/99-tailscale-exit-node.conf` (`net.ipv4.ip_forward=1`, `net.ipv6.conf.all.forwarding=1`).
  - `files/etc/config/gh_sysupgrade` (default UCI config pointing to `hunmar/nanopi-r3s-openwrt`).
  - `docs/migration-24.10-to-25.12.md` (safe step-by-step migration & rollback runbook).
- **Task 1.4 (`luci-app-gh-sysupgrade` under `files/usr/libexec/rpcd/gh_sysupgrade`, `files/usr/share/rpcd/acl.d/luci-app-gh-sysupgrade.json`, `files/usr/share/luci/menu.d/luci-app-gh-sysupgrade.json`, `files/www/luci-static/resources/view/system/gh-sysupgrade.js`, `tests/test_gh_sysupgrade.py`):**
  - Self-contained POSIX shell `rpcd` script using `curl`, `jsonfilter`, `sha256sum`, `sysupgrade -T`, `df`, and atomic `mkdir` lock.
  - Methods: `status`, `check`, `download`, `flash`.
  - Clean LuCI JS view (`LuCI 25.12` native API) under `System → GitHub Sysupgrade` with single-flow **Check → Download & Verify → Flash Firmware** UX and clear progress/error reporting.
- **Task 1.5 (`.github/workflows/build-release.yml` + `.github/workflows/ci.yml` + `README.md`):**
  - `ci.yml`: runs on push/PR (`pytest`, `check_secrets.py`, `sh -n`, `node --check` on LuCI JS, JSON/YAML validation).
  - `build-release.yml`: runs weekly (Sunday 03:00 UTC) + `workflow_dispatch` (with optional `openwrt_version` override and `publish_release` boolean), runs tests + secret scan, builds real NanoPi R3S `25.12.x` image, verifies artifacts, publishes GitHub Release with `release-manifest.json`, and checks for newer major OpenWrt series to open/update a deduplicated tracking issue.
- **Task 1.6 (Integration, Real GitHub Repo Setup & End-to-End CI Build Verification):**
  - Integrate all verified worktree branches onto `main`, run full local test suite, create public GitHub repo `hunmar/nanopi-r3s-openwrt`, push `main`, trigger real `workflow_dispatch` build on GitHub Actions, verify real `25.12.6` `ext4-sysupgrade.img.gz` + `release-manifest.json` + GitHub Release are produced cleanly and pass all checks.

## 3. Key Tradeoffs & Risk Mitigations

1. **Zero legacy cruft ("без костылей"):**
   - Dropped `/etc/init.d/nikki` hook & `home-ops-nikki-update` (superseded by Mihomo HTTP provider `homeops-3xui` on 2026-12-09).
   - Dropped `wan-1g-guard` (disabled on live router; `eth0` auto-negotiates `1000Mb/s Full` cleanly).
   - Dropped `70-rootpt-resize` / `80-rootfs-resize` + `parted`/`resize2fs`/`losetup` in favor of `CONFIG_TARGET_ROOTFS_PARTSIZE=1024` (single clean reboot on upgrade, ~8x headroom over the ~120 MiB system footprint).
   - Dropped ImmortalWrt feed mixing & `luci-app-cpufreq` (kernel `6.12` `schedutil` handles RK3566 frequency scaling natively).
2. **Keeping Tailscale resilient across Nikki outages:**
   - `tailscale-proxy` (`S79tailscale-proxy`) + optional `option proxy` in `/etc/init.d/tailscale` is the single live recovery customization worth keeping so remote Tailscale SSH survives Nikki issues.
3. **Security of one-click LuCI flasher:**
   - Strictly allowlists GitHub HTTPS download URLs, verifies SHA256 against `release-manifest.json`, checks `board_name` and `rootfs_type`, runs `sysupgrade -T` before flashing, uses atomic locking, and gates all ubus RPCs behind LuCI admin ACLs.
