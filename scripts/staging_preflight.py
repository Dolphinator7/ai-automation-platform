from __future__ import annotations

import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
API_DIRECTORY = ROOT / "apps" / "api"
PREFLIGHT_CODE = """
from app.config import settings
from app.rate_limiter import rate_limiter

if settings.app_env != "staging" or settings.auth_mode != "staging":
    raise SystemExit(1)
if not rate_limiter.backend_shared:
    raise SystemExit(1)
"""


def main() -> int:
    try:
        result = subprocess.run(
            [sys.executable, "-c", PREFLIGHT_CODE],
            cwd=API_DIRECTORY,
            capture_output=True,
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        print("Staging preflight could not run. Confirm Python is available and retry.")
        return 2

    if result.returncode:
        print(
            "Staging configuration is invalid. Check APP_ENV/AUTH_MODE, verified "
            "PostgreSQL TLS and CA, HTTPS CORS, credential encryption keys, and "
            "TLS Redis configuration. Secret values and validation output were suppressed."
        )
        return 1

    print(
        "Staging configuration is valid: PostgreSQL TLS/CA, HTTPS CORS, credential "
        "encryption, and shared TLS Redis passed configuration validation. "
        "Database/Redis connectivity and deployment health were not tested."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
