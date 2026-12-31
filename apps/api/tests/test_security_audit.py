"""Security regression suite covering headers, RBAC escalation, IDOR, SSRF, uploads, and tool approval bypass."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import ApiSettings
from app.main import create_app
from app.models import ApprovalRequest, Execution

API_ROOT = Path(__file__).resolve().parents[1]


def _migrate_sqlite(db_file: Path) -> str:
    url = f"sqlite+aiosqlite:///{db_file.as_posix()}"
    env = dict(os.environ)
    env["DATABASE_URL"] = url
    proc = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=str(API_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return url


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_security_controls_end_to_end(tmp_path: Path) -> None:
    db_url = _migrate_sqlite(tmp_path / "sec_audit.db")
    settings = ApiSettings(
        app_env="test",
        log_json=False,
        database_url=db_url,
        cache_use_redis=False,
        jwt_secret="sec-test-jwt-secret-value-at-least-32-chars",
        internal_service_secret="sec-test-internal-secret-at-least-32-chars",
        field_encryption_key="sec-test-field-encryption-key-32-chars-min",
        ai_engine_url="http://127.0.0.1:59995",
        max_upload_bytes=1024,
    )
    app = create_app(settings)

    with TestClient(app) as client:
        # Register Owner (Alice) & User B (Bob)
        ra = client.post(
            "/v1/auth/register",
            json={"email": "owner@sec.test", "password": "StrongPassword!1", "display_name": "Alice Owner"},
        )
        assert ra.status_code == 201
        alice_token = ra.json()["data"]["access_token"]
        ws_a = ra.json()["data"]["default_workspace"]["id"]
        alice_uid = ra.json()["data"]["user"]["id"]

        # 1. Defensive HTTP security headers present on /v1/*
        me = client.get("/v1/auth/me", headers=_auth(alice_token))
        assert me.status_code == 200
        assert me.headers.get("x-content-type-options") == "nosniff"
        assert me.headers.get("x-frame-options") == "DENY"
        assert me.headers.get("referrer-policy") == "no-referrer"
        assert me.headers.get("cache-control") == "no-store"

        rb = client.post(
            "/v1/auth/register",
            json={"email": "bob@sec.test", "password": "StrongPassword!2", "display_name": "Bob Admin"},
        )
        assert rb.status_code == 201
        bob_token = rb.json()["data"]["access_token"]
        ws_b = rb.json()["data"]["default_workspace"]["id"]

        rc = client.post(
            "/v1/auth/register",
            json={"email": "carol@sec.test", "password": "StrongPassword!3", "display_name": "Carol Viewer"},
        )
        assert rc.status_code == 201

        # Add Bob as admin to Alice's workspace
        assign_bob = client.post(
            f"/v1/workspaces/{ws_a}/members",
            headers=_auth(alice_token),
            json={"email": "bob@sec.test", "role": "admin"},
        )
        assert assign_bob.status_code == 201

        # 2. Privilege escalation blocked: admin CANNOT promote anyone to owner
        esc = client.post(
            f"/v1/workspaces/{ws_a}/members",
            headers=_auth(bob_token),
            json={"email": "carol@sec.test", "role": "owner"},
        )
        assert esc.status_code == 403, esc.text

        # Owner CAN assign builder/viewer
        ok_role = client.post(
            f"/v1/workspaces/{ws_a}/members",
            headers=_auth(bob_token),
            json={"email": "carol@sec.test", "role": "builder"},
        )
        assert ok_role.status_code == 201

        # 3. Cross-workspace IDOR blocked: agent in WS A cannot reference LLM config in WS B
        prov_b = client.post(
            f"/v1/workspaces/{ws_b}/models/providers",
            headers=_auth(bob_token),
            json={
                "provider_type": "openai",
                "display_name": "Bob OpenAI",
                "alias": "bob-gpt",
                "model_name": "gpt-4o-mini",
                "api_key": "sk-bob-secret-99999",
            },
        )
        assert prov_b.status_code == 201
        cfg_b_id = prov_b.json()["data"]["configuration"]["id"]

        idor = client.post(
            f"/v1/workspaces/{ws_a}/agents",
            headers=_auth(alice_token),
            json={
                "slug": "idor-agent",
                "name": "IDOR Attempt",
                "configuration": {
                    "llm_configuration_id": cfg_b_id,
                    "system_prompt": "Attempt cross-tenant link",
                },
            },
        )
        assert idor.status_code == 404, idor.text

        # 4. SSRF protection on provider & MCP registration
        ssrf_meta = client.post(
            f"/v1/workspaces/{ws_a}/models/providers",
            headers=_auth(alice_token),
            json={
                "provider_type": "openai",
                "display_name": "Bad Metadata",
                "base_url": "http://169.254.169.254/latest/meta-data/",
            },
        )
        assert ssrf_meta.status_code == 400, ssrf_meta.text

        ssrf_scheme = client.post(
            f"/v1/workspaces/{ws_a}/models/discover",
            headers=_auth(alice_token),
            json={"provider": "groq", "base_url": "file:///etc/passwd", "api_key": "fake"},
        )
        assert ssrf_scheme.status_code == 400, ssrf_scheme.text

        ssrf_loopback_cloud = client.post(
            f"/v1/workspaces/{ws_a}/models/providers",
            headers=_auth(alice_token),
            json={
                "provider_type": "groq",
                "display_name": "Bad Loopback Cloud",
                "base_url": "http://127.0.0.1:8080/v1",
            },
        )
        assert ssrf_loopback_cloud.status_code == 400, ssrf_loopback_cloud.text

        ssrf_mcp = client.post(
            f"/v1/workspaces/{ws_a}/mcp/servers",
            headers=_auth(alice_token),
            json={
                "server_id": "bad-meta",
                "name": "Bad MCP",
                "transport": "streamable_http",
                "endpoint_or_command": "http://169.254.169.254/mcp",
            },
        )
        assert ssrf_mcp.status_code == 400, ssrf_mcp.text

        # 5. File upload validation (extension, empty, oversized)
        bad_ext = client.post(
            f"/v1/workspaces/{ws_a}/documents",
            headers=_auth(alice_token),
            files={"file": ("malware.exe", b"MZ\x90\x00", "application/octet-stream")},
            data={"visibility": "private"},
        )
        assert bad_ext.status_code == 400

        empty_doc = client.post(
            f"/v1/workspaces/{ws_a}/documents",
            headers=_auth(alice_token),
            files={"file": ("empty.txt", b"", "text/plain")},
            data={"visibility": "private"},
        )
        assert empty_doc.status_code == 400

        oversized = client.post(
            f"/v1/workspaces/{ws_a}/documents",
            headers=_auth(alice_token),
            files={"file": ("big.txt", b"A" * 2048, "text/plain")},
            data={"visibility": "private"},
        )
        assert oversized.status_code == 413

        # 6. Tool execution approval bypass blocked unless referencing APPROVED, unexpired ApprovalRequest
        async def _seed_pending_and_expired() -> tuple[str, str]:
            async with app.state.db.session_scope() as session:
                ex = Execution(
                    workspace_id=uuid.UUID(ws_a),
                    user_id=alice_uid,
                    status="WAITING_HITL",
                    input_query="Write file",
                )
                session.add(ex)
                await session.flush()
                ap_pending = ApprovalRequest(
                    workspace_id=uuid.UUID(ws_a),
                    execution_id=ex.id,
                    requested_for_user=alice_uid,
                    kind="mcp_tool_approval",
                    risk_level="high",
                    summary="Pending write",
                    preview_payload={},
                    status="PENDING",
                    expires_at=datetime.now(UTC) + timedelta(hours=1),
                )
                ap_expired = ApprovalRequest(
                    workspace_id=uuid.UUID(ws_a),
                    execution_id=ex.id,
                    requested_for_user=alice_uid,
                    kind="mcp_tool_approval",
                    risk_level="high",
                    summary="Expired approval",
                    preview_payload={},
                    status="APPROVED",
                    expires_at=datetime.now(UTC) - timedelta(minutes=5),
                )
                session.add_all([ap_pending, ap_expired])
                await session.flush()
                return str(ap_pending.id), str(ap_expired.id)

        pending_id, expired_id = asyncio.run(_seed_pending_and_expired())

        # Pending approval rejected with 409
        t_pend = client.post(
            f"/v1/workspaces/{ws_a}/tools/file_ops/execute",
            headers=_auth(alice_token),
            json={"arguments": {"operation": "write", "path": "a.txt", "content": "hi"}, "approval_id": pending_id},
        )
        assert t_pend.status_code == 409

        # Expired approval rejected with 410
        t_exp = client.post(
            f"/v1/workspaces/{ws_a}/tools/file_ops/execute",
            headers=_auth(alice_token),
            json={"arguments": {"operation": "write", "path": "a.txt", "content": "hi"}, "approval_id": expired_id},
        )
        assert t_exp.status_code == 410

        # Non-existent approval rejected with 404
        t_missing = client.post(
            f"/v1/workspaces/{ws_a}/tools/file_ops/execute",
            headers=_auth(alice_token),
            json={"arguments": {"operation": "write", "path": "a.txt", "content": "hi"}, "approval_id": str(uuid.uuid4())},
        )
        assert t_missing.status_code == 404
