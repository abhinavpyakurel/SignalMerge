"""Contract tests for digest-pinned release Compose (no Docker required)."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
RELEASE_COMPOSE = REPO_ROOT / "compose.release.yml"
PROD_COMPOSE = REPO_ROOT / "compose.prod.yml"
RELEASE_ENV_EXAMPLE = REPO_ROOT / ".env.release.example"

IMAGE_VARS = (
    "IMAGE_ANALYSIS",
    "IMAGE_REPORT",
    "IMAGE_MIGRATE",
    "IMAGE_GATEWAY",
)

SERVICE_IMAGE_VARS = {
    "analysis-service": "IMAGE_ANALYSIS",
    "report-service": "IMAGE_REPORT",
    "migrate": "IMAGE_MIGRATE",
    "gateway": "IMAGE_GATEWAY",
}


def _service_block(text: str, service: str) -> str:
    """Return the indented body for a top-level Compose service."""
    pattern = rf"(?ms)^  {re.escape(service)}:\n(.*?)(?=^  [a-z0-9-]+:|^[a-z]|\Z)"
    match = re.search(pattern, text)
    assert match is not None, f"service '{service}' not found"
    return match.group(1)


class TestComposeReleaseFile:
    def test_release_compose_exists(self) -> None:
        assert RELEASE_COMPOSE.is_file()

    def test_no_build_directives(self) -> None:
        text = RELEASE_COMPOSE.read_text(encoding="utf-8")
        assert re.search(r"(?m)^\s+build\s*:", text) is None
        assert "context:" not in text
        assert "dockerfile:" not in text

    def test_services_use_required_digest_image_vars(self) -> None:
        text = RELEASE_COMPOSE.read_text(encoding="utf-8")
        for service, var in SERVICE_IMAGE_VARS.items():
            block = _service_block(text, service)
            assert f"image: ${{{var}:?{var} is required}}" in block

    def test_migrate_ops_profile_and_command(self) -> None:
        block = _service_block(RELEASE_COMPOSE.read_text(encoding="utf-8"), "migrate")
        assert 'profiles: ["ops"]' in block
        assert 'command: ["alembic", "upgrade", "head"]' in block
        assert 'restart: "no"' in block
        assert "DATABASE_URL: ${DATABASE_URL:?DATABASE_URL is required}" in block

    def test_gateway_loopback_and_prod_entrypoint(self) -> None:
        block = _service_block(RELEASE_COMPOSE.read_text(encoding="utf-8"), "gateway")
        assert 'entrypoint: ["/docker-entrypoint.prod.sh"]' in block
        assert '"127.0.0.1:8080:80"' in block
        assert "TRUSTED_PROXY_IP: ${TRUSTED_PROXY_IP:?TRUSTED_PROXY_IP is required}" in block

    def test_healthchecks_and_restart_policies(self) -> None:
        text = RELEASE_COMPOSE.read_text(encoding="utf-8")
        for service in ("analysis-service", "report-service", "gateway"):
            block = _service_block(text, service)
            assert "healthcheck:" in block
            assert "restart: unless-stopped" in block
            assert "interval: 10s" in block
            assert "timeout: 5s" in block
            assert "retries: 5" in block

        analysis = _service_block(text, "analysis-service")
        assert "8002/health" in analysis
        report = _service_block(text, "report-service")
        assert "8001/health" in report
        gateway = _service_block(text, "gateway")
        assert "http://127.0.0.1/health" in gateway

    def test_network_and_dependency_chain(self) -> None:
        text = RELEASE_COMPOSE.read_text(encoding="utf-8")
        assert re.search(
            r"(?ms)^networks:\n  signalmerge:\n    driver: bridge\s*\Z",
            text,
        )
        report = _service_block(text, "report-service")
        assert "analysis-service:" in report
        assert "condition: service_healthy" in report
        gateway = _service_block(text, "gateway")
        assert "report-service:" in gateway
        assert "condition: service_healthy" in gateway
        for service in SERVICE_IMAGE_VARS:
            assert "signalmerge" in _service_block(text, service)

    def test_required_runtime_secrets_match_prod_contract(self) -> None:
        text = RELEASE_COMPOSE.read_text(encoding="utf-8")
        analysis = _service_block(text, "analysis-service")
        assert "CLOUDFLARE_ACCOUNT_ID: ${CLOUDFLARE_ACCOUNT_ID:?CLOUDFLARE_ACCOUNT_ID is required}" in analysis
        assert "CLOUDFLARE_API_TOKEN: ${CLOUDFLARE_API_TOKEN:?CLOUDFLARE_API_TOKEN is required}" in analysis
        report = _service_block(text, "report-service")
        assert "DATABASE_URL: ${DATABASE_URL:?DATABASE_URL is required}" in report
        assert "ANALYSIS_SERVICE_URL: http://analysis-service:8002" in report
        assert "DB_POOL_SIZE:" in report


class TestReleaseEnvExample:
    def test_example_lists_all_image_digest_vars(self) -> None:
        text = RELEASE_ENV_EXAMPLE.read_text(encoding="utf-8")
        for var in IMAGE_VARS:
            assert re.search(rf"(?m)^{var}=", text), f"missing {var}"

    def test_example_uses_digest_reference_format(self) -> None:
        text = RELEASE_ENV_EXAMPLE.read_text(encoding="utf-8")
        for var in IMAGE_VARS:
            match = re.search(rf"(?m)^{var}=(.+)$", text)
            assert match is not None
            value = match.group(1).strip()
            assert "@sha256:" in value
            assert value.startswith("ghcr.io/")


class TestReleasePreservesProdRuntimeContract:
    """Release Compose should keep prod runtime settings while dropping builds."""

    def test_prod_still_uses_build_directives(self) -> None:
        """Guardrail: do not silently convert compose.prod.yml to image-only."""
        text = PROD_COMPOSE.read_text(encoding="utf-8")
        for service in SERVICE_IMAGE_VARS:
            block = _service_block(text, service)
            assert re.search(r"(?m)^\s+build\s*:", block)
            assert "image:" not in block

    def test_prod_has_no_image_pins_for_app_services(self) -> None:
        text = PROD_COMPOSE.read_text(encoding="utf-8")
        for var in IMAGE_VARS:
            assert var not in text

    def test_release_keeps_prod_health_and_security_snippets(self) -> None:
        prod = PROD_COMPOSE.read_text(encoding="utf-8")
        release = RELEASE_COMPOSE.read_text(encoding="utf-8")
        snippets = [
            '"127.0.0.1:8080:80"',
            'entrypoint: ["/docker-entrypoint.prod.sh"]',
            'profiles: ["ops"]',
            'command: ["alembic", "upgrade", "head"]',
            "TRUSTED_PROXY_IP: ${TRUSTED_PROXY_IP:?TRUSTED_PROXY_IP is required}",
            "CLOUDFLARE_API_TOKEN: ${CLOUDFLARE_API_TOKEN:?CLOUDFLARE_API_TOKEN is required}",
            "condition: service_healthy",
            "driver: bridge",
        ]
        for snippet in snippets:
            assert snippet in prod
            assert snippet in release


DOCKER = shutil.which("docker")


def _docker_compose_available() -> bool:
    if not DOCKER:
        return False
    try:
        subprocess.run(
            [DOCKER, "compose", "version"],
            check=True,
            capture_output=True,
            timeout=30,
        )
        return True
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, FileNotFoundError):
        return False


requires_compose = pytest.mark.skipif(
    not _docker_compose_available(),
    reason="docker compose is required to validate interpolated release config",
)


@requires_compose
class TestComposeReleaseConfigResolves:
    def test_compose_config_accepts_digest_env(self, tmp_path: Path) -> None:
        env_prod = tmp_path / ".env.prod"
        env_release = tmp_path / ".env.release"
        env_prod.write_text(
            "\n".join(
                [
                    "APP_ENV=production",
                    "TRUSTED_PROXY_IP=172.18.0.1",
                    "DATABASE_URL=postgresql+psycopg://user:pass@db.example:5432/signalmerge",
                    "CLOUDFLARE_ACCOUNT_ID=placeholder",
                    "CLOUDFLARE_API_TOKEN=placeholder",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        digest = "sha256:" + ("a" * 64)
        env_release.write_text(
            "\n".join(
                [
                    f"IMAGE_ANALYSIS=ghcr.io/example/signalmerge/analysis-service@{digest}",
                    f"IMAGE_REPORT=ghcr.io/example/signalmerge/report-service@{digest}",
                    f"IMAGE_MIGRATE=ghcr.io/example/signalmerge/migrate@{digest}",
                    f"IMAGE_GATEWAY=ghcr.io/example/signalmerge/gateway@{digest}",
                ]
            )
            + "\n",
            encoding="utf-8",
        )

        result = subprocess.run(
            [
                DOCKER,  # type: ignore[list-item]
                "compose",
                "-f",
                str(RELEASE_COMPOSE),
                "--env-file",
                str(env_prod),
                "--env-file",
                str(env_release),
                "--profile",
                "ops",
                "config",
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=60,
            cwd=str(REPO_ROOT),
        )
        assert result.returncode == 0, result.stderr
        rendered = result.stdout
        assert "build:" not in rendered
        for var_value_fragment in (
            f"analysis-service@{digest}",
            f"report-service@{digest}",
            f"migrate@{digest}",
            f"gateway@{digest}",
        ):
            assert var_value_fragment in rendered
        assert "host_ip: 127.0.0.1" in rendered
        assert 'published: "8080"' in rendered or "published: 8080" in rendered
        assert "profiles:" in rendered or "ops" in rendered
