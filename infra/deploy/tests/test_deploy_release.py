"""Failure-path and contract tests for pull-based deploy_release.py."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
DEPLOY_SCRIPT = REPO_ROOT / "infra" / "deploy" / "deploy_release.py"
COMPOSE_RELEASE = REPO_ROOT / "compose.release.yml"
VALID_RELEASE = REPO_ROOT / "infra" / "release" / "testdata" / "release.valid.json"

PREFIX = "ghcr.io/example/signalmerge"
SHA_NEW = "0123456789abcdef0123456789abcdef01234567"
SHA_OLD = "abcdef0123456789abcdef0123456789abcdef01"


def _load_deploy():
    spec = importlib.util.spec_from_file_location("deploy_release", DEPLOY_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


DEPLOY = _load_deploy()


def _digest(char: str) -> str:
    return "sha256:" + (char * 64)


def _manifest(
    *,
    sha: str = SHA_NEW,
    prefix: str = PREFIX,
    digests: dict[str, str] | None = None,
) -> dict[str, Any]:
    digests = digests or {
        "analysis-service": _digest("a"),
        "report-service": _digest("b"),
        "migrate": _digest("c"),
        "gateway": _digest("d"),
    }
    images = {}
    for name, digest in digests.items():
        repo = f"{prefix}/{name}"
        images[name] = {
            "repository": repo,
            "tag": sha,
            "digest": digest,
            "reference": f"{repo}@{digest}",
        }
    return {
        "schema_version": 1,
        "release_tag": f"release-{sha}",
        "git_sha": sha,
        "images": images,
    }


class FakeRunner:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.handlers: list[
            tuple[
                Callable[[list[str]], bool],
                Callable[[list[str]], subprocess.CompletedProcess[str]],
            ]
        ] = []

    def when(
        self,
        predicate: Callable[[list[str]], bool],
        handler: Callable[[list[str]], subprocess.CompletedProcess[str]],
    ) -> None:
        self.handlers.append((predicate, handler))

    def run(
        self,
        args: list[str],
        *,
        cwd: Path | None = None,
        env: Any = None,
        check: bool = True,
        timeout: int = 300,
        input_text: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append(list(args))
        for predicate, handler in self.handlers:
            if predicate(args):
                result = handler(args)
                if check and result.returncode != 0:
                    raise DEPLOY.DeployError(
                        f"command failed ({result.returncode}): {' '.join(args)}\n"
                        f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
                    )
                return result
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")


class FakeGitHub:
    def __init__(
        self,
        tag: str,
        manifest: dict[str, Any],
        published_at: str = "2026-03-04T00:00:00Z",
    ) -> None:
        self.tag = tag
        self.manifest = manifest
        self.published_at = published_at

    def latest_trusted_release(self) -> dict[str, str]:
        return {"tag": self.tag, "published_at": self.published_at}

    def release_meta(self, tag: str) -> dict[str, str]:
        if DEPLOY.RELEASE_TAG_RE.fullmatch(tag) is None:
            raise DEPLOY.DeployError(f"refusing untrusted release tag: {tag}")
        if tag != self.tag:
            raise DEPLOY.DeployError(f"unknown tag {tag}")
        return {"tag": tag, "published_at": self.published_at}

    def download_release_json(self, tag: str, dest: Path) -> Path:
        assert tag == self.tag
        dest.write_text(json.dumps(self.manifest), encoding="utf-8")
        return dest


@pytest.fixture
def deploy_home(tmp_path: Path) -> Path:
    root = tmp_path / "app"
    root.mkdir()
    shutil.copy(COMPOSE_RELEASE, root / "compose.release.yml")
    (root / ".env.prod").write_text(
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
    # Runtime loads infra/release/write_release_manifest.py relative to the
    # deploy script under the real repo; fixtures do not need a .github copy.
    return root


def _make_deployer(
    root: Path,
    runner: FakeRunner,
    github: FakeGitHub,
    **kwargs: Any,
) -> Any:
    paths = DEPLOY.build_paths(root, root / ".deploy")
    return DEPLOY.Deployer(
        paths,
        image_prefix=PREFIX,
        github_repo="example/signalmerge",
        runner=runner,
        github=github,
        sleep=lambda _s: None,
        health_timeout_sec=kwargs.pop("health_timeout_sec", 1),
        **kwargs,
    )


def _ok_ps() -> str:
    return json.dumps(
        [
            {"Service": "analysis-service", "Health": "healthy", "State": "running"},
            {"Service": "report-service", "Health": "healthy", "State": "running"},
            {"Service": "gateway", "Health": "healthy", "State": "running"},
        ]
    )


def _wire_alembic_match(runner: FakeRunner, revision: str = "20261127_0001") -> None:
    runner.when(
        lambda a: a[:2] == ["docker", "run"] and "heads" in a,
        lambda a: subprocess.CompletedProcess(a, 0, f"{revision} (head)\n", ""),
    )
    runner.when(
        lambda a: a[:2] == ["docker", "run"] and "current" in a,
        lambda a: subprocess.CompletedProcess(a, 0, f"{revision} (head)\n", ""),
    )


def _wire_success_docker(runner: FakeRunner) -> None:
    _wire_alembic_match(runner)
    runner.when(
        lambda a: "pull" in a,
        lambda a: subprocess.CompletedProcess(a, 0, "", ""),
    )
    runner.when(
        lambda a: "up" in a and "-d" in a,
        lambda a: subprocess.CompletedProcess(a, 0, "", ""),
    )
    runner.when(
        lambda a: "ps" in a and "--format" in a,
        lambda a: subprocess.CompletedProcess(a, 0, _ok_ps(), ""),
    )


def _wire_running_bootstrap(runner: FakeRunner, manifest: dict[str, Any]) -> None:
    """Make compose ps/inspect report digests matching manifest for app services."""

    def ps_handler(args: list[str]) -> subprocess.CompletedProcess[str]:
        # docker compose ... ps -q <service>
        service = args[-1]
        if service in DEPLOY.RUNNING_IMAGE_NAMES:
            return subprocess.CompletedProcess(args, 0, f"cid-{service}\n", "")
        return subprocess.CompletedProcess(args, 0, "", "")

    def container_inspect_handler(args: list[str]) -> subprocess.CompletedProcess[str]:
        cid = args[-1]
        name = cid.removeprefix("cid-")
        entry = manifest["images"][name]
        config_image = f"{entry['repository']}:{manifest['git_sha']}"
        image_id = f"sha256:img-{name}"
        if "{{.Image}}|{{.Config.Image}}" in " ".join(args):
            return subprocess.CompletedProcess(
                args, 0, f"{image_id}|{config_image}\n", ""
            )
        # Gateway SHA inference uses Config.Image alone.
        return subprocess.CompletedProcess(args, 0, f"{config_image}\n", "")

    def image_inspect_handler(args: list[str]) -> subprocess.CompletedProcess[str]:
        image_id = args[-1]
        name = image_id.removeprefix("sha256:img-")
        entry = manifest["images"][name]
        return subprocess.CompletedProcess(
            args, 0, json.dumps([entry["reference"]]) + "\n", ""
        )

    runner.when(lambda a: "compose" in a and "ps" in a and "-q" in a, ps_handler)
    runner.when(
        lambda a: a[:3] == ["docker", "image", "inspect"], image_inspect_handler
    )
    runner.when(lambda a: a[:2] == ["docker", "inspect"], container_inspect_handler)


class TestComposeCompatibility:
    def test_rejects_build_directives(self, deploy_home: Path) -> None:
        compose = deploy_home / "compose.release.yml"
        text = compose.read_text(encoding="utf-8")
        text = text.replace(
            "image: ${IMAGE_GATEWAY:?IMAGE_GATEWAY is required}",
            "build:\n      context: ./web\n    image: ${IMAGE_GATEWAY:?IMAGE_GATEWAY is required}",
        )
        compose.write_text(text, encoding="utf-8")
        with pytest.raises(DEPLOY.DeployError, match="build/context/dockerfile"):
            DEPLOY.assert_compose_compatible(compose.read_text(encoding="utf-8"))

    def test_rejects_missing_loopback_bind(self, deploy_home: Path) -> None:
        compose = deploy_home / "compose.release.yml"
        text = compose.read_text(encoding="utf-8").replace(
            '"127.0.0.1:8080:80"', '"0.0.0.0:8080:80"'
        )
        with pytest.raises(DEPLOY.DeployError, match="missing required contract"):
            DEPLOY.assert_compose_compatible(text)


class TestManifestTrust:
    def test_rejects_wrong_repository_prefix(self) -> None:
        mod = DEPLOY._load_manifest_module()
        data = _manifest(prefix="ghcr.io/evil/signalmerge")
        with pytest.raises(DEPLOY.DeployError, match="allowlist"):
            DEPLOY.validate_trusted_manifest(
                data,
                image_prefix=PREFIX,
                expected_tag=f"release-{SHA_NEW}",
                manifest_mod=mod,
            )

    def test_rejects_tag_sha_mismatch(self) -> None:
        mod = DEPLOY._load_manifest_module()
        data = _manifest()
        data["release_tag"] = f"release-{SHA_OLD}"
        with pytest.raises(ValueError):
            DEPLOY.validate_trusted_manifest(
                data,
                image_prefix=PREFIX,
                expected_tag=f"release-{SHA_OLD}",
                manifest_mod=mod,
            )

    def test_rejects_untrusted_explicit_tag(self, deploy_home: Path) -> None:
        runner = FakeRunner()
        github = FakeGitHub(f"release-{SHA_NEW}", _manifest())
        deployer = _make_deployer(deploy_home, runner, github)
        with pytest.raises(DEPLOY.DeployError, match="untrusted release tag"):
            deployer.deploy(release_tag="v1.2.3")


class TestAtomicEnvAndLock:
    def test_env_release_written_atomically_and_preserves_prod(
        self, deploy_home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        runner = FakeRunner()
        manifest = _manifest()
        github = FakeGitHub(manifest["release_tag"], manifest)
        _wire_success_docker(runner)
        deployer = _make_deployer(deploy_home, runner, github)

        monkeypatch.setattr(deployer, "http_smoke", lambda: None)
        prod_before = (deploy_home / ".env.prod").read_text(encoding="utf-8")
        assert deployer.deploy() == 0
        assert (deploy_home / ".env.prod").read_text(encoding="utf-8") == prod_before
        env_release = (deploy_home / ".env.release").read_text(encoding="utf-8")
        assert f"IMAGE_GATEWAY={PREFIX}/gateway@{_digest('d')}" in env_release
        assert "CLOUDFLARE_API_TOKEN" not in env_release

    def test_lock_blocks_concurrent_deploy(self, deploy_home: Path) -> None:
        lock = DEPLOY.DeployLock(deploy_home / ".deploy" / "deploy.lock")
        lock.acquire()
        try:
            with pytest.raises(DEPLOY.DeployError, match="deploy lock held"):
                DEPLOY.DeployLock(deploy_home / ".deploy" / "deploy.lock").acquire()
        finally:
            lock.release()


class TestSkipStaleAndBootstrap:
    def test_skip_unchanged_after_fetch_avoids_pull(self, deploy_home: Path) -> None:
        runner = FakeRunner()
        manifest = _manifest()
        github = FakeGitHub(manifest["release_tag"], manifest)
        deployer = _make_deployer(deploy_home, runner, github)
        state = DEPLOY.empty_state()
        state["current"] = DEPLOY.release_record(manifest, status="success")
        DEPLOY.save_state(deployer.paths.state_file, state)
        assert deployer.deploy() == 0
        assert runner.calls == []

    def test_refuses_stale_older_published_release(self, deploy_home: Path) -> None:
        runner = FakeRunner()
        old = _manifest(
            sha=SHA_OLD,
            digests={
                "analysis-service": _digest("1"),
                "report-service": _digest("2"),
                "migrate": _digest("3"),
                "gateway": _digest("4"),
            },
        )
        github = FakeGitHub(old["release_tag"], old, published_at="2026-01-01T00:00:00Z")
        deployer = _make_deployer(deploy_home, runner, github)
        current = _manifest()
        state = DEPLOY.empty_state()
        state["current"] = DEPLOY.release_record(current, status="success")
        state["current"]["published_at"] = "2026-03-04T00:00:00Z"
        DEPLOY.save_state(deployer.paths.state_file, state)
        with pytest.raises(DEPLOY.DeployError, match="stale release refused"):
            deployer.deploy(release_tag=old["release_tag"])
        assert (deploy_home / ".env.release").exists() is False

    def test_bootstrap_verifies_running_container_digests(self, deploy_home: Path) -> None:
        previous = _manifest(sha=SHA_OLD, digests={
            "analysis-service": _digest("1"),
            "report-service": _digest("2"),
            "migrate": _digest("3"),
            "gateway": _digest("4"),
        })
        (deploy_home / ".env.release").write_text(
            DEPLOY.env_release_text(previous), encoding="utf-8"
        )
        runner = FakeRunner()
        _wire_running_bootstrap(runner, previous)
        deployer = _make_deployer(
            deploy_home,
            runner,
            FakeGitHub(f"release-{SHA_NEW}", _manifest()),
        )
        state = deployer.initialize_state_from_deployed(DEPLOY.empty_state())
        assert state["current"]["images"]["gateway"]["digest"] == _digest("4")
        assert state["current"]["git_sha"] == SHA_OLD
        assert state["current"]["bootstrapped_from"] == "running-containers+env.release"

    def test_bootstrap_mismatch_against_running_images_fails(
        self, deploy_home: Path
    ) -> None:
        env_manifest = _manifest(sha=SHA_OLD, digests={
            "analysis-service": _digest("1"),
            "report-service": _digest("2"),
            "migrate": _digest("3"),
            "gateway": _digest("4"),
        })
        running_manifest = _manifest(sha=SHA_OLD, digests={
            "analysis-service": _digest("1"),
            "report-service": _digest("2"),
            "migrate": _digest("3"),
            "gateway": _digest("9"),
        })
        (deploy_home / ".env.release").write_text(
            DEPLOY.env_release_text(env_manifest), encoding="utf-8"
        )
        runner = FakeRunner()
        _wire_running_bootstrap(runner, running_manifest)
        deployer = _make_deployer(
            deploy_home,
            runner,
            FakeGitHub(f"release-{SHA_NEW}", _manifest()),
        )
        with pytest.raises(DEPLOY.DeployError, match="bootstrap mismatch for gateway"):
            deployer.initialize_state_from_deployed(DEPLOY.empty_state())


class TestPreflightLeavesActiveReleaseUntouched:
    def test_alembic_mismatch_aborts_before_switch(
        self, deploy_home: Path
    ) -> None:
        previous = _manifest(sha=SHA_OLD, digests={
            "analysis-service": _digest("1"),
            "report-service": _digest("2"),
            "migrate": _digest("3"),
            "gateway": _digest("4"),
        })
        previous_env = DEPLOY.env_release_text(previous)
        (deploy_home / ".env.release").write_text(previous_env, encoding="utf-8")
        runner = FakeRunner()
        candidate = _manifest()
        github = FakeGitHub(candidate["release_tag"], candidate)
        deployer = _make_deployer(deploy_home, runner, github)
        state = DEPLOY.empty_state()
        state["current"] = DEPLOY.release_record(previous, status="success")
        state["current"]["published_at"] = "2026-01-01T00:00:00Z"
        DEPLOY.save_state(deployer.paths.state_file, state)

        runner.when(
            lambda a: a[:2] == ["docker", "run"] and "heads" in a,
            lambda a: subprocess.CompletedProcess(a, 0, "20261127_0001 (head)\n", ""),
        )
        runner.when(
            lambda a: a[:2] == ["docker", "run"] and "current" in a,
            lambda a: subprocess.CompletedProcess(a, 0, "old_revision\n", ""),
        )

        with pytest.raises(DEPLOY.DeployError, match="alembic revision mismatch"):
            deployer.deploy()

        assert (deploy_home / ".env.release").read_text(encoding="utf-8") == previous_env
        assert not any("pull" in c or ("up" in c and "-d" in c) for c in runner.calls)
        assert not any("upgrade" in c for c in runner.calls)
        saved = DEPLOY.load_state(deployer.paths.state_file)
        assert saved["current"]["git_sha"] == SHA_OLD
        assert saved.get("last_failed") is None

    def test_previously_failed_release_is_not_retried(self, deploy_home: Path) -> None:
        runner = FakeRunner()
        candidate = _manifest()
        github = FakeGitHub(candidate["release_tag"], candidate)
        deployer = _make_deployer(deploy_home, runner, github)
        previous = _manifest(sha=SHA_OLD, digests={
            "analysis-service": _digest("1"),
            "report-service": _digest("2"),
            "migrate": _digest("3"),
            "gateway": _digest("4"),
        })
        previous_env = DEPLOY.env_release_text(previous)
        (deploy_home / ".env.release").write_text(previous_env, encoding="utf-8")
        state = DEPLOY.empty_state()
        state["current"] = DEPLOY.release_record(previous, status="success")
        state["current"]["published_at"] = "2026-01-01T00:00:00Z"
        state["last_failed"] = DEPLOY.release_record(
            candidate, status="failed", error="prior failure"
        )
        DEPLOY.save_state(deployer.paths.state_file, state)

        with pytest.raises(DEPLOY.DeployError, match="refusing to retry previously failed"):
            deployer.deploy()

        assert (deploy_home / ".env.release").read_text(encoding="utf-8") == previous_env
        assert not any("pull" in c for c in runner.calls)


class TestFailurePathsAndRollback:
    def test_pull_failure_rolls_back_with_health_and_smoke(
        self, deploy_home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        previous = _manifest(
            sha=SHA_OLD,
            digests={
                "analysis-service": _digest("1"),
                "report-service": _digest("2"),
                "migrate": _digest("3"),
                "gateway": _digest("4"),
            },
        )
        (deploy_home / ".env.release").write_text(
            DEPLOY.env_release_text(previous), encoding="utf-8"
        )
        runner = FakeRunner()
        candidate = _manifest()
        github = FakeGitHub(candidate["release_tag"], candidate)
        deployer = _make_deployer(deploy_home, runner, github)

        state = DEPLOY.empty_state()
        state["current"] = DEPLOY.release_record(previous, status="success")
        state["current"]["published_at"] = "2026-01-01T00:00:00Z"
        DEPLOY.save_state(deployer.paths.state_file, state)

        _wire_alembic_match(runner)
        pulls = {"n": 0}

        def pull_or_fail(args: list[str]) -> subprocess.CompletedProcess[str]:
            pulls["n"] += 1
            if pulls["n"] == 1:
                return subprocess.CompletedProcess(args, 1, "", "pull failed")
            return subprocess.CompletedProcess(args, 0, "", "")

        runner.when(lambda a: "pull" in a, pull_or_fail)
        runner.when(
            lambda a: "up" in a and "-d" in a,
            lambda a: subprocess.CompletedProcess(a, 0, "", ""),
        )
        runner.when(
            lambda a: "ps" in a and "--format" in a,
            lambda a: subprocess.CompletedProcess(a, 0, _ok_ps(), ""),
        )

        smoke_calls = {"n": 0}

        def smoke() -> None:
            smoke_calls["n"] += 1

        monkeypatch.setattr(deployer, "http_smoke", smoke)

        with pytest.raises(DEPLOY.DeployFailed, match="pull failed"):
            deployer.deploy()

        assert smoke_calls["n"] == 1  # rollback smoke only
        assert any("ps" in c and "--format" in c for c in runner.calls)
        env_after = (deploy_home / ".env.release").read_text(encoding="utf-8")
        assert _digest("4") in env_after
        saved = DEPLOY.load_state(deployer.paths.state_file)
        assert saved["last_failed"]["release_tag"] == candidate["release_tag"]
        assert saved["current"]["git_sha"] == SHA_OLD

    def test_health_failure_triggers_rollback_smoke(
        self, deploy_home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        previous = _manifest(sha=SHA_OLD, digests={
            "analysis-service": _digest("1"),
            "report-service": _digest("2"),
            "migrate": _digest("3"),
            "gateway": _digest("4"),
        })
        (deploy_home / ".env.release").write_text(
            DEPLOY.env_release_text(previous), encoding="utf-8"
        )
        runner = FakeRunner()
        candidate = _manifest()
        github = FakeGitHub(
            candidate["release_tag"],
            candidate,
            published_at="2026-03-05T00:00:00Z",
        )
        deployer = _make_deployer(deploy_home, runner, github, health_timeout_sec=0)
        state = DEPLOY.empty_state()
        state["current"] = DEPLOY.release_record(previous, status="success")
        state["current"]["published_at"] = "2026-01-01T00:00:00Z"
        DEPLOY.save_state(deployer.paths.state_file, state)

        _wire_alembic_match(runner)
        runner.when(
            lambda a: "pull" in a,
            lambda a: subprocess.CompletedProcess(a, 0, "", ""),
        )
        runner.when(
            lambda a: "up" in a and "-d" in a,
            lambda a: subprocess.CompletedProcess(a, 0, "", ""),
        )
        ps_calls = {"n": 0}

        def ps_handler(args: list[str]) -> subprocess.CompletedProcess[str]:
            ps_calls["n"] += 1
            # Candidate switch appears unhealthy; rollback path can still call ps.
            return subprocess.CompletedProcess(
                args,
                0,
                json.dumps(
                    [{"Service": "gateway", "Health": "unhealthy", "State": "running"}]
                ),
                "",
            )

        runner.when(lambda a: "ps" in a and "--format" in a, ps_handler)

        # Force wait_healthy failure on candidate, then succeed on rollback by patching.
        original_wait = deployer.wait_healthy
        waits = {"n": 0}

        def wait_wrapper() -> None:
            waits["n"] += 1
            if waits["n"] == 1:
                raise DEPLOY.DeployFailed("timed out waiting for compose services to become healthy")
            return None

        monkeypatch.setattr(deployer, "wait_healthy", wait_wrapper)
        smoke_calls = {"n": 0}

        def smoke() -> None:
            smoke_calls["n"] += 1

        monkeypatch.setattr(deployer, "http_smoke", smoke)

        with pytest.raises(DEPLOY.DeployFailed, match="timed out waiting"):
            deployer.deploy()

        assert waits["n"] == 2  # candidate + rollback
        assert smoke_calls["n"] == 1
        saved = DEPLOY.load_state(deployer.paths.state_file)
        assert saved["last_failed"]["git_sha"] == SHA_NEW
        assert _digest("4") in (deploy_home / ".env.release").read_text(encoding="utf-8")
        assert original_wait is not None

    def test_successful_deploy_persists_previous_and_never_auto_migrates(
        self, deploy_home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        runner = FakeRunner()
        previous = _manifest(sha=SHA_OLD, digests={
            "analysis-service": _digest("1"),
            "report-service": _digest("2"),
            "migrate": _digest("3"),
            "gateway": _digest("4"),
        })
        candidate = _manifest()
        github = FakeGitHub(
            candidate["release_tag"],
            candidate,
            published_at="2026-03-05T00:00:00Z",
        )
        (deploy_home / ".env.release").write_text(
            DEPLOY.env_release_text(previous), encoding="utf-8"
        )
        deployer = _make_deployer(deploy_home, runner, github)
        state = DEPLOY.empty_state()
        state["current"] = DEPLOY.release_record(previous, status="success")
        state["current"]["published_at"] = "2026-01-01T00:00:00Z"
        DEPLOY.save_state(deployer.paths.state_file, state)
        _wire_success_docker(runner)
        monkeypatch.setattr(deployer, "http_smoke", lambda: None)

        assert deployer.deploy() == 0
        saved = DEPLOY.load_state(deployer.paths.state_file)
        assert saved["previous"]["git_sha"] == SHA_OLD
        assert saved["current"]["git_sha"] == SHA_NEW
        assert saved["last_failed"] is None
        assert not any("rmi" in c for c in runner.calls)
        assert any("pull" in c for c in runner.calls)
        assert not any("upgrade" in c for c in runner.calls)
        # Alembic checked via docker run heads/current only.
        assert any(c[:2] == ["docker", "run"] and "heads" in c for c in runner.calls)
        assert any(c[:2] == ["docker", "run"] and "current" in c for c in runner.calls)


class TestFixtureCompatibility:
    def test_valid_release_fixture_passes_trust_gate(self) -> None:
        mod = DEPLOY._load_manifest_module()
        raw = json.loads(VALID_RELEASE.read_text(encoding="utf-8"))
        validated = DEPLOY.validate_trusted_manifest(
            raw,
            image_prefix="ghcr.io/example/signalmerge",
            expected_tag=raw["release_tag"],
            manifest_mod=mod,
        )
        assert validated["git_sha"] == raw["git_sha"]


class TestDeploymentBundleIsolation:
    def test_bundle_loads_without_github_or_full_repo(self, tmp_path: Path) -> None:
        """Deploy artifacts must work from an isolated tree (no .github)."""
        bundle = tmp_path / "bundle"
        deploy_dir = bundle / "infra" / "deploy"
        release_dir = bundle / "infra" / "release"
        deploy_dir.mkdir(parents=True)
        release_dir.mkdir(parents=True)
        shutil.copy(COMPOSE_RELEASE, bundle / "compose.release.yml")
        shutil.copy(DEPLOY_SCRIPT, deploy_dir / "deploy_release.py")
        shutil.copy(
            REPO_ROOT / "infra" / "release" / "write_release_manifest.py",
            release_dir / "write_release_manifest.py",
        )
        assert not (bundle / ".github").exists()

        spec = importlib.util.spec_from_file_location(
            "deploy_release_bundle", deploy_dir / "deploy_release.py"
        )
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)

        mod = module._load_manifest_module()
        raw = json.loads(VALID_RELEASE.read_text(encoding="utf-8"))
        validated = module.validate_trusted_manifest(
            raw,
            image_prefix="ghcr.io/example/signalmerge",
            expected_tag=raw["release_tag"],
            manifest_mod=mod,
        )
        assert validated["git_sha"] == raw["git_sha"]
        assert "RepoDigests" in module.Deployer.running_image_digests.__doc__


def _production_fingerprints(root: Path) -> dict[str, str | None]:
    """Content hashes for production-adjacent paths dry-run must not touch."""
    paths = [
        root / ".env.prod",
        root / ".env.release",
        root / "compose.release.yml",
        root / ".deploy" / "state.json",
        root / ".deploy" / "env.release.previous",
    ]
    out: dict[str, str | None] = {}
    for path in paths:
        key = str(path.relative_to(root))
        if not path.is_file():
            out[key] = None
            continue
        out[key] = hashlib.sha256(path.read_bytes()).hexdigest()
    out[".deploy/deploy.lock"] = "present" if (root / ".deploy" / "deploy.lock").is_dir() else None
    out[".deploy"] = "present" if (root / ".deploy").exists() else None
    return out


def _wire_dry_run_reads(runner: FakeRunner, *, migrate_present: bool = True) -> None:
    runner.when(
        lambda a: "ps" in a and "--format" in a,
        lambda a: subprocess.CompletedProcess(a, 0, _ok_ps(), ""),
    )
    if migrate_present:
        runner.when(
            lambda a: a[:3] == ["docker", "image", "inspect"],
            lambda a: subprocess.CompletedProcess(a, 0, "[]\n", ""),
        )
        _wire_alembic_match(runner)
    else:
        runner.when(
            lambda a: a[:3] == ["docker", "image", "inspect"],
            lambda a: subprocess.CompletedProcess(a, 1, "", "No such image"),
        )


class TestDryRunReadOnly:
    def test_dry_run_plans_deploy_without_production_mutations(
        self, deploy_home: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        previous = _manifest(
            sha=SHA_OLD,
            digests={
                "analysis-service": _digest("1"),
                "report-service": _digest("2"),
                "migrate": _digest("3"),
                "gateway": _digest("4"),
            },
        )
        (deploy_home / ".env.release").write_text(
            DEPLOY.env_release_text(previous), encoding="utf-8"
        )
        runner = FakeRunner()
        candidate = _manifest()
        github = FakeGitHub(
            candidate["release_tag"],
            candidate,
            published_at="2026-03-05T00:00:00Z",
        )
        deployer = _make_deployer(deploy_home, runner, github)
        state = DEPLOY.empty_state()
        state["current"] = DEPLOY.release_record(previous, status="success")
        state["current"]["published_at"] = "2026-01-01T00:00:00Z"
        DEPLOY.save_state(deployer.paths.state_file, state)
        _wire_dry_run_reads(runner, migrate_present=True)

        before = _production_fingerprints(deploy_home)
        assert deployer.deploy(dry_run=True) == 0
        after = _production_fingerprints(deploy_home)
        assert after == before

        assert not any("pull" in c for c in runner.calls)
        assert not any("up" in c and "-d" in c for c in runner.calls)
        assert not any("upgrade" in c for c in runner.calls)
        assert any(c[:2] == ["docker", "run"] and "heads" in c for c in runner.calls)
        assert any(c[:2] == ["docker", "run"] and "current" in c for c in runner.calls)

        out = capsys.readouterr().out
        assert "dry-run: read-only plan" in out
        assert "== Verified ==" in out
        assert "== Planned actions (not executed) ==" in out
        assert "== Unverifiable without mutating ==" in out
        assert "would deploy" in out
        assert candidate["release_tag"] in out
        assert "CLOUDFLARE_API_TOKEN" not in out
        assert "postgresql+psycopg://" not in out
        assert "DATABASE_URL=" not in out

    def test_dry_run_skip_unchanged_does_not_write_state(
        self, deploy_home: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        runner = FakeRunner()
        manifest = _manifest()
        github = FakeGitHub(manifest["release_tag"], manifest)
        deployer = _make_deployer(deploy_home, runner, github)
        state = DEPLOY.empty_state()
        state["current"] = DEPLOY.release_record(manifest, status="success")
        DEPLOY.save_state(deployer.paths.state_file, state)
        _wire_dry_run_reads(runner, migrate_present=False)
        before = _production_fingerprints(deploy_home)

        assert deployer.deploy(dry_run=True) == 0
        assert _production_fingerprints(deploy_home) == before
        assert runner.calls  # real reads happened
        assert not any("pull" in c for c in runner.calls)
        out = capsys.readouterr().out
        assert "would skip unchanged" in out
        assert "Unverifiable without mutating" in out

    def test_dry_run_alembic_mismatch_fails_closed_without_mutations(
        self, deploy_home: Path
    ) -> None:
        previous = _manifest(
            sha=SHA_OLD,
            digests={
                "analysis-service": _digest("1"),
                "report-service": _digest("2"),
                "migrate": _digest("3"),
                "gateway": _digest("4"),
            },
        )
        previous_env = DEPLOY.env_release_text(previous)
        (deploy_home / ".env.release").write_text(previous_env, encoding="utf-8")
        runner = FakeRunner()
        candidate = _manifest()
        github = FakeGitHub(
            candidate["release_tag"],
            candidate,
            published_at="2026-03-05T00:00:00Z",
        )
        deployer = _make_deployer(deploy_home, runner, github)
        state = DEPLOY.empty_state()
        state["current"] = DEPLOY.release_record(previous, status="success")
        state["current"]["published_at"] = "2026-01-01T00:00:00Z"
        DEPLOY.save_state(deployer.paths.state_file, state)

        runner.when(
            lambda a: "ps" in a and "--format" in a,
            lambda a: subprocess.CompletedProcess(a, 0, _ok_ps(), ""),
        )
        runner.when(
            lambda a: a[:3] == ["docker", "image", "inspect"],
            lambda a: subprocess.CompletedProcess(a, 0, "[]\n", ""),
        )
        runner.when(
            lambda a: a[:2] == ["docker", "run"] and "heads" in a,
            lambda a: subprocess.CompletedProcess(a, 0, "20261127_0001 (head)\n", ""),
        )
        runner.when(
            lambda a: a[:2] == ["docker", "run"] and "current" in a,
            lambda a: subprocess.CompletedProcess(a, 0, "old_revision\n", ""),
        )
        before = _production_fingerprints(deploy_home)

        with pytest.raises(DEPLOY.DeployError, match="alembic revision mismatch"):
            deployer.deploy(dry_run=True)

        assert _production_fingerprints(deploy_home) == before
        assert (deploy_home / ".env.release").read_text(encoding="utf-8") == previous_env
        assert not any("pull" in c for c in runner.calls)
        assert not any("up" in c and "-d" in c for c in runner.calls)
        assert not (deploy_home / ".deploy" / "deploy.lock").exists()

    def test_dry_run_missing_migrate_image_reports_unverifiable_alembic(
        self, deploy_home: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        previous = _manifest(
            sha=SHA_OLD,
            digests={
                "analysis-service": _digest("1"),
                "report-service": _digest("2"),
                "migrate": _digest("3"),
                "gateway": _digest("4"),
            },
        )
        (deploy_home / ".env.release").write_text(
            DEPLOY.env_release_text(previous), encoding="utf-8"
        )
        runner = FakeRunner()
        candidate = _manifest()
        github = FakeGitHub(
            candidate["release_tag"],
            candidate,
            published_at="2026-03-05T00:00:00Z",
        )
        deployer = _make_deployer(deploy_home, runner, github)
        state = DEPLOY.empty_state()
        state["current"] = DEPLOY.release_record(previous, status="success")
        state["current"]["published_at"] = "2026-01-01T00:00:00Z"
        DEPLOY.save_state(deployer.paths.state_file, state)
        _wire_dry_run_reads(runner, migrate_present=False)
        before = _production_fingerprints(deploy_home)

        assert deployer.deploy(dry_run=True) == 0
        assert _production_fingerprints(deploy_home) == before
        assert not any(c[:2] == ["docker", "run"] and "heads" in c for c in runner.calls)
        out = capsys.readouterr().out
        assert "alembic current vs candidate heads" in out
        assert "refusing to docker-pull during dry-run" in out
        assert "would deploy" in out

    def test_cli_dry_run_flag_wired(self) -> None:
        args = DEPLOY.parse_args(
            [
                "--image-prefix",
                PREFIX,
                "--github-repo",
                "example/signalmerge",
                "--dry-run",
            ]
        )
        assert args.dry_run is True
