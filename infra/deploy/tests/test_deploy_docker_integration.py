"""Real Docker integration tests for deploy bootstrap digest verification.

These tests exercise container→image RepoDigests inspection against a live
Docker daemon and a disposable local registry. They must not skip silently in
CI (SIGNALMERGE_REQUIRE_DOCKER=1 / GITHUB_ACTIONS).
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Iterator

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
DEPLOY_SCRIPT = REPO_ROOT / "infra" / "deploy" / "deploy_release.py"
GIT_SHA = "abcdef0123456789abcdef0123456789abcdef01"
MIGRATE_PLACEHOLDER = "sha256:" + ("c" * 64)


def _load_deploy():
    spec = importlib.util.spec_from_file_location(
        "deploy_release_docker_it", DEPLOY_SCRIPT
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


DEPLOY = _load_deploy()
DOCKER = shutil.which("docker")


def _in_ci() -> bool:
    return (
        os.environ.get("SIGNALMERGE_REQUIRE_DOCKER") == "1"
        or os.environ.get("GITHUB_ACTIONS") == "true"
        or os.environ.get("CI") == "true"
    )


def _docker_available() -> bool:
    if not DOCKER:
        return False
    try:
        subprocess.run(
            [DOCKER, "info"],
            check=True,
            capture_output=True,
            timeout=30,
        )
        return True
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, FileNotFoundError, OSError):
        return False


def _require_docker() -> None:
    if _docker_available():
        return
    if _in_ci():
        pytest.fail(
            "Docker is required for deploy digest integration tests in CI; "
            "refusing to skip"
        )
    pytest.skip("Docker is required for deploy digest integration tests")


def _run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        check=kwargs.pop("check", True),
        capture_output=True,
        text=True,
        timeout=kwargs.pop("timeout", 180),
        **kwargs,
    )


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_http(host: str, port: int, timeout_sec: float = 30.0) -> None:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=1.0):
                return
        except OSError:
            time.sleep(0.25)
    raise RuntimeError(f"registry at {host}:{port} did not become ready")


def _file_fingerprint(path: Path) -> tuple[str, int] | None:
    if not path.is_file():
        return None
    data = path.read_bytes()
    return hashlib.sha256(data).hexdigest(), len(data)


@pytest.fixture(scope="module")
def docker_stack(tmp_path_factory: pytest.TempPathFactory) -> Iterator[dict[str, Any]]:
    _require_docker()
    assert DOCKER is not None

    work = tmp_path_factory.mktemp("deploy-docker-it")
    # Use directory-default compose project name so Deployer.compose_cmd (no -p)
    # resolves the same containers.
    registry_name = f"smdep-reg-{uuid.uuid4().hex[:8]}"
    port = _free_port()
    prefix = f"127.0.0.1:{port}/signalmerge"
    services = ("analysis-service", "report-service", "gateway")

    _run(
        [
            DOCKER,
            "run",
            "-d",
            "--rm",
            "--name",
            registry_name,
            "-p",
            f"127.0.0.1:{port}:5000",
            "registry:2",
        ]
    )
    try:
        _wait_http("127.0.0.1", port)

        # Distinct tiny images so each service gets its own digest.
        digests: dict[str, str] = {}
        for name in services:
            context = work / f"ctx-{name}"
            context.mkdir()
            (context / "Dockerfile").write_text(
                "\n".join(
                    [
                        "FROM alpine:3.20",
                        f"LABEL signalmerge.service={name}",
                        f"RUN echo {name}-{uuid.uuid4().hex} > /service-id",
                        'CMD ["sleep", "infinity"]',
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            tag = f"{prefix}/{name}:{GIT_SHA}"
            _run([DOCKER, "build", "-t", tag, str(context)])
            _run([DOCKER, "push", tag])
            # Re-pull so RepoDigests is populated for the allowlisted repository.
            _run([DOCKER, "image", "rm", "-f", tag], check=False)
            _run([DOCKER, "pull", tag])
            inspected = _run(
                [
                    DOCKER,
                    "image",
                    "inspect",
                    "--format",
                    "{{json .RepoDigests}}",
                    tag,
                ]
            )
            repo_digests = json.loads(inspected.stdout)
            assert isinstance(repo_digests, list) and repo_digests
            matched = None
            for item in repo_digests:
                if not isinstance(item, str) or "@" not in item:
                    continue
                repository, digest = item.rsplit("@", 1)
                if repository.lower() == f"{prefix}/{name}".lower() and digest.startswith(
                    "sha256:"
                ):
                    matched = digest
                    break
            assert matched is not None, f"missing RepoDigest for {name}: {repo_digests}"
            digests[name] = matched

        env_release_lines = [
            f"IMAGE_ANALYSIS={prefix}/analysis-service@{digests['analysis-service']}",
            f"IMAGE_REPORT={prefix}/report-service@{digests['report-service']}",
            f"IMAGE_GATEWAY={prefix}/gateway@{digests['gateway']}",
            f"IMAGE_MIGRATE={prefix}/migrate@{MIGRATE_PLACEHOLDER}",
        ]
        compose_text = "\n".join(
            [
                "services:",
                "  analysis-service:",
                "    image: ${IMAGE_ANALYSIS:?IMAGE_ANALYSIS is required}",
                '    command: ["sleep", "infinity"]',
                "  report-service:",
                "    image: ${IMAGE_REPORT:?IMAGE_REPORT is required}",
                '    command: ["sleep", "infinity"]',
                "  gateway:",
                "    image: ${IMAGE_GATEWAY:?IMAGE_GATEWAY is required}",
                '    command: ["sleep", "infinity"]',
            ]
        )
        (work / "compose.release.yml").write_text(compose_text + "\n", encoding="utf-8")
        (work / ".env.prod").write_text(
            "\n".join(
                [
                    "APP_ENV=production",
                    "TRUSTED_PROXY_IP=172.18.0.1",
                    "DATABASE_URL=postgresql+psycopg://u:p@db:5432/signalmerge",
                    "CLOUDFLARE_ACCOUNT_ID=x",
                    "CLOUDFLARE_API_TOKEN=y",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        env_release_path = work / ".env.release"
        env_release_path.write_text("\n".join(env_release_lines) + "\n", encoding="utf-8")

        _run(
            [
                DOCKER,
                "compose",
                "-f",
                str(work / "compose.release.yml"),
                "--env-file",
                str(work / ".env.prod"),
                "--env-file",
                str(env_release_path),
                "up",
                "-d",
            ],
            cwd=str(work),
        )

        yield {
            "work": work,
            "prefix": prefix,
            "digests": digests,
            "env_release_path": env_release_path,
            "env_release_text": env_release_path.read_text(encoding="utf-8"),
            "env_prod_path": work / ".env.prod",
            "env_prod_text": (work / ".env.prod").read_text(encoding="utf-8"),
        }
    finally:
        _run(
            [
                DOCKER,
                "compose",
                "-f",
                str(work / "compose.release.yml"),
                "--env-file",
                str(work / ".env.prod"),
                "--env-file",
                str(work / ".env.release"),
                "down",
                "--remove-orphans",
            ],
            cwd=str(work),
            check=False,
        )
        _run([DOCKER, "rm", "-f", registry_name], check=False)


def _make_deployer(work: Path, prefix: str) -> Any:
    paths = DEPLOY.build_paths(work, work / ".deploy")
    return DEPLOY.Deployer(
        paths,
        image_prefix=prefix,
        github_repo="example/signalmerge",
        runner=DEPLOY.CommandRunner(),
        github=None,
        sleep=lambda _s: None,
        health_timeout_sec=1,
    )


class TestDeployDockerDigestContracts:
    def test_running_image_digests_match_registry(
        self, docker_stack: dict[str, Any]
    ) -> None:
        deployer = _make_deployer(docker_stack["work"], docker_stack["prefix"])
        # Override compose_cmd project isolation: compose ps uses cwd + files.
        running = deployer.running_image_digests()
        for name in DEPLOY.RUNNING_IMAGE_NAMES:
            assert running[name]["digest"] == docker_stack["digests"][name]
            assert running[name]["reference"] == (
                f"{docker_stack['prefix']}/{name}@{docker_stack['digests'][name]}"
            )

    def test_bootstrap_succeeds_when_env_matches_running(
        self, docker_stack: dict[str, Any]
    ) -> None:
        deployer = _make_deployer(docker_stack["work"], docker_stack["prefix"])
        state = deployer.initialize_state_from_deployed(DEPLOY.empty_state())
        assert state["current"]["bootstrapped_from"] == "running-containers+env.release"
        assert state["current"]["images"]["gateway"]["digest"] == docker_stack["digests"][
            "gateway"
        ]
        assert state["current"]["images"]["migrate"]["digest"] == MIGRATE_PLACEHOLDER

    def test_bootstrap_mismatch_fails_without_mutations(
        self, docker_stack: dict[str, Any]
    ) -> None:
        work: Path = docker_stack["work"]
        env_release: Path = docker_stack["env_release_path"]
        env_prod: Path = docker_stack["env_prod_path"]
        original_release = docker_stack["env_release_text"]
        original_prod = docker_stack["env_prod_text"]

        # Snapshot live container IDs and env fingerprints before the failure path.
        deployer = _make_deployer(work, docker_stack["prefix"])
        before_ids = {
            name: deployer._service_container_id(name)
            for name in DEPLOY.RUNNING_IMAGE_NAMES
        }
        assert all(before_ids.values())
        before_release_fp = _file_fingerprint(env_release)
        before_prod_fp = _file_fingerprint(env_prod)
        state_file = work / ".deploy" / "state.json"
        assert not state_file.exists()

        wrong = original_release.replace(
            docker_stack["digests"]["gateway"],
            "sha256:" + ("9" * 64),
            1,
        )
        assert wrong != original_release
        env_release.write_text(wrong, encoding="utf-8")
        try:
            with pytest.raises(DEPLOY.DeployError, match="bootstrap mismatch for gateway"):
                deployer.initialize_state_from_deployed(DEPLOY.empty_state())

            # Zero deployment mutations: env/state/containers unchanged aside from
            # the deliberate .env.release edit under test control.
            assert env_release.read_text(encoding="utf-8") == wrong
            assert env_prod.read_text(encoding="utf-8") == original_prod
            assert _file_fingerprint(env_prod) == before_prod_fp
            assert not state_file.exists()
            assert not (work / ".deploy" / "env.release.previous").exists()
            after_ids = {
                name: deployer._service_container_id(name)
                for name in DEPLOY.RUNNING_IMAGE_NAMES
            }
            assert after_ids == before_ids
        finally:
            # Restore matching env for sibling tests sharing the module fixture.
            env_release.write_text(original_release, encoding="utf-8")
        assert _file_fingerprint(env_release) == before_release_fp


class TestDockerIntegrationCiGuard:
    def test_gateway_job_requires_docker_env(self) -> None:
        workflow = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(
            encoding="utf-8"
        )
        assert "SIGNALMERGE_REQUIRE_DOCKER: \"1\"" in workflow
        assert "infra/deploy/tests" in workflow

    def test_require_docker_fails_closed_in_ci(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("SIGNALMERGE_REQUIRE_DOCKER", "1")
        monkeypatch.setattr(
            sys.modules[__name__],
            "_docker_available",
            lambda: False,
        )
        with pytest.raises(pytest.fail.Exception, match="refusing to skip"):
            _require_docker()
