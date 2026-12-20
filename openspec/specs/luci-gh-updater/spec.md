# luci-gh-updater Specification

## Purpose

Provide a native LuCI System -> GitHub Sysupgrade updater with rpcd backend, SHA256 + sysupgrade -T verification, and one-click flashing without external servers.

## Requirements

### Requirement: Native LuCI Firmware Update View and rpcd Backend
The firmware image SHALL include a self-contained LuCI module (`System → GitHub Sysupgrade`) backed by an `rpcd` ubus service (`gh_sysupgrade`) that checks for updates directly against GitHub Releases without any external intermediate server.

#### Scenario: Checking for latest firmware release in LuCI
- **WHEN** an authenticated administrator opens `System → GitHub Sysupgrade` and clicks **Check for updates** (or loads the page)
- **THEN** the `rpcd` backend reads `/etc/firmware-release` and fetches `https://api.github.com/repos/hunmar/nanopi-r3s-openwrt/releases/latest` (or the configured repo in UCI)
- **AND** extracts the `release-manifest.json` asset metadata (`tag`, `openwrt_version`, `build_date`, `image_name`, `image_url`, `image_sha256`, `image_size`, `board_name`, `rootfs_type`)
- **AND** displays installed version, available version, update status (`up-to-date` vs `update-available`), release notes, and SHA256 in the LuCI UI

#### Scenario: Board and rootfs safety validation before flashing
- **WHEN** `release-manifest.json` reports a `board_name` that does not match `/tmp/sysinfo/board_name` or a `rootfs_type` that does not match the router (`ext4`)
- **THEN** the backend rejects the update with a clear error message and disables the flash action

### Requirement: Verified One-Click Download and Sysupgrade Execution
The updater SHALL download the firmware image to `/tmp`, verify cryptographic integrity and OpenWrt sysupgrade preflight checks, and initiate `sysupgrade` only after all checks pass.

#### Scenario: Happy-path one-click upgrade
- **WHEN** the user triggers **Download & Verify** / **Flash Firmware** in LuCI (with `Keep settings` enabled by default)
- **THEN** the backend checks available `/tmp` free space exceeds `2 * image_size + 32 MiB`, acquires a lockfile to prevent concurrent runs, downloads the image from an allowlisted GitHub HTTPS URL (`https://github.com/` or `https://objects.githubusercontent.com/`) to `/tmp/gh-sysupgrade.img.gz`
- **AND** verifies the downloaded file's `sha256sum` matches `image_sha256` from `release-manifest.json`
- **AND** runs `sysupgrade -T /tmp/gh-sysupgrade.img.gz` and confirms exit code `0`
- **AND** starts detached `sysupgrade` (`sysupgrade /tmp/gh-sysupgrade.img.gz` when keep-settings is checked, or `sysupgrade -n` if explicitly unchecked) while returning a status response so LuCI displays the reboot progress indicator

#### Scenario: Integrity check or network failure aborts safely
- **WHEN** the download fails, times out, returns a SHA256 mismatch, or fails `sysupgrade -T`
- **THEN** the backend deletes `/tmp/gh-sysupgrade.img.gz`, releases the lockfile, returns a structured error to LuCI, and MUST NOT invoke `sysupgrade`

#### Scenario: Access control restricts ubus actions to authenticated LuCI admins
- **WHEN** ACL permissions are installed in `/usr/share/rpcd/acl.d/luci-app-gh-sysupgrade.json`
- **THEN** read (`status`, `check`) and write (`download`, `flash`) ubus methods require authenticated LuCI session authorization via `rpcd`
