from __future__ import annotations

import os
import ssl
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import BinaryIO

import httpx
import pytest


API_ROOT = Path(__file__).resolve().parents[2]
_TLS_PROBE = """
import os
import ssl
from app.rate_limiter import RedisRateLimitBackend

try:
    backend = RedisRateLimitBackend(os.environ["RATE_LIMIT_REDIS_URL"])
    backend.ping()
except Exception as exc:
    pending = [exc]
    verified_failure = False
    seen = set()
    while pending:
        item = pending.pop()
        if id(item) in seen:
            continue
        seen.add(id(item))
        if isinstance(item, ssl.SSLCertVerificationError):
            verified_failure = True
        if item.__cause__ is not None:
            pending.append(item.__cause__)
        if item.__context__ is not None:
            pending.append(item.__context__)
    raise SystemExit(0 if verified_failure else 5)
raise SystemExit(6)
"""


def _required_environment(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        raise RuntimeError(f"Required isolated acceptance setting missing: {name}")
    return value


def _close_process(process: subprocess.Popen[bytes] | None, log_file) -> None:
    if process is not None and process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
    if log_file is not None:
        log_file.close()


class AcceptanceRuntime:
    def __init__(self) -> None:
        self.run_dir = Path(_required_environment("ATLASOPS_ACCEPTANCE_TMP"))
        self.run_id = _required_environment("ATLASOPS_ACCEPTANCE_RUN_ID")
        self.redis_dir = _required_environment("ATLASOPS_ACCEPTANCE_REDIS_DIR")
        self.redis_helper = _required_environment("ATLASOPS_ACCEPTANCE_REDIS_HELPER")
        self.bad_ca = _required_environment("ATLASOPS_ACCEPTANCE_BAD_CA")
        self.redis_url = _required_environment("RATE_LIMIT_REDIS_URL")
        self.key_secret = _required_environment("RATE_LIMIT_KEY_SECRET")
        self.api_ports = (
            int(_required_environment("ATLASOPS_ACCEPTANCE_API_PORT_ONE")),
            int(_required_environment("ATLASOPS_ACCEPTANCE_API_PORT_TWO")),
        )
        self.limit = int(os.environ["RATE_LIMIT_AUTH_LOGIN_LIMIT"])
        self.api_processes: dict[int, subprocess.Popen[bytes]] = {}
        self.log_files: list[BinaryIO] = []
        self.worker: subprocess.Popen[bytes] | None = None
        self.worker_log: BinaryIO | None = None

    def _launch(self, arguments: list[str], name: str) -> subprocess.Popen[bytes]:
        log_file = (self.run_dir / f"{name}.log").open("wb")
        self.log_files.append(log_file)
        return subprocess.Popen(
            arguments,
            cwd=API_ROOT,
            env=os.environ.copy(),
            stdin=subprocess.DEVNULL,
            stdout=log_file,
            stderr=subprocess.STDOUT,
        )

    def start_api(self, port: int) -> None:
        self.api_processes[port] = self._launch(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--no-proxy-headers",
                "--no-access-log",
            ],
            f"api-{port}",
        )

    def stop_api(self, port: int) -> None:
        process = self.api_processes.pop(port, None)
        if process is not None:
            _close_process(process, None)

    def restart_first_api(self) -> None:
        first_port = self.api_ports[0]
        self.stop_api(first_port)
        self.start_api(first_port)
        self.wait_ready(first_port)

    def start(self) -> None:
        if self.limit < 2 or len(self.key_secret.encode("utf-8")) < 32:
            raise RuntimeError("Isolated test policy or key precondition failed.")

        from app.main import app as application
        from app.config import settings, validate_rate_limit_backend
        from app.database import Base, engine
        import app.rate_limiter as rate_limit_module

        assert application is not None
        validate_rate_limit_backend(self.redis_url, self.key_secret, production=True)
        if (
            settings.auth_mode != "staging"
            or settings.rate_limit_auth_login_limit != self.limit
            or settings.database_url.startswith("postgres")
            or not rate_limit_module.rate_limiter.backend_shared
        ):
            raise RuntimeError("Application is not using the isolated acceptance configuration.")

        Base.metadata.create_all(engine)
        self.worker_log = (self.run_dir / "worker.log").open("wb")
        self.worker = subprocess.Popen(
            [sys.executable, "-m", "app.worker"],
            cwd=API_ROOT,
            env=os.environ.copy(),
            stdin=subprocess.DEVNULL,
            stdout=self.worker_log,
            stderr=subprocess.STDOUT,
        )
        for port in self.api_ports:
            self.start_api(port)
        for port in self.api_ports:
            self.wait_ready(port)

    def base_url(self, port: int) -> str:
        return f"http://127.0.0.1:{port}"

    def wait_ready(self, port: int) -> None:
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            process = self.api_processes.get(port)
            if process is None or process.poll() is not None:
                raise RuntimeError("An API acceptance process exited during startup.")
            try:
                response = httpx.get(f"{self.base_url(port)}/ready", timeout=4)
                body = response.json()
                if (
                    response.status_code == 200
                    and body.get("status") == "ready"
                    and body.get("components", {}).get("rate_limit_backend") == "healthy"
                ):
                    return
            except (httpx.HTTPError, ValueError):
                pass
            time.sleep(0.25)
        raise RuntimeError("An API acceptance process did not become ready.")

    def login(self, port: int, identity: str) -> httpx.Response:
        run_suffix = self.run_id[:12]
        try:
            return httpx.post(
                f"{self.base_url(port)}/api/v1/auth/login",
                headers={"X-Forwarded-For": identity},
                json={
                    "email": f"absent-{run_suffix}@example.com",
                    "password": f"synthetic-only-{run_suffix}",
                },
                timeout=12,
            )
        except httpx.HTTPError:
            raise AssertionError("Synthetic protected request failed to reach its local API.") from None

    def set_redis_paused(self, action: str, expected: str) -> None:
        result = subprocess.run(
            [
                "wsl.exe",
                "-d",
                "Ubuntu",
                "--",
                "bash",
                self.redis_helper,
                action,
                self.redis_dir,
                self.run_id,
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        if result.returncode != 0 or expected not in result.stdout:
            raise AssertionError(f"Isolated Redis {action} operation was not confirmed.")

    def wait_for_recovery(self, port: int) -> None:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            try:
                response = httpx.get(f"{self.base_url(port)}/ready", timeout=5)
                if (
                    response.status_code == 200
                    and response.json().get("status") == "ready"
                    and response.json().get("components", {}).get("rate_limit_backend") == "healthy"
                ):
                    return
            except (httpx.HTTPError, ValueError):
                pass
            time.sleep(0.25)
        raise AssertionError("Readiness did not recover after isolated Redis resumed.")

    def close(self) -> None:
        for port in list(self.api_processes):
            self.stop_api(port)
        _close_process(self.worker, self.worker_log)
        self.worker = None
        self.worker_log = None

        secret_bytes = self.key_secret.encode("utf-8")
        url_bytes = self.redis_url.encode("utf-8")
        for path in self.run_dir.glob("*.log"):
            try:
                content = path.read_bytes()
            except OSError:
                raise AssertionError("Acceptance process log could not be checked.") from None
            if secret_bytes in content or url_bytes in content:
                raise AssertionError("An acceptance process log contained protected configuration.")
        for handle in self.log_files:
            if not handle.closed:
                handle.close()


def _certificate_verification_failed(error: BaseException) -> bool:
    pending: list[BaseException] = [error]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, ssl.SSLCertVerificationError):
            return True
        if current.__cause__ is not None:
            pending.append(current.__cause__)
        if current.__context__ is not None:
            pending.append(current.__context__)
    return False


def _assert_rate_limited(response: httpx.Response, limit: int) -> None:
    assert response.status_code == 429, "Expected the route's documented rate-limit response."
    assert response.headers.get("RateLimit-Limit") == str(limit)
    assert response.headers.get("RateLimit-Remaining") == "0"
    assert response.headers.get("RateLimit-Reset", "").isdigit()
    assert response.headers.get("Retry-After", "").isdigit()
    assert response.json().get("error", {}).get("code") == "RATE_LIMIT_EXCEEDED"


@pytest.fixture(scope="module")
def live_runtime():
    runtime = AcceptanceRuntime()
    try:
        runtime.start()
        yield runtime
    finally:
        runtime.close()


def test_real_redis_tls_process_sharing_concurrency_restart_and_recovery(live_runtime) -> None:
    from app.rate_limiter import RedisRateLimitBackend

    runtime: AcceptanceRuntime = live_runtime
    backend = RedisRateLimitBackend(runtime.redis_url)
    assert backend.ping(), "The application Redis client did not complete PING."
    print("live_tls_trusted_ca_hostname=PASS")

    wrong_ca_environment = os.environ.copy()
    wrong_ca_environment["SSL_CERT_FILE"] = runtime.bad_ca
    wrong_ca = subprocess.run(
        [sys.executable, "-c", _TLS_PROBE],
        cwd=API_ROOT,
        env=wrong_ca_environment,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert wrong_ca.returncode == 0, "The application client did not reject the untrusted CA."
    print("live_tls_untrusted_ca_rejected=PASS")

    wrong_hostname_url = runtime.redis_url.replace("localhost", "127.0.0.1", 1)
    try:
        RedisRateLimitBackend(wrong_hostname_url).ping()
    except Exception as error:
        assert _certificate_verification_failed(error), (
            "The application client failed for a reason other than certificate hostname verification."
        )
    else:
        raise AssertionError("The application client accepted a certificate hostname mismatch.")
    print("live_tls_hostname_mismatch_rejected=PASS")

    first_port, second_port = runtime.api_ports
    for index in range(runtime.limit):
        response = runtime.login(
            runtime.api_ports[index % 2],
            "198.18.10.10",
        )
        assert response.status_code == 401, "A within-limit synthetic login should reach authentication."
    shared_denial = runtime.login(second_port, "198.18.10.10")
    _assert_rate_limited(shared_denial, runtime.limit)
    print(f"live_cross_process_shared_budget=PASS allowed={runtime.limit} denied=1")

    with ThreadPoolExecutor(max_workers=runtime.limit * 2) as executor:
        futures = [
            executor.submit(
                runtime.login,
                runtime.api_ports[index % 2],
                "198.18.10.20",
            )
            for index in range(runtime.limit * 2)
        ]
        requests = [future.result(timeout=30) for future in futures]
    statuses = [response.status_code for response in requests]
    assert statuses.count(401) == runtime.limit, "Concurrent requests exceeded or underused the atomic allowance."
    assert statuses.count(429) == runtime.limit
    for response in requests:
        if response.status_code == 429:
            _assert_rate_limited(response, runtime.limit)
    assert set(statuses) == {401, 429}
    print(
        "live_atomic_concurrency=PASS "
        f"requests={len(statuses)} allowed={statuses.count(401)} denied={statuses.count(429)}"
    )

    for index in range(runtime.limit):
        response = runtime.login(
            runtime.api_ports[index % 2],
            "198.18.10.30",
        )
        assert response.status_code == 401
    runtime.restart_first_api()
    persisted_denial = runtime.login(first_port, "198.18.10.30")
    _assert_rate_limited(persisted_denial, runtime.limit)
    print("live_api_restart_bucket_persistence=PASS")

    runtime.set_redis_paused("pause", "redis_pause=PASS")
    outage_readiness = httpx.get(f"{runtime.base_url(second_port)}/ready", timeout=8)
    assert outage_readiness.status_code == 503
    assert outage_readiness.json().get("status") == "not_ready"
    assert (
        outage_readiness.json().get("components", {}).get("rate_limit_backend")
        == "unavailable"
    )
    for port in runtime.api_ports:
        outage_response = runtime.login(port, "198.18.10.40")
        assert outage_response.status_code == 503
        assert outage_response.headers.get("Retry-After") == "1"
        assert outage_response.json().get("error", {}).get("code") == "RATE_LIMIT_UNAVAILABLE"
    print("live_redis_outage_fail_closed_and_readiness=PASS")

    runtime.set_redis_paused("resume", "redis_resume=PASS")
    runtime.wait_for_recovery(second_port)
    for index in range(runtime.limit):
        response = runtime.login(
            runtime.api_ports[index % 2],
            "198.18.10.50",
        )
        assert response.status_code == 401
    recovered_denial = runtime.login(second_port, "198.18.10.50")
    _assert_rate_limited(recovered_denial, runtime.limit)
    print("live_redis_recovery=PASS")
