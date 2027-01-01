"""End-to-end integration tests for all AgentForge Control Plane API endpoints."""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config import ApiSettings
from app.main import create_app
from app.models import ApprovalRequest, Execution, LLMConfiguration
from app.workflow_validator import EdgeInput, NodeInput, validate_workflow_graph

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


def _make_app(db_url: str):
    settings = ApiSettings(
        app_env="test",
        log_json=False,
        database_url=db_url,
        cache_use_redis=False,
        jwt_secret="test-jwt-secret-value-at-least-32-chars-ok",
        internal_service_secret="test-internal-secret-value-at-least-32-chars",
        field_encryption_key="test-field-encryption-key-32-chars-minimum",
        ai_engine_url="http://127.0.0.1:59997",
    )
    return create_app(settings)


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_workflow_dag_validator_cases() -> None:
    # Valid DAG
    ok = validate_workflow_graph(
        [NodeInput("s", "start", "Start"), NodeInput("a", "agent", "Agent"), NodeInput("e", "end", "End")],
        [EdgeInput("e1", "s", "a"), EdgeInput("e2", "a", "e")],
    )
    assert ok.valid is True and not ok.errors

    # Cycle detection
    cyc = validate_workflow_graph(
        [NodeInput("s", "start", "Start"), NodeInput("a", "agent", "A"), NodeInput("b", "agent", "B")],
        [EdgeInput("e1", "s", "a"), EdgeInput("e2", "a", "b"), EdgeInput("e3", "b", "a")],
    )
    assert cyc.valid is False
    assert any(err.code == "CYCLE_DETECTED" for err in cyc.errors)

    # Empty graph
    empty = validate_workflow_graph([], [])
    assert empty.valid is False
    assert empty.errors[0].code == "EMPTY_GRAPH"


def test_full_backend_api_lifecycle_and_rbac(tmp_path: Path) -> None:
    db_url = _migrate_sqlite(tmp_path / "api_e2e.db")
    app = _make_app(db_url)

    with TestClient(app) as client:
        # OpenAPI documentation exists and exposes all domain paths
        openapi = client.get("/openapi.json")
        assert openapi.status_code == 200
        paths = openapi.json()["paths"]
        assert "/v1/auth/register" in paths
        assert "/v1/workspaces/{workspace_id}/agents" in paths
        assert "/v1/workspaces/{workspace_id}/workflows/{workflow_id}/graph" in paths
        assert "/v1/workspaces/{workspace_id}/executions" in paths
        assert "/v1/workspaces/{workspace_id}/models/providers" in paths
        assert "/v1/workspaces/{workspace_id}/approvals" in paths

        # Unauthenticated request rejected
        assert client.get("/v1/auth/me").status_code == 401

        # 1. AUTHENTICATION: Register owner & viewer
        reg_alice = client.post(
            "/v1/auth/register",
            json={
                "email": "alice@example.com",
                "password": "StrongPassword!123",
                "display_name": "Alice Owner",
                "workspace_name": "Alice Lab",
            },
        )
        assert reg_alice.status_code == 201, reg_alice.text
        alice_token = reg_alice.json()["data"]["access_token"]
        ws_id = reg_alice.json()["data"]["default_workspace"]["id"]

        # Duplicate email rejected
        dup_reg = client.post(
            "/v1/auth/register",
            json={"email": "alice@example.com", "password": "StrongPassword!123", "display_name": "Alice 2"},
        )
        assert dup_reg.status_code == 409

        # Wrong password rejected
        bad_login = client.post(
            "/v1/auth/login",
            json={"email": "alice@example.com", "password": "WrongPassword"},
        )
        assert bad_login.status_code == 401

        # Valid login
        good_login = client.post(
            "/v1/auth/login",
            json={"email": "alice@example.com", "password": "StrongPassword!123"},
        )
        assert good_login.status_code == 200
        assert good_login.json()["data"]["workspaces"][0]["id"] == ws_id

        # Register Bob and add him as viewer to Alice's workspace
        reg_bob = client.post(
            "/v1/auth/register",
            json={"email": "bob@example.com", "password": "StrongPassword!456", "display_name": "Bob Viewer"},
        )
        assert reg_bob.status_code == 201
        bob_token = reg_bob.json()["data"]["access_token"]
        bob_ws_id = reg_bob.json()["data"]["default_workspace"]["id"]

        # Bob cannot access Alice's workspace yet
        assert client.get(f"/v1/workspaces/{ws_id}/agents", headers=_auth_header(bob_token)).status_code == 403

        assign = client.post(
            f"/v1/workspaces/{ws_id}/members",
            headers=_auth_header(alice_token),
            json={"email": "bob@example.com", "role": "viewer"},
        )
        assert assign.status_code == 201

        # Bob can read but cannot create agents (builder+ required)
        assert client.get(f"/v1/workspaces/{ws_id}/agents", headers=_auth_header(bob_token)).status_code == 200
        assert (
            client.post(
                f"/v1/workspaces/{ws_id}/agents",
                headers=_auth_header(bob_token),
                json={
                    "slug": "bob-blocked",
                    "name": "Blocked Agent",
                    "configuration": {"system_prompt": "Nope"},
                },
            ).status_code
            == 403
        )
        # Alice cannot access Bob's personal workspace
        assert client.get(f"/v1/workspaces/{bob_ws_id}/agents", headers=_auth_header(alice_token)).status_code == 403

        # 2. MODEL MANAGEMENT: Save provider + encrypted API key & test connectivity honestly
        raw_api_key = "sk-live-secret-never-return-or-store-plaintext-999"
        prov_resp = client.post(
            f"/v1/workspaces/{ws_id}/models/providers",
            headers=_auth_header(alice_token),
            json={
                "provider_type": "ollama",
                "display_name": "Local Ollama",
                "base_url": "http://127.0.0.1:59996",
                "alias": "local-fast",
                "model_name": "llama3.2",
                "api_key": raw_api_key,
                "is_default": True,
            },
        )
        assert prov_resp.status_code == 201, prov_resp.text
        assert raw_api_key not in prov_resp.text
        provider_id = prov_resp.json()["data"]["id"]
        llm_cfg_id = prov_resp.json()["data"]["configuration"]["id"]

        # List providers & models (no plaintext secret)
        provs = client.get(f"/v1/workspaces/{ws_id}/models/providers", headers=_auth_header(alice_token))
        assert provs.status_code == 200 and len(provs.json()["data"]) == 1
        models = client.get(f"/v1/workspaces/{ws_id}/models", headers=_auth_header(alice_token))
        assert models.status_code == 200
        assert raw_api_key not in models.text
        assert models.json()["data"]["workspace_models"][0]["has_api_key"] is True

        # Connectivity test reports honest unreachable=False (never fake success!)
        probe = client.post(
            f"/v1/workspaces/{ws_id}/models/providers/{provider_id}/test",
            headers=_auth_header(alice_token),
        )
        assert probe.status_code == 200
        assert probe.json()["data"]["reachable"] is False

        # 3. AGENT MANAGEMENT: Create, get, update (v2), duplicate, versions, rollback, delete
        create_agent = client.post(
            f"/v1/workspaces/{ws_id}/agents",
            headers=_auth_header(alice_token),
            json={
                "slug": "analyst-agent",
                "name": "Analyst Agent",
                "agent_type": "specialist",
                "configuration": {
                    "llm_configuration_id": llm_cfg_id,
                    "system_prompt": "Analyze documents carefully.",
                    "temperature": 0.2,
                    "max_steps": 5,
                },
            },
        )
        assert create_agent.status_code == 201, create_agent.text
        agent_id = create_agent.json()["data"]["id"]
        v1_id = create_agent.json()["data"]["active_version"]["id"]

        # Update with new configuration creates v2
        upd = client.patch(
            f"/v1/workspaces/{ws_id}/agents/{agent_id}",
            headers=_auth_header(alice_token),
            json={
                "name": "Senior Analyst",
                "configuration": {
                    "llm_configuration_id": llm_cfg_id,
                    "system_prompt": "Analyze documents with strict citations.",
                    "temperature": 0.0,
                    "max_steps": 6,
                },
                "change_note": "Stricter citations",
            },
        )
        assert upd.status_code == 200
        assert upd.json()["data"]["active_version"]["version_number"] == 2

        # Duplicate agent
        dup = client.post(
            f"/v1/workspaces/{ws_id}/agents/{agent_id}/duplicate",
            headers=_auth_header(alice_token),
            json={"slug": "analyst-clone", "name": "Analyst Clone"},
        )
        assert dup.status_code == 201
        clone_id = dup.json()["data"]["id"]
        assert dup.json()["data"]["duplicated_from"] == agent_id

        # Rollback/activate v1
        rollback = client.post(
            f"/v1/workspaces/{ws_id}/agents/{agent_id}/versions/{v1_id}/activate",
            headers=_auth_header(alice_token),
        )
        assert rollback.status_code == 200
        assert rollback.json()["data"]["version_number"] == 1

        versions = client.get(f"/v1/workspaces/{ws_id}/agents/{agent_id}/versions", headers=_auth_header(alice_token))
        assert versions.status_code == 200 and len(versions.json()["data"]) == 2

        # Soft delete clone
        del_clone = client.delete(f"/v1/workspaces/{ws_id}/agents/{clone_id}", headers=_auth_header(alice_token))
        assert del_clone.status_code == 200
        listed_agents = client.get(f"/v1/workspaces/{ws_id}/agents", headers=_auth_header(alice_token))
        assert listed_agents.json()["meta"]["total"] == 1

        # 4. WORKFLOW MANAGEMENT: Create, validate bad/good graphs, save atomically, retrieve, delete
        wf = client.post(
            f"/v1/workspaces/{ws_id}/workflows",
            headers=_auth_header(alice_token),
            json={"slug": "audit-flow", "name": "Audit Flow"},
        )
        assert wf.status_code == 201
        wf_id = wf.json()["data"]["id"]

        # Reject cyclic graph save
        bad_save = client.put(
            f"/v1/workspaces/{ws_id}/workflows/{wf_id}/graph",
            headers=_auth_header(alice_token),
            json={
                "nodes": [
                    {"node_key": "start", "node_type": "start", "label": "Start"},
                    {"node_key": "a", "node_type": "agent", "label": "A", "agent_id": agent_id},
                    {"node_key": "b", "node_type": "agent", "label": "B"},
                ],
                "edges": [
                    {"edge_key": "e1", "source_key": "start", "target_key": "a"},
                    {"edge_key": "e2", "source_key": "a", "target_key": "b"},
                    {"edge_key": "e3", "source_key": "b", "target_key": "a"},
                ],
            },
        )
        assert bad_save.status_code == 400

        # Save valid DAG
        good_save = client.put(
            f"/v1/workspaces/{ws_id}/workflows/{wf_id}/graph",
            headers=_auth_header(alice_token),
            json={
                "nodes": [
                    {"node_key": "start", "node_type": "start", "label": "Start"},
                    {"node_key": "analyst", "node_type": "agent", "label": "Analyst", "agent_id": agent_id},
                    {"node_key": "end", "node_type": "end", "label": "End"},
                ],
                "edges": [
                    {"edge_key": "e1", "source_key": "start", "target_key": "analyst"},
                    {"edge_key": "e2", "source_key": "analyst", "target_key": "end"},
                ],
            },
        )
        assert good_save.status_code == 200
        assert good_save.json()["data"]["version_number"] == 2

        wf_detail = client.get(f"/v1/workspaces/{ws_id}/workflows/{wf_id}", headers=_auth_header(alice_token))
        assert wf_detail.status_code == 200
        assert len(wf_detail.json()["data"]["nodes"]) == 3
        assert len(wf_detail.json()["data"]["edges"]) == 2

        wf_valid = client.post(f"/v1/workspaces/{ws_id}/workflows/{wf_id}/validate", headers=_auth_header(alice_token))
        assert wf_valid.status_code == 200 and wf_valid.json()["data"]["valid"] is True

        # 5. EXECUTION MANAGEMENT: Start returns honest 503 when AI engine unreachable, persists FAILED run + logs
        start_exec = client.post(
            f"/v1/workspaces/{ws_id}/executions",
            headers=_auth_header(alice_token),
            json={"input_query": "Audit Q4 policy.", "agent_id": agent_id, "workflow_id": wf_id},
        )
        assert start_exec.status_code == 503
        failed_exec_id = start_exec.json()["execution_id"]

        ex_status = client.get(
            f"/v1/workspaces/{ws_id}/executions/{failed_exec_id}",
            headers=_auth_header(alice_token),
        )
        assert ex_status.status_code == 200
        assert ex_status.json()["data"]["status"] == "FAILED"
        assert len(ex_status.json()["data"]["events"]) == 2

        ex_logs = client.get(
            f"/v1/workspaces/{ws_id}/executions/{failed_exec_id}/logs",
            headers=_auth_header(alice_token),
        )
        assert ex_logs.status_code == 200
        assert ex_logs.json()["meta"]["total"] >= 2

        history = client.get(
            f"/v1/workspaces/{ws_id}/executions?status=FAILED",
            headers=_auth_header(alice_token),
        )
        assert history.status_code == 200
        assert history.json()["meta"]["total"] == 1

        # 6. APPROVAL MANAGEMENT & CANCEL: seed paused run + approval via real DB session
        import asyncio

        async def _verify_encrypted_key_and_seed_approvals() -> tuple[str, str, str, str]:
            alice_uid = reg_alice.json()["data"]["user"]["id"]
            async with app.state.db.session_scope() as session:
                stored_cfg = (
                    await session.execute(select(LLMConfiguration).where(LLMConfiguration.id == uuid.UUID(llm_cfg_id)))
                ).scalar_one()
                assert stored_cfg.encrypted_api_key is not None
                assert raw_api_key.encode() not in stored_cfg.encrypted_api_key

                ex_a = Execution(
                    workspace_id=uuid.UUID(ws_id),
                    user_id=alice_uid,
                    status="WAITING_HITL",
                    input_query="Search latest regulation",
                )
                ex_b = Execution(
                    workspace_id=uuid.UUID(ws_id),
                    user_id=alice_uid,
                    status="WAITING_HITL",
                    input_query="Call external write tool",
                )
                ex_c = Execution(
                    workspace_id=uuid.UUID(ws_id),
                    user_id=alice_uid,
                    status="RUNNING",
                    input_query="Long running cancellable task",
                )
                session.add_all([ex_a, ex_b, ex_c])
                await session.flush()

                ap_a = ApprovalRequest(
                    workspace_id=uuid.UUID(ws_id),
                    execution_id=ex_a.id,
                    requested_for_user=alice_uid,
                    kind="web_search_approval",
                    risk_level="medium",
                    summary="Approve web search",
                    preview_payload={"query": "EU AI Act"},
                    expires_at=datetime.now(UTC) + timedelta(hours=1),
                )
                ap_b = ApprovalRequest(
                    workspace_id=uuid.UUID(ws_id),
                    execution_id=ex_b.id,
                    requested_for_user=alice_uid,
                    kind="mcp_tool_approval",
                    risk_level="high",
                    summary="Approve MCP write tool",
                    preview_payload={"tool": "update_ticket"},
                    expires_at=datetime.now(UTC) + timedelta(hours=1),
                )
                session.add_all([ap_a, ap_b])
                await session.flush()
                return str(ap_a.id), str(ap_b.id), str(ex_a.id), str(ex_c.id)

        ap_a_id, ap_b_id, ex_a_id, ex_c_id = asyncio.run(_verify_encrypted_key_and_seed_approvals())

        pending = client.get(f"/v1/workspaces/{ws_id}/approvals", headers=_auth_header(alice_token))
        assert pending.status_code == 200 and pending.json()["meta"]["total"] == 2

        approved = client.post(
            f"/v1/workspaces/{ws_id}/approvals/{ap_a_id}/approve",
            headers=_auth_header(alice_token),
            json={"reason": "Approved for research"},
        )
        assert approved.status_code == 200
        assert approved.json()["data"]["status"] == "APPROVED"
        assert approved.json()["data"]["engine_resume"]["background"] is True
        assert approved.json()["data"]["execution"]["status"] == "RUNNING"

        # Background resume runs in TestClient against unreachable engine and honestly marks FAILED
        ex_a_after = client.get(
            f"/v1/workspaces/{ws_id}/executions/{ex_a_id}",
            headers=_auth_header(alice_token),
        )
        assert ex_a_after.status_code == 200
        assert ex_a_after.json()["data"]["status"] == "FAILED"
        assert ex_a_after.json()["data"]["error_code"] == "RESUME_FAILED"

        # Double approval returns 409 Conflict
        dup_approve = client.post(
            f"/v1/workspaces/{ws_id}/approvals/{ap_a_id}/approve",
            headers=_auth_header(alice_token),
            json={"reason": "Duplicate"},
        )
        assert dup_approve.status_code == 409

        # Cancelling a terminal (FAILED) execution returns 409 Conflict
        cancel_failed = client.post(
            f"/v1/workspaces/{ws_id}/executions/{ex_a_id}/cancel",
            headers=_auth_header(alice_token),
        )
        assert cancel_failed.status_code == 409

        # Cancel an active RUNNING execution succeeds
        cancelled = client.post(
            f"/v1/workspaces/{ws_id}/executions/{ex_c_id}/cancel",
            headers=_auth_header(alice_token),
        )
        assert cancelled.status_code == 200
        assert cancelled.json()["data"]["status"] == "CANCELLED"

        # Reject second approval cancels its execution
        rejected = client.post(
            f"/v1/workspaces/{ws_id}/approvals/{ap_b_id}/reject",
            headers=_auth_header(alice_token),
            json={"reason": "Too risky"},
        )
        assert rejected.status_code == 200
        assert rejected.json()["data"]["status"] == "REJECTED"

        # 7. UNIFIED 5-PROVIDER CATALOG & DEEPSEEK SUPPORT
        catalog = client.get(f"/v1/workspaces/{ws_id}/models/catalog", headers=_auth_header(alice_token))
        assert catalog.status_code == 200
        ids = [p["id"] for p in catalog.json()["data"]["providers"]]
        assert ids == ["ollama", "groq", "gemini", "deepseek", "openai"]

        ds_key = "sk-deepseek-secret-never-expose-777"
        ds = client.post(
            f"/v1/workspaces/{ws_id}/models/providers",
            headers=_auth_header(alice_token),
            json={
                "provider_type": "deepseek",
                "display_name": "DeepSeek Cloud",
                "alias": "ds-reason",
                "model_name": "deepseek-chat",
                "api_key": ds_key,
            },
        )
        assert ds.status_code == 201, ds.text
        assert ds_key not in ds.text

        discover_missing = client.post(
            f"/v1/workspaces/{ws_id}/models/discover",
            headers=_auth_header(alice_token),
            json={"provider": "groq"},
        )
        assert discover_missing.status_code == 200
        assert discover_missing.json()["data"]["error_code"] == "MISSING_CREDENTIALS"
