# image-builder Specification

## Purpose

Build reproducible, zero-secret OpenWrt 25.12.x ext4 firmware images for FriendlyElec NanoPi R3S with minimal clean packages and embedded firmware metadata.

## Requirements

### Requirement: Reproducible OpenWrt 25.12.x ImageBuilder Assembly
The repository SHALL provide deterministic build scripts that assemble an `ext4-sysupgrade.img.gz` firmware image for `friendlyarm_nanopi-r3s` (`rockchip/armv8`, `aarch64_generic`) using the official OpenWrt `25.12.x` ImageBuilder (`apk`-based) with a `1024 MiB` rootfs partition (`CONFIG_TARGET_ROOTFS_PARTSIZE=1024`).

#### Scenario: Build succeeds for target OpenWrt 25.12.x release
- **WHEN** the build script runs with an OpenWrt `25.12.x` release version (e.g., `25.12.6`)
- **THEN** it downloads and verifies the official `openwrt-imagebuilder-<ver>-rockchip-armv8.Linux-x86_64.tar.zst` archive against upstream `sha256sums`
- **AND** produces a single `ext4-sysupgrade.img.gz` artifact for profile `friendlyarm_nanopi-r3s`
- **AND** generates `sha256sums.txt`, `packages-manifest.txt`, and `release-manifest.json` in the output directory

#### Scenario: Minimal clean package set without ImmortalWrt feed mixing
- **WHEN** the ImageBuilder resolves packages from `config/packages.txt` and `config/feeds.json`
- **THEN** `dnsmasq` is replaced by `dnsmasq-full`
- **AND** `nikki` and `luci-app-nikki` are installed unmodified from the signed `openwrt-25.12` Nikki feed
- **AND** `luci-theme-argon` is installed from its official GitHub release `.apk` asset
- **AND** core operational packages (`tailscale`, `luci`, `luci-app-upnp`, `miniupnpd-nftables`, `openssh-sftp-server`, `curl`, `bash`, `htop`, `nano`, `ethtool`, `mtr-json`, `tcpdump-mini`, `ip-full`, `kmod-tun`, `ca-bundle`) are included
- **AND** no ImmortalWrt feeds, `luci-app-cpufreq`, `gcc`, `make`, `git`, `parted`, `resize2fs`, or `losetup` are bundled

#### Scenario: Image embeds machine-readable firmware build metadata
- **WHEN** an image is built
- **THEN** `/etc/firmware-release` is stamped inside the rootfs with `FIRMWARE_REPO`, `FIRMWARE_TAG`, `OPENWRT_VERSION`, `BUILD_DATE`, `BUILD_SHA`, `TARGET_PROFILE`, and `ROOTFS_TYPE`
- **AND** the values match `release-manifest.json`

### Requirement: Strict Zero-Secret Public Repository Guard
The repository and its build artifacts SHALL contain zero secrets, private credentials, VPN endpoints, private keys, or personal WAN IP addresses.

#### Scenario: Secret scan runs before build and release
- **WHEN** tests or CI run the repository secret/leak check script
- **THEN** any occurrence of private tokens, SSH private keys, subscription credentials, or hard-coded private WAN IPs/domains fails the check with exit code non-zero
