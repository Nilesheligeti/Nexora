"""Workspace-isolated, soft-delete-aware async repositories for AgentForge."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime
from typing import Any, Generic, TypeVar

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    Agent,
    AgentConfiguration,
    AgentVersion,
    ApprovalRequest,
    Conversation,
    Execution,
    ExecutionEvent,
    ExecutionLog,
    KnowledgeDocument,
    LLMConfiguration,
    LLMProvider,
    Message,
    Tool,
    Workflow,
    WorkflowEdge,
    WorkflowNode,
    Workspace,
)
from app.schemas import (
    AgentConfigInput,
    AgentCreate,
    ApprovalRequestCreate,
    ConversationCreate,
    ExecutionCreate,
    KnowledgeDocumentCreate,
    LLMConfigurationCreate,
    LLMProviderCreate,
    MessageCreate,
    PageParams,
    PageResult,
    ToolCreate,
    WorkflowCreate,
    WorkflowEdgeCreate,
    WorkflowNodeCreate,
    WorkspaceCreate,
)

ModelT = TypeVar("ModelT")


class ConflictError(RuntimeError):
    """Raised when an optimistic state transition conflicts with existing state."""


class NotFoundError(LookupError):
    """Raised when a workspace-scoped record does not exist or is soft-deleted."""


def _canonical_checksum(payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class WorkspaceScopedRepository(Generic[ModelT]):
    """Base CRUD helper enforcing mandatory `workspace_id` isolation & soft-delete filtering."""

    def __init__(self, session: AsyncSession, model: type[ModelT]) -> None:
        self.session = session
        self.model = model

    def _base_stmt(self, workspace_id: uuid.UUID, *, include_deleted: bool = False):
        stmt = select(self.model).where(self.model.workspace_id == workspace_id)  # type: ignore[attr-defined]
        if not include_deleted and hasattr(self.model, "deleted_at"):
            stmt = stmt.where(self.model.deleted_at.is_(None))  # type: ignore[attr-defined]
        return stmt

    async def get_by_id(
        self,
        workspace_id: uuid.UUID,
        record_id: uuid.UUID,
        *,
        include_deleted: bool = False,
    ) -> ModelT | None:
        stmt = self._base_stmt(workspace_id, include_deleted=include_deleted).where(
            self.model.id == record_id  # type: ignore[attr-defined]
        )
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def list_page(
        self,
        workspace_id: uuid.UUID,
        page: PageParams | None = None,
        *,
        include_deleted: bool = False,
        order_by=None,
    ) -> PageResult[ModelT]:
        params = page or PageParams()
        base = self._base_stmt(workspace_id, include_deleted=include_deleted)
        total = int((await self.session.execute(select(func.count()).select_from(base.subquery()))).scalar_one())
        stmt = base
        if order_by is not None:
            stmt = stmt.order_by(order_by)
        elif hasattr(self.model, "created_at"):
            stmt = stmt.order_by(self.model.created_at.desc())  # type: ignore[attr-defined]
        stmt = stmt.limit(params.limit).offset(params.offset)
        items = list((await self.session.execute(stmt)).scalars().all())
        return PageResult(items=items, total=total, limit=params.limit, offset=params.offset)

    async def soft_delete(self, workspace_id: uuid.UUID, record_id: uuid.UUID) -> bool:
        if not hasattr(self.model, "deleted_at"):
            raise TypeError(f"{self.model.__name__} does not support soft deletion.")
        record = await self.get_by_id(workspace_id, record_id)
        if record is None:
            return False
        record.deleted_at = datetime.now(UTC)  # type: ignore[attr-defined]
        await self.session.flush()
        return True


class WorkspaceRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(self, payload: WorkspaceCreate) -> Workspace:
        ws = Workspace(**payload.model_dump())
        self.session.add(ws)
        await self.session.flush()
        return ws

    async def get_by_id(self, workspace_id: uuid.UUID, *, include_deleted: bool = False) -> Workspace | None:
        stmt = select(Workspace).where(Workspace.id == workspace_id)
        if not include_deleted:
            stmt = stmt.where(Workspace.deleted_at.is_(None))
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def list_page(self, page: PageParams | None = None, *, include_deleted: bool = False) -> PageResult[Workspace]:
        params = page or PageParams()
        base = select(Workspace)
        if not include_deleted:
            base = base.where(Workspace.deleted_at.is_(None))
        total = int((await self.session.execute(select(func.count()).select_from(base.subquery()))).scalar_one())
        items = list(
            (await self.session.execute(base.order_by(Workspace.created_at.desc()).limit(params.limit).offset(params.offset)))
            .scalars()
            .all()
        )
        return PageResult(items=items, total=total, limit=params.limit, offset=params.offset)

    async def soft_delete(self, workspace_id: uuid.UUID) -> bool:
        ws = await self.get_by_id(workspace_id)
        if ws is None:
            return False
        ws.deleted_at = datetime.now(UTC)
        await self.session.flush()
        return True


class AgentRepository(WorkspaceScopedRepository[Agent]):
    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session, Agent)

    async def create_with_initial_version(
        self, workspace_id: uuid.UUID, payload: AgentCreate
    ) -> tuple[Agent, AgentConfiguration, AgentVersion]:
        agent = Agent(
            workspace_id=workspace_id,
            slug=payload.slug,
            name=payload.name,
            description=payload.description,
            agent_type=payload.agent_type,
            status=payload.status,
            created_by=payload.created_by,
        )
        self.session.add(agent)
        await self.session.flush()

        cfg_data = payload.configuration.model_dump()
        config = AgentConfiguration(workspace_id=workspace_id, agent_id=agent.id, **cfg_data)
        self.session.add(config)
        await self.session.flush()

        version = await self.publish_version(
            workspace_id,
            agent.id,
            payload.configuration,
            change_note="Initial version",
            created_by=payload.created_by,
        )
        return agent, config, version

    async def publish_version(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        config_payload: AgentConfigInput,
        *,
        change_note: str = "",
        created_by: str | None = None,
    ) -> AgentVersion:
        agent = await self.get_by_id(workspace_id, agent_id)
        if agent is None:
            raise NotFoundError(f"Agent {agent_id} not found in workspace {workspace_id}.")

        latest_stmt = select(func.max(AgentVersion.version_number)).where(
            AgentVersion.workspace_id == workspace_id,
            AgentVersion.agent_id == agent_id,
        )
        latest = (await self.session.execute(latest_stmt)).scalar_one() or 0
        snapshot = config_payload.model_dump(mode="json")
        version = AgentVersion(
            workspace_id=workspace_id,
            agent_id=agent_id,
            version_number=latest + 1,
            snapshot=snapshot,
            checksum=_canonical_checksum(snapshot),
            change_note=change_note,
            created_by=created_by,
        )
        self.session.add(version)
        await self.session.flush()

        agent.active_version_id = version.id
        cfg = (
            await self.session.execute(
                select(AgentConfiguration).where(
                    AgentConfiguration.workspace_id == workspace_id,
                    AgentConfiguration.agent_id == agent_id,
                )
            )
        ).scalar_one_or_none()
        if cfg is not None:
            for field_name, value in config_payload.model_dump().items():
                setattr(cfg, field_name, value)
        await self.session.flush()
        return version


class WorkflowRepository(WorkspaceScopedRepository[Workflow]):
    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session, Workflow)

    async def create(self, workspace_id: uuid.UUID, payload: WorkflowCreate) -> Workflow:
        workflow = Workflow(workspace_id=workspace_id, **payload.model_dump())
        self.session.add(workflow)
        await self.session.flush()
        return workflow

    async def add_node(
        self, workspace_id: uuid.UUID, workflow_id: uuid.UUID, payload: WorkflowNodeCreate
    ) -> WorkflowNode:
        workflow = await self.get_by_id(workspace_id, workflow_id)
        if workflow is None:
            raise NotFoundError(f"Workflow {workflow_id} not found in workspace {workspace_id}.")
        node = WorkflowNode(workspace_id=workspace_id, workflow_id=workflow_id, **payload.model_dump())
        self.session.add(node)
        await self.session.flush()
        return node

    async def add_edge(
        self, workspace_id: uuid.UUID, workflow_id: uuid.UUID, payload: WorkflowEdgeCreate
    ) -> WorkflowEdge:
        workflow = await self.get_by_id(workspace_id, workflow_id)
        if workflow is None:
            raise NotFoundError(f"Workflow {workflow_id} not found in workspace {workspace_id}.")
        edge = WorkflowEdge(workspace_id=workspace_id, workflow_id=workflow_id, **payload.model_dump())
        self.session.add(edge)
        await self.session.flush()
        return edge


class ExecutionRepository(WorkspaceScopedRepository[Execution]):
    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session, Execution)

    async def create(self, workspace_id: uuid.UUID, payload: ExecutionCreate) -> Execution:
        execution = Execution(workspace_id=workspace_id, **payload.model_dump())
        self.session.add(execution)
        await self.session.flush()
        return execution

    async def update_state(
        self,
        workspace_id: uuid.UUID,
        execution_id: uuid.UUID,
        *,
        status: str,
        state_snapshot: dict[str, Any] | None = None,
        checkpoint_ref: str | None = None,
        output_text: str | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> Execution:
        execution = await self.get_by_id(workspace_id, execution_id)
        if execution is None:
            raise NotFoundError(f"Execution {execution_id} not found in workspace {workspace_id}.")
        execution.status = status
        if state_snapshot is not None:
            execution.state_snapshot = state_snapshot
        if checkpoint_ref is not None:
            execution.checkpoint_ref = checkpoint_ref
        if output_text is not None:
            execution.output_text = output_text
        if error_code is not None:
            execution.error_code = error_code
        if error_message is not None:
            execution.error_message = error_message
        now = datetime.now(UTC)
        if status == "RUNNING" and execution.started_at is None:
            execution.started_at = now
        if status in {"COMPLETED", "FAILED", "CANCELLED"}:
            execution.completed_at = now
        await self.session.flush()
        return execution

    async def append_event(
        self,
        workspace_id: uuid.UUID,
        execution_id: uuid.UUID,
        *,
        event_type: str,
        payload: dict[str, Any] | None = None,
        node_key: str | None = None,
    ) -> ExecutionEvent:
        latest_stmt = select(func.max(ExecutionEvent.sequence_no)).where(
            ExecutionEvent.workspace_id == workspace_id,
            ExecutionEvent.execution_id == execution_id,
        )
        latest = (await self.session.execute(latest_stmt)).scalar_one() or 0
        event = ExecutionEvent(
            workspace_id=workspace_id,
            execution_id=execution_id,
            sequence_no=latest + 1,
            event_type=event_type,
            node_key=node_key,
            payload=payload or {},
        )
        self.session.add(event)
        await self.session.flush()
        return event

    async def append_log(
        self,
        workspace_id: uuid.UUID,
        execution_id: uuid.UUID,
        *,
        message: str,
        level: str = "INFO",
        logger_name: str = "agentforge.runtime",
        node_key: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> ExecutionLog:
        log = ExecutionLog(
            workspace_id=workspace_id,
            execution_id=execution_id,
            node_key=node_key,
            level=level,
            logger_name=logger_name,
            message=message,
            context=context or {},
        )
        self.session.add(log)
        await self.session.flush()
        return log

    async def list_events(
        self,
        workspace_id: uuid.UUID,
        execution_id: uuid.UUID,
        *,
        after_sequence: int = 0,
        limit: int = 100,
    ) -> list[ExecutionEvent]:
        stmt = (
            select(ExecutionEvent)
            .where(
                ExecutionEvent.workspace_id == workspace_id,
                ExecutionEvent.execution_id == execution_id,
                ExecutionEvent.sequence_no > after_sequence,
            )
            .order_by(ExecutionEvent.sequence_no.asc())
            .limit(max(1, min(limit, 500)))
        )
        return list((await self.session.execute(stmt)).scalars().all())


class ApprovalRepository(WorkspaceScopedRepository[ApprovalRequest]):
    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session, ApprovalRequest)

    async def create(self, workspace_id: uuid.UUID, payload: ApprovalRequestCreate) -> ApprovalRequest:
        request = ApprovalRequest(workspace_id=workspace_id, **payload.model_dump())
        self.session.add(request)
        await self.session.flush()
        return request

    async def decide_once(
        self,
        workspace_id: uuid.UUID,
        approval_id: uuid.UUID,
        *,
        action: str,
        decided_by: str,
        reason: str = "",
        edited_payload: dict[str, Any] | None = None,
    ) -> ApprovalRequest:
        status_map = {"approve": "APPROVED", "reject": "REJECTED", "edit": "EDITED"}
        new_status = status_map.get(action.lower())
        if new_status is None:
            raise ValueError("action must be 'approve', 'reject', or 'edit'.")

        stmt = (
            update(ApprovalRequest)
            .where(
                ApprovalRequest.id == approval_id,
                ApprovalRequest.workspace_id == workspace_id,
                ApprovalRequest.status == "PENDING",
            )
            .values(
                status=new_status,
                decided_by=decided_by,
                decision_reason=reason,
                edited_payload=edited_payload,
                decided_at=datetime.now(UTC),
                updated_at=datetime.now(UTC),
            )
            .returning(ApprovalRequest)
        )
        updated = (await self.session.execute(stmt)).scalar_one_or_none()
        if updated is None:
            existing = await self.get_by_id(workspace_id, approval_id)
            if existing is None:
                raise NotFoundError(f"Approval request {approval_id} not found.")
            raise ConflictError(f"Approval request {approval_id} is already {existing.status}.")
        return updated


class ConversationRepository(WorkspaceScopedRepository[Conversation]):
    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session, Conversation)

    async def create(self, workspace_id: uuid.UUID, payload: ConversationCreate) -> Conversation:
        conv = Conversation(workspace_id=workspace_id, **payload.model_dump())
        self.session.add(conv)
        await self.session.flush()
        return conv

    async def add_message(self, workspace_id: uuid.UUID, payload: MessageCreate) -> Message:
        conv = await self.get_by_id(workspace_id, payload.conversation_id)
        if conv is None:
            raise NotFoundError(f"Conversation {payload.conversation_id} not found in workspace {workspace_id}.")
        msg = Message(workspace_id=workspace_id, **payload.model_dump())
        self.session.add(msg)
        conv.updated_at = datetime.now(UTC)
        await self.session.flush()
        return msg


class LLMRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create_provider(self, workspace_id: uuid.UUID, payload: LLMProviderCreate) -> LLMProvider:
        provider = LLMProvider(workspace_id=workspace_id, **payload.model_dump())
        self.session.add(provider)
        await self.session.flush()
        return provider

    async def create_configuration(
        self, workspace_id: uuid.UUID, payload: LLMConfigurationCreate
    ) -> LLMConfiguration:
        cfg = LLMConfiguration(workspace_id=workspace_id, **payload.model_dump())
        self.session.add(cfg)
        await self.session.flush()
        return cfg


class ToolRepository(WorkspaceScopedRepository[Tool]):
    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session, Tool)

    async def create(self, workspace_id: uuid.UUID, payload: ToolCreate) -> Tool:
        tool = Tool(workspace_id=workspace_id, **payload.model_dump())
        self.session.add(tool)
        await self.session.flush()
        return tool


class KnowledgeDocumentRepository(WorkspaceScopedRepository[KnowledgeDocument]):
    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session, KnowledgeDocument)

    async def create(self, workspace_id: uuid.UUID, payload: KnowledgeDocumentCreate) -> KnowledgeDocument:
        doc = KnowledgeDocument(workspace_id=workspace_id, **payload.model_dump())
        self.session.add(doc)
        await self.session.flush()
        return doc
