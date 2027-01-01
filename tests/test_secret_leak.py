"""`storage --check` must report status without printing credentials."""

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_storage_check_does_not_print_credentials():
    # Port 1 on loopback refuses immediately; no real database is contacted.
    url = "postgresql://leakuser:leakpassword@127.0.0.1:1/db?connect_timeout=5"
    result = subprocess.run(
        [sys.executable, "-m", "edgedash.storage", "--check"],
        cwd=ROOT,
        env={**os.environ, "DATABASE_URL": url, "PYTHONIOENCODING": "utf-8"},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    output = result.stdout + result.stderr

    assert "Backend active : Postgres" in output
    assert "leakpassword" not in output
    assert url not in output
