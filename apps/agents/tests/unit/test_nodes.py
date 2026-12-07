from unittest.mock import AsyncMock, patch

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.graph import END

import agents.tools as tools_module
from tests.factories import ai_response, ai_with_tool_call, base_state, mock_model


@pytest.fixture(autouse=True)
def _sem_busca_automatica(monkeypatch):
    """Estes testes cobrem o comportamento com AGENTS_AUTO_SEARCH=false (busca forçada
    só na chegada do especialista); a busca automática tem testes em test_auto_search.py."""
    monkeypatch.setenv("AGENTS_AUTO_SEARCH", "false")


# ──────────────────────────────────────────────
# agent_node — ponto de entrada (current_agent_id=None)
# ──────────────────────────────────────────────


@pytest.mark.asyncio
async def test_entry_point_sem_tool_calls_vai_para_end():
    from agents.nodes import agent_node

    with patch("agents.nodes.model", mock_model(ai_response("Olá, como posso ajudar?"))):
        result = await agent_node(base_state())

    assert result.goto == END
    assert result.update["current_agent_id"] == "entry-1"


@pytest.mark.asyncio
async def test_entry_point_com_tool_call_vai_para_tool_node():
    from agents.nodes import agent_node

    fake = ai_with_tool_call("transfer_to_agent", {"agent_id": "other-1"})

    with patch("agents.nodes.model", mock_model(fake)):
        result = await agent_node(base_state())

    assert result.goto == "tool_node"


@pytest.mark.asyncio
async def test_current_agent_id_invalido_cai_no_ponto_de_entrada():
    """Um current_agent_id que não existe mais na lista (agente apagado,
    checkpoint de antes do deploy) cai no fallback do ponto de entrada."""
    from agents.nodes import agent_node

    with patch("agents.nodes.model", mock_model(ai_response("oi"))):
        result = await agent_node(base_state(current_agent_id="agente-apagado"))

    assert result.update["current_agent_id"] == "entry-1"


@pytest.mark.asyncio
async def test_sem_agentes_no_estado_retorna_erro_generico():
    from agents.nodes import agent_node

    result = await agent_node(base_state(agents=[]))

    assert result.goto == END
    assert result.update["messages"][0].content != ""


@pytest.mark.asyncio
async def test_transfer_so_anuncia_depois_de_confirmada():
    from agents.nodes import agent_node

    fake = ai_with_tool_call("transfer_to_agent", {"agent_id": "other-1"}, content="")

    with patch("agents.nodes.model", mock_model(fake)):
        result = await agent_node(base_state())

    ai_msg = result.update["messages"][0]
    assert ai_msg.content == ""
    from agents.nodes import tool_node

    update = await tool_node(base_state(current_agent_id="entry-1", messages=[ai_msg]))
    assert "Condominial" in update["messages"][-1].content


@pytest.mark.asyncio
async def test_transfer_adia_anuncio_do_modelo_ate_confirmacao():
    from agents.nodes import agent_node

    fake = ai_with_tool_call(
        "transfer_to_agent", {"agent_id": "other-1"}, content="Um momento, vou transferir você."
    )

    with patch("agents.nodes.model", mock_model(fake)):
        result = await agent_node(base_state())

    ai_msg = result.update["messages"][0]
    assert ai_msg.content == ""


@pytest.mark.asyncio
async def test_transfer_tool_call_mantem_tool_calls_na_mensagem():
    from agents.nodes import agent_node

    fake = ai_with_tool_call("transfer_to_agent", {"agent_id": "other-1"})

    with patch("agents.nodes.model", mock_model(fake)):
        result = await agent_node(base_state())

    ai_msg = result.update["messages"][0]
    assert ai_msg.tool_calls, "tool_calls não foram preservados na mensagem"
    assert ai_msg.tool_calls[0]["name"] == "transfer_to_agent"


# ──────────────────────────────────────────────
# agent_node — roster de outros agentes no prompt (transferência dinâmica)
# ──────────────────────────────────────────────


@pytest.mark.asyncio
async def test_prompt_inclui_roster_de_outros_agentes_para_transferencia(monkeypatch) -> None:
    from agents.nodes import agent_node

    model = mock_model(ai_response("oi"))
    monkeypatch.setattr("agents.nodes.model", model)

    await agent_node(base_state())

    prompt_arg = model.bind_tools.return_value.ainvoke.call_args.args[0][0]
    assert "other-1" in prompt_arg.content
    assert "Condominial" in prompt_arg.content


@pytest.mark.asyncio
async def test_prompt_nao_inclui_o_proprio_agente_no_roster(monkeypatch) -> None:
    from agents.nodes import agent_node

    model = mock_model(ai_response("oi"))
    monkeypatch.setattr("agents.nodes.model", model)

    await agent_node(base_state())

    prompt_arg = model.bind_tools.return_value.ainvoke.call_args.args[0][0]
    assert "entry-1" not in prompt_arg.content


@pytest.mark.asyncio
async def test_sem_outros_agentes_nao_inclui_bloco_de_roster(monkeypatch) -> None:
    from agents.nodes import agent_node

    model = mock_model(ai_response("oi"))
    monkeypatch.setattr("agents.nodes.model", model)

    state = base_state(
        agents=[
            {
                "id": "entry-1",
                "name": "Secretária",
                "instructions": "Você é a secretária de triagem.",
                "is_entry_point": True,
                "knowledge_base_file_ids": [],
            }
        ]
    )
    await agent_node(state)

    prompt_arg = model.bind_tools.return_value.ainvoke.call_args.args[0][0]
    assert "Agentes disponíveis para transferência" not in prompt_arg.content


# ──────────────────────────────────────────────
# agent_node — regra de continuidade (não repetir pergunta já respondida)
# ──────────────────────────────────────────────


@pytest.mark.asyncio
async def test_prompt_inclui_regra_de_continuidade_no_ponto_de_entrada(monkeypatch) -> None:
    from agents.nodes import agent_node

    model = mock_model(ai_response("oi"))
    monkeypatch.setattr("agents.nodes.model", model)

    await agent_node(base_state())

    prompt_arg = model.bind_tools.return_value.ainvoke.call_args.args[0][0]
    assert "Regra de continuidade de atendimento" in prompt_arg.content


@pytest.mark.asyncio
async def test_prompt_inclui_regra_de_continuidade_no_especialista(monkeypatch) -> None:
    from agents.nodes import agent_node

    model = mock_model(ai_response("oi"))
    monkeypatch.setattr("agents.nodes.model", model)

    await agent_node(base_state(current_agent_id="other-1"))

    prompt_arg = model.bind_tools.return_value.ainvoke.call_args.args[0][0]
    assert "Regra de continuidade de atendimento" in prompt_arg.content


@pytest.mark.asyncio
async def test_prompt_exige_revisao_quando_faltam_fontes(monkeypatch) -> None:
    from agents.nodes import agent_node

    model = mock_model(ai_response("oi"))
    monkeypatch.setattr("agents.nodes.model", model)

    await agent_node(base_state())

    prompt_arg = model.bind_tools.return_value.ainvoke.call_args.args[0][0]
    assert "Regra da base de conhecimento" in prompt_arg.content
    assert "encaminhe ao advogado responsável" in prompt_arg.content
    assert "nunca afirme " in prompt_arg.content


@pytest.mark.asyncio
async def test_prompt_explica_arquivo_que_nao_pode_ser_lido(monkeypatch) -> None:
    from agents.nodes import agent_node

    model = mock_model(ai_response("oi"))
    monkeypatch.setattr("agents.nodes.model", model)

    await agent_node(base_state(current_agent_id="other-1"))

    prompt = model.bind_tools.return_value.ainvoke.call_args.args[0][0].content
    assert "Regra de arquivos que não puderam ser lidos" in prompt
    assert "carimbo" in prompt
    assert "por questões de LGPD" not in prompt
    assert "ferramenta não lê arquivos protegidos" in prompt
    assert "3.000 páginas" in prompt


# ──────────────────────────────────────────────
# agent_node — agente não-entry-point (equivalente aos especialistas de antes)
# ──────────────────────────────────────────────


@pytest.mark.asyncio
async def test_agente_atual_sem_tool_calls_sem_content_vai_para_end():
    from agents.nodes import agent_node

    with patch("agents.nodes.model", mock_model(ai_response(""))):
        result = await agent_node(
            base_state(current_agent_id="other-1", receptive_message_specialist=False)
        )

    assert result.goto == END
    assert result.update["current_agent_id"] == "other-1"


@pytest.mark.asyncio
async def test_agente_atual_com_tool_call_vai_para_tool_node():
    from agents.nodes import agent_node

    fake = ai_with_tool_call("transfer_to_agent", {"agent_id": "entry-1"})

    with patch("agents.nodes.model", mock_model(fake)):
        result = await agent_node(
            base_state(current_agent_id="other-1", receptive_message_specialist=False)
        )

    assert result.goto == "tool_node"


@pytest.mark.asyncio
async def test_agente_atual_com_content_sem_tool_vai_para_end():
    from agents.nodes import agent_node

    with patch("agents.nodes.model", mock_model(ai_response("Vou te ajudar com o condomínio."))):
        result = await agent_node(
            base_state(current_agent_id="other-1", receptive_message_specialist=False)
        )

    assert result.goto == END


@pytest.mark.asyncio
async def test_agente_atual_first_run_reseta_flag():
    """receptive_message_specialist deve ser False no update após first_run=True."""
    from agents.nodes import agent_node

    resposta = ai_response("Olá! Sou o especialista condominial.")
    state = base_state(current_agent_id="other-1", receptive_message_specialist=True)
    state["agents"][1]["knowledge_base_file_ids"] = []  # sem base: nada a buscar
    with patch("agents.nodes.model", mock_model(resposta)):
        result = await agent_node(state)

    assert result.update.get("receptive_message_specialist") is False


@pytest.mark.asyncio
async def test_especialista_com_base_busca_obrigatoriamente_ao_chegar():
    from agents.nodes import agent_node

    model = mock_model(ai_with_tool_call("buscar_base_conhecimento_agente", {"query": "multa"}))
    with patch("agents.nodes.model", model):
        result = await agent_node(
            base_state(current_agent_id="other-1", receptive_message_specialist=True)
        )

    assert model.bind_tools.call_args.kwargs["tool_choice"] == "buscar_base_conhecimento_agente"
    # A apresentação + parecer vem na chamada seguinte, já com o resultado da busca.
    assert "receptive_message_specialist" not in result.update
    assert result.goto == "tool_node"


@pytest.mark.asyncio
async def test_depois_da_busca_forcada_o_especialista_responde_livre():
    from langchain_core.messages import ToolMessage

    from agents.nodes import agent_node

    model = mock_model(ai_response("Sou o Dr. X. A multa é de 15%."))
    state = base_state(current_agent_id="other-1", receptive_message_specialist=True)
    state["messages"].append(
        ToolMessage(content="{}", tool_call_id="c1", name="buscar_base_conhecimento_agente")
    )
    with patch("agents.nodes.model", model):
        result = await agent_node(state)

    assert "tool_choice" not in model.bind_tools.call_args.kwargs
    assert result.update.get("receptive_message_specialist") is False
    prompt = model.bind_tools.return_value.ainvoke.call_args.args[0][0].content
    assert "primeira resposta" in prompt.lower()


@pytest.mark.asyncio
async def test_busca_ja_feita_no_turno_nao_e_forcada_de_novo():
    from agents.nodes import agent_node

    model = mock_model(ai_response("oi"))
    state = base_state(
        current_agent_id="other-1",
        receptive_message_specialist=True,
        source_searches={"other-1": ["found"]},
    )
    with patch("agents.nodes.model", model):
        await agent_node(state)

    assert "tool_choice" not in model.bind_tools.call_args.kwargs


NOTA_DOCUMENTO = (
    "qual a multa?\n[Documento recebido e processado: anexo-1.pdf — disponível para busca.]"
)


def _estado_com_documento_do_contato(**overrides) -> dict:
    from langchain_core.messages import HumanMessage

    messages = overrides.pop("messages", [HumanMessage(content=NOTA_DOCUMENTO)])
    return base_state(
        messages=messages,
        current_agent_id="other-1",
        receptive_message_specialist=True,
        **overrides,
    )


@pytest.mark.asyncio
async def test_especialista_busca_primeiro_no_documento_do_contato():
    from agents.nodes import agent_node

    model = mock_model(ai_with_tool_call("bucar_base_conhecimento_usuario", {"query": "multa"}))
    with patch("agents.nodes.model", model):
        result = await agent_node(_estado_com_documento_do_contato())

    assert model.bind_tools.call_args.kwargs["tool_choice"] == "bucar_base_conhecimento_usuario"
    assert "receptive_message_specialist" not in result.update
    assert result.goto == "tool_node"


@pytest.mark.asyncio
async def test_nota_de_leitura_parcial_tambem_conta_como_documento_do_contato():
    from langchain_core.messages import HumanMessage

    from agents.nodes import agent_node

    nota = "[Documento recebido e processado parcialmente: anexo-1.pdf — disponível para busca]"
    model = mock_model(ai_with_tool_call("bucar_base_conhecimento_usuario", {"query": "x"}))
    with patch("agents.nodes.model", model):
        await agent_node(_estado_com_documento_do_contato(messages=[HumanMessage(content=nota)]))

    assert model.bind_tools.call_args.kwargs["tool_choice"] == "bucar_base_conhecimento_usuario"


@pytest.mark.asyncio
async def test_depois_do_documento_do_contato_busca_na_base_do_escritorio():
    from langchain_core.messages import ToolMessage

    from agents.nodes import agent_node

    state = _estado_com_documento_do_contato()
    state["messages"].append(
        ToolMessage(content="trechos", tool_call_id="c1", name="bucar_base_conhecimento_usuario")
    )
    model = mock_model(ai_with_tool_call("buscar_base_conhecimento_agente", {"query": "multa"}))
    with patch("agents.nodes.model", model):
        result = await agent_node(state)

    assert model.bind_tools.call_args.kwargs["tool_choice"] == "buscar_base_conhecimento_agente"
    assert "receptive_message_specialist" not in result.update


@pytest.mark.asyncio
async def test_documento_do_contato_sem_base_do_escritorio_responde_depois_da_busca():
    from langchain_core.messages import ToolMessage

    from agents.nodes import agent_node

    state = _estado_com_documento_do_contato()
    state["agents"][1]["knowledge_base_file_ids"] = []
    state["messages"].append(
        ToolMessage(content="trechos", tool_call_id="c1", name="bucar_base_conhecimento_usuario")
    )
    model = mock_model(ai_response("Sou o Dr. X. A multa é de 15%."))
    with patch("agents.nodes.model", model):
        result = await agent_node(state)

    assert "tool_choice" not in model.bind_tools.call_args.kwargs
    assert result.update.get("receptive_message_specialist") is False
    prompt = model.bind_tools.return_value.ainvoke.call_args.args[0][0].content
    assert "nunca peça de novo um arquivo que ele já mandou" in prompt


@pytest.mark.asyncio
async def test_busca_no_documento_de_turno_anterior_nao_conta_para_o_turno_atual():
    from langchain_core.messages import HumanMessage, ToolMessage

    from agents.nodes import agent_node

    state = _estado_com_documento_do_contato()
    state["messages"] += [
        ToolMessage(content="trechos", tool_call_id="c1", name="bucar_base_conhecimento_usuario"),
        HumanMessage(content="e o foro?"),
    ]
    model = mock_model(ai_with_tool_call("bucar_base_conhecimento_usuario", {"query": "foro"}))
    with patch("agents.nodes.model", model):
        await agent_node(state)

    assert model.bind_tools.call_args.kwargs["tool_choice"] == "bucar_base_conhecimento_usuario"


@pytest.mark.asyncio
async def test_busca_da_recepcao_antes_de_transferir_nao_dispensa_a_do_especialista():
    from langchain_core.messages import ToolMessage

    from agents.nodes import agent_node

    state = _estado_com_documento_do_contato()
    state["messages"] += [
        ToolMessage(content="trechos", tool_call_id="c1", name="bucar_base_conhecimento_usuario"),
        ToolMessage(content="", tool_call_id="c2", name="transfer_to_agent"),
    ]
    model = mock_model(ai_with_tool_call("bucar_base_conhecimento_usuario", {"query": "multa"}))
    with patch("agents.nodes.model", model):
        await agent_node(state)

    assert model.bind_tools.call_args.kwargs["tool_choice"] == "bucar_base_conhecimento_usuario"


@pytest.mark.asyncio
async def test_busca_da_recepcao_na_base_antes_de_transferir_nao_dispensa_a_do_especialista():
    from langchain_core.messages import ToolMessage

    from agents.nodes import agent_node

    state = base_state(current_agent_id="other-1", receptive_message_specialist=True)
    state["messages"] += [
        ToolMessage(content="{}", tool_call_id="c1", name="buscar_base_conhecimento_agente"),
        ToolMessage(content="", tool_call_id="c2", name="transfer_to_agent"),
    ]
    model = mock_model(ai_with_tool_call("buscar_base_conhecimento_agente", {"query": "multa"}))
    with patch("agents.nodes.model", model):
        await agent_node(state)

    assert model.bind_tools.call_args.kwargs["tool_choice"] == "buscar_base_conhecimento_agente"


@pytest.mark.asyncio
async def test_documento_do_contato_nao_forca_busca_na_recepcao_nem_em_turnos_seguintes():
    from langchain_core.messages import HumanMessage

    from agents.nodes import agent_node

    mensagens = [HumanMessage(content=NOTA_DOCUMENTO)]
    model = mock_model(ai_response("oi"))
    with patch("agents.nodes.model", model):
        await agent_node(base_state(messages=mensagens, receptive_message_specialist=True))
        await agent_node(
            base_state(
                messages=mensagens, current_agent_id="other-1", receptive_message_specialist=False
            )
        )

    for call in model.bind_tools.call_args_list:
        assert "tool_choice" not in call.kwargs


@pytest.mark.asyncio
@pytest.mark.parametrize("first_run", [False, True])
async def test_ponto_de_entrada_e_turnos_seguintes_nao_forcam_busca(first_run):
    from agents.nodes import agent_node

    model = mock_model(ai_response("oi"))
    with patch("agents.nodes.model", model):
        await agent_node(base_state(current_agent_id=None, receptive_message_specialist=first_run))
        await agent_node(base_state(current_agent_id="other-1", receptive_message_specialist=False))

    for call in model.bind_tools.call_args_list:
        assert "tool_choice" not in call.kwargs


@pytest.mark.asyncio
async def test_agente_atual_nao_first_run_nao_inclui_flag_no_update():
    from agents.nodes import agent_node

    with patch("agents.nodes.model", mock_model(ai_response(""))):
        result = await agent_node(
            base_state(current_agent_id="other-1", receptive_message_specialist=False)
        )

    assert "receptive_message_specialist" not in result.update


@pytest.mark.asyncio
async def test_ponto_de_entrada_nunca_recebe_instrucao_de_first_run(monkeypatch):
    """O ponto de entrada nunca ganha a instrução de 'primeira resposta' — mesmo
    que receptive_message_specialist venha True por engano no estado."""
    from agents.nodes import agent_node

    model = mock_model(ai_response("oi"))
    monkeypatch.setattr("agents.nodes.model", model)

    await agent_node(base_state(current_agent_id=None, receptive_message_specialist=True))

    prompt_arg = model.bind_tools.return_value.ainvoke.call_args.args[0][0]
    assert "primeira resposta" not in prompt_arg.content.lower()


@pytest.mark.asyncio
@pytest.mark.parametrize("agent_id", [None, "other-1"])
async def test_todo_agente_busca_na_base_antes_de_pedir_documento(monkeypatch, agent_id):
    from agents.nodes import agent_node

    model = mock_model(ai_response("oi"))
    monkeypatch.setattr("agents.nodes.model", model)

    await agent_node(base_state(current_agent_id=agent_id))

    prompt = model.bind_tools.return_value.ainvoke.call_args.args[0][0].content
    assert "inclusive contratos, processos e documentos de clientes" in prompt
    assert "Só peça o documento ao cliente quando as buscas não trouxerem" in prompt


@pytest.mark.asyncio
async def test_primeira_resposta_do_especialista_busca_antes_de_orientar(monkeypatch):
    from agents.nodes import agent_node

    model = mock_model(ai_response("oi"))
    monkeypatch.setattr("agents.nodes.model", model)

    await agent_node(base_state(current_agent_id="other-1", receptive_message_specialist=True))

    prompt = model.bind_tools.return_value.ainvoke.call_args.args[0][0].content
    assert "consulte a base de conhecimento antes de orientar" in prompt


@pytest.mark.asyncio
async def test_transfer_especialista_adia_despedida():
    from agents.nodes import agent_node

    fake = ai_with_tool_call("transfer_to_agent", {"agent_id": "entry-1"}, content="")

    with patch("agents.nodes.model", mock_model(fake)):
        result = await agent_node(
            base_state(current_agent_id="other-1", receptive_message_specialist=False)
        )

    ai_msg = result.update["messages"][0]
    assert ai_msg.content == ""
    from agents.nodes import tool_node

    update = await tool_node(base_state(current_agent_id="other-1", messages=[ai_msg]))
    assert "Secretária" in update["messages"][-1].content


# ──────────────────────────────────────────────
# tool_node — injeção de conversation_id, KB do agente e transferência
# ──────────────────────────────────────────────


@pytest.mark.asyncio
async def test_tool_node_injeta_conversation_id_do_estado(monkeypatch) -> None:
    from agents.nodes import tool_node

    retrieval = AsyncMock(return_value=[])
    monkeypatch.setattr(tools_module, "retrieval_usuario", retrieval)

    message = AIMessage(
        content="",
        tool_calls=[
            {
                "name": "bucar_base_conhecimento_usuario",
                # O LLM tentou passar outro id — deve ser ignorado.
                "args": {"query": "meu contrato", "conversation_id": "tenant-malicioso:123"},
                "id": "call-1",
            }
        ],
    )
    state = {
        "messages": [HumanMessage(content=NOTA_DOCUMENTO), message],
        "conversation_id": "tenant-real:5511999998888",
        "agents": base_state()["agents"],
    }

    await tool_node(state)

    retrieval.assert_awaited_once_with("tenant-real:5511999998888", "meu contrato")


@pytest.mark.asyncio
async def test_tool_node_sem_documento_do_contato_nao_consulta_o_rag(monkeypatch) -> None:
    from agents.nodes import tool_node

    retrieval = AsyncMock(return_value=[])
    monkeypatch.setattr(tools_module, "retrieval_usuario", retrieval)

    message = AIMessage(
        content="",
        tool_calls=[
            {
                "name": "bucar_base_conhecimento_usuario",
                # O LLM tentou dizer que há documento — deve ser ignorado.
                "args": {"query": "multa", "has_contact_documents": True},
                "id": "call-1",
            }
        ],
    )
    state = {
        "messages": [HumanMessage(content="qual a multa?"), message],
        "conversation_id": "tenant-real:5511999998888",
        "agents": base_state()["agents"],
    }

    result = await tool_node(state)

    retrieval.assert_not_awaited()
    assert "no_documents" in result["messages"][0].content


@pytest.mark.asyncio
async def test_tool_node_injeta_knowledge_base_file_ids_do_agente_atual(monkeypatch) -> None:
    from agents.nodes import tool_node

    retrieval = AsyncMock(return_value=[])
    monkeypatch.setattr(tools_module, "retrieval_escritorio", retrieval)

    message = AIMessage(
        content="",
        tool_calls=[
            {
                "name": "buscar_base_conhecimento_agente",
                # O LLM tentou passar outros ids — deve ser ignorado.
                "args": {"query": "regimento", "knowledge_base_file_ids": ["arquivo-forjado"]},
                "id": "call-1",
            }
        ],
    )
    state = {
        "messages": [message],
        "conversation_id": "tenant-real:5511999998888",
        "current_agent_id": "other-1",
        "agents": base_state()["agents"],
    }

    await tool_node(state)

    retrieval.assert_awaited_once_with("tenant-real:5511999998888", "regimento", doc_ids=["kb-1"])


@pytest.mark.asyncio
async def test_tool_node_injeta_valid_agent_ids_em_transfer_to_agent() -> None:
    from agents.nodes import tool_node

    message = AIMessage(
        content="",
        tool_calls=[
            {
                "name": "transfer_to_agent",
                # O LLM tentou transferir pra um id que não existe.
                "args": {"agent_id": "agente-forjado"},
                "id": "call-1",
            }
        ],
    )
    state = {
        "messages": [message],
        "conversation_id": "tenant-1:5511999998888",
        "agents": base_state()["agents"],
    }

    result = await tool_node(state)

    assert "recusada" in result["messages"][0].content.lower()
    assert "current_agent_id" not in result


@pytest.mark.asyncio
async def test_tool_node_transfer_to_agent_valido_atualiza_estado() -> None:
    from agents.nodes import tool_node

    message = AIMessage(
        content="",
        tool_calls=[{"name": "transfer_to_agent", "args": {"agent_id": "other-1"}, "id": "call-1"}],
    )
    state = {
        "messages": [message],
        "conversation_id": "tenant-1:5511999998888",
        "agents": base_state()["agents"],
    }

    result = await tool_node(state)

    assert result["current_agent_id"] == "other-1"
    assert result["receptive_message_specialist"] is True


@pytest.mark.asyncio
async def test_tool_node_injeta_conversation_id_em_tool_de_documento(monkeypatch) -> None:
    """As 6 tools de documento (fazer_contrato/fazer_multa/etc) também são
    state-scoped — o conversation_id do estado sempre vence, mesmo que o LLM
    tente informar outro (mesmo princípio das tools de RAG)."""
    from agents.nodes import tool_node

    generate_pdf_mock = AsyncMock(return_value=b"%PDF-1.4")
    monkeypatch.setattr(tools_module, "generate_pdf", generate_pdf_mock)
    saved: dict[str, str] = {}

    def save_pdf_mock(pdf_bytes, *, conversation_id):
        saved["conversation_id"] = conversation_id
        return "doc-id"

    monkeypatch.setattr(tools_module, "save_pdf", save_pdf_mock)
    monkeypatch.setattr(
        tools_module, "build_public_url", lambda doc_id: "https://exemplo.com/doc-id"
    )

    message = AIMessage(
        content="",
        tool_calls=[
            {
                "name": "fazer_advertencia",
                "args": {
                    "nome_condominio": "Edifício Alfa",
                    "unidade": "101",
                    "nome_morador": "Fulano",
                    "tipo_infracao": "barulho",
                    "descricao_ocorrencia": "festa",
                    "data_ocorrencia": "2026-01-01",
                    "hora_ocorrencia": "23:00",
                    "nome_responsavel": "Síndico",
                    "cidade_data_emissao": "São Paulo",
                    # O LLM tentou passar outro conversation_id — deve ser ignorado.
                    "conversation_id": "tenant-malicioso:123",
                },
                "id": "call-1",
            }
        ],
    )
    state = {
        "messages": [message],
        "conversation_id": "tenant-real:5511999998888",
        "agents": base_state()["agents"],
    }

    result = await tool_node(state)

    generate_pdf_mock.assert_awaited_once()
    assert saved["conversation_id"] == "tenant-real:5511999998888"
    assert result["generated_documents"][0]["filename"] == "Advertência.pdf"


@pytest.mark.asyncio
async def test_tool_node_transfer_sem_billing_no_state_funciona_normalmente() -> None:
    from agents.nodes import tool_node

    message = AIMessage(
        content="",
        tool_calls=[{"name": "transfer_to_agent", "args": {"agent_id": "other-1"}, "id": "call-1"}],
    )
    state = {
        "messages": [message],
        "conversation_id": "tenant-1:5511999998888",
        "agents": base_state()["agents"],
    }

    result = await tool_node(state)

    assert result.get("current_agent_id") == "other-1"


# ──────────────────────────────────────────────
# Sinalização de urgência
# ──────────────────────────────────────────────


def _bound_tool_names(model) -> set[str]:
    return {t.name for t in model.bind_tools.call_args.args[0]}


@pytest.mark.asyncio
@pytest.mark.parametrize("current_agent_id", [None, "other-1"])
async def test_sinalizar_urgencia_vinculada_e_regra_no_prompt(monkeypatch, current_agent_id):
    from agents.nodes import agent_node

    model = mock_model(ai_response("oi"))
    monkeypatch.setattr("agents.nodes.model", model)

    await agent_node(base_state(current_agent_id=current_agent_id))

    assert "sinalizar_urgencia" in _bound_tool_names(model)
    prompt_arg = model.bind_tools.return_value.ainvoke.call_args.args[0][0]
    assert "Regra de urgência" in prompt_arg.content
    assert "O escritório também considera urgentes" not in prompt_arg.content


@pytest.mark.asyncio
async def test_prompt_ignora_palavras_da_deteccao_direta(monkeypatch) -> None:
    from agents.nodes import agent_node

    model = mock_model(ai_response("oi"))
    monkeypatch.setattr("agents.nodes.model", model)

    await agent_node(base_state(urgency_keywords=["despejo", "audiência amanhã"]))

    prompt_arg = model.bind_tools.return_value.ainvoke.call_args.args[0][0]
    assert "despejo, audiência amanhã" not in prompt_arg.content


@pytest.mark.asyncio
async def test_tool_node_sinalizar_urgencia_atualiza_estado_e_confirma() -> None:
    from agents.nodes import tool_node

    message = AIMessage(
        content="",
        tool_calls=[
            {
                "name": "sinalizar_urgencia",
                "args": {"motivo": "  audiência   amanhã às 9h "},
                "id": "call-1",
            }
        ],
    )
    state = {
        "messages": [message],
        "conversation_id": "tenant-1:5511999998888",
        "agents": base_state()["agents"],
    }

    result = await tool_node(state)

    assert result["urgency_flags"] == [{"reason": "audiência amanhã às 9h"}]
    assert "sinalizada como urgente" in result["messages"][0].content
