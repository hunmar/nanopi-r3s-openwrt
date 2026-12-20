# Migration Runbook: OpenWrt 24.10.1 (`opkg`) to 25.12.x (`apk`) on NanoPi R3S

This runbook documents the one-time migration of a FriendlyElec NanoPi R3S router from OpenWrt `24.10.1` (`opkg`) to the automated custom OpenWrt `25.12.x` (`apk`) firmware built by `hunmar/nanopi-r3s-openwrt`.

After this one-time migration succeeds, subsequent `25.12.x` upgrades can be performed directly in LuCI via **System -> GitHub Sysupgrade**.

## What Changes in 25.12.x

- **Package manager:** `opkg` is replaced by `apk`. All required packages (`dnsmasq-full`, `nikki`, `luci-app-nikki`, `luci-theme-argon`, `tailscale`, `luci-app-upnp`, `openssh-sftp-server`, diagnostic utilities, and the embedded `GitHub Sysupgrade` updater) are pre-baked into the firmware image.
- **Root filesystem sizing:** The `ext4-sysupgrade.img.gz` image is built with a `1024 MiB` rootfs (`CONFIG_TARGET_ROOTFS_PARTSIZE=1024`), eliminating legacy multi-reboot partition resize scripts (`70-rootpt-resize` / `80-rootfs-resize`).
- **Clean overlay:** Only active router customizations are embedded (`/etc/init.d/tailscale-proxy`, proxy-aware `/etc/init.d/tailscale`, `/etc/sysctl.d/99-tailscale-exit-node.conf`, `/etc/config/gh_sysupgrade`, and a clean `/etc/sysupgrade.conf`). Legacy workarounds (`/etc/init.d/nikki` patches, `wan-1g-guard`, `home-ops-nikki-update`, `subscription-fetch*`, `40-clash_rules`) are dropped.

---

## Step 1: Full Off-Router Backup (Mandatory)

Run these commands from your workstation over a local LAN connection (substitute `<router-ip>` with your router's LAN IP, e.g. `192.168.1.1`). Do not proceed until every backup archive is verified on your workstation.

```sh
ROUTER="root@<router-ip>"
BACKUP_DIR="./r3s-backup-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$BACKUP_DIR"

# 1. Generate a full OpenWrt sysupgrade backup archive on the router and copy it off-router
ssh "$ROUTER" 'sysupgrade -b /tmp/r3s-24.10-sysupgrade-backup.tar.gz'
scp -O "$ROUTER:/tmp/r3s-24.10-sysupgrade-backup.tar.gz" "$BACKUP_DIR/"
ssh "$ROUTER" 'rm -f /tmp/r3s-24.10-sysupgrade-backup.tar.gz'

# 2. Explicitly archive critical directories off-router (including secrets and state)
ssh "$ROUTER" 'tar -czf - \
  /etc/tailscale-proxy/ \
  /etc/nikki/ \
  /etc/config/ \
  /etc/tailscale/ \
  /etc/dropbear/ \
  /etc/sysupgrade.conf' > "$BACKUP_DIR/r3s-critical-etc.tar.gz"

# 3. Verify both archives are readable and non-empty
tar -tzf "$BACKUP_DIR/r3s-24.10-sysupgrade-backup.tar.gz" >/dev/null
tar -tzf "$BACKUP_DIR/r3s-critical-etc.tar.gz" >/dev/null
ls -lh "$BACKUP_DIR"
```

Keep `$BACKUP_DIR` offline in a secure location — it contains router credentials, SSH host keys (`/etc/dropbear/`), Tailscale state (`/etc/tailscale/`), and proxy configs (`/etc/tailscale-proxy/`, `/etc/nikki/`).

---

## Step 2: Clean Live `/etc/sysupgrade.conf` Before First Flash

OpenWrt's `sysupgrade` uses the **live** router's `/etc/sysupgrade.conf` when deciding which files to carry into the new image. Before flashing `25.12.x`, replace `/etc/sysupgrade.conf` on the `24.10.1` router so that:

- `/etc/tailscale-proxy/` is **added and preserved**
- `/etc/nikki/mixin.yaml`, `/etc/nikki/profiles/`, and `/etc/nikki/local-providers/` are **preserved**
- Stale legacy entries — `/etc/init.d/nikki`, `wan-1g-guard`, `home-ops-nikki-update`, `subscription-fetch*`, and duplicate `root*-resize` (`70-rootpt-resize`, `80-rootfs-resize`) — are **removed** and NOT carried forward into `25.12.x`

Run on the `24.10.1` router via SSH:

```sh
cat <<'EOF' > /etc/sysupgrade.conf
## This file contains files and directories that should
## be preserved during an upgrade.

/etc/tailscale-proxy/
/etc/nikki/mixin.yaml
/etc/nikki/profiles/
/etc/nikki/local-providers/
EOF
```

Verify the preservation list before flashing:

```sh
cat /etc/sysupgrade.conf
sysupgrade -l | grep -E 'tailscale-proxy|nikki|wan-1g-guard|home-ops-nikki-update|subscription-fetch|resize'
```

Confirm that:
- `/etc/tailscale-proxy/config.yaml`, `/etc/nikki/mixin.yaml`, `/etc/nikki/profiles/...`, and `/etc/nikki/local-providers/...` appear in `sysupgrade -l`.
- None of `/etc/init.d/nikki`, `wan-1g-guard`, `home-ops-nikki-update`, `subscription-fetch*`, `70-rootpt-resize`, or `80-rootfs-resize` appear in `sysupgrade -l`.

---

## Step 3: Download, Verify, and Flash the `25.12.x` Image

Download the latest `friendlyarm_nanopi-r3s` `ext4-sysupgrade.img.gz` and `sha256sums.txt` from the `hunmar/nanopi-r3s-openwrt` GitHub Releases page, copy them to `/tmp` on the router, verify checksum + `sysupgrade -T`, and flash with settings preserved.

From your workstation:

```sh
scp -O openwrt-*-rockchip-armv8-friendlyarm_nanopi-r3s-ext4-sysupgrade.img.gz sha256sums.txt "$ROUTER:/tmp/"
```

On the router via SSH:

```sh
cd /tmp
IMAGE="$(ls openwrt-*-friendlyarm_nanopi-r3s-ext4-sysupgrade.img.gz)"

# 1. Verify SHA256 checksum against sha256sums.txt
grep "$IMAGE" sha256sums.txt | sha256sum -c -

# 2. Validate image compatibility (dry run; must exit 0)
sysupgrade -T "/tmp/$IMAGE"

# 3. Flash while preserving cleaned settings (single reboot; ~60-90 seconds)
sysupgrade "/tmp/$IMAGE"
```

> **Note:** Wait for the router to complete its single reboot. Because the image ships with a `1024 MiB` ext4 rootfs pre-sized, there is no secondary resize reboot.

---

## Step 4: Post-Flash Verification Checklist

Reconnect via SSH after reboot and run every check below.

### 4.1 Firmware Version, Metadata & Rootfs Size

```sh
cat /etc/openwrt_release
cat /etc/firmware-release
df -h /
apk --version
```

Expected:
- `OPENWRT_VERSION` is `25.12.x`
- `/etc/firmware-release` matches the flashed GitHub Release tag
- `/` shows ~1 GiB total size (`ext4`)
- `apk` is installed and working

### 4.2 WAN 1G Link Negotiation

```sh
ethtool eth0 | grep -E 'Speed|Duplex|Link detected'
```

Expected:
- `Speed: 1000Mb/s`
- `Duplex: Full`
- `Link detected: yes`

### 4.3 Nikki Transparent Proxy & Stock Init Script

```sh
/etc/init.d/nikki status
nft list tables
head -n 20 /etc/init.d/nikki
```

Expected:
- `nikki` is `running`
- Nikki nftables table is loaded and forwarding traffic
- `/etc/init.d/nikki` is the unmodified stock `25.12` package script (no legacy `curl` / `home-ops-nikki-update` hooks)

### 4.4 Tailscale, `tailscale-proxy` & IP Forwarding

```sh
/etc/init.d/tailscale-proxy status
/etc/init.d/tailscale status
tailscale status
sysctl net.ipv4.ip_forward net.ipv6.conf.all.forwarding
```

Expected:
- `tailscale-proxy` is `running` (if `/etc/tailscale-proxy/config.yaml` is present)
- `tailscale` is `running` and `tailscale status` shows peers connected
- `net.ipv4.ip_forward = 1`
- `net.ipv6.conf.all.forwarding = 1`

If `tailscale-proxy` was not enabled automatically after migration, enable and start it:

```sh
/etc/init.d/tailscale-proxy enable
/etc/init.d/tailscale-proxy start
/etc/init.d/tailscale restart
```

### 4.5 DNS Resolution Check (`api.eu-pet.com`)

```sh
nslookup api.eu-pet.com 127.0.0.1
```

Expected:
- Resolves cleanly via local `dnsmasq-full` / Nikki DNS pipeline without NXDOMAIN or timeout.

### 4.6 LuCI `GitHub Sysupgrade` Verification

1. Open LuCI in a browser (`http://<router-ip>/`) and navigate to **System -> GitHub Sysupgrade**.
2. Click **Check for updates** and verify:
   - Installed version matches `/etc/firmware-release`
   - Latest release metadata loads from `hunmar/nanopi-r3s-openwrt`
   - Status reports `up-to-date` (or displays the latest available release cleanly)
3. You can also verify from SSH:

```sh
ubus call gh_sysupgrade status
ubus call gh_sysupgrade check
```

---

## Step 5: Rollback & Recovery Procedure

If any critical service fails and cannot be resolved quickly:

1. **Restore individual config files from your off-router backup:**
   ```sh
   scp -O "$BACKUP_DIR/r3s-critical-etc.tar.gz" "$ROUTER:/tmp/"
   ssh "$ROUTER" 'tar -xzf /tmp/r3s-critical-etc.tar.gz -C / etc/tailscale-proxy etc/nikki/mixin.yaml etc/nikki/profiles etc/nikki/local-providers'
   ```
2. **Full rollback to OpenWrt `24.10.1`:**
   - Download the official `openwrt-24.10.1-rockchip-armv8-friendlyarm_nanopi-r3s-ext4-sysupgrade.img.gz` from `downloads.openwrt.org`.
   - Verify its SHA256 checksum and flash cleanly without preserving `25.12` state:
     ```sh
     sysupgrade -n /tmp/openwrt-24.10.1-rockchip-armv8-friendlyarm_nanopi-r3s-ext4-sysupgrade.img.gz
     ```
   - After reboot, restore your `24.10.1` archive:
     ```sh
     sysupgrade -r /tmp/r3s-24.10-sysupgrade-backup.tar.gz
     reboot
     ```
3. **Unresponsive router recovery:** Write a fresh OpenWrt `24.10.1` or `25.12.x` image directly to a microSD card (or boot from microSD to recover eMMC) and restore from `$BACKUP_DIR`.
