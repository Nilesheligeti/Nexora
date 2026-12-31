"""Security (SSRF, magic bytes, tool timeouts) and concurrency tests for the AI Engine."""

from __future__ import annotations

import asyncio

import pytest
from agentforge_common.url_safety import validate_outbound_url

from app.engine.graph import ExecutionEngine
from app.engine.registry import build_default_registry
from app.mcp import MCPClientManager, MCPServerConfig, ToolDefinition, ToolRegistry
from app.retrieval.extractor import UnsupportedDocumentError, extract_document


def test_url_safety_blocks_ssrf_and_metadata_targets() -> None:
    assert validate_outbound_url("https://api.openai.com/v1") == "https://api.openai.com/v1"
    assert validate_outbound_url("http://127.0.0.1:11434", allow_loopback=True) == "http://127.0.0.1:11434"

    for bad in (
        "file:///etc/passwd",
        "ftp://example.com/file",
        "http://169.254.169.254/latest/meta-data/",
        "http://metadata.google.internal/computeMetadata/v1/",
        "http://0.0.0.0:8000/",
    ):
        with pytest.raises(ValueError):
            validate_outbound_url(bad, allow_loopback=True)

    with pytest.raises(ValueError):
        validate_outbound_url("http://127.0.0.1:8080/v1", allow_loopback=False)


def test_mcp_client_blocks_metadata_ssrf() -> None:
    mgr = MCPClientManager(ToolRegistry())
    with pytest.raises(ValueError):
        mgr.register_server(
            MCPServerConfig(
                server_id="ssrf",
                name="SSRF",
                transport="streamable_http",
                endpoint_or_command="http://169.254.169.254/mcp",
            )
        )


def test_document_extractor_rejects_spoofed_pdf_and_docx_magic_bytes() -> None:
    with pytest.raises(UnsupportedDocumentError, match="PDF signature"):
        extract_document("spoofed.pdf", b"not actually a pdf file")

    with pytest.raises(UnsupportedDocumentError, match="DOCX signature"):
        extract_document("spoofed.docx", b"not actually a zip archive")

    # Path traversal name is stripped to basename
    extracted = extract_document("../../notes/../../policy.txt", b"Safe content.")
    assert extracted.file_name == "policy.txt"


@pytest.mark.asyncio
async def test_tool_timeout_and_permission_enforcement() -> None:
    reg = ToolRegistry()

    async def _slow_tool(args, ctx):
        await asyncio.sleep(0.5)
        return {"ok": True}

    reg.register(
        ToolDefinition(
            name="slow_tool",
            description="Sleeps past timeout.",
            input_schema={},
            source="builtin",
            risk_level="low",
            requires_approval=False,
            timeout_seconds=0.05,
        ),
        _slow_tool,
    )

    timed_out = await reg.execute("slow_tool", {})
    assert timed_out.ok is False and timed_out.error_code == "TOOL_TIMEOUT"

    denied = await reg.execute("slow_tool", {}, allowed_tools=["calculator"])
    assert denied.ok is False and denied.error_code == "PERMISSION_DENIED"


@pytest.mark.asyncio
async def test_concurrent_multi_agent_executions_have_no_state_bleed() -> None:
    engine = ExecutionEngine(registry=build_default_registry(llm_gateway=None), enable_hitl_interrupt=False)

    queries = [
        (f"conc-{i}", f"Calculate {i + 1} * 10", str((i + 1) * 10))
        for i in range(10)
    ]
    results = await asyncio.gather(
        *(
            engine.invoke(
                run_id=rid,
                query=q,
                workspace_id=f"ws-{idx}",
                user_id=f"user-{idx}",
                shared_context={"skip_llm": True},
            )
            for idx, (rid, q, _) in enumerate(queries)
        )
    )
    for (_, _, expected), res in zip(queries, results):
        assert res["status"] == "COMPLETED"
        assert expected in res["final_response"]
