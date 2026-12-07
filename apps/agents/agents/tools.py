import asyncio

from langchain.tools import tool
from langgraph.types import Command
from loguru import logger

from clients.document_generation import DocumentGenerationError, generate_pdf
from clients.retrieval import RetrievalUnavailableError, retrieval_escritorio, retrieval_usuario
from core.safe_logging import safe_identifier
from services.document_storage import build_public_url, save_pdf
from services.letterhead import letterhead_for_conversation

# Custo fixo em créditos por documento gerado (contrato/multa/etc), somado ao
# custo normal de tokens do turno — calibrado como um valor pequeno inicial,
# mesma lógica das outras pendências de precificação do projeto.
DOCUMENT_GENERATION_CREDIT_COST = 20


async def _gerar_e_entregar(
    tipo: str, filename: str, text_payload: str, conversation_id: str
) -> str | Command:
    """Encadeia geração do PDF (draft LLM -> LaTeX -> compile) + storage local
    + montagem do link público — usado pelas 6 tools de documento abaixo.
    Devolve uma string de erro (vira ToolMessage normal) em caso de falha, ou
    um Command atualizando `generated_documents` no estado do grafo em caso
    de sucesso (ver services/call_agent.py e api/routes.py, que leem esse
    campo pra efetivamente enviar o PDF pelo WhatsApp/Z-API do tenant)."""
    try:
        letterhead = letterhead_for_conversation(conversation_id)
        pdf_bytes = (
            await generate_pdf(tipo, text_payload, letterhead_pdf=letterhead)
            if letterhead is not None
            else await generate_pdf(tipo, text_payload)
        )
        doc_id = save_pdf(pdf_bytes, conversation_id=conversation_id)
        link = build_public_url(doc_id)
    except DocumentGenerationError as exc:
        return str(exc)

    return Command(
        update={
            "generated_documents": [
                {
                    "id": doc_id,
                    "link": link,
                    "filename": filename,
                    "credit_cost": DOCUMENT_GENERATION_CREDIT_COST,
                }
            ]
        }
    )


@tool("buscar_base_conhecimento_agente")
async def buscar_base_conhecimento_agente(
    query: str,
    conversation_id: str,
    knowledge_base_file_ids: list[str] | None = None,
    reference_file_ids: list[str] | None = None,
) -> dict:
    """Busca na base de conhecimento anexada a este agente.

    Pode conter qualquer documento cadastrado pelo escritório: contratos,
    processos e documentos de clientes, além de materiais institucionais, e
    também a legislação e a jurisprudência da especialidade. Use
    antes de pedir um documento ao cliente e sempre que a pergunta citar um
    contrato, cláusula, prazo, valor, data, pessoa ou processo específico.
    Diferencie fatos documentais de fundamentos jurídicos. Sem fontes suficientes,
    não dê conclusões jurídicas: encaminhe ao advogado responsável. Cada
    agente só acessa os arquivos anexados a ele.

    Args:
        query: Pergunta ou tema a ser pesquisado.
        conversation_id: preenchido automaticamente pelo sistema.
        knowledge_base_file_ids: preenchido automaticamente pelo sistema.
        reference_file_ids: preenchido automaticamente pelo sistema.
    """
    if not knowledge_base_file_ids:
        return {
            "status": "no_documents",
            "results": [],
            "guidance": "Sem documentos: ofereça apoio factual e encaminhe ao advogado "
            "responsável "
            "se precisar concluir sobre direitos, obrigações ou prazos legais.",
        }
    # Legislação e jurisprudência do pacote da especialidade são buscadas à parte:
    # numa busca só, as leis (milhares de páginas) tomariam o lugar dos documentos
    # do próprio escritório nos resultados.
    reference = set(reference_file_ids or [])
    office_ids = [doc_id for doc_id in knowledge_base_file_ids if doc_id not in reference]
    reference_ids = [doc_id for doc_id in knowledge_base_file_ids if doc_id in reference]
    groups = [ids for ids in (office_ids, reference_ids) if ids]
    outcomes = await asyncio.gather(
        *(retrieval_escritorio(conversation_id, query, doc_ids=ids) for ids in groups),
        return_exceptions=True,
    )
    for outcome in outcomes:
        if isinstance(outcome, BaseException) and not isinstance(
            outcome, RetrievalUnavailableError
        ):
            raise outcome
    found = [outcome for outcome in outcomes if not isinstance(outcome, BaseException)]
    if not found:
        return {
            "status": "unavailable",
            "results": [],
            "guidance": "Base indisponível: não conclua sobre direitos, obrigações ou prazos "
            "legais. Encaminhe ao advogado responsável e não alegue consulta aos "
            "documentos.",
        }
    if len(groups) == 1:
        results = found[0]
    else:
        results = [hit for group in found for hit in group]
    guidance = (
        "Priorize os trechos relevantes. Se não encontrou conteúdo relevante, "
        "limite-se ao apoio factual e, para conclusões jurídicas, encaminhe ao advogado "
        "responsável."
    )
    if office_ids and reference_ids:
        guidance += (
            " Os documentos do escritório vêm primeiro; a legislação e a jurisprudência da "
            "base vêm depois. Em pergunta sobre um contrato, cliente ou caso específico, "
            "extraia os fatos dos documentos. Políticas e cláusulas não prevalecem sobre a lei."
        )
    return {"status": "found" if results else "empty", "results": results, "guidance": guidance}


@tool("bucar_base_conhecimento_usuario")
async def bucar_base_conhecimento_usuario(
    query: str,
    conversation_id: str,
    has_contact_documents: bool = True,
) -> dict:
    """Busca nos documentos que o próprio cliente enviou nesta conversa.

    Todo PDF, DOCX ou TXT que o cliente envia é lido e fica disponível aqui. Use
    sempre que o cliente tiver enviado um documento nesta conversa e a pergunta
    puder estar nele — contrato, cláusula, prazo, valor, data, pessoa, processo
    ou página —, antes de dizer que não encontrou a informação e antes de pedir
    um documento. Não peça de novo um arquivo que o cliente já enviou. Quando a
    base do escritório também for relevante, consulte as duas e diga de qual
    documento veio cada informação.

    Args:
        query: Pergunta ou tema a ser localizado nos documentos do cliente.
        conversation_id: preenchido automaticamente pelo sistema.
        has_contact_documents: preenchido automaticamente pelo sistema.
    """
    # Sem documento do cliente, a busca não teria o que achar e ainda gastaria
    # de 10 a 15 s (o api_rag reescreve a pergunta com um LLM antes de buscar).
    if not has_contact_documents:
        return {
            "status": "no_documents",
            "results": [],
            "guidance": "O cliente não enviou documentos nesta conversa. Se a resposta "
            "depende de um documento dele, peça que envie em PDF, DOCX ou TXT.",
        }
    try:
        results = await retrieval_usuario(conversation_id, query)
    except RetrievalUnavailableError:
        return {
            "status": "unavailable",
            "results": [],
            "guidance": "A busca nos documentos do cliente está temporariamente "
            "indisponível. Não diga que consultou o documento nem que a informação não "
            "consta nele: explique que não conseguiu verificar agora e peça que o cliente "
            "tente de novo em instantes ou cole o trecho na conversa.",
        }
    if not results:
        return {
            "status": "empty",
            "results": [],
            "guidance": "Não há trecho sobre isso nos documentos que o cliente enviou. "
            "Diga que não encontrou no documento dele, sem pedir o arquivo de novo; se "
            "ajudar, pergunte a página ou o trecho. Se a nota do documento avisou de "
            "leitura parcial, siga esse aviso.",
        }
    return {
        "status": "found",
        "results": results,
        "guidance": "Use os trechos relevantes dos documentos que o cliente enviou e "
        "deixe claro que a informação veio do documento dele.",
    }


@tool("transfer_to_agent")
def transfer_to_agent(agent_id: str, valid_agent_ids: list[str] | None = None) -> str:
    """
    Transfere a conversa para outro agente do escritório.

    Args:
        agent_id: id do agente de destino — escolha entre os agentes
            disponíveis no seu contexto, nunca invente um id.
        valid_agent_ids: preenchido automaticamente pelo sistema.
    """
    if agent_id not in (valid_agent_ids or []):
        return (
            "Transferência recusada: agent_id inválido — escolha um dos agentes "
            "disponíveis no seu contexto."
        )
    return Command(
        update={
            "current_agent_id": agent_id,
            "receptive_message_specialist": True,
        }
    )


@tool("sinalizar_urgencia")
def sinalizar_urgencia(motivo: str) -> Command:
    """Sinaliza esta conversa como urgente para a equipe do escritório.

    Use quando o cliente relatar algo que exige ação humana rápida (ver a
    regra de urgência no seu contexto). Depois de sinalizar, continue o
    atendimento normalmente.

    Args:
        motivo: frase curta explicando a urgência (ex: "audiência amanhã às 9h").
    """
    return Command(update={"urgency_flags": [{"reason": " ".join(motivo.split())[:300]}]})


@tool("solicitar_atendimento_humano")
def solicitar_atendimento_humano(motivo: str, requesting_agent_id: str = "") -> Command:
    """Registra o pedido de atendimento e encaminha o caso ao advogado responsável.

    Use quando o cliente pedir para falar com alguém do escritório ou quando a
    questão precisar de revisão profissional. Não transfere a outro agente, não
    pausa a IA e não é urgência. Depois de registrar, diga ao cliente que o caso foi
    encaminhado ao advogado responsável, sem prazo, sem prometer atendimento
    imediato ou entrega de e-mail e sem dizer que o advogado já assumiu.
    requesting_agent_id é preenchido pelo sistema.
    """
    return Command(
        update={
            "human_request_pending": True,
            "human_request_agent_id": requesting_agent_id,
            "human_requests": [
                {"reason": " ".join(motivo.split())[:300], "agent_id": requesting_agent_id}
            ],
        }
    )


@tool("fazer_contrato")
async def fazer_contrato(
    tipo_contrato: str,
    objetivo_contrato: str,
    dados_contratante: str,
    dados_contratado: str,
    servico_ou_objeto: str,
    valor_acordado: str,
    forma_pagamento: str,
    prazo_contrato: str,
    multa_ou_penalidade: str,
    regras_importantes: str,
    foro_contrato: str,
    informacoes_especificas: str = "",
    observacoes: str = "",
    conversation_id: str = "",
) -> str | Command:
    """Gera um contrato em PDF (a partir dos dados coletados do cliente) e
    envia ao contato pelo WhatsApp. Só chame depois de coletar e confirmar
    TODOS os dados com o cliente e ele confirmar que quer que o contrato seja
    feito — nunca com dados incompletos ou assumidos.

    Args:
        tipo_contrato: tipo do contrato (ex: prestação de serviço, locação).
        objetivo_contrato: objetivo/finalidade do contrato.
        dados_contratante: nome/qualificação completa do contratante.
        dados_contratado: nome/qualificação completa do contratado.
        servico_ou_objeto: descrição do serviço ou objeto do contrato.
        valor_acordado: valor acordado entre as partes.
        forma_pagamento: forma de pagamento acordada.
        prazo_contrato: prazo/vigência do contrato.
        multa_ou_penalidade: multa ou penalidade por descumprimento.
        regras_importantes: regras/cláusulas importantes a incluir.
        foro_contrato: foro/comarca eleito pra dirimir conflitos.
        informacoes_especificas: informações adicionais específicas deste contrato.
        observacoes: observações gerais (opcional).
        conversation_id: preenchido automaticamente pelo sistema.
    """
    logger.info(
        "Ferramenta fazer_contrato chamada | conversation_ref={}",
        safe_identifier(conversation_id),
    )
    campos = {
        "Tipo de contrato": tipo_contrato,
        "Objetivo do contrato": objetivo_contrato,
        "Dados do contratante": dados_contratante,
        "Dados do contratado": dados_contratado,
        "Serviço ou objeto": servico_ou_objeto,
        "Valor acordado": valor_acordado,
        "Forma de pagamento": forma_pagamento,
        "Prazo do contrato": prazo_contrato,
        "Multa ou penalidade": multa_ou_penalidade,
        "Regras importantes": regras_importantes,
        "Foro do contrato": foro_contrato,
        "Informações específicas": informacoes_especificas,
        "Observações": observacoes,
    }
    text_payload = "\n".join(f"{campo}: {valor}" for campo, valor in campos.items())
    return await _gerar_e_entregar("contrato", "Contrato.pdf", text_payload, conversation_id)


@tool("fazer_multa")
async def fazer_multa(
    nome_condominio: str,
    unidade: str,
    nome_morador: str,
    tipo_infracao: str,
    descricao_ocorrencia: str,
    data_ocorrencia: str,
    hora_ocorrencia: str,
    local_ocorrencia: str,
    houve_advertencia_previa: bool,
    nome_responsavel: str,
    cidade_data_emissao: str,
    valor_multa: str,
    percentual_taxa_condominial: str,
    forma_cobranca: str,
    data_vencimento: str,
    prazo_recurso: str,
    destino_recurso: str,
    artigo_infringido: str = "",
    data_advertencia: str = "",
    descricao_advertencia: str = "",
    observacoes: str = "",
    conversation_id: str = "",
) -> str | Command:
    """Gera uma notificação de multa condominial em PDF e envia ao contato
    pelo WhatsApp. Só chame depois de coletar e confirmar TODOS os dados com
    o cliente e ele confirmar que quer que a multa seja feita — nunca com
    dados incompletos ou assumidos.

    Args:
        nome_condominio: nome do condomínio.
        unidade: unidade/apartamento do morador multado.
        nome_morador: nome do morador multado.
        tipo_infracao: tipo da infração cometida.
        descricao_ocorrencia: descrição detalhada da ocorrência.
        data_ocorrencia: data em que ocorreu a infração.
        hora_ocorrencia: hora em que ocorreu a infração.
        local_ocorrencia: local do condomínio onde ocorreu a infração.
        houve_advertencia_previa: se já houve advertência prévia pelo mesmo motivo.
        nome_responsavel: nome do responsável pela emissão (síndico/administradora).
        cidade_data_emissao: cidade e data de emissão do documento.
        valor_multa: valor da multa aplicada.
        percentual_taxa_condominial: percentual da taxa condominial usado como base do cálculo.
        forma_cobranca: forma de cobrança da multa.
        data_vencimento: data de vencimento da multa.
        prazo_recurso: prazo para o morador recorrer.
        destino_recurso: para onde/quem o recurso deve ser enviado.
        artigo_infringido: artigo da convenção/regimento infringido (opcional).
        data_advertencia: data da advertência prévia, se houve (opcional).
        descricao_advertencia: descrição da advertência prévia, se houve (opcional).
        observacoes: observações gerais (opcional).
        conversation_id: preenchido automaticamente pelo sistema.
    """
    logger.info(
        "Ferramenta fazer_multa chamada | conversation_ref={}",
        safe_identifier(conversation_id),
    )
    campos = {
        "Condomínio": nome_condominio,
        "Unidade": unidade,
        "Morador": nome_morador,
        "Tipo de infração": tipo_infracao,
        "Descrição da ocorrência": descricao_ocorrencia,
        "Data da ocorrência": data_ocorrencia,
        "Hora da ocorrência": hora_ocorrencia,
        "Local da ocorrência": local_ocorrencia,
        "Houve advertência prévia": houve_advertencia_previa,
        "Data da advertência prévia": data_advertencia,
        "Descrição da advertência prévia": descricao_advertencia,
        "Artigo infringido": artigo_infringido,
        "Valor da multa": valor_multa,
        "Percentual da taxa condominial": percentual_taxa_condominial,
        "Forma de cobrança": forma_cobranca,
        "Data de vencimento": data_vencimento,
        "Prazo para recurso": prazo_recurso,
        "Destino do recurso": destino_recurso,
        "Responsável pela emissão": nome_responsavel,
        "Cidade e data de emissão": cidade_data_emissao,
        "Observações": observacoes,
    }
    text_payload = "\n".join(f"{campo}: {valor}" for campo, valor in campos.items())
    return await _gerar_e_entregar("multa", "Multa.pdf", text_payload, conversation_id)


@tool("fazer_advertencia")
async def fazer_advertencia(
    nome_condominio: str,
    unidade: str,
    nome_morador: str,
    tipo_infracao: str,
    descricao_ocorrencia: str,
    data_ocorrencia: str,
    hora_ocorrencia: str,
    nome_responsavel: str,
    cidade_data_emissao: str,
    artigo_infringido: str = "",
    observacoes: str = "",
    conversation_id: str = "",
) -> str | Command:
    """Gera uma advertência condominial em PDF e envia ao contato pelo
    WhatsApp. Só chame depois de coletar e confirmar TODOS os dados com o
    cliente e ele confirmar que quer que a advertência seja feita — nunca
    com dados incompletos ou assumidos.

    Args:
        nome_condominio: nome do condomínio.
        unidade: unidade/apartamento do morador advertido.
        nome_morador: nome do morador advertido.
        tipo_infracao: tipo da infração cometida.
        descricao_ocorrencia: descrição detalhada da ocorrência.
        data_ocorrencia: data em que ocorreu a infração.
        hora_ocorrencia: hora em que ocorreu a infração.
        nome_responsavel: nome do responsável pela emissão (síndico/administradora).
        cidade_data_emissao: cidade e data de emissão do documento.
        artigo_infringido: artigo da convenção/regimento infringido (opcional).
        observacoes: observações gerais (opcional).
        conversation_id: preenchido automaticamente pelo sistema.
    """
    logger.info(
        "Ferramenta fazer_advertencia chamada | conversation_ref={}",
        safe_identifier(conversation_id),
    )
    campos = {
        "Condomínio": nome_condominio,
        "Unidade": unidade,
        "Morador": nome_morador,
        "Tipo de infração": tipo_infracao,
        "Descrição da ocorrência": descricao_ocorrencia,
        "Data da ocorrência": data_ocorrencia,
        "Hora da ocorrência": hora_ocorrencia,
        "Artigo infringido": artigo_infringido,
        "Responsável pela emissão": nome_responsavel,
        "Cidade e data de emissão": cidade_data_emissao,
        "Observações": observacoes,
    }
    text_payload = "\n".join(f"{campo}: {valor}" for campo, valor in campos.items())
    return await _gerar_e_entregar("advertencia", "Advertência.pdf", text_payload, conversation_id)


@tool("fazer_oficio")
async def fazer_oficio(
    numero_oficio: str,
    destinatario: str,
    assunto: str,
    objetivo_oficio: str,
    descricao_detalhada: str,
    nome_responsavel: str,
    cargo_responsavel: str,
    cidade_data: str,
    observacoes: str = "",
    conversation_id: str = "",
) -> str | Command:
    """Gera um ofício em PDF e envia ao contato pelo WhatsApp. Só chame
    depois de coletar e confirmar TODOS os dados com o cliente e ele
    confirmar que quer que o ofício seja feito — nunca com dados
    incompletos ou assumidos.

    Args:
        numero_oficio: número de identificação do ofício.
        destinatario: destinatário do ofício.
        assunto: assunto do ofício.
        objetivo_oficio: objetivo do ofício.
        descricao_detalhada: descrição detalhada do pedido/comunicação.
        nome_responsavel: nome do responsável pela emissão.
        cargo_responsavel: cargo do responsável pela emissão.
        cidade_data: cidade e data de emissão do documento.
        observacoes: observações gerais (opcional).
        conversation_id: preenchido automaticamente pelo sistema.
    """
    logger.info(
        "Ferramenta fazer_oficio chamada | conversation_ref={}",
        safe_identifier(conversation_id),
    )
    campos = {
        "Número do ofício": numero_oficio,
        "Destinatário": destinatario,
        "Assunto": assunto,
        "Objetivo do ofício": objetivo_oficio,
        "Descrição detalhada": descricao_detalhada,
        "Responsável pela emissão": nome_responsavel,
        "Cargo do responsável": cargo_responsavel,
        "Cidade e data": cidade_data,
        "Observações": observacoes,
    }
    text_payload = "\n".join(f"{campo}: {valor}" for campo, valor in campos.items())
    return await _gerar_e_entregar("oficio", "Ofício.pdf", text_payload, conversation_id)


@tool("enviar_edital_convocacao")
async def enviar_edital_convocacao(
    nome_condominio: str,
    cnpj_condominio: str,
    endereco_condominio: str,
    tipo_assembleia: str,
    data_assembleia: str,
    local_plataforma: str,
    horario_primeira_convocacao: str,
    horario_segunda_convocacao: str,
    ordem_dia: str,
    nome_responsavel: str,
    cargo_responsavel: str,
    cidade_data_emissao: str,
    informacoes_complementares: str = "",
    conversation_id: str = "",
) -> str | Command:
    """Gera um edital de convocação de assembleia condominial em PDF e envia
    ao contato pelo WhatsApp. Só chame depois de coletar e confirmar TODOS
    os dados com o cliente e ele confirmar que quer que o edital seja
    enviado — nunca com dados incompletos ou assumidos.

    Args:
        nome_condominio: nome do condomínio.
        cnpj_condominio: CNPJ do condomínio.
        endereco_condominio: endereço do condomínio.
        tipo_assembleia: tipo da assembleia (ordinária/extraordinária).
        data_assembleia: data da assembleia.
        local_plataforma: local físico ou plataforma da assembleia.
        horario_primeira_convocacao: horário da primeira convocação.
        horario_segunda_convocacao: horário da segunda convocação.
        ordem_dia: pauta/ordem do dia da assembleia.
        nome_responsavel: nome do responsável pela convocação (síndico/administradora).
        cargo_responsavel: cargo do responsável pela convocação.
        cidade_data_emissao: cidade e data de emissão do edital.
        informacoes_complementares: informações complementares (opcional).
        conversation_id: preenchido automaticamente pelo sistema.
    """
    logger.info(
        "Ferramenta enviar_edital_convocacao chamada | conversation_ref={}",
        safe_identifier(conversation_id),
    )
    campos = {
        "Condomínio": nome_condominio,
        "CNPJ": cnpj_condominio,
        "Endereço": endereco_condominio,
        "Tipo de assembleia": tipo_assembleia,
        "Data da assembleia": data_assembleia,
        "Local/Plataforma": local_plataforma,
        "Horário da 1ª convocação": horario_primeira_convocacao,
        "Horário da 2ª convocação": horario_segunda_convocacao,
        "Ordem do dia": ordem_dia,
        "Responsável": nome_responsavel,
        "Cargo do responsável": cargo_responsavel,
        "Cidade e data de emissão": cidade_data_emissao,
        "Informações complementares": informacoes_complementares,
    }
    text_payload = "\n".join(f"{campo}: {valor}" for campo, valor in campos.items())
    return await _gerar_e_entregar(
        "edital_convocacao", "Edital de Convocação.pdf", text_payload, conversation_id
    )


@tool("enviar_aviso")
async def enviar_aviso(
    titulo_comunicado: str,
    data: str,
    local_setor: str,
    assunto: str,
    descricao_comunicado: str,
    impactos_alteracoes: str,
    orientacoes: str,
    prazo_periodo: str,
    responsavel_comunicado: str,
    tom_comunicado: str,
    observacoes: str = "",
    conversation_id: str = "",
) -> str | Command:
    """Gera aviso/comunicado informativo em PDF, administrativo ou condominial.
    Não é advertência, multa ou acusação de infração. O arquivo é anexado pela
    plataforma automaticamente. Só chame depois de coletar e confirmar TODOS os dados com o
    cliente e ele confirmar que quer que o aviso seja enviado — nunca com
    dados incompletos ou assumidos.

    Args:
        titulo_comunicado: título do comunicado.
        data: data do comunicado.
        local_setor: local/setor afetado.
        assunto: assunto do comunicado.
        descricao_comunicado: descrição detalhada do comunicado.
        impactos_alteracoes: impactos ou alterações causadas.
        orientacoes: orientações para os moradores.
        prazo_periodo: prazo ou período de vigência.
        responsavel_comunicado: responsável pelo comunicado.
        tom_comunicado: tom do comunicado (ex: formal, urgente, informativo).
        observacoes: observações gerais (opcional).
        conversation_id: preenchido automaticamente pelo sistema.
    """
    logger.info(
        "Ferramenta enviar_aviso chamada | conversation_ref={}",
        safe_identifier(conversation_id),
    )
    campos = {
        "Título": titulo_comunicado,
        "Data": data,
        "Local/Setor": local_setor,
        "Assunto": assunto,
        "Descrição": descricao_comunicado,
        "Impactos/Alterações": impactos_alteracoes,
        "Orientações": orientacoes,
        "Prazo/Período": prazo_periodo,
        "Responsável": responsavel_comunicado,
        "Tom": tom_comunicado,
        "Observações": observacoes,
    }
    text_payload = "\n".join(f"{campo}: {valor}" for campo, valor in campos.items())
    return await _gerar_e_entregar("aviso", "Aviso.pdf", text_payload, conversation_id)


tools = [
    buscar_base_conhecimento_agente,
    bucar_base_conhecimento_usuario,
    transfer_to_agent,
    sinalizar_urgencia,
    solicitar_atendimento_humano,
    fazer_contrato,
    fazer_multa,
    fazer_advertencia,
    fazer_oficio,
    enviar_edital_convocacao,
    enviar_aviso,
]

DOCUMENT_TOOLS = {
    "fazer_contrato",
    "fazer_multa",
    "fazer_advertencia",
    "fazer_oficio",
    "enviar_edital_convocacao",
    "enviar_aviso",
}
