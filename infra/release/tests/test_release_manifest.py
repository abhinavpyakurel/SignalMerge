"""Validation tests for release.json manifest writer and publish workflow contracts."""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
from copy import deepcopy
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "infra" / "release" / "write_release_manifest.py"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"
VALID_FIXTURE = REPO_ROOT / "infra" / "release" / "testdata" / "release.valid.json"

GIT_SHA = "0123456789abcdef0123456789abcdef01234567"
PREFIX = "ghcr.io/example/signalmerge"
DIGESTS = {
    "analysis-service": "sha256:" + ("a" * 64),
    "report-service": "sha256:" + ("b" * 64),
    "migrate": "sha256:" + ("c" * 64),
    "gateway": "sha256:" + ("d" * 64),
}


def _load_script_module():
    spec = importlib.util.spec_from_file_location("write_release_manifest", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


MANIFEST = _load_script_module()


class TestWriteReleaseManifest:
    def test_build_manifest_includes_sha_and_four_exact_digests(self) -> None:
        data = MANIFEST.build_manifest(
            git_sha=GIT_SHA,
            image_prefix=PREFIX,
            digests=DIGESTS,
        )
        assert data["schema_version"] == 1
        assert data["git_sha"] == GIT_SHA
        assert data["release_tag"] == f"release-{GIT_SHA}"
        assert set(data["images"]) == set(DIGESTS)
        for name, digest in DIGESTS.items():
            entry = data["images"][name]
            assert entry["digest"] == digest
            assert entry["tag"] == GIT_SHA
            assert entry["reference"] == f"{PREFIX}/{name}@{digest}"
            assert entry["repository"] == f"{PREFIX}/{name}"

    def test_validate_fixture(self) -> None:
        raw = json.loads(VALID_FIXTURE.read_text(encoding="utf-8"))
        assert MANIFEST.validate_manifest(raw) == raw

    def test_rejects_missing_image(self) -> None:
        digests = dict(DIGESTS)
        del digests["gateway"]
        with pytest.raises(ValueError, match="missing digests"):
            MANIFEST.build_manifest(
                git_sha=GIT_SHA,
                image_prefix=PREFIX,
                digests=digests,
            )

    def test_rejects_invalid_digest(self) -> None:
        digests = dict(DIGESTS)
        digests["migrate"] = "sha256:deadbeef"
        with pytest.raises(ValueError, match="migrate"):
            MANIFEST.build_manifest(
                git_sha=GIT_SHA,
                image_prefix=PREFIX,
                digests=digests,
            )

    def test_rejects_inconsistent_manifest(self) -> None:
        raw = deepcopy(json.loads(VALID_FIXTURE.read_text(encoding="utf-8")))
        raw["images"]["gateway"]["reference"] = "ghcr.io/example/signalmerge/gateway@sha256:" + (
            "e" * 64
        )
        with pytest.raises(ValueError, match="inconsistent"):
            MANIFEST.validate_manifest(raw)

    def test_cli_writes_and_validates(self, tmp_path: Path) -> None:
        out = tmp_path / "release.json"
        write = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--git-sha",
                GIT_SHA,
                "--image-prefix",
                PREFIX,
                "--analysis-digest",
                DIGESTS["analysis-service"],
                "--report-digest",
                DIGESTS["report-service"],
                "--migrate-digest",
                DIGESTS["migrate"],
                "--gateway-digest",
                DIGESTS["gateway"],
                "--output",
                str(out),
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        assert write.returncode == 0, write.stderr
        assert out.is_file()
        payload = json.loads(out.read_text(encoding="utf-8"))
        assert payload["git_sha"] == GIT_SHA
        assert payload["images"]["analysis-service"]["digest"] == DIGESTS["analysis-service"]

        validate = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--output",
                str(out),
                "--validate-only",
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        assert validate.returncode == 0, validate.stderr


class TestPublishWorkflowReleaseContracts:
    def test_workflow_keeps_default_contents_read(self) -> None:
        text = WORKFLOW.read_text(encoding="utf-8")
        assert re.search(r"(?m)^permissions:\n  contents: read\s*$", text)

    def test_publish_job_minimal_elevated_permissions(self) -> None:
        text = WORKFLOW.read_text(encoding="utf-8")
        block = _job_block(text, "publish-ghcr")
        assert "contents: write" in block
        assert "packages: write" in block
        assert "id-token: write" not in block
        assert "actions: write" not in block

    def test_publish_serialized_and_main_not_cancelled(self) -> None:
        text = WORKFLOW.read_text(encoding="utf-8")
        assert "cancel-in-progress: ${{ github.event_name == 'pull_request' }}" in text
        block = _job_block(text, "publish-ghcr")
        assert "group: signalmerge-publish-ghcr" in block
        assert "cancel-in-progress: false" in block

    def test_release_steps_require_all_digests_and_tip_guard(self) -> None:
        text = WORKFLOW.read_text(encoding="utf-8")
        block = _job_block(text, "publish-ghcr")
        assert "id: digests" in block
        assert "infra/release/write_release_manifest.py" in block
        assert ".github/scripts/write-release-manifest.py" not in block
        assert "origin/main" in block
        assert "gh release create" in block
        assert "release.json" in block
        assert "stale" in block
        for name in (
            "analysis-service",
            "report-service",
            "migrate",
            "gateway",
        ):
            assert name in block

    def test_release_only_on_main_after_ci(self) -> None:
        text = WORKFLOW.read_text(encoding="utf-8")
        block = _job_block(text, "publish-ghcr")
        assert "needs: [ci]" in block
        assert "github.ref == 'refs/heads/main'" in block
        assert "needs.ci.result == 'success'" in block
        # Job if-condition must not run on pull_request events.
        assert "github.event_name == 'push'" in block
        assert "workflow_dispatch" in block


def _job_block(text: str, job_id: str) -> str:
    pattern = rf"(?ms)^  {re.escape(job_id)}:\n(.*?)(?=^  [a-z0-9-]+:|\Z)"
    match = re.search(pattern, text)
    assert match is not None, f"job {job_id} not found"
    return match.group(1)
