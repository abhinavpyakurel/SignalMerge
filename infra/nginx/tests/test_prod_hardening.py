"""Verify production NGINX hardening (real_ip, proto, analysis 429 limits).

Docker is required for runtime checks. Template contract tests run without Docker.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import time
import uuid
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
WEB_DIR = REPO_ROOT / "web"
PROD_TEMPLATE = WEB_DIR / "nginx.prod.conf.template"
LOCAL_CONF = WEB_DIR / "nginx.conf"
ENTRYPOINT = WEB_DIR / "docker-entrypoint.prod.sh"

DOCKER = shutil.which("docker")
NETWORK = f"sm-nginx-test-{uuid.uuid4().hex[:8]}"
PREFIX = f"smngx-{uuid.uuid4().hex[:8]}"


def _docker_path(path: Path) -> str:
    """Host path suitable for docker -v on Windows and Unix."""
    return str(path.resolve()).replace("\\", "/")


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
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, FileNotFoundError):
        return False


requires_docker = pytest.mark.skipif(
    not _docker_available(),
    reason="Docker is required for NGINX hardening runtime tests",
)


def _run(args: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        check=kwargs.pop("check", True),
        capture_output=True,
        text=True,
        timeout=kwargs.pop("timeout", 120),
        **kwargs,
    )


def _render_prod_conf(trusted_proxy_ip: str, upstream_host: str) -> str:
    text = PROD_TEMPLATE.read_text(encoding="utf-8")
    text = text.replace("${TRUSTED_PROXY_IP}", trusted_proxy_ip)
    text = text.replace("report-service:8001", f"{upstream_host}:80")
    return text


class TestProdTemplateContract:
    def test_template_trusts_only_placeholder_proxy(self) -> None:
        text = PROD_TEMPLATE.read_text(encoding="utf-8")
        assert "set_real_ip_from ${TRUSTED_PROXY_IP};" in text
        assert "real_ip_header X-Forwarded-For;" in text
        assert "real_ip_recursive on;" in text
        assert "set_real_ip_from 0.0.0.0/0" not in text
        assert "set_real_ip_from 10." not in text
        assert "set_real_ip_from 172." not in text
        assert "set_real_ip_from 192.168." not in text

    def test_template_preserves_existing_limits_and_isolation(self) -> None:
        text = PROD_TEMPLATE.read_text(encoding="utf-8")
        assert "client_max_body_size 1m;" in text
        assert "zone=api_limit:10m rate=10r/s;" in text
        assert "limit_req zone=api_limit burst=20 nodelay;" in text
        assert "location /internal/" in text
        assert "return 404;" in text
        assert "proxy_connect_timeout 5s;" in text
        assert "proxy_send_timeout 30s;" in text
        assert "proxy_read_timeout 30s;" in text

    def test_template_analysis_post_limits_and_429(self) -> None:
        text = PROD_TEMPLATE.read_text(encoding="utf-8")
        assert "zone=analysis_per_ip:10m rate=6r/m;" in text
        assert "zone=analysis_global:10m rate=12r/m;" in text
        assert "location = /api/v1/analyses" in text
        assert "limit_req zone=analysis_per_ip burst=5 nodelay;" in text
        assert "limit_req zone=analysis_global burst=11 nodelay;" in text
        assert "limit_req_status 429;" in text

    def test_template_forwards_https_only_from_trusted_peer(self) -> None:
        text = PROD_TEMPLATE.read_text(encoding="utf-8")
        assert "map $realip_remote_addr $forwarded_proto" in text
        assert "${TRUSTED_PROXY_IP}     $proxy_x_forwarded_proto;" in text
        assert "proxy_set_header X-Forwarded-Proto $forwarded_proto;" in text

    def test_local_conf_unchanged_for_dev_behavior(self) -> None:
        text = LOCAL_CONF.read_text(encoding="utf-8")
        assert "set_real_ip_from" not in text
        assert "analysis_per_ip" not in text
        assert "analysis_global" not in text
        assert "zone=api_limit:10m rate=10r/s;" in text
        assert "location /internal/" in text

    def test_entrypoint_requires_trusted_proxy_ip(self) -> None:
        script = ENTRYPOINT.read_text(encoding="utf-8")
        assert "TRUSTED_PROXY_IP" in script
        assert "envsubst" in script


def _wait_for_gateway(gateway: str) -> None:
    for _ in range(30):
        probe = subprocess.run(
            [
                DOCKER,
                "exec",
                gateway,
                "wget",
                "-q",
                "-O",
                "-",
                "http://127.0.0.1/health",
            ],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if probe.returncode == 0:
            return
        time.sleep(0.2)
    logs = subprocess.run(
        [DOCKER, "logs", gateway],
        capture_output=True,
        text=True,
        check=False,
    )
    raise AssertionError(
        f"gateway failed to become healthy\n{logs.stderr}\n{logs.stdout}"
    )


@pytest.fixture(scope="module")
def hardening_stack(tmp_path_factory: pytest.TempPathFactory):
    if not _docker_available():
        pytest.skip("Docker is required for NGINX hardening runtime tests")

    work = tmp_path_factory.mktemp("nginx-hardening")
    mock_conf = work / "mock-upstream.conf"
    mock_conf.write_text(
        """
worker_processes 1;
error_log /dev/stderr warn;
pid /tmp/nginx.pid;
events { worker_connections 64; }
http {
    access_log /dev/stdout;
    server {
        listen 80;
        location / {
            default_type application/json;
            return 200 '{"x_real_ip":"$http_x_real_ip","x_forwarded_proto":"$http_x_forwarded_proto","x_forwarded_for":"$http_x_forwarded_for"}';
        }
    }
}
""".strip(),
        encoding="utf-8",
    )

    gateway_conf = work / "nginx.conf"
    containers: list[str] = []
    gateway = f"{PREFIX}-gateway"

    def cleanup() -> None:
        for name in reversed(containers):
            subprocess.run(
                [DOCKER, "rm", "-f", name],
                capture_output=True,
                check=False,
            )
        subprocess.run(
            [DOCKER, "network", "rm", NETWORK],
            capture_output=True,
            check=False,
        )

    def restart_gateway() -> None:
        """Reset limit_req zones between rate-limit tests."""
        subprocess.run(
            [DOCKER, "rm", "-f", gateway],
            capture_output=True,
            check=False,
        )
        if gateway in containers:
            containers.remove(gateway)
        _run(
            [
                DOCKER,
                "run",
                "-d",
                "--name",
                gateway,
                "--network",
                NETWORK,
                "--network-alias",
                "gateway",
                "--entrypoint",
                "nginx",
                "-v",
                f"{_docker_path(gateway_conf)}:/etc/nginx/nginx.conf:ro",
                "nginx:1.27-alpine",
                "-g",
                "daemon off;",
            ]
        )
        containers.append(gateway)
        _wait_for_gateway(gateway)

    try:
        _run([DOCKER, "network", "create", NETWORK])

        upstream = f"{PREFIX}-upstream"
        _run(
            [
                DOCKER,
                "run",
                "-d",
                "--name",
                upstream,
                "--network",
                NETWORK,
                "--network-alias",
                "mock-upstream",
                "-v",
                f"{_docker_path(mock_conf)}:/etc/nginx/nginx.conf:ro",
                "nginx:1.27-alpine",
            ]
        )
        containers.append(upstream)

        proxy = f"{PREFIX}-proxy"
        _run(
            [
                DOCKER,
                "run",
                "-d",
                "--name",
                proxy,
                "--network",
                NETWORK,
                "curlimages/curl:8.12.1",
                "sleep",
                "600",
            ]
        )
        containers.append(proxy)

        stranger = f"{PREFIX}-stranger"
        _run(
            [
                DOCKER,
                "run",
                "-d",
                "--name",
                stranger,
                "--network",
                NETWORK,
                "curlimages/curl:8.12.1",
                "sleep",
                "600",
            ]
        )
        containers.append(stranger)

        proxy_ip = _run(
            [
                DOCKER,
                "inspect",
                "-f",
                "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}",
                proxy,
            ]
        ).stdout.strip()
        stranger_ip = _run(
            [
                DOCKER,
                "inspect",
                "-f",
                "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}",
                stranger,
            ]
        ).stdout.strip()
        assert proxy_ip
        assert stranger_ip

        gateway_conf.write_text(
            _render_prod_conf(proxy_ip, "mock-upstream"),
            encoding="utf-8",
        )

        _run(
            [
                DOCKER,
                "run",
                "--rm",
                "--network",
                NETWORK,
                "--entrypoint",
                "nginx",
                "-v",
                f"{_docker_path(gateway_conf)}:/etc/nginx/nginx.conf:ro",
                "nginx:1.27-alpine",
                "-t",
            ]
        )

        restart_gateway()

        yield {
            "proxy": proxy,
            "stranger": stranger,
            "proxy_ip": proxy_ip,
            "stranger_ip": stranger_ip,
            "gateway_conf": gateway_conf,
            "restart_gateway": restart_gateway,
        }
    finally:
        cleanup()


def _curl_json(
    from_container: str,
    method: str,
    url: str,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict]:
    cmd = [
        DOCKER,
        "exec",
        from_container,
        "curl",
        "-sS",
        "-o",
        "/tmp/sm-body.json",
        "-w",
        "%{http_code}",
        "-X",
        method,
        url,
    ]
    for key, value in (headers or {}).items():
        cmd.extend(["-H", f"{key}: {value}"])
    if method == "POST":
        cmd.extend(["-H", "Content-Type: application/json", "-d", "{}"])

    status_proc = _run(cmd)
    status = int(status_proc.stdout.strip())
    body_proc = _run(
        [DOCKER, "exec", from_container, "cat", "/tmp/sm-body.json"],
        check=False,
    )
    body_text = body_proc.stdout.strip()
    try:
        payload = json.loads(body_text) if body_text else {}
    except json.JSONDecodeError:
        payload = {"raw": body_text}
    return status, payload


@requires_docker
class TestProdHardeningRuntime:
    def test_trusted_proxy_uses_x_forwarded_for_as_client_ip(
        self, hardening_stack: dict
    ) -> None:
        status, body = _curl_json(
            hardening_stack["proxy"],
            "GET",
            "http://gateway/api/v1/analyses/00000000-0000-4000-8000-000000000001",
            headers={
                "X-Forwarded-For": "198.51.100.50",
                "X-Forwarded-Proto": "https",
            },
        )
        assert status == 200
        assert body["x_real_ip"] == "198.51.100.50"
        assert body["x_forwarded_proto"] == "https"

    def test_untrusted_peer_cannot_spoof_client_ip_or_proto(
        self, hardening_stack: dict
    ) -> None:
        status, body = _curl_json(
            hardening_stack["stranger"],
            "GET",
            "http://gateway/api/v1/analyses/00000000-0000-4000-8000-000000000001",
            headers={
                "X-Forwarded-For": "198.51.100.50",
                "X-Forwarded-Proto": "https",
            },
        )
        assert status == 200
        assert body["x_real_ip"] == hardening_stack["stranger_ip"]
        assert body["x_forwarded_proto"] == "http"
        assert body["x_real_ip"] != "198.51.100.50"

    def test_analysis_post_per_ip_returns_429(self, hardening_stack: dict) -> None:
        hardening_stack["restart_gateway"]()
        headers = {"X-Forwarded-For": "203.0.113.10", "X-Forwarded-Proto": "https"}
        statuses: list[int] = []
        for _ in range(7):
            status, _ = _curl_json(
                hardening_stack["proxy"],
                "POST",
                "http://gateway/api/v1/analyses",
                headers=headers,
            )
            statuses.append(status)
        assert statuses[:6] == [200, 200, 200, 200, 200, 200]
        assert statuses[6] == 429

    def test_analysis_post_global_returns_429(self, hardening_stack: dict) -> None:
        hardening_stack["restart_gateway"]()
        # Distinct clients so per-IP (6r/m) does not hide the global 12r/m cap.
        statuses: list[int] = []
        for i in range(13):
            status, _ = _curl_json(
                hardening_stack["proxy"],
                "POST",
                "http://gateway/api/v1/analyses",
                headers={
                    "X-Forwarded-For": f"203.0.113.{100 + i}",
                    "X-Forwarded-Proto": "https",
                },
            )
            statuses.append(status)
        assert statuses.count(200) == 12
        assert statuses[-1] == 429
        assert 429 in statuses

    def test_internal_paths_remain_blocked(self, hardening_stack: dict) -> None:
        status, _ = _curl_json(
            hardening_stack["proxy"],
            "POST",
            "http://gateway/internal/v1/analyze",
            headers={"X-Forwarded-For": "203.0.113.200"},
        )
        assert status == 404

    def test_get_analyses_not_subject_to_analysis_post_limits(
        self, hardening_stack: dict
    ) -> None:
        # After POST limits may be saturated from other tests, GETs must still pass
        # the analysis-specific zones (empty map key) via the prefix location.
        statuses = []
        for i in range(3):
            status, _ = _curl_json(
                hardening_stack["proxy"],
                "GET",
                f"http://gateway/api/v1/analyses/00000000-0000-4000-8000-00000000000{i}",
                headers={"X-Forwarded-For": f"198.51.100.{10 + i}"},
            )
            statuses.append(status)
        assert statuses == [200, 200, 200]
