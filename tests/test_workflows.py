"""Tests for GitHub Actions workflows (.github/workflows/*.yml) and README.md."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import stat
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"
RELEASE_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "build-release.yml"
README_PATH = REPO_ROOT / "README.md"

GHA_EXPR_RE = re.compile(r"\$\{\{.*?\}\}", re.DOTALL)


def _load_workflow(path: Path) -> dict[str, Any]:
    assert path.is_file(), f"Workflow file missing: {path}"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict), f"Workflow {path.name} must parse to a YAML mapping"
    return data


def _get_triggers(workflow: dict[str, Any]) -> dict[str, Any]:
    # PyYAML (YAML 1.1) parses unquoted `on:` as boolean True.
    triggers = workflow.get("on")
    if triggers is None:
        triggers = workflow.get(True)
    assert isinstance(triggers, dict), "Workflow must define an 'on' mapping of triggers"
    return triggers


def _all_steps(workflow: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    jobs = workflow.get("jobs")
    assert isinstance(jobs, dict) and jobs, "Workflow must define at least one job"
    steps: list[tuple[str, dict[str, Any]]] = []
    for job_name, job in jobs.items():
        assert isinstance(job, dict)
        for step in job.get("steps", []):
            assert isinstance(step, dict)
            steps.append((job_name, step))
    return steps


def _combined_run_text(workflow: dict[str, Any]) -> str:
    return "\n".join(
        step["run"] for _, step in _all_steps(workflow) if isinstance(step.get("run"), str)
    )


def test_ci_workflow_triggers_permissions_and_no_release() -> None:
    wf = _load_workflow(CI_WORKFLOW)
    triggers = _get_triggers(wf)

    assert "push" in triggers, "ci.yml must trigger on push"
    push_cfg = triggers["push"]
    assert isinstance(push_cfg, dict)
    assert "main" in push_cfg.get("branches", []), "ci.yml push trigger must include main branch"
    assert "pull_request" in triggers, "ci.yml must trigger on pull_request"

    # Least-privilege: no write permissions anywhere in ci.yml
    top_perms = wf.get("permissions", {})
    assert isinstance(top_perms, dict) and top_perms, "ci.yml must declare explicit permissions"
    assert top_perms.get("contents") == "read"
    for perm_key, perm_val in top_perms.items():
        assert perm_val != "write", f"ci.yml must not request write permission for {perm_key}"

    for job_name, job in wf["jobs"].items():
        job_perms = job.get("permissions", {})
        if isinstance(job_perms, dict):
            for perm_key, perm_val in job_perms.items():
                assert perm_val != "write", (
                    f"ci.yml job '{job_name}' must not request write permission for {perm_key}"
                )

    # Must NOT publish any GitHub Release
    raw = CI_WORKFLOW.read_text(encoding="utf-8")
    assert "gh release create" not in raw
    assert "action-gh-release" not in raw
    assert "create-release" not in raw


def test_ci_workflow_runs_all_required_validations() -> None:
    wf = _load_workflow(CI_WORKFLOW)
    runs = _combined_run_text(wf)

    assert "pytest" in runs and "-v" in runs
    assert "scripts/check_secrets.py" in runs
    assert "bash -n scripts/build_image.sh" in runs
    assert "sh -n" in runs
    assert "files/" in runs or "files" in runs
    assert "node --check" in runs
    assert "files/www/luci-static/resources/view/system/gh-sysupgrade.js" in runs
    assert "config" in runs and "files/usr/share" in runs
    assert "json" in runs.lower()


def test_build_release_workflow_triggers_and_permissions() -> None:
    wf = _load_workflow(RELEASE_WORKFLOW)
    triggers = _get_triggers(wf)

    # Weekly schedule Sunday 03:00 UTC
    schedule = triggers.get("schedule")
    assert isinstance(schedule, list) and schedule, "build-release.yml must define schedule trigger"
    crons = [entry.get("cron") for entry in schedule if isinstance(entry, dict)]
    assert "0 3 * * 0" in crons

    # workflow_dispatch inputs
    dispatch = triggers.get("workflow_dispatch")
    assert isinstance(dispatch, dict), "build-release.yml must define workflow_dispatch"
    inputs = dispatch.get("inputs", {})
    assert isinstance(inputs, dict)

    owrt_input = inputs.get("openwrt_version")
    assert isinstance(owrt_input, dict)
    assert owrt_input.get("required") is False
    assert owrt_input.get("type") == "string"

    pub_input = inputs.get("publish_release")
    assert isinstance(pub_input, dict)
    assert pub_input.get("type") == "boolean"
    assert pub_input.get("default") is True

    # Tag push trigger r3s-*
    push_cfg = triggers.get("push")
    assert isinstance(push_cfg, dict)
    assert "r3s-*" in push_cfg.get("tags", [])

    # Least-privilege permissions: exactly contents: write and issues: write
    perms = wf.get("permissions")
    assert perms == {"contents": "write", "issues": "write"}


def test_build_release_workflow_installs_prerequisites_and_runs_checks_before_build() -> None:
    wf = _load_workflow(RELEASE_WORKFLOW)
    jobs = wf["jobs"]
    assert len(jobs) >= 1

    # Confirm ubuntu-latest runner
    runners = [job.get("runs-on") for job in jobs.values()]
    assert "ubuntu-latest" in runners

    steps = [step for _, step in _all_steps(wf)]
    runs_by_index = [(i, step.get("run", "")) for i, step in enumerate(steps) if step.get("run")]
    all_runs = "\n".join(text for _, text in runs_by_index)

    # Required ImageBuilder and test prerequisites
    for tool in ("zstd", "file", "rsync", "unzip", "python3", "pytest", "jq", "curl"):
        assert tool in all_runs, f"Expected prerequisite '{tool}' in build-release.yml"

    # Verify ordering: pytest & check_secrets run strictly BEFORE build_image.sh
    pytest_idx = next((i for i, txt in runs_by_index if "pytest" in txt), None)
    secrets_idx = next((i for i, txt in runs_by_index if "scripts/check_secrets.py" in txt), None)
    resolve_idx = next((i for i, txt in runs_by_index if "scripts/resolve_upstream.py" in txt), None)
    build_idx = next((i for i, txt in runs_by_index if "scripts/build_image.sh" in txt), None)

    assert pytest_idx is not None, "build-release.yml must run pytest"
    assert secrets_idx is not None, "build-release.yml must run scripts/check_secrets.py"
    assert resolve_idx is not None, "build-release.yml must run scripts/resolve_upstream.py"
    assert build_idx is not None, "build-release.yml must run scripts/build_image.sh"

    assert pytest_idx < build_idx, "pytest must run before build_image.sh"
    assert secrets_idx < build_idx, "check_secrets.py must run before build_image.sh"
    assert resolve_idx < build_idx, "resolve_upstream.py must run before build_image.sh"


def test_build_release_workflow_major_branch_guard_issue_deduplication() -> None:
    wf = _load_workflow(RELEASE_WORKFLOW)
    steps = [step for _, step in _all_steps(wf)]

    guard_steps = [
        step
        for step in steps
        if isinstance(step.get("if"), str) and "major_update_available" in step["if"]
    ]
    assert guard_steps, "build-release.yml must have a step conditioned on major_update_available"

    guard_step = guard_steps[0]
    guard_run = guard_step.get("run", "")
    assert "gh issue list" in guard_run, "Major-branch guard must check existing issues to avoid duplicates"
    assert "gh issue create" in guard_run, "Major-branch guard must open an issue when none exists"
    assert "gh issue edit" in guard_run or "gh issue comment" in guard_run, (
        "Major-branch guard must update existing issue rather than duplicating it"
    )
    assert "25.12" in guard_run or "OPENWRT_SERIES" in guard_run
    guard_env = guard_step.get("env", {})
    assert "GH_TOKEN" in guard_env


def test_build_release_workflow_tag_collision_artifacts_and_release_publishing() -> None:
    wf = _load_workflow(RELEASE_WORKFLOW)
    steps = [step for _, step in _all_steps(wf)]
    all_runs = _combined_run_text(wf)

    # Tag format r3s-<openwrt_ver>-<YYYYMMDD> with collision handling
    assert "r3s-" in all_runs
    assert "%Y%m%d" in all_runs
    assert "ls-remote" in all_runs or "gh release view" in all_runs

    # Validate manifest and sha256sums
    assert "generate_manifest.py" in all_runs and "--validate-manifest" in all_runs
    assert "sha256sum -c" in all_runs

    # Upload artifacts via actions/upload-artifact@v4
    upload_steps = [
        step for step in steps if str(step.get("uses", "")).startswith("actions/upload-artifact@v4")
    ]
    assert upload_steps, "build-release.yml must upload build artifacts with actions/upload-artifact@v4"
    upload_path = str(upload_steps[0].get("with", {}).get("path", ""))
    for artifact in ("sysupgrade.img.gz", "sha256sums.txt", "packages-manifest.txt", "release-manifest.json"):
        assert artifact in upload_path, f"upload-artifact path missing {artifact}"

    # GitHub Release publishing step
    release_steps = [
        step for step in steps if isinstance(step.get("run"), str) and "gh release create" in step["run"]
    ]
    assert release_steps, "build-release.yml must publish a GitHub Release via gh release create"
    rel_step = release_steps[0]
    rel_if = str(rel_step.get("if", ""))
    assert "publish_release" in rel_if
    assert "schedule" in rel_if
    assert "push" in rel_if

    rel_run = rel_step["run"]
    for asset in ("sysupgrade.img.gz", "sha256sums.txt", "packages-manifest.txt", "release-manifest.json"):
        assert asset in rel_run, f"GitHub Release publish step missing asset {asset}"
    rel_env = rel_step.get("env", {})
    assert "GH_TOKEN" in rel_env


@pytest.mark.parametrize("workflow_path", [CI_WORKFLOW, RELEASE_WORKFLOW])
def test_workflows_have_no_unsafe_expression_interpolation_in_run_blocks(workflow_path: Path) -> None:
    wf = _load_workflow(workflow_path)
    for job_name, step in _all_steps(wf):
        run_script = step.get("run")
        if not isinstance(run_script, str):
            continue
        matches = GHA_EXPR_RE.findall(run_script)
        assert not matches, (
            f"{workflow_path.name} job '{job_name}' step '{step.get('name', '<unnamed>')}' "
            f"contains direct GitHub expression interpolation in run: {matches!r}; "
            "pass dynamic values via env: instead"
        )


@pytest.mark.parametrize("workflow_path", [CI_WORKFLOW, RELEASE_WORKFLOW])
def test_workflow_run_blocks_pass_bash_syntax_check(workflow_path: Path) -> None:
    wf = _load_workflow(workflow_path)
    for job_name, step in _all_steps(wf):
        run_script = step.get("run")
        if not isinstance(run_script, str):
            continue
        shell = step.get("shell", "bash")
        if "bash" not in str(shell):
            continue
        proc = subprocess.run(
            ["bash", "-n"],
            input=run_script,
            text=True,
            capture_output=True,
            check=False,
        )
        assert proc.returncode == 0, (
            f"bash -n failed in {workflow_path.name} job '{job_name}' "
            f"step '{step.get('name', '<unnamed>')}':\n{proc.stderr}"
        )


def test_readme_documents_architecture_packages_security_updater_tests_and_migration() -> None:
    assert README_PATH.is_file(), "README.md is missing"
    content = README_PATH.read_text(encoding="utf-8")

    # Architecture & hardware/rootfs details
    for token in (
        "NanoPi R3S",
        "25.12",
        "1024",
        "ext4",
        "ImageBuilder",
        "release-manifest.json",
    ):
        assert token in content, f"README.md missing expected architecture detail: {token}"

    # Key included packages
    for pkg in ("dnsmasq-full", "nikki", "luci-app-nikki", "luci-theme-argon", "tailscale"):
        assert pkg in content, f"README.md missing included package: {pkg}"

    # Zero-secret invariant
    assert "check_secrets.py" in content
    assert "zero-secret" in content.lower() or "zero secret" in content.lower()

    # LuCI updater documentation
    assert "GitHub Sysupgrade" in content
    assert "sysupgrade -T" in content
    assert "sha256" in content.lower()

    # Local testing instructions
    assert "pytest" in content

    # Migration runbook link
    assert "docs/migration-24.10-to-25.12.md" in content


def _find_step(workflow_path: Path, *, step_id: str | None = None, name_substr: str | None = None) -> dict[str, Any]:
    wf = _load_workflow(workflow_path)
    for _, step in _all_steps(wf):
        if step_id is not None and step.get("id") == step_id:
            return step
        if name_substr is not None and name_substr in str(step.get("name", "")):
            return step
    raise AssertionError(f"Step not found in {workflow_path.name}: id={step_id!r}, name={name_substr!r}")


def _write_executable(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def test_major_guard_step_creates_then_updates_deduplicated_issue(tmp_path: Path) -> None:
    step = _find_step(RELEASE_WORKFLOW, step_id="major_guard")
    script = step["run"]

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log_file = tmp_path / "gh.log"
    issues_file = tmp_path / "issues.json"

    _write_executable(
        bin_dir / "gh",
        f"""#!/usr/bin/env bash
set -euo pipefail
printf '%s\\n' "$*" >> "{log_file}"
if [[ "$1" == "issue" && "$2" == "list" ]]; then
  cat "{issues_file}"
  exit 0
fi
exit 0
""",
    )

    env = os.environ.copy()
    env["PATH"] = f"{bin_dir}:{env['PATH']}"
    env.update(
        {
            "GH_TOKEN": "test-placeholder",
            "OPENWRT_SERIES": "25.12",
            "OPENWRT_VERSION": "25.12.6",
            "NEWER_MAJOR_VERSION": "26.05.0",
            "REPO_SLUG": "hunmar/nanopi-r3s-openwrt",
            "RUN_ID": "12345",
            "SERVER_URL": "https://github.com",
        }
    )

    # First run: no existing tracking issue -> opens one via `gh issue create`
    issues_file.write_text("[]\n", encoding="utf-8")
    res1 = subprocess.run(["bash", "-c", script], env=env, text=True, capture_output=True, check=False)
    assert res1.returncode == 0, res1.stderr
    assert "::notice::" in res1.stdout
    calls1 = log_file.read_text(encoding="utf-8").splitlines()
    assert any(line.startswith("issue create ") for line in calls1), calls1
    assert not any(line.startswith("issue edit ") for line in calls1), calls1

    # Second run: open issue with marker already exists -> updates via `gh issue edit 42`, no duplicate create
    log_file.write_text("", encoding="utf-8")
    issues_file.write_text(
        json.dumps(
            [
                {
                    "number": 42,
                    "title": "Old title",
                    "body": "<!-- openwrt-major-series-guard -->\nexisting body",
                }
            ]
        ),
        encoding="utf-8",
    )
    res2 = subprocess.run(["bash", "-c", script], env=env, text=True, capture_output=True, check=False)
    assert res2.returncode == 0, res2.stderr
    calls2 = log_file.read_text(encoding="utf-8").splitlines()
    assert any(line.startswith("issue edit 42 ") for line in calls2), calls2
    assert not any(line.startswith("issue create ") for line in calls2), calls2


def test_tag_computation_step_handles_existing_tag_and_release_collisions(tmp_path: Path) -> None:
    step = _find_step(RELEASE_WORKFLOW, step_id="tag")
    script = step["run"]

    today = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d")
    base_tag = f"r3s-25.12.6-{today}"

    origin = tmp_path / "origin.git"
    work = tmp_path / "work"
    subprocess.run(["git", "init", "--bare", str(origin)], check=True, capture_output=True)
    subprocess.run(["git", "init", str(work)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(work), "config", "user.email", "ci@example.invalid"], check=True)
    subprocess.run(["git", "-C", str(work), "config", "user.name", "CI Test"], check=True)
    (work / "README.md").write_text("test\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(work), "add", "README.md"], check=True)
    subprocess.run(["git", "-C", str(work), "commit", "-m", "init"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(work), "remote", "add", "origin", str(origin)], check=True)
    # Create colliding git tag for base_tag on origin
    subprocess.run(["git", "-C", str(work), "tag", base_tag], check=True)
    subprocess.run(["git", "-C", str(work), "push", "origin", base_tag], check=True, capture_output=True)

    # Stub gh where `${base_tag}-2` collides as an existing GitHub Release
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _write_executable(
        bin_dir / "gh",
        f"""#!/usr/bin/env bash
if [[ "$1" == "release" && "$2" == "view" && "$3" == "{base_tag}-2" ]]; then
  exit 0
fi
exit 1
""",
    )

    gh_out = tmp_path / "github_output.txt"
    gh_out.write_text("", encoding="utf-8")
    env = os.environ.copy()
    env["PATH"] = f"{bin_dir}:{env['PATH']}"
    env.update(
        {
            "GH_TOKEN": "test-placeholder",
            "OPENWRT_VERSION": "25.12.6",
            "EVENT_NAME": "schedule",
            "REF_TYPE": "branch",
            "REF_NAME": "main",
            "REPO_SLUG": "hunmar/nanopi-r3s-openwrt",
            "GITHUB_OUTPUT": str(gh_out),
        }
    )

    res = subprocess.run(["bash", "-c", script], cwd=work, env=env, text=True, capture_output=True, check=False)
    assert res.returncode == 0, res.stderr
    outputs = dict(
        line.split("=", 1) for line in gh_out.read_text(encoding="utf-8").splitlines() if "=" in line
    )
    assert outputs["firmware_tag"] == f"{base_tag}-3"

    # Explicit tag push preserves the pushed tag name verbatim
    gh_out_tag = tmp_path / "github_output_tag.txt"
    gh_out_tag.write_text("", encoding="utf-8")
    env_tag = env.copy()
    env_tag.update(
        {
            "EVENT_NAME": "push",
            "REF_TYPE": "tag",
            "REF_NAME": "r3s-25.12.6-20261220",
            "GITHUB_OUTPUT": str(gh_out_tag),
        }
    )
    res_tag = subprocess.run(
        ["bash", "-c", script], cwd=work, env=env_tag, text=True, capture_output=True, check=False
    )
    assert res_tag.returncode == 0, res_tag.stderr
    outputs_tag = dict(
        line.split("=", 1) for line in gh_out_tag.read_text(encoding="utf-8").splitlines() if "=" in line
    )
    assert outputs_tag["firmware_tag"] == "r3s-25.12.6-20261220"


def test_ci_shell_validation_step_checks_extensionless_posix_scripts(tmp_path: Path) -> None:
    step = _find_step(CI_WORKFLOW, name_substr="Validate shell scripts")
    script = step["run"]

    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "build_image.sh").write_text("#!/usr/bin/env bash\necho ok\n", encoding="utf-8")
    init_dir = tmp_path / "files" / "etc" / "init.d"
    rpcd_dir = tmp_path / "files" / "usr" / "libexec" / "rpcd"
    init_dir.mkdir(parents=True)
    rpcd_dir.mkdir(parents=True)
    (init_dir / "tailscale").write_text("#!/bin/sh /etc/rc.common\nSTART=80\n", encoding="utf-8")
    (rpcd_dir / "gh_sysupgrade").write_text("#!/bin/sh\necho ok\n", encoding="utf-8")

    ok_res = subprocess.run(["bash", "-c", script], cwd=tmp_path, text=True, capture_output=True, check=False)
    assert ok_res.returncode == 0, ok_res.stderr
    assert "Verified 2 POSIX shell script(s)" in ok_res.stdout

    # Introduce a POSIX syntax error in an extensionless script -> must fail
    (rpcd_dir / "gh_sysupgrade").write_text("#!/bin/sh\nif [ 1 -eq 1 ]; then\n", encoding="utf-8")
    bad_res = subprocess.run(["bash", "-c", script], cwd=tmp_path, text=True, capture_output=True, check=False)
    assert bad_res.returncode != 0
