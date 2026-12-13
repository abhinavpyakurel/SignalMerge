#!/usr/bin/env python3
"""Pull-based SignalMerge release deployer for compose.release.yml + release.json.

Fetches a trusted GitHub Release, validates the manifest, pulls digest-pinned
images, switches the stack only after preflight checks, verifies health/smoke,
and rolls back automatically on failure. Never runs database migrations —
Alembic current must already equal the candidate migrate image head. Production
secrets in .env.prod are never rewritten. Optional systemd oneshot + timer unit
files live under infra/deploy/systemd/ for /home/ubuntu/signalmerge (not enabled
by default; see README).

``--dry-run`` is strictly read-only: real GitHub/Docker/config inspection only,
no lock/state/env/stack mutations, sanitized plan output, and explicit
unverifiable checks.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

IMAGE_NAMES = (
    "analysis-service",
    "report-service",
    "migrate",
    "gateway",
)
# Always-on app services used to verify bootstrap against the live stack.
RUNNING_IMAGE_NAMES = (
    "analysis-service",
    "report-service",
    "gateway",
)
IMAGE_ENV = {
    "analysis-service": "IMAGE_ANALYSIS",
    "report-service": "IMAGE_REPORT",
    "migrate": "IMAGE_MIGRATE",
    "gateway": "IMAGE_GATEWAY",
}
RELEASE_TAG_RE = re.compile(r"^release-([0-9a-f]{40})$")
STATE_SCHEMA_VERSION = 1
COMPOSE_REQUIRED_SNIPPETS = (
    'image: ${IMAGE_MIGRATE:?IMAGE_MIGRATE is required}',
    'image: ${IMAGE_ANALYSIS:?IMAGE_ANALYSIS is required}',
    'image: ${IMAGE_REPORT:?IMAGE_REPORT is required}',
    'image: ${IMAGE_GATEWAY:?IMAGE_GATEWAY is required}',
    'profiles: ["ops"]',
    'command: ["alembic", "upgrade", "head"]',
    '"127.0.0.1:8080:80"',
    'entrypoint: ["/docker-entrypoint.prod.sh"]',
    "TRUSTED_PROXY_IP: ${TRUSTED_PROXY_IP:?TRUSTED_PROXY_IP is required}",
    "condition: service_healthy",
    "driver: bridge",
)
COMPOSE_FORBIDDEN_PATTERNS = (
    re.compile(r"(?m)^\s+build\s*:"),
    re.compile(r"(?m)^\s+dockerfile\s*:"),
    re.compile(r"(?m)^\s+context\s*:"),
)


class DeployError(Exception):
    """Abort deploy without mutating the live stack when possible."""


class DeployFailed(Exception):
    """Deploy attempted and failed; rollback may be required."""


@dataclass(frozen=True)
class Paths:
    repo_root: Path
    compose_file: Path
    env_prod: Path
    env_release: Path
    state_dir: Path
    state_file: Path
    lock_dir: Path
    work_dir: Path

    @property
    def env_release_backup(self) -> Path:
        return self.state_dir / "env.release.previous"


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _load_manifest_module() -> Any:
    """Load shared release validation from infra/release (never .github)."""
    script = (
        Path(__file__).resolve().parents[1] / "release" / "write_release_manifest.py"
    )
    spec = importlib.util.spec_from_file_location("write_release_manifest", script)
    if spec is None or spec.loader is None:
        raise DeployError(f"cannot load manifest helper: {script}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class CommandRunner:
    """Thin subprocess wrapper; tests replace run()."""

    def run(
        self,
        args: list[str],
        *,
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
        check: bool = True,
        timeout: int = 300,
        input_text: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        merged = os.environ.copy()
        if env:
            merged.update(env)
        result = subprocess.run(
            args,
            cwd=str(cwd) if cwd else None,
            env=merged,
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
            input=input_text,
        )
        if check and result.returncode != 0:
            raise DeployError(
                f"command failed ({result.returncode}): {' '.join(args)}\n"
                f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
            )
        return result


class DeployLock:
    """Exclusive directory lock (portable; safe for EC2 Linux and local tests)."""

    def __init__(self, lock_dir: Path) -> None:
        self.lock_dir = lock_dir
        self._held = False

    def acquire(self) -> None:
        self.lock_dir.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.lock_dir.mkdir()
        except FileExistsError as exc:
            pid_file = self.lock_dir / "pid"
            holder = pid_file.read_text(encoding="utf-8").strip() if pid_file.is_file() else "unknown"
            raise DeployError(
                f"deploy lock held by pid={holder} at {self.lock_dir}"
            ) from exc
        (self.lock_dir / "pid").write_text(f"{os.getpid()}\n", encoding="utf-8")
        self._held = True

    def release(self) -> None:
        if not self._held:
            return
        shutil.rmtree(self.lock_dir, ignore_errors=True)
        self._held = False

    def __enter__(self) -> DeployLock:
        self.acquire()
        return self

    def __exit__(self, *args: object) -> None:
        self.release()


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=str(path.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json_atomic(path: Path, data: dict[str, Any]) -> None:
    atomic_write_text(path, json.dumps(data, indent=2, sort_keys=False) + "\n")


def compose_fingerprint(compose_text: str) -> str:
    return hashlib.sha256(compose_text.encode("utf-8")).hexdigest()


def assert_compose_compatible(compose_text: str) -> str:
    for pattern in COMPOSE_FORBIDDEN_PATTERNS:
        if pattern.search(compose_text):
            raise DeployError(
                "incompatible compose.release.yml: build/context/dockerfile directives are forbidden"
            )
    for snippet in COMPOSE_REQUIRED_SNIPPETS:
        if snippet not in compose_text:
            raise DeployError(
                f"incompatible compose.release.yml: missing required contract snippet: {snippet}"
            )
    for service in IMAGE_NAMES:
        if re.search(rf"(?m)^  {re.escape(service)}:\s*$", compose_text) is None:
            raise DeployError(
                f"incompatible compose.release.yml: missing service {service}"
            )
    return compose_fingerprint(compose_text)


def env_release_text(manifest: Mapping[str, Any]) -> str:
    lines = [
        "# Generated by infra/deploy/deploy_release.py — do not edit by hand during deploys.",
        f"# release_tag={manifest['release_tag']}",
        f"# git_sha={manifest['git_sha']}",
    ]
    images = manifest["images"]
    for name in IMAGE_NAMES:
        lines.append(f"{IMAGE_ENV[name]}={images[name]['reference']}")
    return "\n".join(lines) + "\n"


def parse_env_release(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        values[key.strip()] = value.strip()
    return values


def validate_trusted_manifest(
    data: dict[str, Any],
    *,
    image_prefix: str,
    expected_tag: str | None,
    manifest_mod: Any,
) -> dict[str, Any]:
    manifest = manifest_mod.validate_manifest(data)
    if expected_tag is not None and manifest["release_tag"] != expected_tag:
        raise DeployError(
            f"release_tag mismatch: asset has {manifest['release_tag']}, release is {expected_tag}"
        )
    match = RELEASE_TAG_RE.fullmatch(manifest["release_tag"])
    if match is None or match.group(1) != manifest["git_sha"]:
        raise DeployError("release_tag/git_sha consistency check failed")

    prefix = image_prefix.strip().lower().rstrip("/")
    for name in IMAGE_NAMES:
        entry = manifest["images"][name]
        expected_repo = f"{prefix}/{name}"
        if entry["repository"].lower() != expected_repo:
            raise DeployError(
                f"repository allowlist violation for {name}: "
                f"{entry['repository']} != {expected_repo}"
            )
        expected_ref = f"{expected_repo}@{entry['digest']}"
        if entry["reference"].lower() != expected_ref:
            raise DeployError(f"digest reference mismatch for {name}")
        if entry["tag"] != manifest["git_sha"]:
            raise DeployError(f"image tag must equal git_sha for {name}")
    return manifest


def empty_state() -> dict[str, Any]:
    return {
        "schema_version": STATE_SCHEMA_VERSION,
        "compose_fingerprint": None,
        "current": None,
        "previous": None,
        "last_failed": None,
    }


def load_state(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return empty_state()
    data = read_json(path)
    if data.get("schema_version") != STATE_SCHEMA_VERSION:
        raise DeployError(f"unsupported deploy state schema: {data.get('schema_version')}")
    return data


def save_state(path: Path, state: dict[str, Any]) -> None:
    write_json_atomic(path, state)


def release_record(manifest: Mapping[str, Any], *, status: str, error: str | None = None) -> dict[str, Any]:
    record = {
        "release_tag": manifest["release_tag"],
        "git_sha": manifest["git_sha"],
        "images": {
            name: {
                "repository": manifest["images"][name]["repository"],
                "digest": manifest["images"][name]["digest"],
                "reference": manifest["images"][name]["reference"],
            }
            for name in IMAGE_NAMES
        },
        "status": status,
        "at": _utc_now(),
    }
    if error:
        record["error"] = error
    return record


class GitHubReleaseClient:
    def __init__(
        self,
        runner: CommandRunner,
        *,
        github_repo: str,
        token: str | None,
    ) -> None:
        self.runner = runner
        self.github_repo = github_repo
        self.token = token

    def _gh_env(self) -> dict[str, str]:
        env: dict[str, str] = {}
        if self.token:
            env["GH_TOKEN"] = self.token
            env["GITHUB_TOKEN"] = self.token
        return env

    def latest_trusted_release(self) -> dict[str, str]:
        result = self.runner.run(
            [
                "gh",
                "release",
                "list",
                "--repo",
                self.github_repo,
                "--limit",
                "20",
                "--json",
                "tagName,isDraft,isPrerelease,publishedAt,createdAt",
            ],
            env=self._gh_env(),
        )
        releases = json.loads(result.stdout)
        for item in releases:
            tag = item.get("tagName") or ""
            if item.get("isDraft") or item.get("isPrerelease"):
                continue
            if RELEASE_TAG_RE.fullmatch(tag) is None:
                continue
            return {
                "tag": tag,
                "published_at": item.get("publishedAt") or item.get("createdAt") or "",
            }
        raise DeployError(
            f"no trusted published release tags matching release-<sha> in {self.github_repo}"
        )

    def release_meta(self, tag: str) -> dict[str, str]:
        if RELEASE_TAG_RE.fullmatch(tag) is None:
            raise DeployError(f"refusing untrusted release tag: {tag}")
        result = self.runner.run(
            [
                "gh",
                "release",
                "view",
                tag,
                "--repo",
                self.github_repo,
                "--json",
                "tagName,isDraft,isPrerelease,publishedAt,createdAt",
            ],
            env=self._gh_env(),
        )
        item = json.loads(result.stdout)
        if item.get("isDraft") or item.get("isPrerelease"):
            raise DeployError(f"refusing draft/prerelease tag: {tag}")
        if (item.get("tagName") or "") != tag:
            raise DeployError(f"release view tag mismatch for {tag}")
        return {
            "tag": tag,
            "published_at": item.get("publishedAt") or item.get("createdAt") or "",
        }

    def download_release_json(self, tag: str, dest: Path) -> Path:
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            dest.unlink()
        self.runner.run(
            [
                "gh",
                "release",
                "download",
                tag,
                "--repo",
                self.github_repo,
                "--pattern",
                "release.json",
                "--dir",
                str(dest.parent),
                "--clobber",
            ],
            env=self._gh_env(),
        )
        path = dest.parent / "release.json"
        if not path.is_file():
            raise DeployError(f"release.json asset missing from release {tag}")
        if path != dest:
            os.replace(path, dest)
        return dest


class Deployer:
    def __init__(
        self,
        paths: Paths,
        *,
        image_prefix: str,
        github_repo: str,
        runner: CommandRunner | None = None,
        github: GitHubReleaseClient | None = None,
        health_url: str = "http://127.0.0.1:8080/health",
        smoke_url: str = "http://127.0.0.1:8080/api/v1/analyses",
        health_timeout_sec: int = 120,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.paths = paths
        self.image_prefix = image_prefix.strip().lower().rstrip("/")
        self.github_repo = github_repo
        self.runner = runner or CommandRunner()
        token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
        self.github = github or GitHubReleaseClient(
            self.runner, github_repo=github_repo, token=token
        )
        self.health_url = health_url
        self.smoke_url = smoke_url
        self.health_timeout_sec = health_timeout_sec
        self.sleep = sleep
        self.manifest_mod = _load_manifest_module()

    def compose_cmd(self, *args: str, env_release: Path | None = None) -> list[str]:
        release = env_release or self.paths.env_release
        return [
            "docker",
            "compose",
            "-f",
            str(self.paths.compose_file),
            "--env-file",
            str(self.paths.env_prod),
            "--env-file",
            str(release),
            *args,
        ]

    def ensure_prerequisites(self) -> str:
        if not self.paths.compose_file.is_file():
            raise DeployError(f"missing compose file: {self.paths.compose_file}")
        if not self.paths.env_prod.is_file():
            raise DeployError(
                f"missing production secrets file (preserved, never rewritten): {self.paths.env_prod}"
            )
        compose_text = self.paths.compose_file.read_text(encoding="utf-8")
        return assert_compose_compatible(compose_text)

    def running_image_digests(self) -> dict[str, dict[str, str]]:
        """Return allowlisted digest refs for running app containers.

        RepoDigests is an image field, not a container field. Inspect the
        container for its image ID / Config.Image, then inspect the image.
        """
        images: dict[str, dict[str, str]] = {}
        for name in RUNNING_IMAGE_NAMES:
            result = self.runner.run(
                self.compose_cmd("ps", "-q", name),
                cwd=self.paths.repo_root,
                check=False,
            )
            cid = result.stdout.strip().splitlines()
            if result.returncode != 0 or not cid:
                raise DeployError(
                    f"bootstrap requires running container for service {name}"
                )
            container_inspected = self.runner.run(
                [
                    "docker",
                    "inspect",
                    "--format",
                    "{{.Image}}|{{.Config.Image}}",
                    cid[0],
                ],
                cwd=self.paths.repo_root,
                check=False,
            )
            if container_inspected.returncode != 0:
                detail = (container_inspected.stderr or container_inspected.stdout).strip()
                raise DeployError(
                    f"failed to inspect running container for {name}"
                    + (f": {detail}" if detail else "")
                )
            image_id, _, config_image = container_inspected.stdout.strip().partition("|")
            image_id = image_id.strip()
            if not image_id:
                raise DeployError(f"running container for {name} has empty image id")
            image_inspected = self.runner.run(
                [
                    "docker",
                    "image",
                    "inspect",
                    "--format",
                    "{{json .RepoDigests}}",
                    image_id,
                ],
                cwd=self.paths.repo_root,
                check=False,
            )
            if image_inspected.returncode != 0:
                detail = (image_inspected.stderr or image_inspected.stdout).strip()
                raise DeployError(
                    f"failed to inspect image for {name}"
                    + (f": {detail}" if detail else "")
                )
            digest = self._digest_from_inspect(
                name, image_inspected.stdout.strip(), config_image
            )
            repository = f"{self.image_prefix}/{name}"
            images[name] = {
                "repository": repository,
                "digest": digest,
                "reference": f"{repository}@{digest}",
            }
        return images

    def _digest_from_inspect(
        self, name: str, repo_digests_json: str, config_image: str
    ) -> str:
        expected_repo = f"{self.image_prefix}/{name}"
        try:
            repo_digests = json.loads(repo_digests_json or "[]")
        except json.JSONDecodeError as exc:
            raise DeployError(f"invalid RepoDigests for {name}") from exc
        if isinstance(repo_digests, list):
            for item in repo_digests:
                if not isinstance(item, str) or "@" not in item:
                    continue
                repository, digest = item.rsplit("@", 1)
                if repository.lower() == expected_repo and digest.startswith("sha256:"):
                    return digest
        # Fall back to Config.Image when it is already a digest reference.
        image = config_image.strip()
        if "@sha256:" in image:
            repository, digest = image.rsplit("@", 1)
            if repository.lower() == expected_repo and digest.startswith("sha256:"):
                return digest
        raise DeployError(
            f"running {name} image is not an allowlisted digest reference "
            f"(expected {expected_repo}@sha256:...)"
        )

    def _infer_git_sha_from_config_image(self, config_image: str) -> str | None:
        image = config_image.strip()
        if ":" in image and "@" not in image:
            tag = image.rsplit(":", 1)[-1]
            if re.fullmatch(r"[0-9a-f]{40}", tag):
                return tag
        return None

    def _service_container_id(self, name: str) -> str | None:
        result = self.runner.run(
            self.compose_cmd("ps", "-q", name),
            cwd=self.paths.repo_root,
            check=False,
        )
        lines = result.stdout.strip().splitlines()
        if result.returncode != 0 or not lines:
            return None
        return lines[0].strip() or None

    def initialize_state_from_deployed(self, state: dict[str, Any]) -> dict[str, Any]:
        if state.get("current"):
            return state

        values = parse_env_release(self.paths.env_release)
        any_running = any(self._service_container_id(name) for name in RUNNING_IMAGE_NAMES)
        if not values and not any_running:
            # Fresh host: no active release to bootstrap.
            return state
        if not values:
            raise DeployError(
                "bootstrap requires .env.release matching running container digests"
            )
        if not any_running:
            raise DeployError(
                "bootstrap requires running analysis-service, report-service, and gateway "
                "containers to verify .env.release"
            )

        running = self.running_image_digests()
        for name in RUNNING_IMAGE_NAMES:
            env_key = IMAGE_ENV[name]
            ref = values.get(env_key, "").strip()
            if not ref:
                raise DeployError(
                    f"bootstrap mismatch: .env.release missing {env_key} "
                    "while containers are running"
                )
            if ref.lower() != running[name]["reference"].lower():
                raise DeployError(
                    f"bootstrap mismatch for {name}: .env.release has {ref}, "
                    f"running container has {running[name]['reference']}"
                )
        migrate_ref = values.get("IMAGE_MIGRATE", "").strip()
        if not migrate_ref or "@sha256:" not in migrate_ref:
            raise DeployError("bootstrap requires IMAGE_MIGRATE digest in .env.release")
        migrate_repo, migrate_digest = migrate_ref.rsplit("@", 1)
        expected_migrate = f"{self.image_prefix}/migrate"
        if migrate_repo.lower() != expected_migrate:
            raise DeployError(
                f"bootstrap IMAGE_MIGRATE repository not allowlisted: {migrate_repo}"
            )
        running["migrate"] = {
            "repository": expected_migrate,
            "digest": migrate_digest,
            "reference": f"{expected_migrate}@{migrate_digest}",
        }

        git_sha = None
        gateway_cid = self._service_container_id("gateway")
        if gateway_cid:
            inspected = self.runner.run(
                [
                    "docker",
                    "inspect",
                    "--format",
                    "{{.Config.Image}}",
                    gateway_cid,
                ],
                check=False,
            )
            if inspected.returncode == 0:
                git_sha = self._infer_git_sha_from_config_image(inspected.stdout)

        release_tag = f"release-{git_sha}" if git_sha else "bootstrap"
        state["current"] = {
            "release_tag": release_tag,
            "git_sha": git_sha,
            "images": running,
            "status": "success",
            "at": _utc_now(),
            "bootstrapped_from": "running-containers+env.release",
        }
        return state

    def assert_not_previously_failed(
        self, state: dict[str, Any], candidate: Mapping[str, Any]
    ) -> None:
        last_failed = state.get("last_failed") or {}
        if last_failed.get("git_sha") and last_failed.get("git_sha") == candidate["git_sha"]:
            raise DeployError(
                f"refusing to retry previously failed release {candidate['release_tag']}; "
                "deploy a newer published release after fixing the failure"
            )

    def assert_not_stale(self, state: dict[str, Any], candidate: Mapping[str, Any], published_at: str) -> None:
        current = state.get("current") or {}
        current_sha = current.get("git_sha")
        if not current_sha:
            return
        if candidate["git_sha"] == current_sha:
            return
        current_published = current.get("published_at") or ""
        if current_published and published_at and published_at < current_published:
            raise DeployError(
                f"stale release refused: {candidate['release_tag']} published_at={published_at} "
                f"is older than current {current.get('release_tag')} published_at={current_published}"
            )
        if current_published and not published_at:
            raise DeployError(
                f"stale release refused: {candidate['release_tag']} has no published_at "
                f"while current release {current.get('release_tag')} is recorded"
            )

    def skip_unchanged(self, state: dict[str, Any], candidate: Mapping[str, Any]) -> bool:
        current = state.get("current") or {}
        if current.get("git_sha") and current.get("git_sha") == candidate["git_sha"]:
            return True
        current_images = current.get("images") or {}
        if not current_images:
            return False
        return all(
            (current_images.get(name) or {}).get("digest")
            == candidate["images"][name]["digest"]
            for name in IMAGE_NAMES
        )

    def pull_images(self, env_release: Path) -> None:
        self.runner.run(
            self.compose_cmd("pull", env_release=env_release),
            cwd=self.paths.repo_root,
            timeout=600,
        )

    def database_url_from_prod(self) -> str:
        values = parse_env_release(self.paths.env_prod)
        url = values.get("DATABASE_URL", "").strip()
        if not url:
            raise DeployError("DATABASE_URL missing from .env.prod")
        return url

    def alembic_heads(self, migrate_ref: str) -> str:
        result = self.runner.run(
            [
                "docker",
                "run",
                "--rm",
                "--entrypoint",
                "alembic",
                migrate_ref,
                "heads",
            ],
            cwd=self.paths.repo_root,
        )
        heads = [
            line.strip().split()[0]
            for line in result.stdout.splitlines()
            if line.strip() and not line.strip().startswith("FAILED")
        ]
        if len(heads) != 1:
            raise DeployError(f"expected exactly one alembic head, got {heads!r}")
        return heads[0]

    def alembic_current(self, migrate_ref: str) -> str:
        """Read DB revision using the candidate migrate image (no schema changes)."""
        result = self.runner.run(
            [
                "docker",
                "run",
                "--rm",
                "-e",
                f"DATABASE_URL={self.database_url_from_prod()}",
                "--entrypoint",
                "alembic",
                migrate_ref,
                "current",
            ],
            cwd=self.paths.repo_root,
        )
        for line in result.stdout.splitlines():
            line = line.strip()
            if not line:
                continue
            return line.split()[0]
        return ""

    def assert_alembic_ready(self, manifest: Mapping[str, Any]) -> None:
        """Abort before switching when DB revision != candidate heads. Never migrates."""
        migrate_ref = manifest["images"]["migrate"]["reference"]
        heads = self.alembic_heads(migrate_ref)
        current = self.alembic_current(migrate_ref)
        if current != heads:
            raise DeployError(
                "alembic revision mismatch; refusing to switch release "
                f"(current={current!r}, candidate_heads={heads!r}). "
                "Apply migrations manually with compose.release.yml --profile ops, "
                "then re-run deploy."
            )

    def up_stack(self, env_release: Path) -> None:
        self.runner.run(
            self.compose_cmd("up", "-d", "--remove-orphans", env_release=env_release),
            cwd=self.paths.repo_root,
            timeout=600,
        )

    def wait_healthy(self) -> None:
        deadline = time.monotonic() + self.health_timeout_sec
        while time.monotonic() < deadline:
            result = self.runner.run(
                self.compose_cmd("ps", "--format", "json"),
                cwd=self.paths.repo_root,
                check=False,
            )
            if result.returncode == 0 and self._compose_ps_healthy(result.stdout):
                return
            self.sleep(2)
        raise DeployFailed("timed out waiting for compose services to become healthy")

    @staticmethod
    def _compose_ps_healthy(stdout: str) -> bool:
        text = stdout.strip()
        if not text:
            return False
        rows: list[dict[str, Any]]
        if text.startswith("["):
            loaded = json.loads(text)
            if not isinstance(loaded, list):
                return False
            rows = loaded
        else:
            rows = []
            for line in text.splitlines():
                line = line.strip()
                if not line:
                    continue
                row = json.loads(line)
                if isinstance(row, dict):
                    rows.append(row)
        if not rows:
            return False
        for row in rows:
            service = str(row.get("Service") or row.get("Name") or "")
            if service == "migrate" or service.endswith("_migrate"):
                continue
            health = str(row.get("Health") or "").lower()
            state = str(row.get("State") or row.get("Status") or "").lower()
            if health:
                if health != "healthy":
                    return False
            elif "running" not in state:
                return False
        return True

    def http_smoke(self) -> None:
        self._http_get_ok(self.health_url)
        root = self.health_url.rsplit("/health", 1)[0] + "/"
        self._http_get_ok(root)
        body = json.dumps(
            {
                "reports": [
                    {"id": "1", "text": "The payment server is down"},
                    {"id": "2", "text": "Payment server outage right now"},
                    {"id": "3", "text": "I cannot reset my password"},
                ]
            }
        ).encode("utf-8")
        request = urllib.request.Request(
            self.smoke_url,
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                if response.status != 200:
                    raise DeployFailed(f"smoke POST expected 200, got {response.status}")
                payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.URLError as exc:
            raise DeployFailed(f"smoke POST failed: {exc}") from exc
        if "id" not in payload:
            raise DeployFailed(f"smoke POST missing analysis id: {payload!r}")

    def _http_get_ok(self, url: str) -> None:
        try:
            with urllib.request.urlopen(url, timeout=15) as response:
                if response.status != 200:
                    raise DeployFailed(f"GET {url} expected 200, got {response.status}")
        except urllib.error.URLError as exc:
            raise DeployFailed(f"GET {url} failed: {exc}") from exc

    def backup_env_release(self) -> None:
        if self.paths.env_release.is_file():
            atomic_write_text(
                self.paths.env_release_backup,
                self.paths.env_release.read_text(encoding="utf-8"),
            )

    def restore_env_release_from_backup(self) -> None:
        if not self.paths.env_release_backup.is_file():
            raise DeployError("cannot rollback: previous .env.release backup missing")
        atomic_write_text(
            self.paths.env_release,
            self.paths.env_release_backup.read_text(encoding="utf-8"),
        )

    def rollback(self, state: dict[str, Any], error: str, failed_manifest: Mapping[str, Any] | None) -> None:
        if failed_manifest is not None:
            state["last_failed"] = release_record(failed_manifest, status="failed", error=error)
        if self.paths.env_release_backup.is_file():
            self.restore_env_release_from_backup()
            try:
                self.pull_images(self.paths.env_release)
                self.up_stack(self.paths.env_release)
                self.wait_healthy()
                self.http_smoke()
            except Exception as rollback_exc:  # noqa: BLE001 - must surface both errors
                state["last_failed"] = {
                    **(state.get("last_failed") or {}),
                    "rollback_error": str(rollback_exc),
                    "at": _utc_now(),
                }
                save_state(self.paths.state_file, state)
                raise DeployFailed(
                    f"deploy failed ({error}); rollback also failed: {rollback_exc}"
                ) from rollback_exc
        save_state(self.paths.state_file, state)

    def image_available(self, reference: str) -> bool:
        result = self.runner.run(
            ["docker", "image", "inspect", reference],
            cwd=self.paths.repo_root,
            check=False,
        )
        return result.returncode == 0

    def lock_held(self) -> bool:
        return self.paths.lock_dir.is_dir()

    def current_stack_health_snapshot(self) -> str:
        """Read-only compose ps summary for dry-run reporting."""
        result = self.runner.run(
            self.compose_cmd("ps", "--format", "json"),
            cwd=self.paths.repo_root,
            check=False,
        )
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()
            return f"unreadable ({detail or f'exit {result.returncode}'})"
        if self._compose_ps_healthy(result.stdout):
            return "healthy"
        return "not-healthy-or-incomplete"

    def _print_dry_run_report(
        self,
        *,
        verified: list[str],
        planned: list[str],
        unverifiable: list[str],
        outcome: str,
    ) -> None:
        print("dry-run: read-only plan (no production mutations)")
        print("== Verified ==")
        for line in verified:
            print(f"- {line}")
        if planned:
            print("== Planned actions (not executed) ==")
            for line in planned:
                print(f"- {line}")
        print("== Unverifiable without mutating ==")
        if unverifiable:
            for line in unverifiable:
                print(f"- {line}")
        else:
            print("- (none)")
        print(f"dry-run OK: {outcome}")

    def dry_run(self, *, release_tag: str | None = None) -> int:
        """Strictly read-only deploy plan using real GitHub/Docker/config inspection."""
        verified: list[str] = []
        planned: list[str] = []
        unverifiable: list[str] = [
            "candidate image pull success from registry (docker pull mutates local image store)",
            "switched compose stack becoming healthy after up -d",
            "HTTP smoke POST success (skipped: would create analysis data)",
            "post-switch running container digests matching candidate",
        ]

        fingerprint = self.ensure_prerequisites()
        verified.append(
            f"compose.release.yml contract OK (fingerprint={fingerprint[:12]}…)"
        )
        verified.append(
            f".env.prod present (secrets not displayed; path={self.paths.env_prod.name})"
        )

        if self.lock_held():
            verified.append(
                f"deploy lock currently held at {self.paths.lock_dir.name} "
                "(dry-run does not acquire or clear it)"
            )
        else:
            verified.append("deploy lock not held")

        # In-memory bootstrap only — never persists state.json.
        state = self.initialize_state_from_deployed(load_state(self.paths.state_file))
        current = state.get("current") or {}
        if current.get("bootstrapped_from"):
            verified.append(
                "bootstrap digests match running containers + .env.release "
                f"(git_sha={current.get('git_sha') or 'unknown'})"
            )
        elif current.get("git_sha"):
            verified.append(
                f"loaded deploy state current git_sha={current.get('git_sha')}"
            )
        else:
            verified.append("no current release state (fresh or empty host)")

        stack_health = self.current_stack_health_snapshot()
        if stack_health in {"healthy", "not-healthy-or-incomplete"}:
            verified.append(f"current compose ps health snapshot: {stack_health}")
        else:
            unverifiable.append(f"current compose ps health: {stack_health}")

        with tempfile.TemporaryDirectory(prefix="signalmerge-dry-run-") as tmp:
            asset_path = Path(tmp) / "release.json"
            if release_tag:
                meta = self.github.release_meta(release_tag)
            else:
                meta = self.github.latest_trusted_release()
            self.github.download_release_json(meta["tag"], asset_path)
            raw = read_json(asset_path)
            manifest = validate_trusted_manifest(
                raw,
                image_prefix=self.image_prefix,
                expected_tag=meta["tag"],
                manifest_mod=self.manifest_mod,
            )

        verified.append(
            f"GitHub release {manifest['release_tag']} "
            f"published_at={meta.get('published_at') or 'unknown'}"
        )
        verified.append(
            "manifest trust OK (schema, allowlisted repositories, digest refs)"
        )
        for name in IMAGE_NAMES:
            digest = manifest["images"][name]["digest"]
            verified.append(f"candidate {name} digest={digest}")

        if self.skip_unchanged(state, manifest):
            self._print_dry_run_report(
                verified=verified,
                planned=[],
                unverifiable=unverifiable,
                outcome=f"would skip unchanged release {manifest['release_tag']}",
            )
            return 0

        self.assert_not_previously_failed(state, manifest)
        verified.append("candidate SHA not recorded in last_failed")
        self.assert_not_stale(state, manifest, meta.get("published_at") or "")
        verified.append("candidate is not stale vs current published_at")

        migrate_ref = manifest["images"]["migrate"]["reference"]
        if self.image_available(migrate_ref):
            self.assert_alembic_ready(manifest)
            verified.append(
                "alembic preflight OK (DB current matches candidate migrate heads; "
                "no upgrade run)"
            )
        else:
            unverifiable.append(
                "alembic current vs candidate heads "
                f"(migrate image not present locally: {migrate_ref}; "
                "refusing to docker-pull during dry-run)"
            )

        planned.extend(
            [
                f"backup .env.release to {self.paths.env_release_backup.name}",
                f"atomic write .env.release for {manifest['release_tag']}",
                "docker compose pull (digest-pinned images)",
                "docker compose up -d --remove-orphans",
                "wait for compose healthy + HTTP smoke GET/POST",
                f"persist .deploy/state.json current={manifest['release_tag']}",
            ]
        )
        self._print_dry_run_report(
            verified=verified,
            planned=planned,
            unverifiable=unverifiable,
            outcome=f"would deploy {manifest['release_tag']}",
        )
        return 0

    def deploy(self, *, release_tag: str | None = None, dry_run: bool = False) -> int:
        if dry_run:
            return self.dry_run(release_tag=release_tag)

        self.paths.state_dir.mkdir(parents=True, exist_ok=True)
        self.paths.work_dir.mkdir(parents=True, exist_ok=True)
        fingerprint = self.ensure_prerequisites()
        with DeployLock(self.paths.lock_dir):
            state = self.initialize_state_from_deployed(load_state(self.paths.state_file))

            if release_tag:
                meta = self.github.release_meta(release_tag)
            else:
                meta = self.github.latest_trusted_release()

            asset_path = self.paths.work_dir / "release.json"
            self.github.download_release_json(meta["tag"], asset_path)
            raw = read_json(asset_path)
            manifest = validate_trusted_manifest(
                raw,
                image_prefix=self.image_prefix,
                expected_tag=meta["tag"],
                manifest_mod=self.manifest_mod,
            )

            if self.skip_unchanged(state, manifest):
                print(f"skip unchanged release {manifest['release_tag']}")
                state["compose_fingerprint"] = fingerprint
                save_state(self.paths.state_file, state)
                return 0

            # Preflight only — must not mutate .env.release / running stack.
            self.assert_not_previously_failed(state, manifest)
            self.assert_not_stale(state, manifest, meta.get("published_at") or "")
            self.assert_alembic_ready(manifest)

            self.backup_env_release()
            atomic_write_text(self.paths.env_release, env_release_text(manifest))

            try:
                self.pull_images(self.paths.env_release)
                self.up_stack(self.paths.env_release)
                self.wait_healthy()
                self.http_smoke()
            except (DeployError, DeployFailed) as exc:
                self.rollback(state, str(exc), manifest)
                raise DeployFailed(str(exc)) from exc
            except Exception as exc:  # noqa: BLE001
                self.rollback(state, str(exc), manifest)
                raise DeployFailed(str(exc)) from exc

            previous = state.get("current")
            if previous:
                state["previous"] = previous
            record = release_record(manifest, status="success")
            record["published_at"] = meta.get("published_at") or ""
            state["current"] = record
            state["last_failed"] = None
            state["compose_fingerprint"] = fingerprint
            save_state(self.paths.state_file, state)
            print(f"deployed {manifest['release_tag']}")
            return 0


def build_paths(repo_root: Path, state_dir: Path | None = None) -> Paths:
    root = repo_root.resolve()
    state = (state_dir or (root / ".deploy")).resolve()
    return Paths(
        repo_root=root,
        compose_file=root / "compose.release.yml",
        env_prod=root / ".env.prod",
        env_release=root / ".env.release",
        state_dir=state,
        state_file=state / "state.json",
        lock_dir=state / "deploy.lock",
        work_dir=state / "work",
    )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path.cwd(),
        help="SignalMerge repository root containing compose.release.yml",
    )
    parser.add_argument(
        "--image-prefix",
        default=os.environ.get("SIGNALMERGE_IMAGE_PREFIX", ""),
        help="Allowlisted GHCR prefix, e.g. ghcr.io/owner/signalmerge",
    )
    parser.add_argument(
        "--github-repo",
        default=os.environ.get("SIGNALMERGE_GITHUB_REPO", ""),
        help="Trusted GitHub repo owner/name that publishes releases",
    )
    parser.add_argument(
        "--release-tag",
        default=None,
        help="Optional explicit release-<sha> tag (must still be a published trusted release)",
    )
    parser.add_argument(
        "--state-dir",
        type=Path,
        default=None,
        help="Deploy state/lock directory (default: <repo>/.deploy)",
    )
    parser.add_argument(
        "--health-url",
        default="http://127.0.0.1:8080/health",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help=(
            "Strictly read-only plan: real GitHub/Docker/config inspection only; "
            "never mutates .env.*, .deploy state/lock, or the running stack"
        ),
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if not args.image_prefix:
        print("error: --image-prefix or SIGNALMERGE_IMAGE_PREFIX is required", file=sys.stderr)
        return 2
    if not args.github_repo:
        print("error: --github-repo or SIGNALMERGE_GITHUB_REPO is required", file=sys.stderr)
        return 2
    paths = build_paths(args.repo_root, args.state_dir)
    deployer = Deployer(
        paths,
        image_prefix=args.image_prefix,
        github_repo=args.github_repo,
        health_url=args.health_url,
    )
    try:
        return deployer.deploy(release_tag=args.release_tag, dry_run=args.dry_run)
    except DeployFailed as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except DeployError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
