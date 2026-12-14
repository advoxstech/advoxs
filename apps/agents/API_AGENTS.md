# API Agent — Documentação Técnica Completa

> Serviço de atendimento jurídico automatizado via WhatsApp (Meta Cloud API ou Z-API),
> construído sobre **LangGraph** (multi-agente) + **FastAPI**. Este documento
> descreve a arquitetura, o fluxo de execução, os contratos de entrada/saída e
> as dependências externas. É a **fonte da verdade** sobre o comportamento
> atual do serviço — manter atualizado quando o código mudar.

---

## 1. Visão geral

O serviço é um **microserviço interno** da plataforma: recebe mensagens já
resolvidas pelo backend geral (`api`), que identificou o tenant a partir do
webhook e descriptografou as credenciais do provedor do tenant. O serviço
agrupa mensagens em rajada (debounce via
**Redis**), encaminha para um grafo de agentes de IA (**LangGraph**), persiste
o estado da conversa (**PostgreSQL**) e envia a(s) resposta(s) ao cliente
diretamente pela **Meta Cloud API** ou pela **Z-API**, usando as credenciais e
o `whatsapp_provider` recebidos na request.

O grafo é **genérico**: os agentes de cada tenant (nome, instruções, se é o
ponto de entrada, quais arquivos de base de conhecimento tem anexados) são
definidos pelo próprio escritório no painel (`apps/api`, tabela `agents`) e
chegam **em cada request** de `POST /messages` — este serviço nunca acessa o
Postgres principal (`advoxs`) pra resolver quem são os agentes, só o Postgres
próprio do checkpoint (`advoxs_agents`). O agente que recebe a primeira
mensagem de uma conversa nova é o **ponto de entrada** (`is_entry_point`); a
partir de uma transferência (`transfer_to_agent`), a conversa fica fixada no
agente de destino, persistido no estado (`current_agent_id`).

```
Cliente (WhatsApp) ──▶ Meta/Z-API ──webhook──▶ api (backend geral)
                                          │ resolve tenant_id + credenciais
                                          │ + carrega a lista de agentes do tenant
                                          ▼
                              POST /messages ──▶ FastAPI (api/routes.py)
                                                      │
                                                      ▼
                                            debounce (Redis, 12s por padrão)
                                                      │
                                                      ▼
                                  run_agent (LangGraph + Postgres checkpoint)
                                                      │
                                                      ▼
                                    agent_node (resolve o agente ativo
                                    de state["agents"] por current_agent_id,
                                    fallback pro ponto de entrada)
                                                      │
                                                      ▼
                                                 tool_node ──▶ (de volta ao agent_node)
                                                      │
                                                      ▼
                              respostas ──▶ WhatsAppClient ou ZApiClient
                                            (credenciais do tenant)
```

### Stack

| Camada             | Tecnologia                                        |
|--------------------|---------------------------------------------------|
| API HTTP           | FastAPI + Uvicorn                                 |
| Orquestração agent | LangGraph 1.2+ (`StateGraph`, `Command`)          |
| LLM                | OpenAI `gpt-5-mini-2025-08-07` via `langchain-openai` |
| Persistência conv. | PostgreSQL (`AsyncPostgresSaver` checkpointer)    |
| Buffer/debounce    | Redis (`redis.asyncio`)                           |
| Mensageria         | WhatsApp Cloud API (Meta) ou Z-API                 |
| RAG / retrieval    | API externa HTTP (`RAG_API_URL`)                  |
| Observabilidade    | Langfuse (callback handler) + Loguru              |
| Runtime            | Python 3.13, gerenciado por `uv`                  |

---

## 2. Estrutura de diretórios

```
api_agent/
├── main.py                     # Entrypoint: configura logging e sobe o Uvicorn
├── api/
│   └── routes.py               # Mensagens, contexto, resumos, documentos e deleção
├── agents/
│   ├── workflow.py             # Grafo LangGraph genérico: 2 nós (agent_node + tool_node), arestas fixas
│   ├── nodes.py                # agent_node (resolve o agente ativo do tenant) + tool_node
│   ├── tools.py                # Tools LangChain (retrieval por agente, transferência, envio de docs)
│   ├── helpers.py              # strip_messages: saneamento/recorte do histórico
│   └── registry.py             # AGENTS_REGISTRY (metadados das tools genéricas p/ endpoint /agents)
├── services/
│   ├── call_agent.py           # run_agent: compila o grafo e invoca com checkpoint
│   └── concat_messages.py      # debounce_messages: buffer de rajada via Redis
├── clients/
│   ├── whatsapp.py             # WhatsAppClient: envio de mensagens via Graph API (Meta)
│   ├── zapi.py                 # ZApiClient: envio de mensagens e documentos via Z-API
│   └── retrieval.py            # retrieval_sistema / retrieval_usuario (RAG externo)
├── core/
│   └── logging.py              # setup_logging: configuração do Loguru
├── tests/                      # Testes unitários e de integração (pytest)
├── docker-compose.yml          # api + postgres + redis
├── Dockerfile                  # Imagem Python 3.13 + uv + playwright/chromium
├── pyproject.toml              # Dependências (uv)
└── .env.example                # Variáveis de ambiente necessárias
```

---

## 3. API HTTP (`api/routes.py`)

A aplicação FastAPI expõe 6 endpoints. O objeto exportado é `app`.

**Autenticação (serviço interno):** se a env `AGENTS_API_KEY` estiver setada,
`POST /messages`, `DELETE /conversations/{thread_id}`, `POST` ou `PUT
/conversations/{thread_id}/context` e `POST /summaries` exigem o header
`Authorization: <AGENTS_API_KEY>` (valor cru, sem `Bearer`; comparação com
`secrets.compare_digest`). `GET /agents` não usa essa dependência. A rota de
documentos usa um token temporário próprio na URL, pois Meta/Z-API precisam
buscar o arquivo diretamente. Em development/test, a chave interna vazia
permite o modo local. Em production, a inicialização rejeita a ausência ou
valor de exemplo da chave. Consulte ../../docs/configuracao-producao.md.

### 3.1 `POST /messages` — Recebimento de mensagens (contrato interno)

Ponto de entrada principal. Chamado pelo fluxo `api`/`worker`, que **já
resolveu o tenant e o provedor** a partir do webhook, validou o estado da
conversa (`agent`, `human` ou `billing_gate`) e descriptografou as credenciais
do WhatsApp. Somente o estado `agent`, com saldo liberado, executa o grafo.

**Corpo esperado (JSON — modelo `IncomingMessage`):**

```jsonc
{
  "tenant_id": "uuid-do-escritorio",           // obrigatório
  "contact_phone_number": "5511999999999",     // obrigatório; cliente final
  "message": "texto da mensagem do cliente",   // opcional se houver attachments
  "attachments": [],                           // opcional
  "whatsapp_provider": "meta",                 // "meta" (default) ou "zapi"
  "phone_number_id": "1234567890",             // usado pelo provedor Meta
  "access_token": "EAAG...",                   // usado pelo provedor Meta
  "zapi_instance_id": "",                      // usado quando whatsapp_provider="zapi"
  "zapi_token": "",                            // usado quando whatsapp_provider="zapi"
  "zapi_client_token": "",                     // opcional na Z-API
  "send_to_whatsapp": true,                     // false pula o envio no provedor (playground/testes)
  "agents": [                                  // opcional, default [] — lista COMPLETA de agentes do tenant
    {
      "id": "uuid-do-agente",
      "name": "Secretária",
      "instructions": "texto livre — vira o system prompt do agente",
      "is_entry_point": true,
      "knowledge_base_file_ids": ["uuid-arquivo-1"],
      "reference_file_ids": []                 // opcional — subconjunto: cópias do pacote da especialidade
    }
  ]
}
```

`agents` é resolvido pelo chamador (`worker` para mensagens reais de WhatsApp,
`api` para playground/conversas de teste) a partir do Postgres principal — este
serviço **nunca** consulta esse banco diretamente. Sem `agents` (lista vazia),
o grafo cai no fallback "nenhum agente disponível" (ver §5.2) e devolve uma
mensagem de erro genérica, sem chamar o LLM.

**Regras de validação:**

- `message` vazio **e** sem `attachments` → `400 Mensagem inválida`.
- Campos obrigatórios ausentes → `422` (validação Pydantic).

**Fluxo interno:**

1. Monta o `thread_id = "{tenant_id}:{contact_phone_number}"` — chave de
   isolamento por tenant usada no debounce, no checkpoint do LangGraph e no
   escopo dos documentos de usuário no RAG.
2. **Debounce** (`debounce_messages`) — aguarda 12s por padrão, agrupando mensagens em
   rajada da mesma conversa. Se outra execução mais recente assumiu o buffer,
   retorna `202 Accepted` (`{"message": "Execução em andamento"}`) e encerra.
   Falha de Redis → `503`.
3. **Agente** (`run_agent`) — invoca o grafo com a mensagem consolidada.
4. **Envio** (só quando `send_to_whatsapp=true`, o default) — cada resposta
   gerada é enviada ao cliente pelo cliente Meta ou Z-API selecionado em
   `whatsapp_provider`, usando as credenciais recebidas na request. Com
   `send_to_whatsapp=false` este passo é pulado — usado pelo playground de
   admin (`apps/api`), que só quer as respostas de volta, sem canal.

**Resposta de sucesso (200):**

```json
{
  "responses": ["resposta 1", "resposta 2"],
  "tokens_used": 1234,
  "tokens_input": 1000,
  "tokens_output": 234,
  "current_agent": "Condominial",
  "current_agent_id": "uuid-do-agente",
  "delivery_failures": [],
  "documents": [],
  "urgency": null
}
```

`urgency`: motivo da última chamada a `sinalizar_urgencia` nesta execução
(ou `null`). O chamador grava em `conversations.urgent_*`. O campo legado
`urgency_keywords` ainda é aceito durante o rollout, mas é ignorado: a
detecção direta por palavras acontece no API/worker e usa a lista própria do
agente responsável pela conversa.

Todas as respostas geradas são devolvidas ao chamador (`worker`) para
persistência em `messages`. `tokens_used` é a soma de tokens (input+output)
das mensagens de IA da execução — incluindo as chamadas intermediárias com
tool_calls — obtida do `usage_metadata` do langchain-openai
(`sum_usage_breakdown` em `services/call_agent.py`). `tokens_input` e
`tokens_output` são o mesmo consumo separado por prompt/completion — auditoria
e insumo da ponderação de créditos no chamador (`tokens_used` continua sendo o
total, por compatibilidade). O `worker` converte em créditos (ceil,
`CREDIT_TOKENS_PER_CREDIT`) e debita do tenant.

`current_agent` é o **nome** do agente que respondeu por último nesta execução
(ex: `"Secretária"`, `"Condominial"`, ou qualquer nome que o tenant tenha dado
ao próprio agente) — resolvido em `run_agent` (`services/call_agent.py`)
buscando `current_agent_id` (campo do estado do grafo, `None` antes de
qualquer transferência) na lista `agents` recebida na request; `None` quando
não há correspondência. O campo mantém o nome de sempre (`current_agent`), só
o valor deixou de ser a chave interna de um nó fixo — isso evita qualquer
mudança de contrato no playground de admin (`apps/api`/`apps/web`), que já
exibe esse valor como a tag do agente ativo na conversa.

**Erros:** `202` (execução concorrente), `400` (validação), `403` (API key),
`422` (payload), `503` (Redis), `500` (erro no agente).

> ⚠️ **Observação sobre anexos:** quando há `attachments` e `message` está vazio,
> a mensagem enviada ao agente vira `str(attachments)`.

### 3.2 `GET /agents` — Listagem de ferramentas genéricas

Retorna `AGENTS_REGISTRY` (ver `agents/registry.py`): metadados das **tools
genéricas** do grafo (as mesmas para todo tenant) — não confundir com a
listagem de agentes de um tenant específico, que vive na tabela `agents` do
`api` e é exposta por `GET /api/v1/agents` (rota diferente, em outro serviço).
Desde a introdução dos agentes por tenant, não existe mais uma lista fixa de
"agentes da plataforma" pra retornar aqui.

```json
{
  "tools": [
    { "name": "buscar_base_conhecimento_agente", "description": "..." },
    { "name": "bucar_base_conhecimento_usuario", "description": "..." },
    { "name": "transfer_to_agent", "description": "..." }
  ]
}
```

### 3.3 `DELETE /conversations/{thread_id}` — Apagar conversa

Remove o histórico persistido de uma conversa no checkpointer do LangGraph
(Postgres). `thread_id` == `conversation_id`.

**Resposta:** `{ "deleted": "<thread_id>" }` · Erros → `500`.

### 3.4 `POST /conversations/{thread_id}/context` — Anexar contexto ao checkpoint

Anexa mensagens ao checkpoint do LangGraph **sem rodar o grafo** (sem LLM, sem
débito de créditos). Usado pra manter a memória do agente durante o takeover
humano: quando a IA reassume, o histórico contém o que atendente e contato
conversaram.

- Auth: mesma API key de serviço (`Authorization: <AGENTS_API_KEY>`).
- Body: `{"messages": [{"role": "contact" | "attendant", "content": "..."}]}`
  (mínimo 1 mensagem).
- Mapeamento: `contact` → `HumanMessage`; `attendant` → `AIMessage` (o
  atendente fala pelo escritório).
- Resposta: `200 {"added": <n>}`. `messages` vazio ou `role` inválido → 422.
  Falha de checkpoint → 500.
- Implementação: `services/update_context.py` (`aupdate_state` com o reducer
  do campo `messages` do estado, `operator.add` — ver §sobre o State).

### 3.5 `PUT /conversations/{thread_id}/context` — Substituir o checkpoint

Apaga o checkpoint atual e o reconstrói com o histórico persistido recebido no
body. O worker usa esta rota quando descarta uma resposta produzida antes de
uma nova mensagem do contato, para que uma resposta não enviada não fique na
memória do agente.

- Auth: mesma API key de serviço (`Authorization: <AGENTS_API_KEY>`).
- Body: `{"messages": [{"role": "contact" | "attendant", "content": "..."}]}`;
  aceita lista vazia.
- Resposta: `200 {"replaced": <n>}`. `role` inválido → 422; falha de
  checkpoint → 500.

### 3.6 `POST /summaries` — Resumir uma conversa

Recebe `{"messages": [{"sender_type": "contact", "content": "..."}]}` e
gera um resumo diretamente com o LLM, sem executar o grafo nem alterar o
checkpoint. Retorna `summary`, `tokens_used`, `tokens_input` e
`tokens_output`, usados pelo `api` para persistir o resumo e cobrar o consumo.
Lista vazia retorna `400`; falha do modelo retorna `500`.

### 3.7 `GET /generated-documents/{doc_id}` — Entregar PDF gerado

Serve o PDF criado pelas tools de documento. A rota não exige a API key
interna porque Meta/Z-API precisam buscar o arquivo pela URL pública, mas
exige o parâmetro `token` aleatório emitido durante a geração. O token e o
arquivo expiram em 24 horas; token ausente, incorreto, expirado ou documento
inexistente retornam o mesmo `404`, sem revelar qual validação falhou. O PDF e
seus metadados de vínculo com o tenant/conversa ficam no volume privado e são
gravados de forma atômica. Durante o primeiro deploy, links criados pela versão
anterior continuam disponíveis somente pelo restante da retenção original de
24 horas, evitando perder entregas que já estavam pendentes.

---

## 4. Camada de serviços

### 4.1 `services/call_agent.py` — `run_agent(...)`

Compila o grafo com um checkpointer Postgres e o invoca.

```python
async def run_agent(
    message: str,
    conversation_id: str,
    attachments: list = [],
    number_whatsapp: str | None = None,
    db_uri: str = DB_URI,
    num_before_messages: int = 60,   # nº de mensagens de histórico enviadas ao LLM
    extra_data: dict = {},
) -> tuple[list[str], int, str]:
```

- Cria `config = {"configurable": {"thread_id": conversation_id}, "callbacks": [langfuse_handler]}`.
  **O `thread_id` é o `conversation_id`** — é a chave de isolamento/continuidade
  da conversa. No fluxo atual, a rota passa como `conversation_id` o valor
  composto `"{tenant_id}:{contact_phone_number}"`, garantindo isolamento por
  tenant no checkpoint e no RAG de documentos do usuário.
- `AsyncPostgresSaver.from_conn_string(db_uri)` + `await checkpointer.setup()`
  (cria tabelas se não existirem) → `graph.compile(checkpointer=...)`.
- Lê o estado anterior (`aget_state`) para saber quantas mensagens já existiam
  (`prior_count`) e assim isolar apenas as **novas** mensagens geradas nesta
  execução.
- Invoca o grafo com a `HumanMessage` nova.
- **Retorno:** tupla `(answers, usage, current_agent)`:
  - `answers`: lista com os `content` de todas as `AIMessage` novas e não-vazias.
    Pode conter mais de uma mensagem (ex.: despedida de transferência + resposta
    do especialista).
  - `usage`: dict `{"input_tokens", "output_tokens", "total_tokens"}` com a soma
    de tokens da execução (`sum_usage_breakdown`).
  - `current_agent`: nome do agente ativo no estado (`"agente_secretaria"` ou um
    dos 3 especialistas, obtido de `response.get("current_specialist")`; padrão
    é `"agente_secretaria"` se indefinido).

`DB_URI` é montado como:
`postgresql://postgres:{POSTGRES_PASSWORD}@{DATABASE_HOST}:{DATABASE_PORT}/postgres`.

### 4.2 `services/concat_messages.py` — `debounce_messages(...)`

Implementa **debounce de rajada de mensagens** com Redis, para lidar com o
usuário que manda várias mensagens curtas seguidas no WhatsApp.

```python
async def debounce_messages(
    message: str,
    conversation_id: str,
    redis_host=..., redis_port=...,
    debounce_seconds: int | None = None,
) -> dict
```

**Mecânica:**

1. Gera um `exec_id` (UUID) único para esta chamada.
2. Faz `RPUSH` da mensagem em `whatsapp:buffer:{conversation_id}` e grava
   `exec_id` em `whatsapp:timer:{conversation_id}` (com TTL).
3. Dorme `debounce_seconds`.
4. Ao acordar, lê `whatsapp:timer:{conversation_id}`:
   - Se o valor **não é** o próprio `exec_id`, significa que outra mensagem
     chegou depois e assumiu o processamento → retorna
     `{"combined_message": None, "other_exec_is_running": True}`.
   - Se **é** o próprio `exec_id` → drena o buffer (`LRANGE` + `DELETE`),
     concatena as mensagens com `\n` e retorna
     `{"combined_message": "...", "other_exec_is_running": False}`.

**Retorno:**

```python
{"combined_message": str | None, "other_exec_is_running": bool}
```

> Esse padrão garante que, numa rajada, **apenas a última** chamada processa o
> lote completo; as anteriores retornam cedo com `202`.

---

## 5. O grafo de agentes (LangGraph)

### 5.1 Estado (`agents/workflow.py`)

```python
class State(TypedDict):
    messages: Annotated[list[AnyMessage], operator.add]  # histórico acumulado
    attachments: list
    conversation_id: str
    num_before_messages: int  # janela de histórico
    current_agent_id: str | None  # agente fixado (id na lista `agents`)
    receptive_message_specialist: bool  # flag "primeira resposta"
    agents: list[
        dict
    ]  # agentes do tenant (id, name, instructions, is_entry_point, knowledge_base_file_ids)
```

- `messages` usa o reducer `operator.add` → cada execução do `agent_node`
  **acrescenta** mensagens.
- `current_agent_id` é a chave de roteamento: quando aponta pra um id presente
  em `agents`, a próxima execução resolve esse agente como ativo; quando `None`
  ou aponta pra um id que não existe mais em `agents` (agente apagado,
  checkpoint anterior a esta migração), cai no fallback do agente com
  `is_entry_point=True`.
- `agents` chega em cada request via `POST /messages` — o `agents` service
  nunca resolve essa lista por conta própria.
- `receptive_message_specialist` sinaliza que é a **primeira** vez que o
  agente ativo assume (fica `True` só depois de uma transferência), para que
  ele se apresente. O ponto de entrada nunca recebe esse tratamento.

### 5.2 Nós

| Nó           | Papel                                                                      |
|--------------|-----------------------------------------------------------------------------|
| `agent_node` | Genérico: resolve o agente ativo (`current_agent_id`, fallback pro ponto de entrada), monta o prompt a partir de `agents[i]["instructions"]`, faz `model.bind_tools([...])` e `ainvoke`. |
| `tool_node`  | Executa as tool calls e atualiza o estado — o mesmo nó de sempre, agora com injeção genérica por agente (ver §5.4). |

Não existem mais nós fixos por especialista — um único `agent_node`
representa qualquer agente do tenant, resolvido dinamicamente a partir de
`state["agents"]`. Se `state["agents"]` estiver vazia ou sem nenhum agente
marcado como ponto de entrada (bug do chamador — todo tenant deveria ter ≥1
agente), o `agent_node` devolve uma mensagem de erro genérica sem chamar o LLM.

`agent_node`, por execução:
1. Resolve o agente ativo (`current`, fallback pro ponto de entrada).
2. Recorta o histórico com `strip_messages(state["messages"], num_before_messages)`.
3. Monta a lista de tools (`transfer_to_agent`, `buscar_base_conhecimento_agente`,
   `bucar_base_conhecimento_usuario`) e faz `bind_tools`+`ainvoke`.
4. Se o modelo chamou tools → `Command(goto="tool_node")`; senão →
   `Command(goto=END)`. Em ambos os casos, `current_agent_id` é sempre
   gravado no `update`.

**Injeção de "primeira resposta":** quando `receptive_message_specialist` é
`True` **e** o agente ativo não é o ponto de entrada, o prompt recebe uma
instrução extra pedindo que o agente se apresente e assuma o atendimento;
depois a flag é zerada. O ponto de entrada nunca recebe essa instrução, mesmo
que a flag venha `True` por engano no estado.

**Regra de urgência (`_URGENCY_RULE`):** colocada no **início** do prompt de
todo agente (no fim, o modelo a ignorava ao transferir). Lista as situações
urgentes e manda chamar `sinalizar_urgencia` antes de responder ou transferir,
depois avisar o cliente que a equipe foi notificada. Essa análise contextual
é independente das palavras usadas pela detecção direta.

**Injeção da regra de continuidade (`_CONTINUITY_RULE`):** diferente das
injeções acima (condicionais), esta é concatenada **incondicionalmente** a
`prompt = current["instructions"]`, pra todo agente, em toda execução —
instrui a nunca repetir uma pergunta cuja resposta já esteja no histórico
(pelo cliente, pelo próprio agente, ou por outro agente antes de uma
transferência). Corrige um bug real de produto: os prompts padrão dos 3
especialistas tinham "peça uma descrição breve do problema" como primeiro
passo da própria triagem, repetindo o que a secretária já tinha perguntado
antes de transferir (ver `app/services/default_agents.py` no `apps/api`,
corrigido à parte, e a migration `0029` que faz o backfill nos tenants já
provisionados). Por estar no código do `agents` (não no `instructions` do
tenant), vale pra todo tenant automaticamente, sem depender de nenhum
backfill de dado.

**Despedida de transferência:** quando o modelo chama `transfer_to_agent` sem
texto próprio, injeta-se uma `AIMessage` do tipo _"um momento... vou te
passar pra(o) X agora"_ (`X` = nome do agente de destino) antes de ir pro
`tool_node` — se aplica a **qualquer** agente.

### 5.3 Roteamento

```python
graph.add_edge(START, "agent_node")
graph.add_edge("tool_node", "agent_node")
```

Sem arestas condicionais: como existe só um nó de agente, toda execução
começa em `agent_node` e todo resultado de tool volta pra `agent_node`, que
resolve de novo o agente ativo a partir do estado (já atualizado pela
tool, se houve transferência).

**Ciclo típico de transferência:**

```
START → agent_node (ponto de entrada) → (transfer_to_agent) → tool_node
      → (current_agent_id agora setado) → agent_node (agente de destino) → END
```

### 5.4 `tool_node` (`agents/nodes.py`)

- Lê `tool_calls` da última mensagem.
- Para cada call, resolve a tool pelo nome (`tools` de `agents/tools.py`) e faz
  `await tool.ainvoke(args)`.
- **Injeção de `conversation_id` do estado (segurança multi-tenant):** para as
  tools em `STATE_SCOPED_TOOLS` (`bucar_base_conhecimento_usuario`,
  `buscar_base_conhecimento_agente`), o `conversation_id` recebido do LLM em
  `tool_call["args"]` é **sempre sobrescrito** por `state["conversation_id"]`
  antes do `ainvoke`.
- **Injeção de `knowledge_base_file_ids` do agente ativo:** para
  `buscar_base_conhecimento_agente`, resolve o agente ativo
  (`state["current_agent_id"]`) em `state["agents"]` e sobrescreve
  `knowledge_base_file_ids` com os arquivos de KB anexados a ele — o LLM nunca
  escolhe quais arquivos são consultados. `reference_file_ids` (cópias do pacote
  da especialidade: legislação e jurisprudência) é injetado junto; quando o
  agente tem os dois tipos, a tool faz duas buscas ao mesmo tempo e devolve
  primeiro os trechos do escritório, para as leis não tomarem o lugar deles.
  Arquivos da pasta F ("não selecionáveis") nunca chegam nessas listas
  (`worker` e `api` os excluem). Ver `docs/arvore-base-de-conhecimento.md`.
- **Injeção de `valid_agent_ids`:** para `transfer_to_agent`, sobrescreve
  `valid_agent_ids` com os ids reais de `state["agents"]` — a tool recusa a
  transferência se o `agent_id` escolhido pelo LLM não estiver nessa lista.
- O LLM nunca decide de fato nenhum desses valores — evita que uma mensagem
  maliciosa induza a tool a vazar dado de outro tenant/agente.
- Se a tool retorna um `Command` (caso de `transfer_to_agent`), aplica o
  `update` ao estado (seta `current_agent_id`) e emite uma `ToolMessage`
  vazia.
- Caso contrário, emite uma `ToolMessage` com o resultado stringificado.

- As chamadas da mesma rodada rodam ao mesmo tempo (`asyncio.gather`); o
  pós-processamento (fontes, `Command`, `ToolMessage`) segue a ordem das chamadas.

### 5.4.1 Busca automática (`agents/auto_search.py`)

Com `AGENTS_AUTO_SEARCH=true` (padrão), a cada mensagem do cliente com conteúdo

# Trava contra PDF duplicado na mesma conversa (segundos; 0 desliga)
DOCUMENT_COOLDOWN_SECONDS=600
o `agent_node` monta ele mesmo, sem chamar o modelo, as buscas que faltam no turno
e manda para o `tool_node`; na volta, o modelo responde já com os resultados no
histórico (`_AUTO_SEARCH_RULE` no prompt).

- **Texto da busca:** o que o cliente escreveu desde a última resposta do agente
  (mensagens em rajada e o pedido feito junto com um documento de leitura demorada),
  sem as notas do sistema entre colchetes. Até 1.500 caracteres.
- **Quando não busca:** mensagem trivial (até 3 palavras, sem `?` e sem número, como
  "ok" ou "obrigado").
- **Documento do cliente:** uma vez por mensagem do cliente, se há a nota
  `[Documento recebido e processado` no histórico; depois de uma transferência, o
  especialista usa o resultado da recepção (a pergunta é a mesma).
- **Base do agente:** uma vez por agente no turno, se ele tem arquivos; a busca da
  recepção não vale pelo especialista.
- As chamadas montadas pelo código têm id `auto-search-…`; as de turnos anteriores
  saem do contexto (`drop_previous_turns`), para não ocupar a janela de
  `num_before_messages` nem gastar tokens.
- Com `AGENTS_AUTO_SEARCH=false`, volta a busca forçada (`tool_choice`) só na
  primeira resposta do especialista.

### 5.5 `strip_messages` (`agents/helpers.py`)

Sanitiza e recorta o histórico antes de mandar ao LLM. Responsabilidades:

- Reconstrói mensagens limpas por tipo (human/ai/system/tool).
- **Fecha tool calls pendentes**: para cada `AIMessage` com `tool_calls` que não
  tenha a `ToolMessage` correspondente, injeta um placeholder vazio — evita erro
  da OpenAI de "tool_call sem resposta".
- Recorta às últimas `num_before_messages` mensagens, **sem cortar no meio de um
  bloco de tool** (retrocede até uma fronteira segura).

---

## 6. Ferramentas (`agents/tools.py`)

| Tool                                                          | Tipo   | Função                                                                 |
|----------------------------------------------------------------|--------|------------------------------------------------------------------------|
| `transfer_to_agent(agent_id, valid_agent_ids)`                  | sync   | Retorna `Command` que seta `current_agent_id` e `receptive_message_specialist=True` — só se `agent_id` estiver em `valid_agent_ids` (injetado pelo `tool_node`). |
| `buscar_base_conhecimento_agente(query, conversation_id, knowledge_base_file_ids)` | async | RAG restrito aos arquivos de KB anexados ao agente ativo (injetados pelo `tool_node`), via `/retrieval/users` com `conversation_id="kb"` + `doc_ids`. A base pode ter contratos e documentos de clientes, não só material institucional: o agente busca nela antes de pedir um documento ao cliente (`_KNOWLEDGE_BASE_RULE` em `agents/nodes.py`). Sem arquivo ou resultado, usa seu conhecimento nativo. |
| `bucar_base_conhecimento_usuario(query, conversation_id, has_contact_documents)` | async | RAG nos documentos que o próprio contato enviou na conversa (base pessoal, por `conversation_id`). A descrição manda usar sempre que houver documento do contato e a pergunta puder estar nele, antes de dizer que não encontrou ou de pedir o arquivo. `has_contact_documents` é injetado pelo `tool_node` (nota `[Documento recebido e processado` no histórico): sem documento, devolve `no_documents` sem chamar o `api_rag`. Devolve `{status, results, guidance}` com `found`, `empty`, `no_documents` ou `unavailable`, como a busca do escritório. |
| `sinalizar_urgencia(motivo)`                                    | sync   | Vinculada a todos os agentes, inclusive o ponto de entrada. Retorna `Command` que acumula `{"reason"}` em `urgency_flags` (reducer `operator.add`); `run_agent` fatia só os desta execução e devolve o último motivo como `urgency`. |
| `solicitar_atendimento_humano(motivo, requesting_agent_id)` | sync | Registra o pedido de atendimento pela equipe (`human_requests`), sem transferir de agente nem pausar a IA. Ao cliente, o agente diz que o caso foi encaminhado ao **advogado responsável** — nunca "atendimento humano" (regra em `agents/legal_safety.py`). `requesting_agent_id` é injetado pelo `tool_node`. |
| `fazer_contrato`/`fazer_multa`/`fazer_advertencia`/`fazer_oficio`/`enviar_edital_convocacao`/`enviar_aviso` | async | Geram um documento (draft LLM -> LaTeX -> PDF, ver `clients/document_generation.py`) e entregam via `Command` que atualiza `generated_documents` no estado — quem de fato envia pelo WhatsApp/Z-API é `api/routes.py`. O PDF fica em volume privado e o link exige token temporário. Custo fixo de `DOCUMENT_GENERATION_CREDIT_COST` créditos cada. |

A lista `tools` exportada (usada pelo `tool_node`) contém as 3 primeiras da
tabela. As 6 tools de documento não entram nela — são bindadas por
`agent_node` (`agents/nodes.py`) direto no `tools_for_agent` de cada
execução, condicionadas a `not is_entry_point`: o ponto de entrada (a
"secretária", por padrão) só faz triagem/transferência; gerar documento é
só pros demais agentes, por ora — decisão de produto, não limitação
técnica.

`transfer_to_agent`/`buscar_base_conhecimento_agente` substituem, respectivamente,
a antiga `transfer_to_specialist` (valores fixos `agente_condominial`/
`agente_contratos`/`agente_direito_consumidor`) e as antigas 3 tools de
categoria (`bucar_base_conhecimento_condominial/contratos/direito_consumidor`)
+ `buscar_base_conhecimento_escritorio` — generalizadas pra funcionar com
qualquer agente que o tenant tenha criado, em vez de um conjunto fixo de 4
agentes da plataforma.

Para `bucar_base_conhecimento_usuario`, `buscar_base_conhecimento_agente` e
`transfer_to_agent`, os campos que o LLM "preenche" na chamada
(`conversation_id`, `has_contact_documents`, `knowledge_base_file_ids`,
`valid_agent_ids`) existem na
assinatura só para permitir a injeção — o `tool_node` **sempre** sobrescreve
esses valores a partir do estado real antes de invocar (ver §5.4). Isso é o
que garante isolamento de tenant/agente: o LLM nunca controla de fato qual
tenant/conversa/base de conhecimento é consultada, nem qual agente é um
destino válido de transferência.

> ⚠️ **Pontos de atenção para integração:**
> - Há **typos intencionais** mantidos por compatibilidade: `bucar_...` (função)
>   e `convesation_id` (campo do form no upload).

### RAG externo (`clients/retrieval.py`)

Fazem `POST` para uma API externa e retornam a lista `data["results"]`. Nos
retrievals do escritório e dos documentos do contato, uma lista vazia significa
que a consulta terminou sem conteúdo relevante; falhas HTTP ou de conexão
levantam `RetrievalUnavailableError`, que a tool converte em uma instrução
segura (no do contato: não dizer que a informação não consta no documento). Só o
client legado de sistema ainda mantém o fallback `[]` em caso de erro.

| Função               | Endpoint                          | Payload                                        |
|----------------------|-----------------------------------|------------------------------------------------|
| `retrieval_usuario`  | `POST {RAG_API_URL}/retrieval/users`  | `{"tenant_id": <tenant>, "conversation_id": <contato>, "message": <query>}` |
| `retrieval_escritorio` | `POST {RAG_API_URL}/retrieval/users` | `{"tenant_id": <tenant>, "conversation_id": "kb", "message": <query>, "doc_ids": [...]}` — `doc_ids` opcional |

`retrieval_usuario` recebe o `thread_id` composto (`"{tenant_id}:{contact_phone_number}"`)
e o divide no primeiro `:` para enviar `tenant_id` e `conversation_id` separados —
contrato multi-tenant do `api_rag` (ver `apps/api_rag/API.md` §3.7).

`retrieval_escritorio` também recebe o `thread_id` composto, mas usa só a
parte do `tenant_id` (via `partition(":")`) — a busca é sempre feita com o
`conversation_id` reservado `"kb"` (constante `KB_CONVERSATION_ID`), que é o
marcador usado pela ingestão da base de conhecimento do escritório (worker do
monorepo, fora deste microserviço). `doc_ids`, quando informado por
`buscar_base_conhecimento_agente` (ver §6), restringe a busca aos arquivos
anexados ao agente ativo; omitido, busca em todo o pool de KB do tenant.

A regra permanente adicionada ao prompt trata a base como complemento opcional:
conteúdo recuperado tem prioridade; sem arquivos ou hits, o agente responde com
conhecimento nativo; em indisponibilidade técnica, também pode responder, mas
não pode afirmar que consultou ou encontrou informação nos documentos.

`retrieval_sistema` (busca por categoria na base do sistema/plataforma) ainda
existe no arquivo mas ficou **sem nenhuma tool que a chame** desde que os 3
agentes fixos de categoria foram substituídos por `buscar_base_conhecimento_agente`
— candidata a remoção numa limpeza futura, fora do escopo desta mudança.

Header: `Authorization: {RAG_API_KEY}`. Timeout: 30s.

---

## 7. Clientes WhatsApp (`clients/whatsapp.py` e `clients/zapi.py`)

`WhatsAppClient` — cliente `httpx.AsyncClient` para enviar mensagens via
**WhatsApp Cloud API** (Graph API da Meta). As credenciais são **por tenant** e
chegam no construtor (vindas da request): o serviço não armazena token de
nenhum tenant.

- Suporta uso como async context manager
  (`async with WhatsAppClient(phone_number_id, access_token) as c:`) ou
  instância simples (cria o client sob demanda em `_get_client`).
- `_safe_request` centraliza tratamento de erro (timeout, conexão, HTTP) e
  **nunca levanta** — retorna `{"success", "data", "error"}`.
- **Métodos principais:**

```python
await client.send_text_message(to, text)
# POST {GRAPH_API_BASE_URL}/{GRAPH_API_VERSION}/{phone_number_id}/messages
# payload: {"messaging_product": "whatsapp", "to": to, "type": "text", "text": {"body": text}}
# header:  {"Authorization": "Bearer <access_token>"}

await client.send_document_message(to, link, filename=None, caption=None)
# type "document" com link — para o agente enviar PDFs/documentos gerados.
```

`ZApiClient` oferece a mesma interface pública e usa `instance_id`,
`instance_token` e `client_token` recebidos na request. A rota escolhe o cliente
por `whatsapp_provider`; ambos retornam o formato
`{"success", "data", "error"}` e possuem retry para falhas transitórias.

---

## 8. Configuração — variáveis de ambiente

Todas carregadas via `python-dotenv` (`.env`). Ver `.env.example`:

```dotenv
# RAG / Retrieval
RAG_API_URL=
RAG_API_KEY=

# Redis (debounce / buffer de mensagens)
REDIS_HOST=redis
REDIS_PORT=6379
REDIS_PASSWORD=

# PostgreSQL (checkpoint do LangGraph)
POSTGRES_PASSWORD=
DATABASE_HOST=postgres
DATABASE_PORT=5432

# OpenAI (LLM dos agentes)
OPENAI_API_KEY=
# Modelo dos agentes (padrão gpt-6.1-terra; gpt-5-mini desligado em 2026-12-11)
AGENTS_LLM_MODEL=gpt-6.1-terra
# Raciocínio (gpt-6.1-terra só aceita ferramentas com none)
AGENTS_LLM_REASONING_EFFORT=none

# Auth interna (chamadas do `api` → este serviço)
AGENTS_API_KEY=

# Busca automática nas bases antes de a IA responder (padrão true, ver §5.4.1)
AGENTS_AUTO_SEARCH=true

# WhatsApp Cloud API (credenciais por tenant chegam em cada request)
GRAPH_API_BASE_URL=https://graph.facebook.com
GRAPH_API_VERSION=v23.0

# Langfuse (observabilidade — opcional)
LANGFUSE_SECRET_KEY=
LANGFUSE_PUBLIC_KEY=
LANGFUSE_BASE_URL=

# Logging
LOG_LEVEL=INFO          # default INFO
LOG_FILE=logs/api.log   # se setado, ativa arquivo com rotação 10MB / retenção 7d
```

| Variável | Onde é usada | Obrigatória |
|----------|--------------|-------------|
| `OPENAI_API_KEY` | `ChatOpenAI` (nodes.py) | Sim |
| `POSTGRES_PASSWORD`, `DATABASE_HOST`, `DATABASE_PORT` | `DB_URI` (call_agent.py) | Sim |
| `REDIS_HOST`, `REDIS_PORT`, `REDIS_PASSWORD` | debounce (concat_messages.py) | Sim (para `POST /messages`) |
| `RAG_API_URL`, `RAG_API_KEY` | retrieval (clients/retrieval.py) | Sim (para tools de conhecimento) |
| `AGENTS_API_KEY` | auth interna (api/routes.py) | Não (sem ela, auth desligada — só dev) |
| `GRAPH_API_BASE_URL`, `GRAPH_API_VERSION` | envio via Graph API (clients/whatsapp.py) | Não (defaults: `https://graph.facebook.com` / `v23.0`) |
| `LANGFUSE_*` | callback de tracing | Não (degradação) |
| `LOG_LEVEL`, `LOG_FILE` | logging | Não |

---

## 9. Execução

### Local (uv)

```bash
uv sync
uv run uvicorn main:app --host 0.0.0.0 --port 8082
# main.py também roda com reload=True se executado diretamente: uv run python main.py
```

### Docker Compose

Sobe `api` (porta 8082) + `postgres:17` (5432) + `redis:8` (6379), com
healthchecks e volumes persistentes:

```bash
docker compose up --build
```

> O `Dockerfile` instala `playwright + chromium` (dependência ainda não usada no
> código de agente atual — provavelmente reservada para geração/render de
> documentos).

### Testes

```bash
uv run pytest            # configurado em pyproject.toml (asyncio_mode=auto, testpaths=tests)
```

`test_agents.py` (raiz) é um **script manual** de invocação do grafo contra um
Postgres real (não é teste automatizado do pytest).

---

## 10. Como integrar em outro projeto

Dependendo do nível de acoplamento desejado:

### Opção A — Consumir via HTTP (menor acoplamento, recomendado)

Trate este serviço como um microsserviço interno. O projeto integrador (`api`):

1. Recebe o webhook da Meta ou Z-API, resolve `tenant_id`, provedor e credenciais e chama
   `POST /messages` com o payload da seção 3.1 (header
   `Authorization: <AGENTS_API_KEY>`).
2. Usa o endpoint de contexto para sincronizar mensagens do takeover humano.
3. Usa `POST /summaries` para o resumo sob demanda e
   `DELETE /conversations/{thread_id}` para resetar conversas.

O serviço cuida de debounce, estado e envio das respostas pelo provedor
selecionado; o integrador persiste o resultado e contabiliza créditos.

### Opção B — Importar o grafo como biblioteca (maior acoplamento)

Para embutir a lógica de agentes sem o servidor HTTP:

```python
from services.call_agent import run_agent

respostas: list[str] = await run_agent(
    message="texto do usuário",
    conversation_id="id-unico-da-conversa",  # vira o thread_id do checkpoint
    attachments=[],
    num_before_messages=60,
)
```

Requisitos mínimos para a Opção B:
- Postgres acessível (`DB_URI`) — o checkpoint é obrigatório; `run_agent`
  sempre compila o grafo com um `AsyncPostgresSaver`.
- `OPENAI_API_KEY` e, se as tools de conhecimento forem usadas,
  `RAG_API_URL`/`RAG_API_KEY`.
- Redis e WhatsApp **não** são necessários nesta opção (só a rota `POST /messages` os usa).

### Pontos de contrato importantes

- **`thread_id` = `"{tenant_id}:{contact_phone_number}"`**: é a chave de
  continuidade e de isolamento por tenant da conversa (checkpoint, debounce e
  RAG de documentos do usuário). O integrador deve garantir estabilidade desses
  dois valores por cliente.
- **Estado persistente**: as conversas ficam no Postgres indefinidamente até um
  `DELETE`. Planeje uma política de retenção/limpeza.
- **Respostas múltiplas**: `run_agent` retorna uma **lista** de strings; envie
  todas ao cliente na ordem.
- **Instruções são dados do tenant**: o comportamento de cada agente vem do
  campo `instructions` enviado em `POST /messages`. O serviço acrescenta regras
  fixas de execução, como `_CONTINUITY_RULE`, mas não mantém prompts individuais
  em arquivos por agente.

---

## 11. Débitos técnicos / atenção (para o integrador)

- Nome com typo preservado por compatibilidade:
  `bucar_base_conhecimento_usuario`.
- `retrieval_sistema` (`clients/retrieval.py`) ficou sem chamador desde que os
  3 agentes fixos de categoria foram substituídos por
  `buscar_base_conhecimento_agente` — candidata a remoção.
- `run_agent` usa argumentos default mutáveis (`attachments=[]`,
  `extra_data={}`) — não os mutar dentro da função.
- `main.py` sobe com `reload=True` (modo desenvolvimento). Em produção use o
  comando do Dockerfile/compose.

---

## 12. Referência rápida de endpoints

| Método | Rota                            | Descrição                                    | Sucesso | Erros                |
|--------|---------------------------------|----------------------------------------------|---------|----------------------|
| POST   | `/messages`                     | Mensagem do cliente (contrato interno, via `api`) | 200 | 202/400/403/422/503/500 |
| GET    | `/agents`                       | Lista agentes e ferramentas                  | 200     | —                    |
| GET    | `/generated-documents/{doc_id}?token=...` | Entrega temporária de PDF gerado por tool | 200 | 404 |
| DELETE | `/conversations/{thread_id}`    | Apaga histórico da conversa                  | 200     | 403/500              |
| POST   | `/conversations/{thread_id}/context` | Anexa mensagens ao checkpoint sem executar a IA | 200 | 403/422/500 |
| PUT    | `/conversations/{thread_id}/context` | Substitui o checkpoint pelo histórico persistido | 200 | 403/422/500 |
| POST   | `/summaries`                    | Gera resumo sem alterar o checkpoint         | 200     | 400/403/422/500      |
