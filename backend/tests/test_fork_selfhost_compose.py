"""Fork contract: the self-host overlay keeps the audit's conditions (FORK.md).

Runs `deploy/check-selfhost.sh`, which renders docker-compose.prod.yml plus
deploy/docker-compose.selfhost.yml with dummy values and checks that images
are built from this checkout, no port binds every interface, the optional
outbound calls are off, and mcp-server holds a read-only database role and
none of the app's secrets (audit F-11). Skipped where Docker Compose is not
installed; the script itself starts nothing.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "deploy" / "check-selfhost.sh"


def _compose_available() -> bool:
    if shutil.which("docker") is None:
        return False
    probe = subprocess.run(["docker", "compose", "version"], capture_output=True, text=True)
    return probe.returncode == 0


@pytest.mark.skipif(not _compose_available(), reason="docker compose is not installed")
def test_selfhost_overlay_renders_and_meets_audit_conditions():
    result = subprocess.run([str(SCRIPT)], cwd=REPO, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "selfhost static check OK" in result.stdout


def test_mcp_role_script_grants_select_only():
    sql = (REPO / "deploy" / "db" / "mcp-readonly-role.sql").read_text()
    upper = sql.upper()
    assert "GRANT SELECT ON ALL TABLES IN SCHEMA PUBLIC" in upper
    assert "ALTER DEFAULT PRIVILEGES FOR ROLE POSTGRES IN SCHEMA PUBLIC" in upper
    assert "DEFAULT_TRANSACTION_READ_ONLY = ON" in upper
    for verb in ("INSERT", "UPDATE", "DELETE", "TRUNCATE"):
        assert f"GRANT {verb}" not in upper
    assert "instance_secrets" in sql
