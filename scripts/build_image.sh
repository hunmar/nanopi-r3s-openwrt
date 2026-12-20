#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="${REPO_ROOT:-$(cd "${SCRIPT_DIR}/.." && pwd)}"
PYTHON_BIN="${PYTHON_BIN:-python3}"

log() {
  printf '[build_image] %s\n' "$*" >&2
}

die() {
  printf '[build_image] ERROR: %s\n' "$*" >&2
  exit 1
}

usage() {
  cat <<'EOF'
Usage: scripts/build_image.sh [options]

Build a reproducible OpenWrt 25.12.x ext4 sysupgrade image for FriendlyElec NanoPi R3S
using official OpenWrt ImageBuilder, signed Nikki apk feed, and official luci-theme-argon .apk.

Options:
  --openwrt-version <ver>     Explicit OpenWrt 25.12.x version (default: resolve via resolve_upstream.py)
  --tag <tag>                 Firmware release tag (default: r3s-<ver>-<YYYYMMDD>)
  --out-dir <dir>             Output directory for build artifacts (default: <repo>/dist)
  --work-dir <dir>            Working directory for extraction/build (default: temporary directory)
  --cache-dir <dir>           Optional cache directory for ImageBuilder tarball & sha256sums
  --build-date <iso8601>      UTC ISO-8601 build timestamp (default: current UTC time)
  --build-sha <sha>           Git commit SHA for build metadata (default: git rev-parse --short=12 HEAD)
  --extra-image-name <name>   EXTRA_IMAGE_NAME passed to ImageBuilder (default: <tag>)
  --release-notes <text>      Inline release notes for release-manifest.json
  --release-notes-file <path> File containing release notes for release-manifest.json
  --keep-work-dir             Keep temporary work directory on exit
  --dry-run                   Validate config, run secret check, stage overlay, and print build plan
  -h, --help                  Show this help message
EOF
}

parse_packages_file() {
  local pkg_file="$1"
  [[ -f "${pkg_file}" ]] || die "Packages file not found: ${pkg_file}"

  "${PYTHON_BIN}" - "${pkg_file}" <<'PY'
import sys
from pathlib import Path

pkg_file = Path(sys.argv[1])
packages: list[str] = []
for raw_line in pkg_file.read_text(encoding="utf-8").splitlines():
    line = raw_line.split("#", 1)[0].strip()
    if not line:
        continue
    packages.extend(line.split())
print(" ".join(packages))
PY
}

validate_feeds_json() {
  local feeds_file="$1"
  local allow_local_http="${ALLOW_LOCAL_HTTP_URLS:-0}"
  [[ -f "${feeds_file}" ]] || die "Feeds config not found: ${feeds_file}"

  "${PYTHON_BIN}" - "${feeds_file}" "${allow_local_http}" <<'PY'
import json
import sys
from pathlib import Path

feeds_path = Path(sys.argv[1])
allow_local_http = sys.argv[2] == "1"
raw = feeds_path.read_text(encoding="utf-8")

if "immortalwrt" in raw.lower():
    sys.exit("ImmortalWrt references are forbidden in feeds configuration")

data = json.loads(raw)
if not isinstance(data, dict):
    sys.exit("feeds.json must be a JSON object")


def check_url(url: str, label: str) -> None:
    if not isinstance(url, str) or not url.strip():
        sys.exit(f"Missing URL for {label}")
    if "immortalwrt" in url.lower():
        sys.exit(f"ImmortalWrt URL is forbidden for {label}: {url}")
    if url.startswith("https://"):
        return
    if allow_local_http and (url.startswith("http://127.0.0.1:") or url.startswith("http://localhost:")):
        return
    sys.exit(f"URL for {label} must use https://: {url}")


apk_feeds = data.get("apk_feeds", [])
if not isinstance(apk_feeds, list) or len(apk_feeds) == 0:
    sys.exit("feeds.json must define apk_feeds")
for feed in apk_feeds:
    name = feed.get("name", "<unnamed>")
    check_url(feed.get("url", ""), f"apk_feeds[{name}].url")
    if feed.get("index_url"):
        check_url(feed["index_url"], f"apk_feeds[{name}].index_url")
    check_url(feed.get("key_url", ""), f"apk_feeds[{name}].key_url")

gh_assets = data.get("github_apk_assets", [])
if not isinstance(gh_assets, list):
    sys.exit("feeds.json github_apk_assets must be a list")
for asset in gh_assets:
    name = asset.get("name", "<unnamed>")
    check_url(asset.get("release_api_url", ""), f"github_apk_assets[{name}].release_api_url")
    if not asset.get("asset_regex") and not asset.get("asset_glob"):
        sys.exit(f"github_apk_assets[{name}] must specify asset_regex or asset_glob")
PY
}

validate_pem_public_key() {
  local key_path="$1"
  [[ -s "${key_path}" ]] || die "Downloaded key file is empty or missing: ${key_path}"

  if grep -qiE '<html|<!doctype' "${key_path}"; then
    die "Downloaded key file appears to be HTML instead of a PEM public key: ${key_path}"
  fi
  if ! grep -q '^-----BEGIN PUBLIC KEY-----$' "${key_path}" || ! grep -q '^-----END PUBLIC KEY-----$' "${key_path}"; then
    die "Downloaded key file is not a valid PEM public key: ${key_path}"
  fi
}

verify_archive_sha256() {
  local archive_path="$1"
  local sha256sums_path="$2"
  local archive_name archive_dir expected_line

  [[ -f "${archive_path}" ]] || die "Archive not found for SHA256 check: ${archive_path}"
  [[ -f "${sha256sums_path}" ]] || die "sha256sums file not found: ${sha256sums_path}"

  archive_name="$(basename "${archive_path}")"
  archive_dir="$(dirname "${archive_path}")"

  expected_line="$(
    "${PYTHON_BIN}" - "${sha256sums_path}" "${archive_name}" <<'PY'
import re
import sys
from pathlib import Path

sums_path = Path(sys.argv[1])
target_name = sys.argv[2]
line_re = re.compile(r"^([0-9a-fA-F]{64})\s+\*?(.+)$")

for raw_line in sums_path.read_text(encoding="utf-8").splitlines():
    m = line_re.match(raw_line.strip())
    if m and m.group(2).strip() == target_name:
        print(f"{m.group(1).lower()}  {target_name}")
        sys.exit(0)
sys.exit(1)
PY
  )" || die "No SHA256 entry found for ${archive_name} in ${sha256sums_path}"

  (cd "${archive_dir}" && printf '%s\n' "${expected_line}" | sha256sum -c - >/dev/null) \
    || die "SHA256 verification FAILED for ${archive_name}"
}

set_rootfs_partsize() {
  local config_path="$1"
  local partsize_mb="$2"

  [[ -f "${config_path}" ]] || die "ImageBuilder .config not found: ${config_path}"
  [[ "${partsize_mb}" =~ ^[0-9]+$ ]] || die "ROOTFS_PARTSIZE_MB must be a positive integer, got: ${partsize_mb}"

  "${PYTHON_BIN}" - "${config_path}" "${partsize_mb}" <<'PY'
import re
import sys
from pathlib import Path

cfg_path = Path(sys.argv[1])
size_mb = sys.argv[2]
lines = cfg_path.read_text(encoding="utf-8").splitlines()
pattern = re.compile(r"^(?:CONFIG_TARGET_ROOTFS_PARTSIZE=.*|#\s*CONFIG_TARGET_ROOTFS_PARTSIZE is not set)$")

replaced = False
out: list[str] = []
for line in lines:
    if pattern.match(line):
        if not replaced:
            out.append(f"CONFIG_TARGET_ROOTFS_PARTSIZE={size_mb}")
            replaced = True
    else:
        out.append(line)

if not replaced:
    out.append(f"CONFIG_TARGET_ROOTFS_PARTSIZE={size_mb}")

cfg_path.write_text("\n".join(out) + "\n", encoding="utf-8")
PY
}

stage_overlay_files() {
  local src_files_dir="$1"
  local staged_dir="$2"

  rm -rf "${staged_dir}"
  mkdir -p "${staged_dir}"

  if [[ -d "${src_files_dir}" ]]; then
    cp -a "${src_files_dir}/." "${staged_dir}/"
  fi

  "${PYTHON_BIN}" "${REPO_ROOT}/scripts/generate_manifest.py" \
    --stamp-release "${staged_dir}/etc/firmware-release" \
    --repo "${FIRMWARE_REPO}" \
    --tag "${FIRMWARE_TAG}" \
    --openwrt-version "${OPENWRT_VERSION}" \
    --build-date "${BUILD_DATE}" \
    --build-sha "${BUILD_SHA}" \
    --profile "${PROFILE}" \
    --board-name "${BOARD_NAME}" \
    --rootfs-type "${ROOTFS_TYPE}"
}

curl_fetch() {
  local url="$1"
  local dest="$2"
  shift 2
  curl -fsSL --retry 3 --retry-delay 2 "$@" "${url}" -o "${dest}"
}

configure_imagebuilder_feeds() {
  local ib_dir="$1"
  local feeds_file="$2"
  local staged_dir="${3:-}"
  local allow_local_http="${ALLOW_LOCAL_HTTP_URLS:-0}"

  validate_feeds_json "${feeds_file}"
  mkdir -p "${ib_dir}/keys" "${ib_dir}/packages"
  [[ -f "${ib_dir}/repositories" ]] || die "ImageBuilder repositories file not found: ${ib_dir}/repositories"

  # 1. Configure signed apk feeds (only Nikki openwrt-25.12; zero ImmortalWrt)
  local feed_name index_url key_url key_filename
  while IFS=$'\t' read -r feed_name index_url key_url key_filename; do
    [[ -n "${feed_name}" ]] || continue
    local key_dest="${ib_dir}/keys/${key_filename}"
    log "Adding signed apk feed '${feed_name}': ${index_url}"
    curl_fetch "${key_url}" "${key_dest}"
    validate_pem_public_key "${key_dest}"
    if ! grep -Fxq "${index_url}" "${ib_dir}/repositories"; then
      printf '%s\n' "${index_url}" >> "${ib_dir}/repositories"
    fi
    # Also embed the signed feed key + repository definition inside target rootfs (/etc/apk/)
    if [[ -n "${staged_dir}" ]]; then
      mkdir -p "${staged_dir}/etc/apk/keys" "${staged_dir}/etc/apk/repositories.d"
      cp "${key_dest}" "${staged_dir}/etc/apk/keys/${key_filename}"
      printf '%s\n' "${index_url}" > "${staged_dir}/etc/apk/repositories.d/${feed_name}.list"
    fi
  done < <(
    "${PYTHON_BIN}" - "${feeds_file}" <<'PY'
import json
import sys
from pathlib import Path

data = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
for feed in data.get("apk_feeds", []):
    name = feed["name"]
    index_url = feed.get("index_url") or f"{feed['url'].rstrip('/')}/packages.adb"
    key_url = feed["key_url"]
    key_filename = feed.get("key_filename") or f"{name}.pem"
    print(f"{name}\t{index_url}\t{key_url}\t{key_filename}")
PY
  )

  # 2. Download official GitHub release .apk assets (e.g. luci-theme-argon) into packages/
  local asset_entry_name api_url asset_glob asset_regex
  while IFS=$'\t' read -r asset_entry_name api_url asset_glob asset_regex; do
    [[ -n "${asset_entry_name}" ]] || continue
    log "Resolving GitHub .apk release asset for '${asset_entry_name}' from ${api_url}"
    local release_json_tmp
    release_json_tmp="$(mktemp)"
    local -a auth_headers=(-H "Accept: application/vnd.github+json" -H "User-Agent: nanopi-r3s-openwrt-builder/1.0")
    if [[ -n "${GITHUB_TOKEN:-}" ]]; then
      auth_headers+=(-H "Authorization: Bearer ${GITHUB_TOKEN}")
    fi
    if ! curl_fetch "${api_url}" "${release_json_tmp}" "${auth_headers[@]}"; then
      rm -f "${release_json_tmp}"
      die "Failed to fetch release metadata from ${api_url}"
    fi

    local resolved_line
    resolved_line="$(
      "${PYTHON_BIN}" - "${release_json_tmp}" "${asset_glob}" "${asset_regex}" "${allow_local_http}" <<'PY'
import fnmatch
import json
import re
import sys
from pathlib import Path

payload = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
asset_glob = sys.argv[2]
asset_regex = sys.argv[3]
allow_local_http = sys.argv[4] == "1"

matches: list[tuple[str, str]] = []
for asset in payload.get("assets", []):
    name = asset.get("name", "")
    url = asset.get("browser_download_url", "")
    if not name or not url:
        continue
    matched = False
    if asset_regex:
        matched = re.search(asset_regex, name) is not None
    elif asset_glob:
        matched = fnmatch.fnmatch(name, asset_glob)
    if matched:
        if "immortalwrt" in url.lower():
            sys.exit(f"Refusing ImmortalWrt asset URL: {url}")
        if not url.startswith("https://"):
            if not (allow_local_http and (url.startswith("http://127.0.0.1:") or url.startswith("http://localhost:"))):
                sys.exit(f"Asset URL must use https://: {url}")
        matches.append((name, url))

if not matches:
    sys.exit(f"No release asset matched glob={asset_glob!r} regex={asset_regex!r}")

matches.sort(key=lambda item: item[0])
chosen_name, chosen_url = matches[-1]
print(f"{chosen_name}\t{chosen_url}")
PY
    )" || {
      rm -f "${release_json_tmp}"
      die "Failed to select .apk asset for '${asset_entry_name}'"
    }
    rm -f "${release_json_tmp}"

    local apk_filename apk_url
    IFS=$'\t' read -r apk_filename apk_url <<< "${resolved_line}"
    local apk_dest="${ib_dir}/packages/${apk_filename}"
    log "Downloading ${apk_filename} -> ${apk_dest}"
    curl_fetch "${apk_url}" "${apk_dest}"
    [[ -s "${apk_dest}" ]] || die "Downloaded .apk asset is empty: ${apk_dest}"
  done < <(
    "${PYTHON_BIN}" - "${feeds_file}" <<'PY'
import json
import sys
from pathlib import Path

data = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
for asset in data.get("github_apk_assets", []):
    print(
        f"{asset['name']}\t{asset['release_api_url']}\t"
        f"{asset.get('asset_glob', '')}\t{asset.get('asset_regex', '')}"
    )
PY
  )

  # Remove any stale local packages.adb so ImageBuilder's package_reload re-indexes packages/*.apk
  rm -f "${ib_dir}/packages/packages.adb"
}

select_single_sysupgrade_image() {
  local bin_dir="$1"
  local rootfs_type="${2:-ext4}"
  local -a matches=()
  local candidate

  while IFS= read -r -d '' candidate; do
    matches+=("${candidate}")
  done < <(find "${bin_dir}" -maxdepth 2 -type f -name "*-${rootfs_type}-sysupgrade.img.gz" -print0 | sort -z)

  if [[ ${#matches[@]} -eq 0 ]]; then
    die "No *-${rootfs_type}-sysupgrade.img.gz image produced in ${bin_dir}"
  fi
  if [[ ${#matches[@]} -gt 1 ]]; then
    die "Expected exactly 1 *-${rootfs_type}-sysupgrade.img.gz image in ${bin_dir}, found ${#matches[@]}: ${matches[*]}"
  fi
  printf '%s\n' "${matches[0]}"
}

extract_packages_manifest() {
  local bin_dir="$1"
  local ib_dir="$2"
  local out_manifest="$3"
  local manifest_src

  manifest_src="$(find "${bin_dir}" -maxdepth 2 -type f -name '*.manifest' | sort | head -n 1 || true)"
  if [[ -n "${manifest_src}" && -s "${manifest_src}" ]]; then
    cp "${manifest_src}" "${out_manifest}"
    return 0
  fi

  log "No *.manifest file found in ${bin_dir}; generating via 'make manifest'"
  (cd "${ib_dir}" && make -s manifest PROFILE="${PROFILE}" PACKAGES="${PACKAGES}") > "${out_manifest}"
  [[ -s "${out_manifest}" ]] || die "Failed to extract installed packages manifest"
}

main() {
  local arg_openwrt_version="${OPENWRT_VERSION:-}"
  local arg_tag="${FIRMWARE_TAG:-}"
  local arg_out_dir="${OUT_DIR:-${REPO_ROOT}/dist}"
  local arg_work_dir="${WORK_DIR:-}"
  local arg_cache_dir="${IMAGEBUILDER_CACHE_DIR:-}"
  local arg_build_date="${BUILD_DATE:-}"
  local arg_build_sha="${BUILD_SHA:-}"
  local arg_extra_image_name="${EXTRA_IMAGE_NAME:-}"
  local arg_release_notes="${RELEASE_NOTES:-}"
  local arg_release_notes_file="${RELEASE_NOTES_FILE:-}"
  local keep_work_dir=0
  local dry_run=0

  while [[ $# -gt 0 ]]; do
    case "$1" in
      --openwrt-version)
        arg_openwrt_version="$2"
        shift 2
        ;;
      --tag)
        arg_tag="$2"
        shift 2
        ;;
      --out-dir)
        arg_out_dir="$2"
        shift 2
        ;;
      --work-dir)
        arg_work_dir="$2"
        shift 2
        ;;
      --cache-dir)
        arg_cache_dir="$2"
        shift 2
        ;;
      --build-date)
        arg_build_date="$2"
        shift 2
        ;;
      --build-sha)
        arg_build_sha="$2"
        shift 2
        ;;
      --extra-image-name)
        arg_extra_image_name="$2"
        shift 2
        ;;
      --release-notes)
        arg_release_notes="$2"
        shift 2
        ;;
      --release-notes-file)
        arg_release_notes_file="$2"
        shift 2
        ;;
      --keep-work-dir)
        keep_work_dir=1
        shift
        ;;
      --dry-run)
        dry_run=1
        shift
        ;;
      -h|--help)
        usage
        exit 0
        ;;
      *)
        die "Unknown option: $1"
        ;;
    esac
  done

  local env_file="${ENV_FILE:-${REPO_ROOT}/config/build.env}"
  local packages_file="${PACKAGES_FILE:-${REPO_ROOT}/config/packages.txt}"
  local feeds_file="${FEEDS_FILE:-${REPO_ROOT}/config/feeds.json}"
  local files_dir="${FILES_DIR:-${REPO_ROOT}/files}"
  local releases_base_url="${OPENWRT_RELEASES_BASE_URL:-https://downloads.openwrt.org/releases}"

  [[ -f "${env_file}" ]] || die "Build config not found: ${env_file}"
  # shellcheck disable=SC1090
  source "${env_file}"

  # 1. Always enforce zero-secret guard before doing any build work
  log "Running zero-secret repository check..."
  "${PYTHON_BIN}" "${REPO_ROOT}/scripts/check_secrets.py" "${REPO_ROOT}"

  # 2. Validate feeds.json and parse packages.txt
  validate_feeds_json "${feeds_file}"
  PACKAGES="$(parse_packages_file "${packages_file}")"
  [[ -n "${PACKAGES}" ]] || die "No packages parsed from ${packages_file}"

  # 3. Resolve OpenWrt version (explicit arg/env or resolve_upstream.py)
  if [[ -n "${arg_openwrt_version}" ]]; then
    OPENWRT_VERSION="${arg_openwrt_version}"
  else
    log "Resolving latest OpenWrt ${OPENWRT_SERIES}.x release..."
    OPENWRT_VERSION="$(
      "${PYTHON_BIN}" "${REPO_ROOT}/scripts/resolve_upstream.py" \
        --series "${OPENWRT_SERIES}" \
        --target "${TARGET}" \
        --subtarget "${SUBTARGET}" | "${PYTHON_BIN}" -c 'import json, sys; print(json.load(sys.stdin)["openwrt_version"])'
    )"
  fi

  local series_regex="^${OPENWRT_SERIES//./\\.}\\.[0-9]+$"
  if [[ ! "${OPENWRT_VERSION}" =~ ${series_regex} ]]; then
    die "OPENWRT_VERSION '${OPENWRT_VERSION}' does not match pinned OPENWRT_SERIES '${OPENWRT_SERIES}.x'"
  fi

  BUILD_DATE="${arg_build_date:-$(date -u +%Y-%m-%dT%H:%M:%SZ)}"
  if [[ -n "${arg_build_sha}" ]]; then
    BUILD_SHA="${arg_build_sha}"
  elif command -v git >/dev/null 2>&1 && git -C "${REPO_ROOT}" rev-parse --short=12 HEAD >/dev/null 2>&1; then
    BUILD_SHA="$(git -C "${REPO_ROOT}" rev-parse --short=12 HEAD)"
  else
    BUILD_SHA="local"
  fi
  FIRMWARE_TAG="${arg_tag:-r3s-${OPENWRT_VERSION}-$(date -u +%Y%m%d)}"
  EXTRA_IMAGE_NAME="${arg_extra_image_name:-${FIRMWARE_TAG}}"

  local ib_base="openwrt-imagebuilder-${OPENWRT_VERSION}-${TARGET}-${SUBTARGET}.Linux-x86_64"
  local ib_archive="${ib_base}.tar.zst"
  local ib_url="${releases_base_url%/}/${OPENWRT_VERSION}/targets/${TARGET}/${SUBTARGET}/${ib_archive}"
  local sha256sums_url="${releases_base_url%/}/${OPENWRT_VERSION}/targets/${TARGET}/${SUBTARGET}/sha256sums"

  local auto_work_dir=0
  if [[ -n "${arg_work_dir}" ]]; then
    WORK_DIR="${arg_work_dir}"
    mkdir -p "${WORK_DIR}"
  else
    WORK_DIR="$(mktemp -d)"
    auto_work_dir=1
  fi

  _CLEANUP_WORK_DIR=""
  if [[ ${auto_work_dir} -eq 1 && ${keep_work_dir} -eq 0 ]]; then
    _CLEANUP_WORK_DIR="${WORK_DIR}"
  fi

  cleanup() {
    if [[ -n "${_CLEANUP_WORK_DIR:-}" && -d "${_CLEANUP_WORK_DIR}" ]]; then
      rm -rf "${_CLEANUP_WORK_DIR}"
    fi
  }
  trap cleanup EXIT

  local staged_files="${WORK_DIR}/staged-files"
  stage_overlay_files "${files_dir}" "${staged_files}"

  if [[ ${dry_run} -eq 1 ]]; then
    printf 'DRY_RUN=1\n'
    printf 'OPENWRT_SERIES=%s\n' "${OPENWRT_SERIES}"
    printf 'OPENWRT_VERSION=%s\n' "${OPENWRT_VERSION}"
    printf 'TARGET=%s\n' "${TARGET}"
    printf 'SUBTARGET=%s\n' "${SUBTARGET}"
    printf 'PROFILE=%s\n' "${PROFILE}"
    printf 'BOARD_NAME=%s\n' "${BOARD_NAME}"
    printf 'ROOTFS_TYPE=%s\n' "${ROOTFS_TYPE}"
    printf 'ROOTFS_PARTSIZE_MB=%s\n' "${ROOTFS_PARTSIZE_MB}"
    printf 'FIRMWARE_REPO=%s\n' "${FIRMWARE_REPO}"
    printf 'FIRMWARE_TAG=%s\n' "${FIRMWARE_TAG}"
    printf 'EXTRA_IMAGE_NAME=%s\n' "${EXTRA_IMAGE_NAME}"
    printf 'BUILD_DATE=%s\n' "${BUILD_DATE}"
    printf 'BUILD_SHA=%s\n' "${BUILD_SHA}"
    printf 'IMAGEBUILDER_URL=%s\n' "${ib_url}"
    printf 'SHA256SUMS_URL=%s\n' "${sha256sums_url}"
    printf 'PACKAGES=%s\n' "${PACKAGES}"
    printf 'FEEDS_SUMMARY=%s\n' "$("${PYTHON_BIN}" - "${feeds_file}" <<'PY'
import json
import sys
from pathlib import Path
d = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
parts = [f"apk:{f['name']}={f.get('index_url') or f['url']}" for f in d.get("apk_feeds", [])]
parts += [f"gh:{a['name']}={a['repo']}" for a in d.get("github_apk_assets", [])]
print(",".join(parts))
PY
)"
    printf 'OUT_DIR=%s\n' "${arg_out_dir}"
    exit 0
  fi

  # 4. Download & verify ImageBuilder archive against upstream sha256sums
  local dl_dir="${arg_cache_dir:-${WORK_DIR}/downloads}"
  mkdir -p "${dl_dir}"
  local archive_path="${dl_dir}/${ib_archive}"
  local sums_path="${dl_dir}/sha256sums.${OPENWRT_VERSION}"

  log "Downloading upstream sha256sums: ${sha256sums_url}"
  curl_fetch "${sha256sums_url}" "${sums_path}"

  if [[ -f "${archive_path}" ]]; then
    if verify_archive_sha256 "${archive_path}" "${sums_path}" 2>/dev/null; then
      log "Using verified cached ImageBuilder archive: ${archive_path}"
    else
      log "Cached ImageBuilder archive checksum mismatch; re-downloading..."
      rm -f "${archive_path}"
    fi
  fi

  if [[ ! -f "${archive_path}" ]]; then
    log "Downloading ImageBuilder: ${ib_url}"
    curl_fetch "${ib_url}" "${archive_path}"
    verify_archive_sha256 "${archive_path}" "${sums_path}"
  fi
  log "SHA256 verified for ${ib_archive}"

  # 5. Extract ImageBuilder
  local ib_dir="${WORK_DIR}/${ib_base}"
  rm -rf "${ib_dir}"
  log "Extracting ${ib_archive}..."
  tar --zstd -xf "${archive_path}" -C "${WORK_DIR}"
  [[ -d "${ib_dir}" ]] || die "Expected extracted ImageBuilder directory not found: ${ib_dir}"

  # 6. Configure Nikki apk feed (both ImageBuilder and target /etc/apk/) + luci-theme-argon .apk asset
  configure_imagebuilder_feeds "${ib_dir}" "${feeds_file}" "${staged_files}"

  # 7. Set CONFIG_TARGET_ROOTFS_PARTSIZE in .config (and pass ROOTFS_PARTSIZE to make image)
  set_rootfs_partsize "${ib_dir}/.config" "${ROOTFS_PARTSIZE_MB}"

  # 8. Build the firmware image
  local ib_bin_dir="${WORK_DIR}/bin"
  rm -rf "${ib_bin_dir}"
  mkdir -p "${ib_bin_dir}"

  log "Building image PROFILE=${PROFILE} ROOTFS_PARTSIZE=${ROOTFS_PARTSIZE_MB}..."
  (
    cd "${ib_dir}"
    make image \
      PROFILE="${PROFILE}" \
      PACKAGES="${PACKAGES}" \
      FILES="${staged_files}" \
      EXTRA_IMAGE_NAME="${EXTRA_IMAGE_NAME}" \
      ROOTFS_PARTSIZE="${ROOTFS_PARTSIZE_MB}" \
      BIN_DIR="${ib_bin_dir}"
  )

  # 9. Copy single ext4-sysupgrade image + extract manifest + generate sha256sums & release-manifest.json
  mkdir -p "${arg_out_dir}"
  local built_image image_name out_image out_packages_manifest
  built_image="$(select_single_sysupgrade_image "${ib_bin_dir}" "${ROOTFS_TYPE}")"
  image_name="$(basename "${built_image}")"
  out_image="${arg_out_dir}/${image_name}"
  out_packages_manifest="${arg_out_dir}/packages-manifest.txt"

  cp "${built_image}" "${out_image}"
  extract_packages_manifest "${ib_bin_dir}" "${ib_dir}" "${out_packages_manifest}"

  local -a manifest_args=(
    --image "${out_image}"
    --manifest-out "${arg_out_dir}/release-manifest.json"
    --sha256sums "${arg_out_dir}/sha256sums.txt"
    --checksum-file "${out_packages_manifest}"
    --packages-manifest "${out_packages_manifest}"
    --repo "${FIRMWARE_REPO}"
    --tag "${FIRMWARE_TAG}"
    --openwrt-version "${OPENWRT_VERSION}"
    --build-date "${BUILD_DATE}"
    --build-sha "${BUILD_SHA}"
    --target "${TARGET}"
    --subtarget "${SUBTARGET}"
    --profile "${PROFILE}"
    --board-name "${BOARD_NAME}"
    --rootfs-type "${ROOTFS_TYPE}"
  )
  if [[ -n "${arg_release_notes_file}" ]]; then
    manifest_args+=(--release-notes-file "${arg_release_notes_file}")
  elif [[ -n "${arg_release_notes}" ]]; then
    manifest_args+=(--release-notes "${arg_release_notes}")
  fi

  "${PYTHON_BIN}" "${REPO_ROOT}/scripts/generate_manifest.py" "${manifest_args[@]}"

  log "Build complete. Artifacts written to ${arg_out_dir}:"
  log "  - ${image_name}"
  log "  - packages-manifest.txt"
  log "  - sha256sums.txt"
  log "  - release-manifest.json"
}

if [[ "${BASH_SOURCE[0]}" == "$0" && "${BUILD_IMAGE_LIB_ONLY:-0}" != "1" ]]; then
  main "$@"
fi
