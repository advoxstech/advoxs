"""CRUD de agentes de IA próprios do tenant."""

import uuid
from datetime import UTC, datetime

from arq.connections import ArqRedis
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import TenantContext, get_current_tenant, get_tenant_session
from app.core.knowledge_tree import specialty_from_name
from app.core.queue import get_arq_pool
from app.models import (
    Agent,
    AgentKnowledgeBaseFile,
    AgentTestSession,
    AgentVersion,
    Conversation,
    KnowledgeBaseFile,
    Tenant,
    User,
)
from app.schemas.agents import (
    AgentCreate,
    AgentDraftIn,
    AgentKnowledgeBaseFileOut,
    AgentOut,
    AgentPackageOut,
    AgentPublishIn,
    AgentSpecialtyIn,
    AgentUpdate,
    AgentVersionOut,
    AgentWorkspaceOut,
    AttachKnowledgeBaseFileIn,
    DraftRevisionIn,
)
from app.schemas.conversations import ConversationOut
from app.schemas.knowledge_base import KnowledgeBaseFileOut
from app.services import agent_versions as versions
from app.services.agents_engine import load_agents_for_engine
from app.services.packages import (
    count_package_files,
    detach_agent_package,
    enqueue_copies,
    sync_agent_package,
)
from app.services.subscriptions import get_active_subscription
from app.services.team_access import require_admin
from app.services.urgency import build_default_urgency_keywords

router = APIRouter(prefix="/agents", tags=["agents"])


@router.get("/{agent_id}/workspace")
async def agent_workspace(
    agent_id: uuid.UUID,
    ctx: TenantContext = Depends(get_current_tenant),
    session: AsyncSession = Depends(get_tenant_session),
) -> AgentWorkspaceOut:
    return versions.workspace(await _get_agent(agent_id, ctx, session))


@router.patch("/{agent_id}/draft")
async def save_draft(
    agent_id: uuid.UUID,
    body: AgentDraftIn,
    ctx: TenantContext = Depends(get_current_tenant),
    session: AsyncSession = Depends(get_tenant_session),
) -> AgentWorkspaceOut:
    agent = await versions.get_agent(session, ctx.tenant_id, agent_id)
    versions.check_revision(agent, body.expected_revision)
    if not body.name.strip() or not body.instructions.strip():
        raise HTTPException(422, "Preencha o nome e as instruções.")
    agent.draft_name = body.name
    agent.draft_instructions = body.instructions
    agent.draft_revision += 1
    await session.commit()
    return versions.workspace(agent)


@router.post("/{agent_id}/publish")
async def publish_version(
    agent_id: uuid.UUID,
    body: AgentPublishIn,
    ctx: TenantContext = Depends(get_current_tenant),
    session: AsyncSession = Depends(get_tenant_session),
) -> AgentWorkspaceOut:
    agent = await versions.get_agent(session, ctx.tenant_id, agent_id)
    versions.check_revision(agent, body.expected_revision)
    draft = versions.workspace(agent)
    if not draft.has_unpublished_changes:
        raise HTTPException(409, "Não há alterações para publicar.")
    agent.name = draft.name
    agent.instructions = draft.instructions
    agent.published_version += 1
    agent.draft_revision += 1
    agent.updated_at = datetime.now(UTC)
    session.add(
        AgentVersion(
            tenant_id=ctx.tenant_id,
            agent_id=agent.id,
            number=agent.published_version,
            name=agent.name,
            instructions=agent.instructions,
            author_id=ctx.user_id,
            description=body.description,
            restored_from_version=agent.restored_from_version,
        )
    )
    agent.restored_from_version = None
    await session.commit()
    return versions.workspace(agent)


@router.get("/{agent_id}/versions")
async def list_versions(
    agent_id: uuid.UUID,
    before: int | None = Query(default=None, ge=1),
    limit: int = Query(default=20, ge=1, le=50),
    ctx: TenantContext = Depends(get_current_tenant),
    session: AsyncSession = Depends(get_tenant_session),
) -> list[AgentVersionOut]:
    await _get_agent(agent_id, ctx, session)
    query = (
        select(AgentVersion, User.name)
        .outerjoin(User, User.id == AgentVersion.author_id)
        .where(AgentVersion.agent_id == agent_id, AgentVersion.tenant_id == ctx.tenant_id)
    )
    if before is not None:
        query = query.where(AgentVersion.number < before)
    rows = await session.execute(query.order_by(AgentVersion.number.desc()).limit(limit))
    return [
        AgentVersionOut.model_validate(version).model_copy(update={"author_name": name})
        for version, name in rows.all()
    ]


@router.post("/{agent_id}/versions/{number}/restore")
async def restore_version(
    agent_id: uuid.UUID,
    number: int,
    body: DraftRevisionIn,
    ctx: TenantContext = Depends(get_current_tenant),
    session: AsyncSession = Depends(get_tenant_session),
) -> AgentWorkspaceOut:
    agent = await versions.get_agent(session, ctx.tenant_id, agent_id)
    versions.check_revision(agent, body.expected_revision)
    version = await session.scalar(
        select(AgentVersion).where(
            AgentVersion.agent_id == agent_id,
            AgentVersion.tenant_id == ctx.tenant_id,
            AgentVersion.number == number,
        )
    )
    if version is None:
        raise HTTPException(404, "Versão não encontrada")
    agent.draft_name = version.name
    agent.draft_instructions = version.instructions
    agent.restored_from_version = number
    agent.draft_revision += 1
    await session.commit()
    return versions.workspace(agent)


@router.post("/{agent_id}/tests", status_code=status.HTTP_201_CREATED)
async def create_draft_test(
    agent_id: uuid.UUID,
    body: DraftRevisionIn,
    ctx: TenantContext = Depends(get_current_tenant),
    session: AsyncSession = Depends(get_tenant_session),
) -> ConversationOut:
    agent = await versions.get_agent(session, ctx.tenant_id, agent_id)
    versions.check_revision(agent, body.expected_revision)
    draft = versions.workspace(agent)
    agents = await load_agents_for_engine(session, ctx.tenant_id)
    for config in agents:
        if config["id"] == str(agent_id):
            config.update(name=draft.name, instructions=draft.instructions)
    conversation = Conversation(
        id=uuid.uuid4(),
        tenant_id=ctx.tenant_id,
        contact_phone_number=f"rascunho-{uuid.uuid4().hex}",
        is_test=True,
        human_only=False,
        current_agent_id=agent_id,
    )
    session.add(conversation)
    await session.flush()
    session.add(
        AgentTestSession(
            conversation_id=conversation.id,
            tenant_id=ctx.tenant_id,
            agent_id=agent_id,
            draft_revision=agent.draft_revision,
            agents_snapshot=agents,
        )
    )
    await session.commit()
    await session.refresh(conversation)
    return ConversationOut.model_validate(conversation)


@router.get("")
async def list_agents(
    ctx: TenantContext = Depends(get_current_tenant),
    session: AsyncSession = Depends(get_tenant_session),
) -> list[AgentOut]:
    result = await session.execute(
        select(Agent).where(Agent.tenant_id == ctx.tenant_id).order_by(Agent.created_at)
    )
    return [AgentOut.model_validate(a) for a in result.scalars().all()]


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_agent(
    body: AgentCreate,
    ctx: TenantContext = Depends(get_current_tenant),
    session: AsyncSession = Depends(get_tenant_session),
) -> AgentOut:
    subscription, plan = await get_active_subscription(session, ctx.tenant_id)
    if subscription.status != "active":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Sua assinatura não está ativa — regularize o pagamento para continuar",
        )

    total = await session.scalar(
        select(func.count()).select_from(Agent).where(Agent.tenant_id == ctx.tenant_id)
    )
    if plan.max_agents is not None and total >= plan.max_agents:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Seu plano atual ({plan.name}) permite até {plan.max_agents} agentes — "
                "faça upgrade para criar mais"
            ),
        )

    agent = Agent(
        id=uuid.uuid4(),
        tenant_id=ctx.tenant_id,
        is_entry_point=False,
        specialty=specialty_from_name(body.name),
        **body.model_dump(),
    )
    session.add(agent)
    await session.flush()
    for keyword in build_default_urgency_keywords(ctx.tenant_id, agent.id):
        session.add(keyword)
    # The insert trigger creates v1 for every provisioning path.
    await session.execute(
        update(AgentVersion)
        .where(
            AgentVersion.agent_id == agent.id,
            AgentVersion.tenant_id == ctx.tenant_id,
            AgentVersion.number == 1,
        )
        .values(author_id=ctx.user_id)
    )
    await session.commit()
    await session.refresh(agent)
    return AgentOut.model_validate(agent)


async def _get_agent(agent_id: uuid.UUID, ctx: TenantContext, session: AsyncSession) -> Agent:
    agent = await session.scalar(
        select(Agent).where(Agent.id == agent_id, Agent.tenant_id == ctx.tenant_id)
    )
    if agent is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agente não encontrado")
    return agent


@router.patch("/{agent_id}")
async def update_agent(
    agent_id: uuid.UUID,
    body: AgentUpdate,
    ctx: TenantContext = Depends(get_current_tenant),
    session: AsyncSession = Depends(get_tenant_session),
) -> AgentOut:
    await _get_agent(agent_id, ctx, session)
    raise HTTPException(
        409, "Atualize a página: salve um rascunho e publique a versão para alterar o atendimento."
    )


@router.put("/{agent_id}/specialty", dependencies=[Depends(require_admin)])
async def set_agent_specialty(
    agent_id: uuid.UUID,
    body: AgentSpecialtyIn,
    ctx: TenantContext = Depends(get_current_tenant),
    session: AsyncSession = Depends(get_tenant_session),
    arq: ArqRedis = Depends(get_arq_pool),
) -> AgentPackageOut:
    """Define a especialidade do agente e traz o pacote de documentos dela.

    Trocar de especialidade tira do agente as cópias do pacote anterior (as que
    não estiverem em outro agente são excluídas) antes de trazer o novo.
    """
    await session.execute(select(Tenant.id).where(Tenant.id == ctx.tenant_id).with_for_update())
    agent = await _get_agent(agent_id, ctx, session)
    to_copy: list[uuid.UUID] = []
    if agent.specialty != body.specialty:
        await detach_agent_package(session, agent)
        agent.specialty = body.specialty
        to_copy = await sync_agent_package(session, agent)
        await session.commit()
        await session.refresh(agent)
        await enqueue_copies(arq, ctx.tenant_id, to_copy)
    return AgentPackageOut(
        agent=AgentOut.model_validate(agent),
        copying=len(to_copy),
        documents=await count_package_files(session, agent),
    )


@router.post("/{agent_id}/package/restore", dependencies=[Depends(require_admin)])
async def restore_agent_package(
    agent_id: uuid.UUID,
    ctx: TenantContext = Depends(get_current_tenant),
    session: AsyncSession = Depends(get_tenant_session),
    arq: ArqRedis = Depends(get_arq_pool),
) -> AgentPackageOut:
    """Traz de volta os documentos do pacote que foram excluídos e atualiza os
    que mudaram na base da Advoxs. Não mexe nos documentos do próprio escritório."""
    await session.execute(select(Tenant.id).where(Tenant.id == ctx.tenant_id).with_for_update())
    agent = await _get_agent(agent_id, ctx, session)
    if not agent.specialty:
        raise HTTPException(409, "Escolha a especialidade do agente antes de restaurar o pacote.")
    to_copy = await sync_agent_package(session, agent)
    await session.commit()
    await session.refresh(agent)
    await enqueue_copies(arq, ctx.tenant_id, to_copy)
    return AgentPackageOut(
        agent=AgentOut.model_validate(agent),
        copying=len(to_copy),
        documents=await count_package_files(session, agent),
    )


@router.delete("/{agent_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_agent(
    agent_id: uuid.UUID,
    ctx: TenantContext = Depends(get_current_tenant),
    session: AsyncSession = Depends(get_tenant_session),
) -> None:
    agent = await _get_agent(agent_id, ctx, session)

    if agent.is_entry_point:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Não é possível apagar o agente ponto de entrada",
        )

    total = await session.scalar(
        select(func.count()).select_from(Agent).where(Agent.tenant_id == ctx.tenant_id)
    )
    if total <= 1:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="O tenant precisa ter ao menos 1 agente — crie outro antes de apagar este",
        )

    await detach_agent_package(session, agent)
    await session.delete(agent)
    await session.commit()


@router.post("/{agent_id}/knowledge-base-files", status_code=status.HTTP_201_CREATED)
async def attach_knowledge_base_file(
    agent_id: uuid.UUID,
    body: AttachKnowledgeBaseFileIn,
    ctx: TenantContext = Depends(get_current_tenant),
    session: AsyncSession = Depends(get_tenant_session),
) -> AgentKnowledgeBaseFileOut:
    await _get_agent(agent_id, ctx, session)
    await session.execute(select(Tenant.id).where(Tenant.id == ctx.tenant_id).with_for_update())

    file = await session.scalar(
        select(KnowledgeBaseFile).where(
            KnowledgeBaseFile.id == body.knowledge_base_file_id,
            KnowledgeBaseFile.tenant_id == ctx.tenant_id,
            KnowledgeBaseFile.superseded_at.is_(None),
            KnowledgeBaseFile.replaces_file_id.is_(None),
            KnowledgeBaseFile.deletion_requested_at.is_(None),
        )
    )
    if file is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Arquivo não encontrado")

    link = AgentKnowledgeBaseFile(agent_id=agent_id, knowledge_base_file_id=file.id)
    session.add(link)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Este arquivo já está anexado a este agente",
        )
    return AgentKnowledgeBaseFileOut.model_validate(link)


@router.delete("/{agent_id}/knowledge-base-files/{file_id}", status_code=status.HTTP_204_NO_CONTENT)
async def detach_knowledge_base_file(
    agent_id: uuid.UUID,
    file_id: uuid.UUID,
    ctx: TenantContext = Depends(get_current_tenant),
    session: AsyncSession = Depends(get_tenant_session),
) -> None:
    await _get_agent(agent_id, ctx, session)
    await session.execute(select(Tenant.id).where(Tenant.id == ctx.tenant_id).with_for_update())

    link = await session.get(AgentKnowledgeBaseFile, (agent_id, file_id))
    if link is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Vínculo não encontrado")

    total_links = await session.scalar(
        select(func.count())
        .select_from(AgentKnowledgeBaseFile)
        .where(AgentKnowledgeBaseFile.knowledge_base_file_id == file_id)
    )
    if total_links <= 1:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Não é possível desanexar o último agente deste arquivo — "
                "exclua o arquivo se não for mais usar"
            ),
        )

    await session.delete(link)
    await session.commit()


@router.get("/{agent_id}/knowledge-base-files")
async def list_agent_knowledge_base_files(
    agent_id: uuid.UUID,
    ctx: TenantContext = Depends(get_current_tenant),
    session: AsyncSession = Depends(get_tenant_session),
) -> list[KnowledgeBaseFileOut]:
    await _get_agent(agent_id, ctx, session)

    result = await session.execute(
        select(KnowledgeBaseFile)
        .join(
            AgentKnowledgeBaseFile,
            AgentKnowledgeBaseFile.knowledge_base_file_id == KnowledgeBaseFile.id,
        )
        .where(
            AgentKnowledgeBaseFile.agent_id == agent_id,
            KnowledgeBaseFile.deletion_requested_at.is_(None),
        )
        .order_by(KnowledgeBaseFile.uploaded_at.desc())
    )
    # Mesma montagem de GET /knowledge-base/files: no banco, partial_pages é NULL
    # quando não houve leitura parcial, e model_validate direto recusava esse valor
    # (500 para qualquer agente com arquivo assim).
    return [
        KnowledgeBaseFileOut(
            id=f.id,
            filename=f.filename,
            size_bytes=f.size_bytes,
            mime_type=f.mime_type,
            status=f.status,
            error_message=f.error_message,
            category=getattr(f, "category", None),
            uploaded_at=f.uploaded_at,
            agent_ids=[agent_id],
            drive_file_id=getattr(f, "drive_file_id", None),
            imported_at=getattr(f, "imported_at", None),
            replaces_file_id=getattr(f, "replaces_file_id", None),
            deletion_requested_at=getattr(f, "deletion_requested_at", None),
            pages_total=getattr(f, "pages_total", None),
            partial_pages=getattr(f, "partial_pages", None) or [],
            from_package=getattr(f, "public_document_id", None) is not None,
        )
        for f in result.scalars().all()
    ]
