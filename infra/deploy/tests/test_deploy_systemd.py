"""Contract tests for SignalMerge deploy systemd unit files.

These assert unit text and the LoadCredential wrapper behaviour. They do not
enable timers, talk to systemctl, or mutate production hosts.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SYSTEMD_DIR = REPO_ROOT / "infra" / "deploy" / "systemd"
SERVICE = SYSTEMD_DIR / "signalmerge-deploy.service"
TIMER = SYSTEMD_DIR / "signalmerge-deploy.timer"
WRAPPER = SYSTEMD_DIR / "run-deploy.sh"
ENV_EXAMPLE = SYSTEMD_DIR / "deploy.env.example"
DEPLOY_PY = REPO_ROOT / "infra" / "deploy" / "deploy_release.py"
# Existing production checkout — units must not invent a different root.
PRODUCTION_REPO_ROOT = "/home/ubuntu/signalmerge"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _active_unit_lines(text: str) -> list[str]:
    """Return non-empty unit lines with comments stripped."""
    lines: list[str] = []
    for raw in text.splitlines():
        stripped = raw.split("#", 1)[0].strip()
        if stripped:
            lines.append(stripped)
    return lines


def _in_ci() -> bool:
    return (
        os.environ.get("SIGNALMERGE_REQUIRE_BASH") == "1"
        or os.environ.get("GITHUB_ACTIONS") == "true"
        or os.environ.get("CI") == "true"
    )


def _bash_available() -> bool:
    bash = shutil.which("bash")
    if not bash:
        return False
    try:
        result = subprocess.run(
            [bash, "-c", "echo ok"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and "ok" in result.stdout


def _require_bash() -> str:
    if _bash_available():
        bash = shutil.which("bash")
        assert bash is not None
        return bash
    if _in_ci():
        pytest.fail(
            "working bash is required for deploy wrapper tests in CI; "
            "refusing to skip"
        )
    pytest.skip("working bash required to execute run-deploy.sh")


class TestDeploySystemdUnitsExist:
    def test_unit_files_present(self) -> None:
        assert SERVICE.is_file()
        assert TIMER.is_file()
        assert WRAPPER.is_file()
        assert ENV_EXAMPLE.is_file()


class TestDeployServiceContract:
    def test_oneshot_reuses_deployer_state_and_lock_paths(self) -> None:
        text = _read(SERVICE)
        active = "\n".join(_active_unit_lines(text))
        assert "Type=oneshot" in active
        assert "User=root" in active
        assert (
            f"ExecStart={PRODUCTION_REPO_ROOT}/infra/deploy/systemd/run-deploy.sh"
            in active
        )
        assert f"WorkingDirectory={PRODUCTION_REPO_ROOT}" in active
        assert f"SIGNALMERGE_REPO_ROOT={PRODUCTION_REPO_ROOT}" in active
        # Default state/lock stay under the repo .deploy/ via deployer defaults.
        assert "--state-dir" not in active
        assert "alembic" not in active.lower()
        assert "Never automates Alembic migrations" in text
        assert "/opt/signalmerge" not in text

    def test_load_credential_for_gh_token_not_plaintext_env(self) -> None:
        text = _read(SERVICE)
        active = _active_unit_lines(text)
        assert "LoadCredential=gh_token:/etc/signalmerge/gh_token" in active
        assert "EnvironmentFile=-/etc/signalmerge/deploy.env" in active
        assert not any(line.startswith("Environment=GH_TOKEN=") for line in active)
        assert not any("GITHUB_TOKEN=" in line for line in active)
        assert "GH_TOKEN=ghp_" not in text
        assert "LoadCredential=gh_token:/etc/signalmerge/gh_token" in text

    def test_protected_paths_and_root_docker_auth(self) -> None:
        text = _read(SERVICE)
        active = _active_unit_lines(text)
        assert "ProtectSystem=strict" in active
        assert "ProtectHome=read-only" in active
        assert "PrivateTmp=true" in active
        # Checkout lives under /home; ReadWritePaths must carve out write access.
        assert f"ReadWritePaths={PRODUCTION_REPO_ROOT}" in active
        assert "NoNewPrivileges=true" in active
        assert "ExecStartPre=/usr/bin/test -r /root/.docker/config.json" in active
        assert "docker login" not in text
        assert "/opt/signalmerge" not in text

    def test_dependency_preflight_checks(self) -> None:
        text = _read(SERVICE)
        required_pre = [
            "ExecStartPre=/usr/bin/test -x /usr/bin/python3",
            "ExecStartPre=/usr/bin/test -x /usr/bin/docker",
            "ExecStartPre=/usr/bin/test -x /usr/bin/gh",
            f"ExecStartPre=/usr/bin/test -f {PRODUCTION_REPO_ROOT}/compose.release.yml",
            f"ExecStartPre=/usr/bin/test -f {PRODUCTION_REPO_ROOT}/.env.prod",
            f"ExecStartPre=/usr/bin/test -f {PRODUCTION_REPO_ROOT}/infra/deploy/deploy_release.py",
            f"ExecStartPre=/usr/bin/test -x {PRODUCTION_REPO_ROOT}/infra/deploy/systemd/run-deploy.sh",
            "ExecStartPre=/usr/bin/docker info",
            "ExecStartPre=/usr/bin/docker compose version",
            "ExecStartPre=/usr/bin/gh --version",
        ]
        for line in required_pre:
            assert line in text, f"missing preflight: {line}"
        assert "Requires=docker.service" in text
        assert "After=network-online.target docker.service" in text

    def test_journal_logging(self) -> None:
        text = _read(SERVICE)
        assert "StandardOutput=journal" in text
        assert "StandardError=journal" in text
        assert "SyslogIdentifier=signalmerge-deploy" in text

    def test_service_not_enabled_at_boot(self) -> None:
        text = _read(SERVICE)
        assert "[Install]" not in text
        assert "WantedBy=multi-user.target" not in text


class TestDeployTimerContract:
    def test_two_minute_interval_after_inactive(self) -> None:
        text = _read(TIMER)
        assert "[Timer]" in text
        assert "OnBootSec=2min" in text
        assert "OnUnitInactiveSec=2min" in text
        assert "Unit=signalmerge-deploy.service" in text
        assert "Requires=signalmerge-deploy.service" in text
        assert "WantedBy=timers.target" in text
        assert f"Documentation=file:{PRODUCTION_REPO_ROOT}/README.md" in text
        assert "enable --now" not in text
        assert "/opt/signalmerge" not in text

    def test_timer_documents_lock_serialization(self) -> None:
        text = _read(TIMER)
        assert "deploy.lock" in text


class TestDeployEnvExampleContract:
    def test_example_has_non_secrets_only(self) -> None:
        text = _read(ENV_EXAMPLE)
        assert f"SIGNALMERGE_REPO_ROOT={PRODUCTION_REPO_ROOT}" in text
        assert "SIGNALMERGE_IMAGE_PREFIX=" in text
        assert "SIGNALMERGE_GITHUB_REPO=" in text
        assert "GH_TOKEN" not in text or "Do NOT put GH_TOKEN" in text
        assert "ghp_" not in text
        assert "GITHUB_TOKEN=" not in text
        assert "/opt/signalmerge" not in text


class TestRunDeployWrapper:
    def test_wrapper_requires_credentials_directory(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        bash = _require_bash()
        monkeypatch.delenv("CREDENTIALS_DIRECTORY", raising=False)
        monkeypatch.setenv("SIGNALMERGE_REPO_ROOT", str(REPO_ROOT))
        result = subprocess.run(
            [bash, str(WRAPPER), "--dry-run"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == 2
        assert "CREDENTIALS_DIRECTORY" in result.stderr
        assert "ghp_" not in result.stderr
        assert "github_pat" not in result.stderr.lower()

    def test_wrapper_rejects_empty_credential(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        bash = _require_bash()
        cred_dir = tmp_path / "creds"
        cred_dir.mkdir()
        (cred_dir / "gh_token").write_text("", encoding="utf-8")
        monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(cred_dir))
        monkeypatch.setenv("SIGNALMERGE_REPO_ROOT", str(REPO_ROOT))
        result = subprocess.run(
            [bash, str(WRAPPER)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == 2
        assert "empty" in result.stderr.lower()

    def test_wrapper_exports_token_and_invokes_deployer(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        bash = _require_bash()

        # Tiny stand-in so the wrapper can exec without a full deploy.
        fake_root = tmp_path / "repo"
        fake_deploy = fake_root / "infra" / "deploy"
        fake_deploy.mkdir(parents=True)
        probe = fake_deploy / "deploy_release.py"
        probe.write_text(
            "\n".join(
                [
                    "import os, sys",
                    "token = os.environ.get('GH_TOKEN', '')",
                    "print('token_len=' + str(len(token)))",
                    "print('argv=' + ','.join(sys.argv[1:]))",
                    "raise SystemExit(0)",
                ]
            )
            + "\n",
            encoding="utf-8",
        )

        cred_dir = tmp_path / "creds"
        cred_dir.mkdir()
        secret = "unit-test-token-value-not-for-production"
        (cred_dir / "gh_token").write_text(secret + "\n", encoding="utf-8")

        monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(cred_dir))
        monkeypatch.setenv("SIGNALMERGE_REPO_ROOT", str(fake_root))
        result = subprocess.run(
            [bash, str(WRAPPER), "--dry-run"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == 0, result.stderr
        assert f"token_len={len(secret)}" in result.stdout
        assert "--repo-root" in result.stdout
        assert secret not in result.stdout
        assert secret not in result.stderr

    def test_wrapper_defaults_to_production_repo_root(self) -> None:
        text = _read(WRAPPER)
        assert f'SIGNALMERGE_REPO_ROOT:-{PRODUCTION_REPO_ROOT}' in text
        assert "/opt/signalmerge" not in text

    def test_wrapper_contract_text_and_unix_executable_bit(self) -> None:
        # On Windows checkouts the +x bit may be absent; CI/Linux should keep it.
        # Always require a shebang so install docs (`chmod +x`) remain valid.
        text = _read(WRAPPER)
        assert text.startswith("#!/usr/bin/env bash")
        assert "set -euo pipefail" in text
        assert "CREDENTIALS_DIRECTORY" in text
        assert "gh_token" in text
        assert "export GH_TOKEN" in text
        assert "exec /usr/bin/python3" in text
        assert "deploy_release.py" in text
        assert "--repo-root" in text
        assert 'echo "$GH_TOKEN"' not in text
        assert "printf '%s' \"$GH_TOKEN\"" not in text
        mode = WRAPPER.stat().st_mode
        if sys.platform != "win32":
            assert mode & stat.S_IXUSR, "run-deploy.sh must be executable on Unix"
        assert DEPLOY_PY.is_file()


class TestDeploySystemdCiGuard:
    def test_gateway_job_requires_bash_for_wrapper_tests(self) -> None:
        workflow = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(
            encoding="utf-8"
        )
        assert "SIGNALMERGE_REQUIRE_BASH: \"1\"" in workflow
        assert "infra/deploy/tests" in workflow

    def test_require_bash_fails_closed_in_ci(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("SIGNALMERGE_REQUIRE_BASH", "1")
        monkeypatch.setattr(
            sys.modules[__name__],
            "_bash_available",
            lambda: False,
        )
        with pytest.raises(pytest.fail.Exception, match="refusing to skip"):
            _require_bash()
