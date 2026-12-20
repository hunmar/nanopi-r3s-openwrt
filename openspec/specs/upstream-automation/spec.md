# upstream-automation Specification

## Purpose

Track upstream OpenWrt 25.12.x minor releases automatically with a major-series guard and publish checksummed firmware releases via GitHub Actions.

## Requirements

### Requirement: Automatic 25.12.x Minor Release Tracking with Major-Branch Guard
The repository SHALL include an upstream version resolver and GitHub Actions workflow that automatically tracks new `25.12.x` service releases from OpenWrt while refusing to auto-jump across major OpenWrt series.

#### Scenario: Resolving latest minor version within pinned major series
- **WHEN** the version resolver queries `https://downloads.openwrt.org/.versions.json` with `OPENWRT_SERIES=25.12`
- **THEN** it selects the latest stable `25.12.x` version matching `^25\.12\.[0-9]+$`
- **AND** verifies that the corresponding `rockchip/armv8` ImageBuilder archive exists before proceeding

#### Scenario: Newer major OpenWrt series detected
- **WHEN** `downloads.openwrt.org/.versions.json` advertises a stable version outside `OPENWRT_SERIES` (e.g. `26.x`)
- **THEN** the scheduled workflow continues building the latest `25.12.x` release without jumping major versions
- **AND** records a clear notice (and optionally opens/updates a deduplicated GitHub Issue) informing the owner that a new major OpenWrt series is available for manual review

### Requirement: Scheduled and Manual CI Builds with GitHub Release Publishing
GitHub Actions SHALL build, test, and publish firmware releases automatically on a weekly schedule, on manual dispatch, and on explicit release tags.

#### Scenario: Weekly scheduled build publishes a dated release
- **WHEN** the weekly cron workflow runs (or `workflow_dispatch` runs with `publish_release=true`)
- **THEN** it runs repository unit tests and secret checks first
- **AND** executes the ImageBuilder build for `friendlyarm_nanopi-r3s`
- **AND** publishes a GitHub Release tagged `r3s-<openwrt_ver>-<YYYYMMDD>` (or unique suffix if rebuilt same day) containing `sysupgrade.img.gz`, `sha256sums.txt`, `packages-manifest.txt`, and `release-manifest.json`

#### Scenario: Push to main validates without publishing a premature release
- **WHEN** commits are pushed to `main` (or a PR is opened)
- **THEN** CI runs linting, shellcheck/syntax checks, unit tests, and secret checks
- **AND** validates `release-manifest.json` schema and LuCI/rpcd logic without creating a GitHub Release unless triggered by schedule, tag, or explicit `workflow_dispatch`
