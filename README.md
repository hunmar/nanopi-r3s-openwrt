# NanoPi R3S OpenWrt 25.12.x Firmware Pipeline

Automated, reproducible OpenWrt **`25.12.x`** (`apk`-based) firmware build pipeline and native LuCI one-click updater for the **FriendlyElec NanoPi R3S** (`rockchip/armv8`, profile `friendlyarm_nanopi-r3s`).

## Architecture

```text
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
                                        - *-ext4-sysupgrade.img.gz
                                        - release-manifest.json
                                        - sha256sums.txt
                                        - packages-manifest.txt
                                                ▲
                                                │ HTTPS (no token, no external server)
                                        NanoPi R3S (LuCI → System → GitHub Sysupgrade)
                                        - rpcd ubus backend (`gh_sysupgrade`)
                                        - download → sha256sum → sysupgrade -T → flash
```

### Key Properties
- **Official OpenWrt `25.12.x` ImageBuilder (`apk`):** Downloads and verifies upstream `openwrt-imagebuilder-<ver>-rockchip-armv8.Linux-x86_64.tar.zst` against upstream `sha256sums` before assembly.
- **1024 MiB `ext4` rootfs out of the box:** Built with `CONFIG_TARGET_ROOTFS_PARTSIZE=1024` so upgrades complete in a single reboot without multi-reboot partition resize hacks.
- **Pinned `25.12.x` minor tracking with major-branch guard:** Weekly builds automatically track new `25.12.x` service releases while refusing to auto-jump across major series (e.g. `26.x`). When a newer major OpenWrt series appears, CI opens or updates a single deduplicated GitHub Issue for manual review.
- **Embedded build metadata:** Every image stamps `/etc/firmware-release` matching the published `release-manifest.json`.

## Included Packages & Minimal Overlay

Package selection is defined in `config/packages.txt` and third-party sources in `config/feeds.json`:

| Category | Packages / Sources |
|---|---|
| **DNS** | `dnsmasq-full` (replaces base `dnsmasq`) |
| **Web UI** | `luci`, `luci-theme-argon` (official `.apk` from `jerrykuku/luci-theme-argon`), `luci-app-upnp`, `miniupnpd-nftables`, built-in `System → GitHub Sysupgrade` |
| **Proxy & Mesh** | `nikki`, `luci-app-nikki` (signed `openwrt-25.12` feed, stock init unmodified), `tailscale`, `kmod-tun` |
| **Operations & Diagnostics** | `openssh-sftp-server`, `curl`, `ca-bundle`, `bash`, `htop`, `nano`, `ethtool`, `mtr-json`, `tcpdump-mini`, `ip-full` |

**Explicitly excluded:** ImmortalWrt feed mixing, `luci-app-cpufreq`, `gcc`, `make`, `git`, `parted`, `resize2fs`, `losetup`, and legacy resize/polling hooks.

The minimal `files/` overlay embeds only active router customizations:
- `/etc/init.d/tailscale-proxy` (`START=79`, runs `/usr/bin/mihomo -d /etc/tailscale-proxy`)
- `/etc/init.d/tailscale` (`START=80`, supports optional UCI `settings.proxy` and `settings.no_proxy` so Tailscale recovery stays independent of Nikki)
- `/etc/sysctl.d/99-tailscale-exit-node.conf` (IPv4/IPv6 forwarding)
- `/etc/sysupgrade.conf` (clean, deduplicated preservation list for `/etc/tailscale-proxy/`, `/etc/nikki/mixin.yaml`, `/etc/nikki/profiles/`, `/etc/nikki/local-providers/`)
- `/etc/config/gh_sysupgrade` (default repository pointer `hunmar/nanopi-r3s-openwrt`)

## Zero-Secret Public Repository Invariant

This repository is public and strictly enforces a **zero-secret invariant**:
- No private keys, SSH keys, WireGuard keys, Tailscale auth/API keys, GitHub tokens, VPN subscription URLs, or personal WAN IP addresses may ever be committed.
- `python3 scripts/check_secrets.py` scans tracked files, config, scripts, workflows, and `files/` on every push, pull request, and release build, failing fast with exit code non-zero on any match.

## Native LuCI One-Click Updater (`System → GitHub Sysupgrade`)

Every built image embeds a self-contained LuCI view and POSIX `rpcd` ubus backend (`gh_sysupgrade`) requiring zero external infrastructure or auth tokens:

1. Open **System → GitHub Sysupgrade** in LuCI (restricted to authenticated LuCI administrators via `/usr/share/rpcd/acl.d/luci-app-gh-sysupgrade.json`).
2. **Check for updates:** Compares `/etc/firmware-release` against `release-manifest.json` from `https://api.github.com/repos/hunmar/nanopi-r3s-openwrt/releases/latest`.
3. **Preflight safety gates:** Verifies `board_name` (`/tmp/sysinfo/board_name`) and `rootfs_type` (`ext4`), checks `/tmp` free space (`> 2 * image_size + 32 MiB`), acquires an atomic lock, and allows downloads only from allowlisted GitHub HTTPS URLs.
4. **Download & Verify → Flash Firmware:** Downloads the `.img.gz` image to `/tmp`, verifies its `sha256sum` against `release-manifest.json`, runs `sysupgrade -T` validation, and invokes `sysupgrade` with **Keep settings** enabled by default. Any download, checksum, or `sysupgrade -T` error cleans up `/tmp`, releases the lock, and aborts without flashing.

## GitHub Actions Workflows

- **`.github/workflows/ci.yml`** (`push` to `main` and `pull_request`): runs `scripts/check_secrets.py`, `bash -n`, `sh -n` on `files/` shell scripts, `node --check` on the LuCI view JS, JSON/YAML validation, and `pytest -v`. Never publishes releases.
- **`.github/workflows/build-release.yml`** (weekly Sunday `03:00 UTC`, `workflow_dispatch`, and tags `r3s-*`): runs unit tests + secret scan, resolves the latest `25.12.x` release (or validated `openwrt_version` input override), triggers the deduplicated major-series GitHub Issue guard if a newer major series exists, builds the `1024 MiB` `ext4-sysupgrade.img.gz` image, verifies `sha256sums.txt` and `release-manifest.json`, uploads workflow artifacts, and publishes a dated GitHub Release (`r3s-<openwrt_ver>-<YYYYMMDD>`).

## Migrating from OpenWrt 24.10.1 (`opkg`) to 25.12.x (`apk`)

For the one-time upgrade from OpenWrt `24.10.1` (`opkg`) to `25.12.x` (`apk`)—including off-router backups, cleaning `/etc/sysupgrade.conf`, and post-flash verification—follow the migration runbook:

- [OpenWrt 24.10.1 to 25.12.x Migration Runbook](docs/migration-24.10-to-25.12.md)

## Running Tests & Local Verification

Install `pytest` and `PyYAML` (e.g. `sudo apt-get install python3-pytest python3-yaml`), then run from the repository root:

```bash
# 1. Zero-secret repository scan
python3 scripts/check_secrets.py

# 2. Full Python test suite (upstream resolver, secret scanner, build scripts, overlay, LuCI updater, workflows)
python3 -m pytest -v

# 3. Shell & JS syntax checks
bash -n scripts/build_image.sh
node --check files/www/luci-static/resources/view/system/gh-sysupgrade.js

# 4. Dry-run build validation (no large download, resolves latest 25.12.x and prints build plan)
./scripts/build_image.sh --dry-run
```
