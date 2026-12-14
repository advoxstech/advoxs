"""Promessa de PDF sem geração e trava contra PDF duplicado (GVA, 2026-12-11)."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.types import Command

from agents.nodes import agent_node, tool_node
from agents.office_identity import asks_for_new_version, promises_document
from tests.factories import ai_response, ai_with_tool_call, base_state

# Frases reais da conversa em que o PDF nunca veio, e variações.
PROMISES = [
    "Recebi os dados e vou gerar o contrato em PDF com estes termos: • Contratante: Elias",
    "Tô gerando o PDF agora; ele vai aparecer em anexo aqui na conversa assim que estiver "
    "pronto. Quer incluir algo antes de eu finalizar?",
    "entendi — desculpa se o serviço pareceu ruim, vou gerar o PDF oficial agora",
    "Vc já autorizou a geração; vou criar o PDF oficial agora e, assim que estiver pronto, "
    "ele será anexado nesta conversa 😊",
    "Perfeito, estou preparando a advertência e já te envio.",
    "Segue em anexo o ofício para a seguradora.",
]

NOT_PROMISES = [
    "Quer que eu gere o contrato agora com esses termos?",
    "Recebi os dados e vou gerar o contrato com estes termos: valor R$ 2.000. Está correto?",
    "Posso gerar a multa com esses dados?",
    "Não consigo gerar em DOCX; os documentos saem em PDF.",
    "Para gerar o contrato preciso do CNPJ da ótica.",
    "Se quiser, eu gero o edital depois que você confirmar a data.",
    "O escritório gera os documentos oficialmente em PDF.",
    "Normalmente é rápido — alguns segundos até, no máximo, 1 minuto.",
    "Vou te explicar como funciona a convenção do condomínio.",
    # Respostas reais de produção (dados trocados) que não podem disparar geração:
    "Para eu gerar o PDF agora, por favor confirme o seu nome completo e endereço. "
    "Assim que confirmar, eu gero o PDF e envio.",
    "entendi, vou gerar o PDF oficial pra vc 😊  antes de gerar preciso confirmar os dados "
    "das partes: me manda o CPF/CNPJ seu e da ótica, e confirma o valor?",
    "Quer que eu: (A) gere o PDF oficial ou (B) eu já escrevo o texto do contrato aqui "
    "para você copiar e salvar em DOCX?",
    "Houve um erro técnico ao gerar o PDF. Responda “1” para receber o texto aqui ou “2” "
    "para que eu tente gerar o PDF outra vez.",
    "Vou te ajudar a fazer o contrato. Se quiser que eu redija o contrato agora, confirma "
    "pra eu começar.",
    "O comunicado foi gerado em PDF. Posso enviar o PDF nesta conversa?",
    "Vou encaminhar você ao assistente de Contratos.",
    "",
]


@pytest.mark.parametrize("text", PROMISES)
def test_detects_promise_of_document(text):
    assert promises_document(text)


@pytest.mark.parametrize("text", NOT_PROMISES)
def test_questions_negations_and_explanations_are_not_promises(text):
    assert not promises_document(text)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("corrige o CNPJ da ótica", True),
        ("troca o valor para 2500", True),
        ("faz outro contrato pra outra cliente", True),
        ("quero uma nova versão", True),
        ("está errado o nome", True),
        ("kde?", False),
        ("manda o contrato", False),
        ("manda de novo", False),
        ("sim, pode gerar", False),
    ],
)
def test_new_version_request(text, expected):
    assert asks_for_new_version([HumanMessage(content=text)]) is expected


# ---------------------------------------------------------------- geração forçada

CONTRACT_ARGS = {"tipo_contrato": "prestação de serviço"}


def _models(first: AIMessage, forced: AIMessage | Exception):
    """agent_node chama bind_tools duas vezes: a resposta normal e a forçada."""
    normal = MagicMock()
    normal.ainvoke = AsyncMock(return_value=first)
    second = MagicMock()
    if isinstance(forced, Exception):
        second.ainvoke = AsyncMock(side_effect=forced)
    else:
        second.ainvoke = AsyncMock(return_value=forced)
    model = MagicMock()
    model.bind_tools.side_effect = [normal, second]
    return model


def _specialist_state(messages):
    return base_state(current_agent_id="other-1", messages=messages)


@pytest.fixture(autouse=True)
def _no_auto_search(monkeypatch):
    monkeypatch.setenv("AGENTS_AUTO_SEARCH", "false")


async def test_promise_without_tool_forces_document_call():
    model = _models(
        ai_response("Tô gerando o PDF agora; vai aparecer em anexo."),
        ai_with_tool_call("fazer_contrato", CONTRACT_ARGS),
    )
    with patch("agents.nodes.model", model):
        result = await agent_node(_specialist_state([HumanMessage(content="sim, está correto")]))
    assert result.goto == "tool_node"
    message = result.update["messages"][0]
    assert message.tool_calls[0]["name"] == "fazer_contrato"
    assert message.content == ""
    forced_bind = model.bind_tools.call_args_list[1]
    assert forced_bind.kwargs["tool_choice"] == "required"
    assert {t.name for t in forced_bind.args[0]} == {
        "fazer_contrato",
        "fazer_multa",
        "fazer_advertencia",
        "fazer_oficio",
        "enviar_edital_convocacao",
        "enviar_aviso",
    }


async def test_no_forcing_after_document_attempt_this_turn():
    messages = [
        HumanMessage(content="kde?"),
        AIMessage(content="", tool_calls=[{"id": "d", "name": "fazer_contrato", "args": {}}]),
        ToolMessage(content="Geração não repetida", tool_call_id="d", name="fazer_contrato"),
    ]
    model = _models(ai_response("O PDF já vai aparecer em anexo aqui."), AssertionError())
    with patch("agents.nodes.model", model):
        result = await agent_node(_specialist_state(messages))
    assert result.goto != "tool_node"
    assert model.bind_tools.call_count == 1


async def test_entry_point_promise_is_not_forced():
    model = _models(ai_response("Vou gerar o contrato em PDF agora."), AssertionError())
    with patch("agents.nodes.model", model):
        result = await agent_node(base_state(messages=[HumanMessage(content="faz o contrato")]))
    assert not result.update["messages"][0].tool_calls
    assert model.bind_tools.call_count == 1


async def test_pending_human_request_never_forces_and_warns_in_prompt():
    model = _models(ai_response("Vou gerar o contrato em PDF agora."), AssertionError())
    state = _specialist_state([HumanMessage(content="sim")])
    state.update(human_request_pending=True, human_request_agent_id="other-1")
    normal = MagicMock()
    normal.ainvoke = AsyncMock(return_value=ai_response("Vou gerar o contrato em PDF agora."))
    model.bind_tools.side_effect = [normal]
    with patch("agents.nodes.model", model):
        await agent_node(state)
    assert model.bind_tools.call_count == 1
    assert "fazer_contrato" not in {t.name for t in model.bind_tools.call_args.args[0]}
    prompt = normal.ainvoke.await_args.args[0][0].content
    assert "geração de documentos fica suspensa" in prompt


async def test_forced_call_without_document_tool_keeps_original_answer():
    model = _models(
        ai_response("Vou gerar o contrato em PDF agora."),
        ai_response("Preciso do CNPJ antes."),
    )
    with patch("agents.nodes.model", model):
        result = await agent_node(_specialist_state([HumanMessage(content="sim")]))
    assert result.update["messages"][0].content.startswith("Vou gerar")


async def test_forcing_error_keeps_original_answer():
    model = _models(ai_response("Vou gerar o contrato em PDF agora."), RuntimeError("boom"))
    with patch("agents.nodes.model", model):
        result = await agent_node(_specialist_state([HumanMessage(content="sim")]))
    assert not result.update["messages"][0].tool_calls


# ---------------------------------------------------------------- trava de duplicado


def _fake_tool(name="fazer_contrato", result=None):
    fake = MagicMock()
    fake.name = name
    fake.ainvoke = AsyncMock(
        return_value=result
        or Command(
            update={"generated_documents": [{"filename": f"{name}.pdf", "link": "https://x.test"}]}
        )
    )
    return fake


def _call(name="fazer_contrato", call_id="c1", user="sim, pode gerar"):
    return base_state(
        messages=[
            HumanMessage(content=user),
            AIMessage(content="", tool_calls=[{"id": call_id, "name": name, "args": {}}]),
        ]
    )


async def test_second_request_soon_after_does_not_generate_again(monkeypatch):
    fake = _fake_tool()
    monkeypatch.setattr("agents.nodes.tools", [fake])
    await tool_node(_call(user="sim, pode gerar"))
    result = await tool_node(_call(call_id="c2", user="kde?"))
    assert fake.ainvoke.await_count == 1
    assert "já foi gerado" in result["messages"][0].content
    assert result["messages"][0].name == "fazer_contrato"


async def test_request_while_generating_is_blocked(monkeypatch, guard_redis):
    from services import document_guard

    fake = _fake_tool()
    monkeypatch.setattr("agents.nodes.tools", [fake])
    assert await document_guard.reserve("conv-test", "fazer_contrato", new_version=False) is None
    result = await tool_node(_call(user="manda o contrato"))
    assert fake.ainvoke.await_count == 0
    assert "sendo gerado" in result["messages"][0].content


async def test_failed_generation_releases_the_lock(monkeypatch):
    failing = _fake_tool(result="Falha ao gerar o documento")
    monkeypatch.setattr("agents.nodes.tools", [failing])
    await tool_node(_call())
    ok = _fake_tool()
    monkeypatch.setattr("agents.nodes.tools", [ok])
    result = await tool_node(_call(call_id="c2", user="tenta de novo"))
    assert ok.ainvoke.await_count == 1
    assert result["messages"][0].additional_kwargs["generated_filenames"]


async def test_correction_generates_new_pdf(monkeypatch):
    fake = _fake_tool()
    monkeypatch.setattr("agents.nodes.tools", [fake])
    await tool_node(_call())
    await tool_node(_call(call_id="c2", user="corrige o CNPJ da ótica"))
    assert fake.ainvoke.await_count == 2


async def test_other_document_type_is_not_blocked(monkeypatch):
    contrato, multa = _fake_tool("fazer_contrato"), _fake_tool("fazer_multa")
    monkeypatch.setattr("agents.nodes.tools", [contrato, multa])
    await tool_node(_call("fazer_contrato"))
    await tool_node(_call("fazer_multa", call_id="c2", user="agora a multa"))
    assert contrato.ainvoke.await_count == 1
    assert multa.ainvoke.await_count == 1


async def test_two_calls_of_same_type_in_one_response_generate_once(monkeypatch):
    fake = _fake_tool()
    monkeypatch.setattr("agents.nodes.tools", [fake])
    state = base_state(
        messages=[
            HumanMessage(content="sim"),
            AIMessage(
                content="",
                tool_calls=[
                    {"id": "a", "name": "fazer_contrato", "args": {}},
                    {"id": "b", "name": "fazer_contrato", "args": {}},
                ],
            ),
        ]
    )
    await tool_node(state)
    assert fake.ainvoke.await_count == 1


async def test_cooldown_zero_disables_the_lock(monkeypatch):
    monkeypatch.setenv("DOCUMENT_COOLDOWN_SECONDS", "0")
    fake = _fake_tool()
    monkeypatch.setattr("agents.nodes.tools", [fake])
    await tool_node(_call())
    await tool_node(_call(call_id="c2", user="kde?"))
    assert fake.ainvoke.await_count == 2


async def test_redis_down_still_generates(monkeypatch):
    from services import document_guard

    broken = MagicMock()
    broken.set = AsyncMock(side_effect=ConnectionError("redis fora"))
    broken.aclose = AsyncMock()
    monkeypatch.setattr(document_guard, "_client", lambda: broken)
    fake = _fake_tool()
    monkeypatch.setattr("agents.nodes.tools", [fake])
    await tool_node(_call())
    assert fake.ainvoke.await_count == 1


async def test_lock_expires_after_cooldown(monkeypatch, guard_redis):
    fake = _fake_tool()
    monkeypatch.setattr("agents.nodes.tools", [fake])
    await tool_node(_call())
    guard_redis.store.clear()  # o Redis expira a chave depois de DOCUMENT_COOLDOWN_SECONDS
    await tool_node(_call(call_id="c2", user="kde?"))
    assert fake.ainvoke.await_count == 2
