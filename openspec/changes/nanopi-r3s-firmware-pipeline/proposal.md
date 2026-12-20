# Proposal: Automated NanoPi R3S OpenWrt Firmware Pipeline & LuCI One-Click Updater

## Why

The FriendlyElec NanoPi R3S router currently runs OpenWrt `24.10.1` (April 2025, `opkg`, kernel `6.6.86`) with accumulated manual scripts, duplicate resize entries, and mixed OpenWrt + ImmortalWrt feeds. Upgrading manually across OpenWrt releases—especially `24.10` (`opkg`) → `25.12` (`apk`)—is tedious and risks losing critical configs (such as `/etc/tailscale-proxy/config.yaml`) or dragging stale legacy workarounds forward.

We need a clean, zero-secret public repository (`hunmar/nanopi-r3s-openwrt`) that builds a minimal, near-stock OpenWrt `25.12.x` firmware image on GitHub Actions, automatically tracks upstream `25.12.x` minor releases and `nikki` updates, publishes checksummed GitHub Releases, and embeds a native LuCI one-click updater (`System → GitHub Sysupgrade`) requiring zero external servers.

## What Changes

1. **Reproducible OpenWrt `25.12.x` ImageBuilder Pipeline (`image-builder`):**
   - Build `friendlyarm_nanopi-r3s` (`rockchip/armv8`, `aarch64_generic`, `ext4-sysupgrade.img.gz`) using official OpenWrt `25.12.x` ImageBuilder (`apk`-based) with `CONFIG_TARGET_ROOTFS_PARTSIZE=1024` (1 GiB ready-to-use rootfs out of the box—eliminating multi-reboot partition resize hacks).
   - Keep package sources minimal and clean: official OpenWrt `25.12.x` feeds + signed `nikki` `openwrt-25.12` feed + official `jerrykuku/luci-theme-argon` `.apk` asset (no ImmortalWrt feed mixing, no `luci-app-cpufreq`, no `gcc`/`make`/`git`/`parted`/`resize2fs`/`losetup`).
   - Replace `dnsmasq` with `dnsmasq-full` and stamp `/etc/firmware-release` build metadata inside every image.
2. **Upstream Tracking & Release Automation (`upstream-automation`):**
   - GitHub Actions workflow triggered weekly (cron), on `workflow_dispatch`, and on tags; push/PR CI runs linting, secret scan, and unit tests.
   - Resolves the latest `25.12.x` release from `downloads.openwrt.org/.versions.json` while never auto-jumping to a new major series (`26.x`); opens/updates a deduplicated GitHub Issue when a newer major series appears.
   - Publishes GitHub Releases with `sysupgrade.img.gz`, `sha256sums.txt`, `packages-manifest.txt`, and `release-manifest.json`.
3. **Native LuCI One-Click Updater (`luci-gh-updater`):**
   - Lightweight native LuCI view (`System → GitHub Sysupgrade`) + `rpcd` ubus backend + ACL embedded in the image.
   - Queries GitHub Releases API (`releases/latest`) directly from the router (zero external servers, no auth token required for public repo).
   - Displays installed vs. latest version metadata and changelog, checks `board_name`/`rootfs_type` and `/tmp` space, verifies `sha256sum` + `sysupgrade -T`, and flashes with `Keep settings` enabled by default.
4. **Minimal Zero-Secret Router Overlay & Safe Migration (`router-overlay`):**
   - Embeds only the three genuinely active customizations: `/etc/init.d/tailscale-proxy`, `/etc/init.d/tailscale` with optional UCI `option proxy` support, `/etc/sysctl.d/99-tailscale-exit-node.conf`, plus a clean deduplicated `/etc/sysupgrade.conf` and `/etc/config/gh_sysupgrade`.
   - Explicitly drops obsolete legacy hacks (`wan-1g-guard`, `/etc/init.d/nikki` custom curl hook, `home-ops-nikki-update`, `70-rootpt-resize`/`80-rootfs-resize`, `40-clash_rules`).
   - Provides a safe pre-upgrade backup and `24.10.1 → 25.12.x` migration runbook.

## Capabilities

### New Capabilities
- `image-builder`: Reproducible OpenWrt `25.12.x` ImageBuilder build scripts, minimal package/feed definitions, `1024 MiB` ext4 rootfs sizing, and `/etc/firmware-release` stamping.
- `upstream-automation`: GitHub Actions CI/CD for weekly + on-demand builds, `25.12.x` minor-version auto-resolution, major-branch guard, and GitHub Release + `release-manifest.json` publishing.
- `luci-gh-updater`: Native LuCI frontend (`System → GitHub Sysupgrade`), `rpcd` backend, ACL, SHA256 + `sysupgrade -T` verification, and safe one-click flash flow.
- `router-overlay`: Minimal zero-secret `files/` rootfs overlay (`tailscale-proxy`, proxy-aware `tailscale` init, `99-tailscale-exit-node.conf`, clean `/etc/sysupgrade.conf`) and `24.10.1 → 25.12.x` migration runbook.

## Non-Goals

- Storing any private credentials, VPN subscriptions, Tailscale keys, SSH private keys, WireGuard keys, or private hostnames/WAN IPs in the public repository (strict zero-secret invariant).
- Mixing ImmortalWrt package feeds into OpenWrt.
- Carrying forward obsolete host scripts (`wan-1g-guard`, `home-ops-nikki-update`, `/etc/init.d/nikki` patches, `70/80-root*-resize`, `40-clash_rules`).
- Automatically flashing the live router from CI.

## Impact

- New public GitHub repository: `hunmar/nanopi-r3s-openwrt` (local workspace `/root/nanopi-r3s-openwrt`).
- No live router mutation occurs during pipeline creation; once the first `25.12.6` release is verified on GitHub, the operator can migrate once using `docs/migration-24.10-to-25.12.md` and upgrade via one click in LuCI thereafter.
