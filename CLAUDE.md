# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Guia de contexto e convenções do projeto para o Claude Code e demais colaboradores.

## Estado atual do repositório

**Configuração de produção:** os quatro serviços Python validam os segredos
na inicialização quando `APP_ENV=production`. O Compose base fixa esse ambiente;
o override local usa development. Integrações Meta, Stripe e Stripe Connect
podem ser desabilitadas explicitamente, bloqueando suas rotas. O deploy valida
as novas imagens antes de parar os serviços. Consulte
`docs/configuracao-producao.md` para a matriz de chaves e preparação do servidor.

O núcleo da plataforma está **implementado**. Os cinco serviços do monorepo participam do fluxo operacional e os serviços `agents` e `api_rag` já operam com isolamento por tenant.

| Serviço | Estado | Responsabilidade atual |
|---|---|---|
| `apps/web` | Implementado | Cadastro, autenticação, dashboard, conversas reais e de teste, takeover humano, agentes, base de conhecimento, WhatsApp Meta/Z-API, créditos, cobrança do cliente final, onboarding, perfil e administração da plataforma. |
| `apps/api` | Implementado | API multi-tenant, JWT, RLS, webhooks Meta/Z-API/Stripe, conversas, agentes, arquivos, billing, perfil, dashboard e rotas administrativas. |
| `apps/worker` | Implementado | Processamento assíncrono de mensagens e arquivos, billing gate, consumo de créditos, integração com `agents`/`api_rag` e retries. |
| `apps/agents` | Implementado | Agentes dinâmicos por tenant, LangGraph, memória em checkpoint, tools, resumos, geração de documentos, debounce e entrega por Meta ou Z-API. |
| `apps/api_rag` | Implementado | Ingestão PDF/DOCX/TXT e busca híbrida no Qdrant, sempre filtradas por tenant. |

Funcionalidades **parciais** ou com trabalho de robustez permanecem registradas nas seções de pendências e em `docs/sugestoes-chatgpt-2026-09-21.md`. Entre elas estão o fluxo comercial completo de planos da própria plataforma, permissões além de `admin`, proteção e entrega de documentos gerados, recuperação durável de falhas e maior cobertura de testes de integração. Os arquivos em `docs/superpowers/specs` e `docs/superpowers/plans` são registros históricos das decisões; use o código e a documentação atual como fonte do comportamento vigente.

Documentação técnica: `apps/agents/API_AGENTS.md` e `apps/api_rag/API.md`. Comandos de execução e validação: `README.md` na raiz.

## Visão do produto

Plataforma **multi-tenant B2B** que fornece **agentes de IA prontos** para escritórios de advocacia.

- Cada tenant é um **escritório de advocacia**.
- Cada escritório gerencia seus próprios **agentes**, com nome, instruções e arquivos de base de conhecimento. Todo tenant começa com quatro agentes padrão editáveis; o ponto de entrada é provisionado pela plataforma e não pode ser trocado pela API.
- Cada escritório pode conectar um número por **Meta Cloud API** ou **Z-API**.
- Os agentes usam **tools** (ex: geração de documentos, consulta a base de conhecimento) para executar tarefas.

## Arquitetura geral

Monorepo com múltiplos apps. O serviço de agentes é **isolado como microserviço** por receber requests de todos os tenants e concentrar a orquestração LangGraph. O RAG também é isolado em microserviço próprio (`api_rag`) por suas dependências de Qdrant, embeddings, chunking e parsing. `agents` consulta a base durante o atendimento; `api` e `worker` coordenam a gestão e a ingestão dos arquivos enviados pelo painel.

```
apps/
  web/          # Next.js — painel do escritório e da administração da plataforma
  api/          # FastAPI — backend geral, autenticação, billing, integrações e webhooks
  agents/       # FastAPI — execução dos agentes dinâmicos (LangGraph)
  api_rag/      # FastAPI — ingestão e retrieval híbrido multi-tenant
  worker/       # Arq — processamento assíncrono de mensagens e arquivos
packages/
  ui/           # componentes compartilhados (shadcn/ui)
  types/        # tipos TS compartilhados (contratos de API)
  config/       # eslint, tsconfig, configs compartilhadas
infra/
  postgres/
  qdrant/
  redis/
docker-compose.yml
docker-compose.override.yml   # dev local
```

### Fluxo resumido implementado
1. Escritório interage via painel (`web`) ou via WhatsApp Business (webhook → `api`).
2. `api` identifica o `tenant_id`, valida permissões e repassa a requisição para o `agents` service.
3. `agents` resolve qual agente (grafo LangGraph) deve ser executado, injeta o contexto do tenant (qual KB consultar via `api_rag`) e executa as tools necessárias.
4. Tools chamam `api_rag` (que acessa Qdrant), geram documentos, etc. — sempre escopadas por `tenant_id`.
5. Resposta volta pela cadeia até o canal de origem (painel ou WhatsApp).

O caminho Meta/Z-API → `api` → fila Arq → `worker` → `agents` → Meta/Z-API está implementado. O `worker` verifica os estados `agent`, `human` e `billing_gate`, e as respostas retornam ao `api` para persistência e cobrança. O painel configura o provedor em `/configuracoes/whatsapp`.

## Stack e versões

| Camada | Escolha |
|---|---|
| Frontend | Next.js 15 (App Router, RSC) |
| Backend geral | FastAPI + Python 3.12 |
| Microserviço de agentes (`agents`) | FastAPI + Python 3.13 |
| Microserviço de RAG (`api_rag`) | FastAPI + Python 3.13 |
| Orquestração de agentes | LangGraph (`StateGraph` + `Command`, checkpoint em Postgres) |
| LLM (agentes) | OpenAI `gpt-6.1-terra` via `langchain-openai` (`AGENTS_LLM_MODEL`; o `gpt-5-mini`, usado até 2026-12-11, foi desligado pela OpenAI nessa data e derrubou o atendimento) |
| Observabilidade dos agentes | Langfuse (tracing) + Loguru |
| Banco relacional | PostgreSQL 16 (17 nos dois microserviços existentes) |
| Banco vetorial | Qdrant — busca híbrida (denso OpenAI + esparso via API própria), fusão RRF, expansão de query via HyDE |
| Cache / fila | Redis 7 (também usado hoje no `agents` para debounce de rajada de mensagens) |
| Fila de jobs assíncronos | Arq |
| Gerenciador pacotes JS | pnpm + Turborepo |
| Gerenciador pacotes Python | uv |
| Autenticação | JWT customizado no FastAPI |
| Integração de canal | WhatsApp Business por Meta Cloud API ou Z-API, configurado pelo painel |
| Infra local/deploy | Docker Compose + volumes |

## Multi-tenancy

- Isolamento por **`tenant_id`** em todas as camadas.
- **Postgres**: toda tabela multi-tenant tem coluna `tenant_id` (FK indexada, `NOT NULL`). **RLS (Row-Level Security) ativado como camada extra de proteção**, além do filtro na aplicação — cada policy filtra por `tenant_id = current_setting('app.tenant_id')::uuid`; a aplicação seta essa variável de sessão a cada request. Justificativa: dado jurídico sensível, defesa em profundidade (mesmo um bug/query sem filtro não expõe dado de outro tenant).
- **Qdrant**: **collection única** com `tenant_id` como payload indexado. Todo acesso ao Qdrant passa obrigatoriamente por filtro de `tenant_id` na camada de acesso (nunca opcional/decisão do agente).
  - ✅ **Implementado no `api_rag`**: collection única (`QDRANT_COLLECTION`, provisionada no startup), filtro de `tenant_id` obrigatório em busca/deleção e validado no upsert (`clients/qdrant.py`). A base de conhecimento da plataforma (compartilhada) usa o tenant reservado `"system"`. ⚠️ Dados indexados antes do retrofit (collections antigas) precisam ser re-ingeridos.
- **Agents service**: recebe `tenant_id` no contexto de cada request e resolve dinamicamente qual KB/coleção consultar — os agentes em si são os mesmos para todos os tenants.
  - ✅ **Resolvido no `agents`**: o `thread_id` do checkpoint agora é `"{tenant_id}:{contact_phone_number}"` (isola checkpoint, debounce no Redis e docs de usuário no RAG por tenant), e as credenciais do WhatsApp são por tenant, recebidas em cada request (`phone_number_id` + `access_token`, resolvidas/descriptografadas pelo `api` a partir de `whatsapp_numbers`). O Chatwoot foi removido.
- **Super-admin (plataforma)**: o painel `/admin` lê dados agregados de todos os tenants, portanto opera fora do filtro por `tenant_id`. ✅ **RLS efetiva em produção implementada**: o `api`/`worker` não conectam mais como owner das tabelas — três papéis de banco: `advoxs` (owner, só Alembic), `advoxs_app` (sem ownership, sem `BYPASSRLS` — rotas tenant-scoped via `get_tenant_session`/`get_session`, e jobs do `worker` via `open_tenant_session`) e `advoxs_system` (sem ownership, com `BYPASSRLS` — rotas genuinamente cross-tenant: login por e-mail, webhooks, idempotência de pagamento, e as rotas do painel de admin, via `get_system_session`). As policies `tenant_isolation` da migration `0001` agora têm efeito real pro papel `advoxs_app` — comprovado por um teste de integração dedicado (`apps/api/tests/integration/test_rls_isolation.py`) contra um Postgres real. A leitura de um tenant específico (não a agregada) continua auditada (ver Painel de Administração da Plataforma).

## Modelo de Dados (Postgres)

Tabelas principais e relacionamentos. Todas as tabelas marcadas como "tenant-scoped" têm `tenant_id` (RLS aplicado — ver seção Multi-tenancy). `tenants` e `credit_packages` são globais (não tenant-scoped).

### `tenants` (escritórios — global)
- `id` (uuid, PK)
- `name`
- `cnpj` (unique, nullable)
- `email_contato`
- `credit_balance` (integer, cache do saldo — fonte da verdade é o ledger em `credit_transactions`, mas mantemos essa coluna pra leitura rápida, atualizada na mesma transação de cada lançamento)
- `status` (`active` | `suspended`)
- `created_at`, `updated_at`

### `users` (tenant-scoped)
- `id` (uuid, PK)
- `tenant_id` (FK → `tenants`)
- `name`
- `email` (**unique globalmente** — 1 e-mail = 1 conta em toda a plataforma; simplifica o login, que continua sendo apenas e-mail + senha, sem precisar identificar o tenant antes)
- `password_hash`
- `role` — mínimo viável por agora (`admin`); refinamento de papéis (ex: atendente, com permissões restritas) fica como pendência futura
- `created_at`

### `whatsapp_numbers` (tenant-scoped, 1:1 com tenant)
- `id` (uuid, PK)
- `tenant_id` (FK → `tenants`, `UNIQUE`)
- `phone_number_id` (Meta — `UNIQUE`, é a chave de resolução do webhook)
- `waba_id`
- `display_phone_number`
- `access_token_encrypted`
- `status` (`connected` | `disconnected`)
- `connected_at`

### `knowledge_base_files` (tenant-scoped)
- `id` (uuid, PK)
- `tenant_id` (FK → `tenants`)
- `filename`
- `size_bytes`
- `mime_type`
- `status` (`processing` | `ready` | `error`)
- `error_message` (nullable)
- `uploaded_at`

### `agents` (tenant-scoped)
> Agente de IA próprio do tenant — nome e instruções (prompt) em texto livre, editável pelo escritório via `/api/v1/agents` (ver seção "Agentes por Tenant"). Substituiu, na Etapa 2 (2026-07), os 4 agentes fixos da plataforma (secretária + 3 especialistas) por um conjunto de agentes que cada tenant define.
- `id` (uuid, PK)
- `tenant_id` (FK → `tenants`)
- `name`
- `instructions` (text — vira o system prompt do agente no `agents` service)
- `is_entry_point` (bool, default `false`) — recebe a primeira mensagem de conversas novas; índice único parcial garante **exatamente 1** por tenant (`WHERE is_entry_point = true`)
- `created_at`, `updated_at`

### `agent_knowledge_base_files` (vínculo N:N — sem `tenant_id` próprio)
> Isolamento só por join com `agents` (sem RLS própria — a policy de `agents` já basta, já que todo acesso passa por um `agent_id` de um tenant específico).
- `agent_id` (FK → `agents`, `ondelete=CASCADE`, parte da PK composta)
- `knowledge_base_file_id` (FK → `knowledge_base_files`, `ondelete=CASCADE`, parte da PK composta)
- `created_at`
- Cada agente só tem acesso, via a tool `buscar_base_conhecimento_agente`, aos arquivos anexados a ele por este vínculo — nunca à base inteira do escritório nem à de outro agente. Um arquivo pode ser anexado a mais de um agente (N:N), mas o upload direciona por padrão a um único agente (`agent_id` no `POST /knowledge-base/files`, opcional com fallback pro ponto de entrada).

### `conversations` (tenant-scoped)
- `id` (uuid, PK)
- `tenant_id` (FK → `tenants`)
- `contact_phone_number`
- `state` (`agent` | `human` | `billing_gate` — terceiro estado do **billing gate determinístico**, ver seção "Cobrança do cliente final"; nunca setável via `PATCH /conversations/{id}` público, só o `worker`/webhook Stripe escrevem nele direto no banco)
- `billing_gate_step` (nullable — step do gate determinístico: `null` | `aguardando_selecao_pacote` | `aguardando_pagamento`)
- `billing_gate_retries` (integer, default `0` — tentativas não reconhecidas dentro do step atual; reseta a cada mudança de step)
- `billing_gate_checkout_url` (nullable — link de pagamento já gerado, reenviado enquanto aguarda pagamento, nunca recriado)
- `end_customer_billing_exempt` (boolean, default `false` — isenção de cobrança por contato, ver seção "Cobrança do cliente final"; enquanto `true`, o TENANT absorve o custo do turno e o billing gate determinístico não é acionado pro contato)
- `urgent_since` / `urgent_reason` / `urgent_source` (nullable — sinalização de urgência, migration `0041`; urgente = `urgent_since` preenchido; `urgent_source` ∈ `agent` | `keyword` | `manual`; limpas quando a equipe marca como resolvida)
- `contact_id` (FK → `contacts`, nullable, `ON DELETE SET NULL`) / `human_only` (boolean, default `false`) — vínculo com o contato cadastrado e cópia da regra de atendimento exclusivamente humano (migration `0048`); preenchidos só pelos triggers do banco, nunca em conversas de teste
- `last_message_at`
- `created_at`
- `UNIQUE (tenant_id, contact_phone_number)` — uma conversa por contato por tenant, espelha o `thread_id` do checkpoint no `agents`

### `messages` (tenant-scoped)
- `id` (uuid, PK)
- `conversation_id` (FK → `conversations`)
- `tenant_id` (FK → `tenants`, denormalizado — facilita filtro/RLS direto na tabela sem join)
- `sender_type` (`agent` | `human` | `contact` | `system` — `system` é usado só pra confirmação de pagamento do cliente final, ver seção Billing / Créditos)
- `content` (text)
- `delivery_status` (nullable — `sent`|`failed`; só significativo pra `sender_type` `agent`/`human`; `NULL` pra mensagens de contato e mensagens anteriores a esta feature)
- `media_url` (nullable — pra mensagem de contato, guarda o media ID da Meta ou a URL da Z-API, ver "Fluxo de mensagem entrante"; pra mensagem de agente/humano, a URL pública do documento entregue)
- `media_type` (nullable)
- `wa_message_id` (nullable, unique — wamid da Meta, dedup de retries do webhook)
- `tokens_used` (nullable, integer — para cálculo de crédito)
- `credits_consumed` (nullable, numeric)
- `created_at`
- Índice composto `(tenant_id, created_at)` para as queries do painel de conversas

### `message_media` (tenant-scoped)
> Estado do processamento de mídia recebida do contato (áudio hoje; documento/imagem reservados para o OCR). 1 linha por mensagem com mídia — ver "Fluxo de mensagem entrante".
- `message_id` (uuid, PK, FK → `messages`, `ON DELETE CASCADE`)
- `tenant_id` (FK → `tenants`, `NOT NULL`)
- `kind` (`audio` | `document` | `image`)
- `status` (`pending` | `processing` | `done` | `failed` | `skipped`)
- `attempts` (integer, default `0`)
- `error_code` (nullable — `download_failed` | `timeout` | `provider_unavailable` | `invalid_format` | `too_large` | `too_long` | `silence` | `no_credits` | `billing_gate`)
- `text` (nullable — transcrição, com palavras de baixa confiança marcadas `[?palavra?]`)
- `uncertain_spans` (jsonb, nullable)
- `duration_seconds` (numeric(8,2), nullable)
- `provider` (nullable), `cost_usd` (numeric(10,6), nullable), `credits_consumed` (numeric(12,4), nullable)
- `started_at`, `finished_at` (nullable), `created_at`, `updated_at`
- Índice `(tenant_id, status)`; RLS `tenant_isolation` como as demais tabelas tenant-scoped

### `platform_admins` (global — administração da plataforma)
> Usuários da **empresa fornecedora** (você), não pertencem a nenhum tenant. Tabela separada de `users` de propósito: super-admin vê métricas agregadas de toda a plataforma e nunca deve se confundir com um usuário de escritório.
- `id` (uuid, PK)
- `name`
- `email` (unique globalmente)
- `password_hash`
- `role` (`superadmin` — por ora só leitura; papéis com ações virão depois)
- `created_at`

### `credit_packages` (global)
- `id` (uuid, PK)
- `name`
- `price_brl` (numeric)
- `credits_granted` (integer)
- `active` (bool)

### `credit_transactions` (tenant-scoped — ledger/auditoria)
- `id` (uuid, PK)
- `tenant_id` (FK → `tenants`)
- `type` (`purchase` | `consumption` | `refund` | `bonus`)
- `amount_credits` (integer — positivo em `purchase`/`bonus`, negativo em `consumption`)
- `related_message_id` (FK → `messages`, nullable — rastreia consumo até a mensagem/execução que gerou)
- `credit_package_id` (FK → `credit_packages`, nullable — preenchido em `purchase`)
- `stripe_payment_id` (nullable)
- `description`
- `created_at`

### `tenant_billing_settings` (tenant-scoped, 1:1 com tenant)
> Configuração da cobrança do cliente final — cada tenant usa a própria conta Stripe para vender créditos aos próprios clientes (ver seção Billing / Créditos).
- `id` (uuid, PK)
- `tenant_id` (FK → `tenants`, `UNIQUE`)
- `enabled` (bool, default `false` — opt-in)
- `billing_mode` (`credits` — único valor suportado por ora; hook de extensibilidade pra modos futuros como assinatura/por conversa)
- `stripe_secret_key_encrypted` (nullable, cifrado — Fernet, chave própria `TENANT_STRIPE_KEY_ENCRYPTION_KEY`, nunca a mesma do WhatsApp)
- `stripe_webhook_secret_encrypted` (nullable, cifrado — mesma chave)
- `end_customer_tokens_per_credit` (nullable, integer — conversão de consumo, definida por tenant)
- `billing_gate_welcome_text` (nullable — texto de boas-vindas customizado pelo tenant pro billing gate; cai num texto institucional padrão se não configurado)
- `created_at`, `updated_at`

### `end_customer_credit_packages` (tenant-scoped)
- `id` (uuid, PK)
- `tenant_id` (FK → `tenants`)
- `name`
- `price_brl` (numeric)
- `kind` (`one_time` default | `subscription` — imutável depois de criado, ver seção "Assinatura mensal recorrente do cliente final")
- `credits_granted` (integer, nullable — obrigatório só quando `kind="one_time"`; sempre `NULL` num pacote `subscription`, já que o acesso é ilimitado, não medido em créditos)
- `active` (bool)

### `end_customer_subscriptions` (tenant-scoped)
> Assinatura mensal recorrente ativa (ou já cancelada) de um cliente final com um tenant — equivalente, pra assinatura, do que `end_customer_balances` é pro saldo de créditos avulsos (ver seção "Assinatura mensal recorrente do cliente final").
- `id` (uuid, PK)
- `tenant_id` (FK → `tenants`)
- `contact_phone_number`
- `end_customer_credit_package_id` (FK → `end_customer_credit_packages`, nullable)
- `stripe_subscription_id` (unique)
- `status`
- `current_period_end` (nullable — `NULL` cobre a corrida entre `checkout.session.completed` e o primeiro `invoice.payment_succeeded`, tratado como "ainda ativa, confia no `status`")
- `created_at`, `updated_at`
- `UNIQUE (tenant_id, contact_phone_number)`

### `urgency_keywords` (tenant-scoped)
- `id`, `tenant_id`, `keyword` (texto exibido), `normalized` (minúsculo, sem acento), `created_at`
- `UNIQUE (tenant_id, normalized)`; lista padrão de 21 termos provisionada com o tenant (e backfill na migration `0041`)

### `contacts` / `contact_tags` / `contact_tag_links` (tenant-scoped)
> Cadastro de contatos com tags e regra de atendimento exclusivamente humano (migration `0048`, RLS nas 3 tabelas). Ver Frontend/Painel de Conversas.
- `contacts`: `id`, `tenant_id`, `phone_number` (só dígitos, 8 a 15, sem `+`/`00`), `name`, `human_only`, `created_at` — `UNIQUE (tenant_id, phone_number)`
- `contact_tags`: `id`, `tenant_id`, `name` (máx. 50), `color` (hex, default `#2563EB`) — `UNIQUE (tenant_id, name)`
- `contact_tag_links`: PK `(contact_id, tag_id)` + `tenant_id`, FKs compostas com `tenant_id` (impede vínculo entre tenants)

### `follow_up_batches` / `follow_up_recipients` (tenant-scoped)
> Follow-up manual (migration `0049`, RLS nas 2 tabelas). Ver Frontend/Painel de Conversas.
- `follow_up_batches`: `id`, `tenant_id`, `created_by_user_id`/`created_by_name`, `provider` (`meta` | `zapi`), `template` (jsonb — snapshot do modelo aprovado: nome, idioma, formato e nomes dos parâmetros, cabeçalho/corpo/rodapé; só Meta), `params` (jsonb — `{source: text|contact_name, value}` por variável), `text` (texto livre; só Z-API — no ORM, `message_text`), `last_enqueued_at`, `created_at`
- `follow_up_recipients`: `id`, `tenant_id`, `batch_id` (FK composta com `tenant_id`, `ON DELETE CASCADE`), `contact_id`, `phone` (só dígitos), `contact_name`, `conversation_id`/`message_id` (preenchidos após o envio), `status` (`pending` | `processing` | `sent` | `failed` | `skipped`), `attempts`, `available_at`, `locked_at`, `error`, `sent_at` — `UNIQUE (batch_id, phone)`

### `end_customer_balances` (tenant-scoped)
- `id` (uuid, PK)
- `tenant_id` (FK → `tenants`)
- `contact_phone_number`
- `credit_balance` (integer, default `0`)
- `created_at`, `updated_at`
- `UNIQUE (tenant_id, contact_phone_number)`

### `end_customer_credit_transactions` (tenant-scoped — ledger/auditoria)
- `id` (uuid, PK)
- `tenant_id` (FK → `tenants`)
- `contact_phone_number`
- `type` (`purchase` | `consumption`)
- `amount_credits` (integer — positivo em `purchase`, negativo em `consumption`)
- `end_customer_credit_package_id` (FK → `end_customer_credit_packages`, nullable — preenchido em `purchase`)
- `related_message_id` (FK → `messages`, nullable — preenchido em `consumption`)
- `stripe_payment_id` (nullable, unique — idempotência do webhook)
- `description`
- `created_at`

### `subscription_plans` (global)
- `id` (uuid, PK)
- `name` (string — "Essencial", "Profissional", "Escritório Completo", "Legado")
- `price_brl` (numeric)
- `max_agents` (integer, nullable = sem limite)
- `max_extra_tools` (integer, nullable — reservado, sem enforcement)
- `max_knowledge_base_files` (integer, nullable = sem limite)
- `max_knowledge_base_storage_bytes` (bigint, nullable = sem limite)
- `monthly_credits_granted` (integer, default `0`)
- `is_legacy` (bool, default `false`) — marca o plano de migração, nunca vendido
- `active` (bool, default `true`)
- `created_at`, `updated_at`

### `tenant_subscriptions` (tenant-scoped, 1:1 com tenant)
- `id` (uuid, PK)
- `tenant_id` (FK → `tenants`, `UNIQUE`)
- `plan_id` (FK → `subscription_plans`)
- `stripe_subscription_id` (nullable, `UNIQUE` — `NULL` só pros tenants no plano Legado)
- `status` (`active` | `past_due` | `canceled`)
- `current_period_end` (nullable — `NULL` pros tenants Legado, que nunca expiram)
- `created_at`, `updated_at`

### Relacionamentos (resumo)
```
tenants 1───N users
tenants 1───1 whatsapp_numbers
tenants 1───N knowledge_base_files
tenants 1───N agents
agents N───N knowledge_base_files (via agent_knowledge_base_files)
tenants 1───N conversations 1───N messages
tenants 1───N credit_transactions
tenants 1───1 tenant_billing_settings
tenants 1───N end_customer_credit_packages
tenants 1───N end_customer_balances
tenants 1───N end_customer_credit_transactions
tenants 1───N end_customer_subscriptions
credit_packages 1───N credit_transactions (quando type = purchase)
messages 1───N credit_transactions (quando type = consumption, via related_message_id)
end_customer_credit_packages 1───N end_customer_credit_transactions (quando type = purchase)
end_customer_credit_packages 1───N end_customer_subscriptions
tenants 1───1 tenant_subscriptions
tenant_subscriptions N───1 subscription_plans
tenants 1───N follow_up_batches 1───N follow_up_recipients
tenants 1───N contacts N───N contact_tags (via contact_tag_links)
contacts 1───N conversations (via contact_id, resolvido pelo número)
```

### Migrations
- **Alembic** (Python), rodando como step do `deploy.yml` antes de subir o `api` (já mencionado em CI/CD).

### Pendências do modelo de dados
- [ ] Papéis/permissões de `users` além de `admin` (ex: papel de atendente).

## Autenticação — ✅ implementada no `api`

- JWT customizado (HS256, `pyjwt`), emitido pelo `api` (FastAPI). Senhas com `bcrypt` direto (sem passlib — incompatível com bcrypt>=4.1).
- Fluxo:
  1. `POST /api/v1/auth/login` → valida credenciais (comparação com hash dummy para e-mail inexistente — evita enumeração por timing; tenant suspenso → 403) → retorna access + refresh token. Falhas são limitadas no Redis por hash do e-mail (5 em 15 minutos) e do endereço de rede (20 em 15 minutos); o limite retorna 429 com `Retry-After`, sem armazenar e-mail ou senha nas chaves.
  2. Next.js guarda os tokens em cookies `httpOnly` + `secure`; o proxy autenticado renova o access token quando recebe 401.
  3. Toda request autenticada passa pela dependency `get_current_tenant` (`app/api/deps.py`), que decodifica o JWT (`type=access`), consulta o usuário e confere `session_version` antes de injetar `user_id`/`tenant_id`/`role` no contexto. A troca de senha incrementa essa versão, invalida imediatamente access e refresh tokens anteriores, limpa os cookies atuais e exige um novo login. Para rotas tenant-scoped, usar `get_tenant_session`, que também seta `app.tenant_id` na transação (ativa as policies de RLS).
  4. `POST /api/v1/auth/refresh` com **rotação atômica**: `SET NX` consome o `jti` antigo no Redis (`auth:blacklist:{jti}`, TTL = expiração restante), garantindo que apenas uma requisição emita o novo par. Requisições realmente simultâneas recebem o mesmo resultado por uma chave efêmera de 5 segundos; reutilização posterior retorna 401. `POST /api/v1/auth/logout` revoga o refresh.

## Frontend (`apps/web`) — páginas e funcionalidades

**Convenções de interface (revisão Impeccable, 2026-10):**
- **Layout:** toda página do painel usa `TenantShell`, com menu lateral `TenantNav` no desktop e `MobileTabBar` abaixo de `md`.
- **Menu lateral:** expande por cima do conteúdo, sem reflow, também com foco de teclado, e marca a página com `aria-current`.
- **Tamanhos de texto:** nada funcional abaixo de 11px.
  - `text-micro` (11px) é para rótulos e selos em mono maiúsculo.
  - `text-action` (13px, sans) é para botões e links de ação.
- **Cores de texto:** latão e azul público como texto usam `brass-ink` e `auth-accent-ink`, para manter o contraste ≥ 4,5:1. `brass` e `auth-accent` ficam para preenchimentos.
- **Conversa:** o cabeçalho tem uma ação primária ("Assumir atendimento" em latão ou "Devolver para IA" em verde) e o resto vai no `ActionMenu` ("Mais ações").
- **Revisões:** ficam arquivadas em `.impeccable/critique/`.

Páginas e funcionalidades atuais:

- **`/`** — ✅ implementada: página pública de cadastro self-service. Sem sessão, mostra os pacotes de créditos (`GET /api/v1/credit-packages`) + formulário (nome do escritório, e-mail e senha). O submit cria/atualiza um `pending_signup` e envia um link de confirmação; tokens são aleatórios, armazenados só como SHA-256, de uso único e expiram em 30 minutos. `/cadastro/verifique` permite reenviar (1 minuto entre envios, 3 por hora); `/cadastro/verificar` exige uma ação explícita para confirmar e grava uma credencial de checkout `httpOnly` por 24 horas. Só então `/cadastro/pagamento` chama `POST /api/v1/signup/checkout` e redireciona pro Checkout hospedado da Stripe. A metadata da Stripe contém apenas `pending_signup_id`; senha e e-mail ficam no banco. O webhook provisiona tenant/usuário/créditos apenas quando `payment_status=paid`, aceita também `checkout.session.async_payment_succeeded`, preserva idempotência e limpa a senha temporária. `/cadastro/sucesso` faz polling em `GET /api/v1/signup/status` e troca o `login_token` one-time por JWT para entrar automaticamente. `/cadastro/cancelado` permite retomar a mesma sessão de pagamento. Com sessão autenticada, o middleware redireciona `/` para `/inicio`.
- **`/login`** — ✅ implementada: autenticação do escritório (JWT, ver seção Autenticação); server action troca credenciais por tokens e grava cookies `httpOnly`. Excesso de tentativas mostra uma mensagem específica. Após troca de senha, todas as sessões são revogadas e a tela pede novo login com a nova senha.
- **`/inicio`** — ✅ implementada: página inicial pós-login (dashboard do escritório) — não confundir com a página pública `/` (cadastro, sem sessão). Stat tiles com saldo de créditos (crítico quando `<= 0`, link pra `/creditos`), status do WhatsApp (número mascarado, link pro setup), conversas (total + aguardando humano), consumo dos últimos 30 dias (respostas do agente + créditos consumidos), base de conhecimento (prontos/erros) e o ganho com clientes finais (soma de todo o histórico de `EndCustomerCreditTransaction` tipo `purchase` + `EndCustomerSubscriptionPayment` — mesmas tabelas do relatório de Faturamento, só que sem filtro de data; "conectado" espelha a mesma condição que libera a aba Faturamento no front, `enabled && billing_provider === "connect"` com `stripe_account_id` presente — sem isso, mostra "Sem conta conectada", link pra `/configuracoes/cobranca-clientes`), mais a lista das 5 conversas mais recentes. Alimentada por **`GET /api/v1/dashboard`** — endpoint agregado tenant-scoped (`get_current_tenant` + `get_tenant_session`, toda query com filtro explícito de `tenant_id`), mesmo desenho do dashboard do admin. O pós-login (server action de login + redirects do middleware pra `/` e `/login` com sessão) aponta pra cá.
- **`/base-de-conhecimento`** — ✅ implementada: gestão da base de conhecimento em árvore expansível, com uma pasta por agente. O upload é feito dentro da pasta selecionada; `?agent_id=` abre diretamente o agente indicado.
  - ✅ **API pronta** (`/api/v1/knowledge-base/files`, autenticada e tenant-scoped): `POST` upload (multipart, PDF/DOCX/TXT — extensão é a fonte da verdade, mime genérico aceito; campo `agent_id` opcional — direciona o arquivo a um agente específico do tenant, ver seção "Agentes por Tenant"; omitido, cai no ponto de entrada), `GET` lista (paginado, por `uploaded_at`), `DELETE /{id}` exclusão (recusa com 409 durante `processing`). Upload grava o arquivo no volume compartilhado `kb_uploads` (`{tenant_id}/{file_id}`), registra `knowledge_base_files` com `status=processing`, vincula ao agente (`agent_knowledge_base_files`, mesma transação) e enfileira `ingest_knowledge_base_file` no Arq **após o commit**.
  - ✅ **Limites**: 60 MB por arquivo (`KB_MAX_FILE_SIZE_BYTES`, configurável por env) e storage total por tenant vindo do **plano de assinatura** do tenant (`max_knowledge_base_storage_bytes` em `subscription_plans`/`tenant_subscriptions` — ver seção "Planos de Assinatura"; o antigo env global `KB_MAX_TOTAL_SIZE_BYTES` foi removido).
  - ✅ **Nome duplicado**: rejeitado com `409` (unique constraint `(tenant_id, filename)` como backstop de corrida entre uploads concorrentes) — o usuário exclui o arquivo antigo antes de re-subir; sem versionamento.
  - ✅ **Ingestão assíncrona** (`worker`/Arq): lê o arquivo do volume, chama `api_rag` (`doc_id` = id do registro, `conversation_id` reservado `"kb"` — ver seção RAG Service) e atualiza `status` → `ready`/`error` (com `error_message` legível, retry com backoff em erro transiente). Roda na **fila própria `arq:ingestion`**, consumida pelo container `worker-ingestion` (`IngestionWorkerSettings`: `max_jobs=1`, prazo de 30 min, espera de até 25 min pelo `api_rag`) — um arquivo por vez, separado do atendimento; upload, reprocessar, importação do Drive e a recuperação do Drive enfileiram com `_queue_name=INGESTION_QUEUE` (`app/core/queue.py` no `api`, `app/tasks/knowledge_base.py` no `worker`). Recusas do `api_rag` (4xx: senha, corrompido, sem texto nem com OCR, páginas ou páginas escaneadas demais) chegam ao painel com o motivo; erro interno (5xx) fica genérico.
  - ✅ **Front pronto em `/base-de-conhecimento`**: upload por pasta com validação client-side, listagem com badge de status (`processando`/`pronto`/`erro`), anexação a outro agente, desanexação, reprocessamento de falhas, polling condicionado a haver arquivo `processing` e exclusão com confirmação.
  - ✅ Cada agente só consulta os arquivos anexados a ele nas conversas — ver tool `buscar_base_conhecimento_agente` na seção Agents Service.
  - ✅ **Importação manual do Google Drive** (`/api/v1/knowledge-base/drive/{config,preview,import}`, `GoogleDriveImport.tsx`, migration `0042`): seletor do Google (Picker + OAuth token model, escopo `drive.file`, até 20 arquivos), token só em memória (nunca persistido, sem refresh token), Documentos Google exportados como DOCX, atualização explícita com troca atômica de versão após ingestão bem-sucedida (versões anteriores ficam privadas pras fontes antigas). Desligada por padrão — exige `GOOGLE_DRIVE_ENABLED=true` + client ID/API key/número do projeto no `.env`. App no Google Cloud ainda em modo **Teste** (só usuários de teste autorizam); publicação depende de política de privacidade + verificação da marca. Detalhes: `docs/importacao-google-drive.md`.
- **`/agentes`** e **`/agentes/[id]`** — ✅ implementadas: gestão dos agentes de IA do escritório (ver seção "Agentes por Tenant"). `/agentes` lista os agentes (badge "ponto de entrada", só leitura), cria novos (nome + instruções — sem nenhum controle de ponto de entrada, ver "Ponto de entrada imutável" abaixo) e apaga (recusa refletida na UI quando é o ponto de entrada ou o único agente). `/agentes/{id}` edita nome/instruções e mostra um resumo somente-leitura da base de conhecimento anexada ("N arquivo(s) anexado(s)" + link pra `/base-de-conhecimento?agent_id=...`, que já abre a pasta certa) — a gestão de fato (anexar/desanexar/upload) mora inteiramente em `/base-de-conhecimento`, ver seção "Base de conhecimento agrupada por agente" abaixo. `AgentsPanel`/`AgentDetail`, sem Server Actions (mesmo padrão de `EndCustomerBillingPanel`).
- **`/creditos`** — ✅ implementada: recompra de créditos **para escritórios já cadastrados** (comprar mais depois do cadastro inicial), reaproveitando a mesma integração com a Stripe do cadastro self-service (ver seção Billing / Créditos).
  - ✅ **API pronta** (`/api/v1/billing/{balance,checkout,status}`, autenticada com `get_current_tenant`): `GET /balance` (saldo atual do tenant), `POST /checkout` (body só com `credit_package_id` — o `tenant_id` vem sempre do JWT, nunca do corpo da requisição, pra impedir que um tenant credite a conta de outro), `GET /status` (mesma lógica de idempotência do `signup/status`, mas escopada por `tenant_id` via `get_tenant_session` + filtro explícito — diferente do signup, aqui o tenant já existe e é autenticado, então precisa do isolamento normal).
  - ✅ **Front pronto em `/creditos`**: saldo atual + os 4 pacotes com botão "Comprar" por card, redireciona pro checkout hospedado da Stripe. Botão "Comprar" trava em "Redirecionando…" até a navegação de fato ocorrer (evita duplo-checkout num duplo-clique). `/creditos/sucesso` é a página de retorno do pagamento (mesmo padrão de `/cadastro/sucesso`): faz polling até confirmar e mostra um botão "Voltar para o início". Ambas protegidas pelo middleware como as demais páginas do painel.
  - ✅ **Extrato** (`CreditosExtrato`, abaixo do saldo/pacotes): lista cronológica (mais recente primeiro) do ledger completo do tenant (`GET /api/v1/billing/transactions`, paginado) — tipo traduzido (Compra/Consumo/Revenda/Ajuste/Reembolso/Bônus), valor em créditos (`formatCredits`) e descrição. Sem filtro na v1.
  - ✅ **Gasto mensal** (`SpendingChart`, entre os pacotes e o extrato, `docs/superpowers/specs/2026-07-28-dashboard-financeiro-tenant-design.md`): gráfico de barras (`MonthlyBarChart.tsx`, mesmo componente reaproveitado pela aba "Faturamento" de `/configuracoes/cobranca-clientes` — ver "Cobrança do cliente final") de quanto o próprio escritório pagou à Advoxs por créditos, mês a mês, com o mesmo seletor de período (presets 7/30/90 dias + intervalo customizado) já usado no relatório de consumo. `GET /api/v1/billing/spending?from=&to=` (`get_spending_report`, `apps/api/app/services/billing.py`) agrega `credit_transactions` tipo `purchase` via join com `credit_packages.price_brl` — mesma ressalva de preço já registrada pro dashboard de admin (reflete o preço **atual** do pacote, não necessariamente o pago na época, já que a transação não guarda o preço pago no momento da compra). Cobre os dois fluxos que geram uma linha `purchase`: o cadastro self-service inicial e toda recompra feita aqui em `/creditos`.
  - Pagamento via **Stripe**.
  - Modelo de **créditos**: o escritório compra créditos na plataforma, e o consumo dos agentes debita desse saldo (ver seção Billing / Créditos para a regra completa).
- **`/perfil`** — ✅ implementada: dados do escritório (nome editável, logo com upload PNG/JPG até 2 MB), troca de senha (exige a senha atual), botão "Sair da conta". A logo, quando cadastrada, substitui o monograma na nav lateral.
- **`/configuracao-inicial`** — ✅ implementada: acompanhamento opcional da configuração inicial. `GET /api/v1/onboarding` calcula o estado real de agente, WhatsApp, créditos, base de conhecimento, teste respondido e primeiro atendimento; a tela mostra o progresso e links para cada ação. A rota antiga `/boas-vindas` redireciona para a atual. `tenants.onboarding_completed_at` registra apenas que o lembrete foi ocultado por `POST /api/v1/onboarding/complete`; não representa prontidão operacional. O `/inicio` sempre renderiza o painel e pode exibir um cartão dispensável (`OnboardingGate`); onboarding pendente ou API indisponível nunca redireciona, bloqueia acesso ou impede atendimentos.
- **Painel de Conversas** (`/conversas`) — funcionalidade central do produto:
  - Lista de conversas em andamento (por canal — ex: WhatsApp).
  - Visualização em tempo real das conversas acontecendo.
  - **Takeover humano**: o usuário do escritório pode interromper o agente de IA e responder diretamente na conversa.
    - Precisa de um estado de conversa (`agent` | `human`) refletido no backend.
    - Enquanto em modo `human`, o `agents` service não deve responder automaticamente.
    - Retorno pro agente: somente por ação explícita no botão "Devolver para IA". Fechar a aba ou perder conexão não encerra o takeover. O botão "Assumir atendimento" muda a conversa para `human`, cancela entregas automáticas pendentes e libera o composer; o worker reconfirma o estado antes de executar a IA, persistir/cobrar a resposta e entregá-la. Mensagens do takeover (atendente e contato) são sincronizadas no checkpoint do LangGraph via `POST /conversations/{thread_id}/context` do `agents` (best-effort, sem LLM/débito) — a IA retorna sabendo o que foi conversado.
  - ✅ **API pronta** (`/api/v1/conversations`, autenticada e tenant-scoped): `GET` lista conversas (paginado, por `last_message_at`), `GET /{id}/messages` histórico, `PATCH /{id}` toggle `agent|human` (mesma flag consultada pelo worker), `POST /{id}/messages` resposta humana — exige modo `human` (409 caso contrário), envia via Graph API com o token do tenant e persiste com `sender_type=human`.
  - ✅ **Front pronto em `/conversas`**: lista + thread com polling (5s/4s — "tempo real" via polling por ora; WebSocket/SSE fica como evolução), paginação de conversas e mensagens em blocos de 50 e mesclagem por id. Falhas de atualização preservam os últimos dados, mostram o horário da última sincronização e permitem tentar novamente. Quem está lendo mensagens antigas permanece na mesma posição e recebe um aviso de mensagens novas; no celular, lista e conversa são telas separadas com ação de voltar, enquanto o desktop mantém as duas colunas. Há botões explícitos "Assumir atendimento"/"Devolver para IA" e o composer de resposta manual é habilitado apenas em modo `human`. O browser fala com o `api` através do proxy `/api/backend/*` do Next (cookies httpOnly + refresh transparente). Cada conversa tem uma seção recolhível de resumo (resumo sob demanda via `POST /conversations/{id}/summary`, botão "Resumir conversa"/"Atualizar resumo", bloqueado com aviso quando o saldo de créditos está esgotado). Quando a cobrança do cliente final está habilitada pro tenant, cada conversa mostra o saldo de créditos daquele contato específico (lista e cabeçalho da thread) — `end_customer_balance` em `ConversationOut`, `null` quando a feature não está habilitada ou o contato ainda não tem registro de saldo — e, ao lado, o ciclo de créditos atual (`end_customer_cycle_total`/`end_customer_cycle_consumed`, ex: "20 de 200 créditos usados"): total da compra mais recente e quanto já foi consumido desse lote, derivado do ledger em tempo de leitura (sem migração), resetando a cada nova compra — complementa o saldo, nunca o substitui. Mensagens que falharam ao entregar (`delivery_status="failed"`) mostram um badge "Não entregue" na bolha; entregas automáticas canceladas pelo takeover mostram "Cancelado". A página também tem a aba **Testes**: conversas de teste persistidas (`is_test=true`, contato sintético `teste-{hex12}`, migration `0011`) onde o usuário conversa com os próprios agentes sem WhatsApp — `POST /api/v1/test-conversations` cria, `POST /api/v1/conversations/{id}/test-messages` roda o agente síncrono (`send_to_whatsapp=false`, reusa o caminho do playground) **debitando créditos normalmente** (402 quando o saldo esgota). ✅ **Anexo (PDF/DOCX/TXT) na conversa de teste**: o composer aceita anexar um arquivo (com ou sem legenda) — `test-messages` virou multipart (`content` + `file`, ambos opcionais, 400 se os dois vierem vazios); o arquivo chega no corpo da própria requisição (sem download, diferente do caminho real via WhatsApp) e é ingerido síncrono no `api_rag` antes de chamar o agente (`app/services/test_attachments.py`), com a mesma nota de sucesso/falha anexada à mensagem que o `worker` já usa nas conversas reais (ver "Fluxo de mensagem entrante"). A exclusão de histórico (`DELETE /api/v1/conversations/{id}`) vale pra qualquer conversa, real ou de teste — botão "Excluir conversa" em ambas as threads (`ConversationThread`/`TestConversationThread`, mesma confirmação via `window.confirm`) apaga mensagens e a conversa, zera `related_message_id` nos dois ledgers de créditos (tenant e cliente final, sem estornar o que já foi consumido) e limpa o checkpoint do agente **e os anexos do contato ingeridos no `api_rag`** (`delete_documents`, `doc_id` = id de cada mensagem do contato com `media_url` — cobre tanto WhatsApp real quanto teste), ambos best-effort; `GET /api/v1/conversations?origin=real|test` separa as listas (default `real` — conversas de teste nunca aparecem na aba principal). Thread de teste é um componente dedicado (`TestConversationThread`, sem takeover/resumo).
  - ✅ **Sinalização de urgência** (migration `0041`, `app/services/urgency.py`): duas fontes. (1) **Palavras-chave do escritório**, editáveis em `/configuracoes/urgencia` (`/api/v1/urgency-keywords` — listar, adicionar, remover, restaurar padrão; máx. 100) e checadas no momento em que a mensagem do contato é gravada (`whatsapp_inbound.py` e `test_conversations.py`), então funcionam mesmo com IA pausada, sem créditos, em modo humano ou no billing gate; casam por palavra/frase inteira, ignorando acento e caixa. (2) **O próprio agente**, via tool `sinalizar_urgencia` (ver Agents Service). A IA continua atendendo e avisa o cliente; não há e-mail nem passagem automática pra humano. No painel: selo "Urgente" + filtro "Urgentes" na lista (`GET /conversations?urgent=true`), faixa com motivo e "Marcar como resolvida"/"Marcar como urgente" na thread (`PATCH /conversations/{id}/urgency`), contador vermelho no menu (`GET /conversations/urgent-count`, polling de 30 s) e quadro "Urgentes" no `/inicio` — contador e quadro contam só conversas reais. Baixa confiança e notificações externas ficam fora desta versão.
  - ✅ **Contatos, tags e atendimento exclusivamente humano** (migration `0048`, `app/api/v1/contacts.py`, `ContactsPanel.tsx`, `docs/contatos-tags-atendimento-humano.md`): aba **Contatos** em `/conversas`, ao lado de Conversas/Testes (só administradores — `require_admin`; advogados não veem a aba; sem botão de voltar, a própria aba Conversas retorna à lista) abre o cadastro de nome, WhatsApp completo, tags e a opção **Atendimento exclusivamente humano**; também dá pra cadastrar a partir de uma conversa existente. API: `/api/v1/contacts` (CRUD, busca `q`, paginado) e `/api/v1/contact-tags` (CRUD). As tags são internas do escritório, nunca enviadas ao contato; a lista de conversas filtra por tag (`GET /conversations?tag_id=` ou `?untagged=true`, aplicado antes da paginação) e mostra nome/tags do contato (`ContactBadges`). **Vínculo feito no banco por triggers**: o número é normalizado (só dígitos, sem `00` — não acrescenta país nem mexe no nono dígito, usar o número exatamente como chega do WhatsApp) e casado com `contacts` ao criar/atualizar a conversa (`contact_route_conversation`), com advisory lock por número contra corrida entre cadastro e primeira mensagem; alterar o cadastro atualiza as conversas existentes na mesma transação (`contact_sync_conversations`). Com `human_only`, o trigger põe a conversa em `human`, zera o billing gate e cancela entregas pendentes (`contact_cancel_deliveries`); o `worker` sai antes do billing gate e do agente (`process_inbound_message`/`maybe_enter_gate`/`handle_billing_gate`, este último com `FOR UPDATE`), e avisos automáticos de compra/assinatura/isenção também não são enviados (o efeito financeiro continua registrado). Vale para Meta e Z-API; conversas de teste nunca recebem a regra. ⚠️ Desativar a regra ou apagar o contato **não** devolve a conversa pra IA — é preciso "Devolver para IA". Apagar a conversa não apaga o contato. **Anexos do contato baixáveis no painel** (`GET /conversations/{id}/messages/{message_id}/attachment`, `app/clients/contact_media.py`, `ContactAttachment.tsx`): sob demanda, até 60 MB, sem IA/RAG, só HTTPS em domínios de mídia permitidos, sem seguir redirecionamentos nem repassar o `Client-Token` da Z-API ao storage; não há arquivo permanente — link expirado no provedor mostra erro.
  - ✅ **Follow-up manual** (migration `0049`, `app/api/v1/follow_ups.py`, `app/services/follow_ups.py`, worker `app/tasks/follow_ups.py`, `FollowUpDialog.tsx`/`FollowUpHistory.tsx`): só administradores (`require_admin`) enviam uma mensagem a contatos escolhidos, inclusive fora da janela de 24h. Pontos de entrada: na aba **Contatos**, caixa de seleção por contato + "Selecionar todos desta página" + botão "Enviar follow-up (N)", e ação "Follow-up" em cada tag (todos os contatos da tag); na conversa, item "Enviar follow-up" em "Mais ações". **Meta**: só **modelos aprovados** (`GET /api/v1/follow-ups/templates` lê `GET /{waba_id}/message_templates`, até 500); variáveis do corpo (posicionais ou nomeadas) preenchidas com texto fixo ou "nome do contato" (com nome de reserva, padrão "cliente"); modelos com cabeçalho de mídia/variável, botão com link variável, botões especiais, carrossel ou categoria autenticação aparecem desabilitados com o motivo; modelos pausados/rejeitados/em análise também. A criação e aprovação de modelos continua no Gerenciador do WhatsApp. **Z-API**: texto livre com `{{nome}}`. `POST /api/v1/follow-ups` (`contact_ids`, `conversation_ids` e/ou `tag_ids`; máximo de **100 destinatários** únicos por envio, números repetidos são unidos; conversas de teste ou em exclusão são recusadas) revalida o modelo na Meta, grava o lote e enfileira `deliver_follow_up_batch` (`_job_id=follow-up:{batch_id}`, `keep_result=0`). O worker reserva um destinatário por vez (`FOR UPDATE SKIP LOCKED`), envia com 1 s de intervalo, registra a mensagem na conversa do contato (`sender_type=human`, autor = quem criou o envio; cria a conversa se não existir, casando o número por `contact_phone_key`) e sincroniza o texto no checkpoint da IA (`role=attendant`, melhor esforço). Não muda o estado da conversa: se o cliente responder, segue o fluxo normal (IA, humano ou contato só humano). Falhas temporárias (rede, 5xx, 429, códigos de limite da Meta) e erros inesperados voltam para a fila com espera crescente (30 s × tentativas) até **3 tentativas**; recusas definitivas (modelo pausado, número inválido, opt-out de marketing etc.) viram `failed` com o motivo em português. Se o envio sair mas o registro na conversa falhar, o destinatário fica `sent` com aviso e **nunca é reenviado**. Cron `recover_follow_up_batches` (a cada minuto) libera reservas abandonadas há mais de 10 min e reenfileira lotes com pendências. `GET /api/v1/follow-ups` e `/{id}` alimentam o histórico "Envios de follow-up" na aba Contatos (contagem por situação, motivo por contato, atualização a cada 5 s enquanto houver fila). Na conversa em atendimento humano, se a última mensagem do cliente tem mais de 24h, o composer avisa que, no WhatsApp oficial, a resposta comum não é entregue. **Sem cobrança de créditos do Advoxs** (não usa IA); a Meta cobra cada modelo na conta do escritório. Fora desta versão: agendamento/envio automático, modelos com mídia ou botões variáveis e criação de modelos pelo painel.
  - ✅ **Relatório de consumo** (`ConversationsUsageReport`): créditos consumidos por conversa, com filtro de data (presets 7/30/90 dias + intervalo customizado, default 30). `GET /api/v1/conversations/usage?from=&to=` agrega `messages.credits_consumed` (não o ledger) por `conversation_id`, somando os créditos e contando as execuções cobradas (`billed_responses`) no período; ordenado por consumo desc. Conversas de teste aparecem com um badge "teste" (não ficam escondidas). ⚠️ **Limitação conhecida**: o resumo sob demanda debita o ledger direto (`related_message_id=None`, sem linha em `messages`) — o custo dele não aparece atribuído a nenhuma conversa neste relatório, só no extrato geral de `/creditos`. **Não fica mais em `/conversas`** — mora na aba "Consumo" de `/configuracoes/cobranca-clientes` (ver seção "Cobrança do cliente final" abaixo), já que é sobre a wallet do tenant vista por conversa, não sobre a operação diária de atendimento. `/conversas` tem 3 abas hoje: **Conversas**, **Testes** e **Contatos** (esta só para administradores).

## Painel de Administração da Plataforma (`apps/web`, rota `/admin`) — ✅ implementado

Área de **back-office da empresa fornecedora** (você), separada do painel dos escritórios. Acesso restrito a `platform_admins` (tabela própria — ver Modelo de Dados), autenticado à parte dos `users` dos tenants — **sessão totalmente isolada**: JWT com secret próprio (`PLATFORM_JWT_SECRET`, nunca `JWT_SECRET`), claims `type: platform_access`/`platform_refresh` (nunca `access`/`refresh`), blacklist de refresh no Redis com prefixo próprio (`platform_auth:blacklist:`, nunca `auth:blacklist:`), cookies próprios (`platform_access_token`/`platform_refresh_token`) e proxy dedicado no `web` (`/api/admin-backend/*`, nunca `/api/backend/*`). Um token de tenant nunca é aceito nas rotas do admin, e vice-versa — validado por teste dedicado. Provisionamento do `platform_admin` via script (`scripts/seed_platform_admin.py`), não é cadastro público. Rota `/admin` dentro do mesmo `apps/web` por enquanto; preparado para virar subdomínio (`admin.…`) no futuro sem refatorar o modelo.

**Escopo atual: somente leitura (dashboard de métricas + lista/detalhe de tenants).** Ações (suspender escritório, creditar manualmente) ficam como evolução futura — o modelo de dados já comporta.

Rotas (`api`): `POST /api/v1/platform-admin/auth/{login,refresh,logout}`, `GET /api/v1/platform-admin/dashboard`, `GET /api/v1/platform-admin/tenants`, `GET /api/v1/platform-admin/tenants/{id}`.

Métricas do dashboard (`GET /api/v1/platform-admin/dashboard`, calculadas na hora, sem cache/view materializada):
- Total de escritórios (tenants) e ativos vs suspensos.
- Novos escritórios por período (últimos 30 dias, por dia).
- Receita: total vendido em créditos (R$) por período (agregado de `credit_transactions` tipo `purchase`, via join com `credit_packages.price_brl`). ⚠️ **Ressalva**: `credit_transactions` não guarda o preço pago no momento da compra, só o `credit_package_id` — se o preço de um pacote mudar depois, o valor calculado reflete o preço **atual** do pacote, não o histórico real da venda. Precisão contábil histórica exigiria uma coluna `price_brl_paid` em `credit_transactions` (fora de escopo).
- Créditos vendidos vs consumidos (saldo "parado" no sistema).
- Consumo agregado: mensagens processadas, execuções de agente (via `tokens_used IS NOT NULL`), tokens consumidos.
- Escritórios com menor saldo de créditos (top 10, sem threshold fixo).
- Números de WhatsApp conectados (quantos tenants ativaram o canal).
- Uso de base de conhecimento (nº de arquivos e storage por tenant).

Lista (`GET /api/v1/platform-admin/tenants`, paginada) e detalhe (`GET /api/v1/platform-admin/tenants/{id}`, com transações recentes e arquivos de KB) de tenants. **Toda chamada ao detalhe de um tenant específico grava uma linha em `admin_audit_logs`** (`platform_admin_id`, `tenant_id`, `created_at`) — a listagem agregada e o dashboard não geram auditoria, só o drill-down num tenant específico atravessa o isolamento normal por `tenant_id`.

Front (`web`): `/admin/login`, `/admin` (dashboard, stat tiles + gráfico de novos escritórios), `/admin/tenants` (lista), `/admin/tenants/[id]` (detalhe), `/admin/playground` (ver abaixo) — nav lateral própria (`AdminNav`, compartilhada entre as 4 páginas), middleware com bloco isolado para `/admin/*` (nunca compartilhado com a lógica de sessão de tenant).

> Toda leitura de dados de um tenant específico pelo super-admin deve ser auditada (log), já que atravessa o isolamento normal por `tenant_id`.

### Playground de agentes (`/admin/playground`) — ✅ implementado

Chat de teste para desenvolvedores conversarem com os agentes de qualquer tenant sem passar pelo WhatsApp — dev escolhe um tenant, troca mensagens, e vê uma tag mostrando qual agente está atendendo (`Secretária`/`Condominial`/`Contratos`/`Direito do Consumidor`, mapeada de `current_agent`).

- **Efêmero por design**: nada é persistido no Postgres do `api` (sem `conversations`/`messages`/`credit_transactions`) — a memória da conversa vive só no checkpoint do LangGraph, isolada por um `thread_id` com prefixo `playground-` (`contact_phone_number = "playground-{session_id}"`), nunca colidindo com um contato real.
- O `api` chama o `agents` (`POST /messages`) com `send_to_whatsapp=false` — o grafo roda normalmente (debounce, tools de RAG, checkpoint), só o envio pela Graph API é pulado.
- Rotas (`api`): `POST /api/v1/platform-admin/playground/messages` (`{tenant_id, session_id, message}` → `{responses, tokens_used, current_agent, grouped}`), `DELETE /api/v1/platform-admin/playground/conversations/{tenant_id}/{session_id}` (higiene do checkpoint, melhor esforço).
- Front (`web`): `AdminPlaygroundPanel.tsx` — seletor de tenant, chat com indicador "digitando", aviso de mensagem agrupada pelo debounce, erro inline sem apagar o histórico, "Nova conversa" (gera novo `session_id`, limpa o chat, dispara `DELETE` da sessão abandonada).
- Fora de escopo: anexos/mídia, streaming de resposta, trace do grafo (usar Langfuse).

## Billing / Créditos

- Gateway de pagamento: **Stripe**.
- Modelo: pré-pago por **créditos**.
- **Valor do crédito (interno)**: 1 crédito = **R$ 0,10** (referência interna para calibrar pacotes e consumo; nunca exibido ao cliente em R$, só como saldo de créditos).

### Pacotes de compra (com bônus progressivo)

| Pacote | Preço | Créditos | Bônus |
|---|---|---|---|
| Starter | R$ 100 | 1.000 | — |
| Growth | R$ 250 | 2.750 | +10% |
| Scale | R$ 500 | 6.000 | +20% |
| Enterprise | R$ 1.000 | 13.000 | +30% |

> ✅ Esses 4 pacotes já existem no banco (seedados via migration Alembic `0003`, todos `active=true`) — não são mais valores hipotéticos. Ajustar preço/créditos depois de validar custo real de LLM/infra é só editar a linha em `credit_packages`, sem deploy novo.

### Regra de consumo — ✅ implementada (fundação + consumo ponderado, calibração de pesos pendente)
- **Não é flat por mensagem.** Consumo é calculado a partir do custo real de cada execução, sempre em **créditos inteiros**:
  - Tokens de input e output, com **pesos diferentes** (`input_weight`/`output_weight`, refletindo o custo real da API) — `tokens_ponderados = tokens_input × input_weight + tokens_output × output_weight`.
  - `créditos = tokens_ponderados / tokens_per_credit`, arredondado pro **inteiro mais próximo** (`ROUND_HALF_UP`, simétrico — não é `ceil` sistemático) — sem casas decimais. Consumo muito barato pode arredondar pra 0 créditos (sem mínimo de 1 crédito por cobrança, decisão deliberada). Sem migração de histórico: transações já lançadas antes dessa mudança continuam com as casas decimais que já tinham.
  - Novas linhas de `pricing_configs` precisam carregar `transcription_credits_per_minute`; se vier `NULL`, a transcrição de áudio passa a ser gratuita (o worker só registra um warning).
  - Tools de geração de documento somam `DOCUMENT_GENERATION_CREDIT_COST` por arquivo, além dos tokens. O custo próprio de ingestão e retrieval do RAG ainda não é instrumentado.
- ✅ **`pricing_configs` — configuração global versionada (não tenant-scoped)**: tabela seedada (migration `0013`) com os valores aprovados — `tokens_per_credit=1000`, `input_weight=0.3`, `output_weight=1.0`. Nunca editar uma linha existente — mudar pesos/proporção insere uma linha nova com `effective_at`; a config vigente é a de `effective_at` mais recente já alcançado. Cada lançamento de consumo grava o `pricing_config_id` usado (auditoria/recalculabilidade do histórico). Leitura via `get_current_pricing_config` (`apps/api/app/services/pricing.py` e `apps/worker/app/pricing.py`, mesmo padrão duplicado por serviço da antiga env) — nenhuma constante de pricing fica hardcoded no código de negócio. As envs `CREDIT_TOKENS_PER_CREDIT` foram **removidas** dos dois serviços.
- **Como funciona hoje**: o `agents` devolve `tokens_used` (total, mantido por compatibilidade) **e** `tokens_input`/`tokens_output` separados (soma do `usage_metadata` das mensagens de IA da execução, incluindo chamadas com tool_calls) em `POST /messages` e `POST /summaries`; o `worker`/`api` calculam `calcular_creditos(tokens_input, tokens_output, tokens_used, pricing_config)` (função espelhada nos dois serviços), gravam `tokens_used`/`credits_consumed` (agora `Numeric(12,4)`) na primeira mensagem de resposta, lançam `credit_transactions` (tipo `consumption`, negativo, `related_message_id`, `tokens_input`/`tokens_output`/`pricing_config_id` para auditoria) e atualizam `tenants.credit_balance` (idem fracionado), tudo na mesma transação. ⚠️ **Fallback de transição**: se o `agents` ainda não devolver o breakdown (deploy intermediário), `tokens_input`/`tokens_output` chegam zerados e o cálculo trata `tokens_used` inteiro como output (peso 1.0) — cobra a mais, nunca a menos, só durante a janela de deploy.
- ✅ **Lock de concorrência**: o débito em `tenants`/`end_customer_balances` faz `SELECT ... FOR UPDATE` na linha da wallet antes do update relativo — mensagens simultâneas do mesmo tenant/contato serializam no débito, sem race de leitura de saldo obsoleto.
- ✅ **Bloqueio por saldo esgotado implementado**: o `worker` (`process_inbound_message`) consulta `credit_balance` do tenant antes de chamar o `agents` service — quando `credit_balance <= 0` **e o turno não é custeado pelo cliente final** (ver "Cobrança do cliente final" abaixo — moeda única), a chamada é pulada (nenhum débito, nenhum custo de LLM) e o cliente final recebe **silêncio total**: a mensagem já persistida pelo `api` fica apenas visível em `/conversas`, esperando um humano do escritório assumir (mesmo comportamento do modo `human`). O painel (`web`) mostra um banner de aviso (`LowBalanceBanner`, reaproveitando `GET /api/v1/billing/balance`) nas páginas do tenant (`/conversas`, `/base-de-conhecimento`, `/configuracoes/whatsapp`) com link pra `/creditos`; omitido na própria `/creditos` (redundante com o saldo já exibido ali). Sem buffer de tolerância — o limite é exatamente `<= 0`.
- ✅ **Aviso de créditos por e-mail ao escritório** (migration `0047`): trigger `team_queue_credit_alert` em `tenants.credit_balance` enfileira em `team_emails` um `low_credits` quando o saldo cruza para baixo de 20% da última compra (`low_credits_threshold`, 100 créditos sem compra registrada) e um `credits_depleted` quando chega a `<= 0` — 1 linha por administrador ativo do escritório, uma vez por cruzamento (rearma após recompra). Trigger no banco cobre todos os caminhos de débito (`worker`, conversas de teste, resumo); `SECURITY DEFINER` e falha engolida, nunca bloqueia o débito. O `worker` (`deliver_team_emails`) reconfere saldo e papel antes de enviar e cancela se o escritório já recarregou. Link do e-mail: `/escritorios?escritorio={id}&destino=creditos`. O e-mail da Advoxs (`ADMIN_NOTIFICATION_EMAIL`) quando um saldo zera continua existindo, separado.
- O resumo de conversa sob demanda e as conversas de teste também debitam créditos pela mesma fórmula ponderada (`calcular_creditos`, via `apps/api/app/services/pricing.py`), com o mesmo lock e o mesmo registro de auditoria.
- Toda transação (compra ou consumo) é registrada em `credit_transactions` (auditoria por tenant) — os tipos `resale`/`adjustment` já são aceitos pelo check constraint (preparado para a próxima etapa de revenda ao cliente final), ainda sem nenhuma rota que os gere.
- Saldos e valores de crédito expostos pela API (`/api/v1/billing/balance`, `/api/v1/dashboard`, painel de admin) são `float` (antes `int`) — o `web` formata com `formatCredits` (`src/lib/format.ts`, `toLocaleString("pt-BR", { maximumFractionDigits: 2 })`).
- ✅ **Visibilidade de créditos para o tenant implementada** (Etapa 5 do plano de wallet unificada, `docs/superpowers/specs/2026-07-17-visibilidade-creditos-tenant-design.md`): extrato geral em `/creditos`, consumo por conversa e saldo/consumo dos clientes finais reunidos em `/configuracoes/cobranca-clientes` (ver "Cobrança do cliente final" abaixo) — ver detalhes nas respectivas seções de Frontend acima. Regra transversal: nenhuma tela do tenant menciona "tokens", só "créditos" (as `description` gravadas no ledger por `worker`/`api` também foram limpas dessa palavra).
- ✅ **Consolidação em abas** (`docs/superpowers/specs/2026-07-22-consolidacao-billing-cliente-final-design.md`): `/configuracoes/cobranca-clientes` reúne, como 3 abas (`EndCustomerBillingTabs`) — **Configurações** (chaves Stripe + CRUD de pacotes, `EndCustomerBillingPanel`), **Clientes** (`EndCustomerList`, só aparece quando a cobrança está habilitada) e **Consumo** (`ConversationsUsageReport`, movido de `/conversas`) — o que antes vivia espalhado em 2 lugares diferentes.
- ✅ **Cadastro self-service com pagamento implementado**: o escritório escolhe um pacote em `/` (ver seção Frontend) e o `api` (`POST /api/v1/signup/checkout`) cria uma Stripe Checkout Session (modo `payment`, sem assinatura recorrente) guardando os dados do cadastro (nome, e-mail, hash da senha, pacote) na `metadata` da sessão — **nada é persistido no banco antes do pagamento confirmar**. O webhook (`POST /api/v1/webhooks/stripe`, assinatura validada via `STRIPE_WEBHOOK_SECRET`) trata `checkout.session.completed`: cria `tenant`+`user`(`role=admin`)+`credit_transactions` (tipo `purchase`) numa única transação, e atualiza `tenants.credit_balance`. Idempotente pela `id` da Checkout Session (`stripe_payment_id`) — webhook duplicado (retry da Stripe) não duplica tenant/crédito. `GET /api/v1/signup/status` é consultado pelo front (`/cadastro/sucesso`) até a conta ficar pronta. O webhook também gera o token one-time do auto-login (best-effort, `store_login_token` em `app/services/signup_tokens.py` — Redis `signup:handoff:{session_id}` TTL 120s + `signup:token:{sha256}` TTL 900s, GETDEL nos dois; recompra não gera), entregue uma única vez pelo `signup/status` e trocado por par JWT em `POST /api/v1/auth/signup-login` (ver Frontend/`/`).
- ✅ **Recompra de créditos implementada** (`/creditos`, escritório já cadastrado): mesmo webhook único (`POST /api/v1/webhooks/stripe`), mas a metadata da sessão carrega `flow="recompra"` em vez dos dados de cadastro — o `tenant_id` vem do JWT do tenant autenticado no momento de criar o checkout (`POST /api/v1/billing/checkout`), nunca do corpo da requisição, e é gravado na metadata pelo servidor. `process_checkout_completed` ramifica por esse campo: `flow="recompra"` credita um `tenant` já existente (soma em `credit_balance`, lança `credit_transactions` tipo `purchase`) **sem criar** `user`/`tenant` novos; ausência do campo (formato do cadastro self-service, já em produção) continua indo pro fluxo antigo, sem nenhuma mudança de comportamento. Mesma idempotência por `stripe_payment_id`, compartilhada entre os dois fluxos.

### Cobrança do cliente final — ✅ implementada (segunda camada, independente do billing acima)

Além do billing tenant→plataforma (acima), cada tenant pode cobrar os **próprios clientes finais** pelo uso dos agentes no WhatsApp, usando a **conta Stripe do próprio tenant** — completamente independente da Stripe da plataforma. Mesmo modelo de créditos, dois ledgers/saldos separados — mas ✅ **moeda única (implementada)**: uma execução do agente nunca debita os dois ao mesmo tempo. Quando a cobrança está habilitada **e** o cliente final tinha saldo positivo antes da chamada, o turno é **custeado só pela wallet do cliente final**; senão, é custeado só pelo estoque do tenant com a plataforma (regra da seção "Regra de consumo" acima) — decidido inteiramente no `worker`, antes de qualquer chamada ao `agents`.

✅ **Dois modelos de provedor Stripe, coexistindo via `tenant_billing_settings.billing_provider`** (migration `0021` — colunas `billing_provider`, default `"standalone"`, `stripe_account_id` e `stripe_account_status`): **Stripe Connect (Accounts v2)** é a via atual — o tenant nunca sai do painel Advoxs nem cola nenhuma credencial da própria Stripe, conclui um onboarding embutido (Connect.js) direto em `/configuracoes/cobranca-clientes`. O modelo **standalone** (secret key + webhook secret colados manualmente — bullets abaixo) é legado/transitório: continua funcionando pra quem já tinha configurado a cobrança antes desta entrega, mas não pode mais ser configurado do zero — `PATCH /end-customer-billing/settings` recusa (`400`) receber `stripe_secret_key` quando o tenant ainda não tem nenhuma linha em `tenant_billing_settings`, direcionando pra `POST /end-customer-billing/connect-account` em vez disso. Spec completa: `docs/superpowers/specs/2026-07-24-stripe-connect-cobranca-cliente-final-design.md`.

- ✅ **Onboarding Connect** (`POST /end-customer-billing/connect-account`, `apps/api/app/services/stripe_connect.py`): na primeira chamada cria a conta conectada v2 (`identity.country="BR"`, `dashboard="full"`, `defaults.responsibilities.{fees_collector,losses_collector}="stripe"`, capability `card_payments` já solicitada na própria criação da conta) com uma chave restrita própria (`stripe_connect_secret_key` — escopo Connected Accounts + Account Sessions, nunca a chave do billing tenant→Advoxs nem a secret key cifrada de nenhum tenant `standalone`). A capability `pix_payments` **não pode** ser pedida na chamada v2 de criação da conta (`configuration.merchant.capabilities` não a suporta nesta API — só um subconjunto de capabilities tem suporte a Accounts v2), então é solicitada numa chamada de fallback separada e best-effort, via a API v1 clássica de Capabilities (`stripe.Account.modify_capability(account_id, "pix_payments", requested=True, ...)`, apontando pro `id` da conta v2 já criada) — uma falha aqui nunca impede a conta de existir nem de seguir pro onboarding, só loga e segue sem Pix. Toda chamada ao endpoint (a primeira ou as seguintes) devolve o `client_secret` de uma **Account Session** nova (`stripe.AccountSession.create`, componente `account_onboarding`), consumido pelo frontend (`ConnectAccountOnboarding.tsx`, Connect.js via `loadConnectAndInitialize`) pra montar o formulário de onboarding embutido num container da própria página — sem redirect externo; a própria Stripe pergunta PF vs CNPJ e valida os dados dentro do iframe. `EndCustomerBillingPanel` ramifica a UI inteira por `billing_provider`: tenants `"connect"` veem só esse bloco de onboarding + um toggle "Cobrar meus clientes pelo uso dos agentes" com submit próprio (`PATCH /settings` só com `{enabled}`, desabilitado até `stripe_account_status="active"`); tenants `"standalone"` continuam vendo o formulário antigo de secret key/webhook secret (bullet "Painel" abaixo).
- ✅ **`stripe_account_status` com self-heal e 3 estados** (`onboarding` | `in_review` | `active`, `resolve_account_status` em `apps/api/app/services/stripe_connect.py`, compartilhada com o webhook de `account.updated`): `"active"` quando `capabilities.card_payments == "active"`; `"in_review"` quando o tenant já enviou os dados (`details_submitted=true`) mas a Stripe ainda não terminou de processar; `"onboarding"` caso contrário. Como o webhook `account.updated` pode nunca chegar (endpoint mal configurado do lado da Stripe, ou a conta simplesmente demora a ativar as capabilities depois do "Revisar e confirmar"), `create_or_refresh_connect_account` também revalida o status ao vivo (`stripe.Account.retrieve`) toda vez que a tela de onboarding é aberta, corrigindo `stripe_account_status` no banco sem depender só do webhook — descoberto em produção quando uma conta já totalmente ativa na Stripe ficou presa mostrando o onboarding pra sempre porque o webhook nunca atualizou o campo. `EndCustomerBillingPanel.tsx` usa os 3 estados pra decidir o que mostrar: `"active"` → badge "Sua conta Stripe já está configurada" + `ConnectEarnings`; `"in_review"` → aviso "sua conta está em análise" em vez do formulário (evita reapresentar o onboarding — que faria o usuário achar que o envio anterior falhou — enquanto é só questão de esperar a Stripe terminar; o componente `ConnectAccountOnboarding` ainda é montado com `visible={false}` nesse estado, só pra manter o self-heal rodando a cada carregamento da tela, sem montar o widget da Stripe); qualquer outro valor → formulário de onboarding normal.
- ✅ **Checkout em Direct charge**: pra `billing_provider="connect"`, `create_end_customer_checkout_session` cria a Checkout Session com a chave da própria plataforma (`stripe_connect_secret_key`) e `stripe_account=<acct_id do tenant>` (kwarg extraído pelo SDK como `Stripe-Account` — não vai no corpo da sessão) — o dinheiro cai direto na conta conectada do tenant (merchant of record), **sem `application_fee_amount`** (a Advoxs não cobra comissão sobre essa cobrança, só sobre a venda de créditos própria ao tenant). Pra `"standalone"`, comportamento inalterado (chave cifrada do próprio tenant).
- ✅ **Tenant vê quanto já recebeu** (`GET /end-customer-billing/connect-account/earnings`, `ConnectEarnings.tsx` em `/configuracoes/cobranca-clientes`, só aparece com `stripe_account_status="active"`): saldo disponível/pendente + últimos repasses, lidos ao vivo da própria Stripe (`Balance.retrieve`/`Payout.list` com `stripe_account=<acct_id>`, mesma `stripe_connect_secret_key` do onboarding) — nada é guardado em cache no nosso banco. ⚠️ Exige permissão de leitura em **Balance** e **Payouts** na coluna "Permissões do Connect" dessa chave — sem isso, `502` (mesma categoria de erro de permissão já documentada no onboarding acima).
- ✅ **Dashboard financeiro: faturamento por mês e por cliente** (`docs/superpowers/specs/2026-07-28-dashboard-financeiro-tenant-design.md`) — resolve exatamente a lacuna do bullet acima: `ConnectEarnings` mostra quanto está parado/foi repassado na conta Stripe do tenant, mas nunca respondeu "quanto eu faturei este mês" nem "qual cliente mais gastou", já que a Stripe não agrega por cliente final e o saldo Connect mistura tudo. Tabela nova `end_customer_subscription_payments` (migration `0023`, tenant-scoped, RLS de verdade, `stripe_invoice_id` `UNIQUE` — idempotência de webhook repetido) grava 1 linha por invoice pago de uma assinatura mensal recorrente (cobre tanto a cobrança de criação quanto cada renovação, já que a Stripe dispara `invoice.payment_succeeded` nas duas situações — não existe um evento separado só pra primeira cobrança). `_record_subscription_payment`, chamada de dentro de `process_end_customer_subscription_renewed` (`apps/api/app/services/end_customer_billing.py`) depois de já atualizar `status`/`current_period_end` da assinatura, grava `amount_brl` (copiado de `end_customer_credit_packages.price_brl` no momento do pagamento — se o pacote foi excluído depois, a função só loga um warning e não grava a linha, sem desfazer a atualização de status já commitada) e `paid_at` extraído de `status_transitions.paid_at` do invoice (`_extract_paid_at` — momento real do pagamento na Stripe, não o do nosso processamento do webhook). `GET /end-customer-billing/revenue?from=&to=` (`get_revenue_report`) soma essa tabela **com** `end_customer_credit_transactions` tipo `purchase` (compra avulsa de créditos) e devolve receita bruta (sem desconto de reembolso nesta v1) agregada de duas formas: `by_month` (cronológico) e `by_customer` (ordenado por total **decrescente**, ao contrário do `by_month` — é o ranking "quem mais gastou" que importa aqui, não a ordem de cadastro) — 100% calculado a partir do nosso próprio banco, **nunca** uma chamada à Stripe em tempo de leitura. Só disponível pra `billing_provider="connect"` (`404` caso contrário — pra `standalone` o dinheiro do cliente final nunca passa pela conta da Advoxs nem por essa tabela, não tem o que reportar). Front: aba **Faturamento** em `/configuracoes/cobranca-clientes` (`RevenueReport.tsx`, gráfico de barras mensal via `MonthlyBarChart.tsx` — reaproveitado do gasto do tenant em `/creditos`, ver Frontend abaixo — mais uma tabela "Por cliente"), com o mesmo seletor de período (presets 7/30/90 dias + intervalo customizado) do relatório de consumo. A aba só aparece em `EndCustomerBillingTabs.tsx` quando `enabled && billing_provider === "connect"` — checar só `enabled` mostraria a aba (vazia, sem endpoint que funcione) pra tenant `standalone` com a cobrança habilitada, que também tem `enabled=true` mas nunca tem `billing_provider="connect"`.
- ✅ **Webhook único de Connect** (`POST /api/v1/webhooks/stripe/connect` — endpoint novo, separado de `/webhooks/stripe/tenant/{tenant_id}` abaixo, que continua existindo só pra `"standalone"`): um único segredo de assinatura da plataforma (`stripe_connect_webhook_secret`) valida eventos de **todas** as contas conectadas de todos os tenants; o tenant é resolvido via `event["account"]` (lookup em `stripe_account_id`), nunca por um path param — evento de conta desconhecida ou sem `account` no payload é ignorado com `200`. Trata `checkout.session.completed` (mesma lógica de crédito de sempre, `process_end_customer_checkout_completed`, agora também acionada por compras via Connect) e `account.updated` — confirmado, contra a doc atual da Stripe e o SDK instalado, como o único evento compatível com `stripe.Webhook.construct_event` pra mudança de status/capability de uma conta v2 (existe também um evento v2 nativo "thin", `capability_status_updated`, mas ele usa uma API de eventos totalmente diferente — sem `event["account"]`, sem `data.object` — incompatível com o verificador de assinatura usado aqui; adotá-lo exigiria endpoint/verificação próprios, fora de escopo). `account.updated` atualiza `stripe_account_status` pra `"active"` quando `capabilities.card_payments == "active"` no payload, senão mantém `"onboarding"`.

✅ **Assinatura mensal recorrente do cliente final** (`docs/superpowers/specs/2026-07-25-assinatura-recorrente-cliente-final-design.md`, só disponível pra tenants `billing_provider="connect"` — nunca `"standalone"`, já que depende de Direct charge em `mode="subscription"` sobre a conta conectada): além do pacote avulso de créditos, o tenant pode cadastrar um pacote de assinatura mensal com acesso **ilimitado**, cobrado recorrentemente na mesma conta conectada, sem passar pela wallet de créditos do cliente final.

- ✅ **`kind` em `end_customer_credit_packages`** (migration `0022`): coluna nova `kind` (`"one_time"` default | `"subscription"`), validada em `EndCustomerCreditPackageIn` e **imutável** depois de criado — `EndCustomerCreditPackageUpdate` (`PATCH /end-customer-billing/packages/{id}`) nem aceita o campo. `credits_granted` deixou de ser `NOT NULL` (só obrigatório quando `kind="one_time"`, via validação Pydantic; um pacote `subscription` sempre tem `credits_granted=NULL`, já que o acesso é ilimitado, não medido em créditos). `POST /end-customer-billing/packages` recusa (`409`) criar um pacote `kind="subscription"` quando o tenant ainda não é `billing_provider="connect"`.
- ✅ **Tabela `end_customer_subscriptions`** (migration `0022`, tenant-scoped **com RLS de verdade** — mesma policy `tenant_isolation` das demais tabelas tenant-scoped, corrigido já nesta migration): 1 linha por `(tenant_id, contact_phone_number)` (`UNIQUE`), guarda `stripe_subscription_id` (`UNIQUE`), `status` e `current_period_end` — ver Modelo de Dados.
- ✅ **Checkout com `mode="subscription"`**: `create_end_customer_checkout_session` ramifica por `package.kind` — um pacote `subscription` monta `price_data.recurring={"interval": "month"}` e cria a sessão com `mode="subscription"` (em vez de `"payment"`), sempre em Direct charge na conta conectada do tenant (mesmo mecanismo do pacote avulso, sem `application_fee_amount`).
- ✅ **3 eventos novos no webhook único de Connect** (`POST /api/v1/webhooks/stripe/connect`): `checkout.session.completed` passou a despachar pras **duas** funções de processamento (`process_end_customer_checkout_completed` + `process_end_customer_subscription_created`) — cada uma checa a própria `metadata.kind` (`"end_customer_purchase"` vs `"end_customer_subscription"`) e não faz nada se não bater, já que compra avulsa e assinatura são o mesmo tipo de evento Stripe, diferenciado só pela metadata. `invoice.payment_succeeded` (renovação mensal, `process_end_customer_subscription_renewed`) atualiza `status`/`current_period_end` **silenciosamente** — sem notificar o cliente, decisão deliberada pra evitar spam mensal. `customer.subscription.deleted`/`.updated` (`process_end_customer_subscription_status_changed`) atualizam `status`; só o `deleted` (cancelamento) manda aviso via WhatsApp ("Sua assinatura mensal foi cancelada — o atendimento volta a consumir créditos normalmente"), `updated` (ex: `past_due`) é silencioso.
- ⚠️ **2 bugs reais encontrados e corrigidos durante a revisão desta feature** (documentados em comentário no próprio código, `apps/api/app/services/end_customer_billing.py` — divergem do que a spec original assumia):
  - **Upsert, não `INSERT` cego, em `process_end_customer_subscription_created`**: a unique constraint de `end_customer_subscriptions` é por `(tenant_id, contact_phone_number)`, não por `stripe_subscription_id` sozinho — um cliente que cancelou (a linha sobrevive, só o `status` muda) e depois re-assina ganha um `stripe_subscription_id` **novo** da Stripe; um `INSERT` cego colidiria com a linha antiga (`IntegrityError`, a Stripe reagenda o webhook pra sempre, o cliente nunca é reativado). A função reaproveita a linha existente quando encontra um `(tenant_id, contact_phone_number)` já cadastrado, resetando `current_period_end=None` (mesma tolerância do caminho de criação — ver ponto seguinte).
  - **Extração dupla do id da subscription em `invoice.payment_succeeded`** (`_extract_subscription_id`): a versão da API Stripe pinada no projeto (`2026-06-24.dahlia`) não expõe mais `invoice.subscription` como campo raiz — só `invoice.parent.subscription_details.subscription`. Sem esse fallback pro path novo (tentado depois do legado, por retrocompatibilidade), `invoice.get("subscription")` seria sempre `None` num payload real e renovações nunca atualizariam nada, silenciosamente.
- ✅ **Checagem no `worker`** (`InboundContext.end_customer_has_active_subscription`, `apps/worker/app/tasks/inbound_context.py`/`messages.py`): resolvida em `_load_context` por uma query que trata `current_period_end IS NULL` como "ainda ativa, confia no `status`" — cobre deliberadamente a corrida em que `checkout.session.completed` chega antes do primeiro `invoice.payment_succeeded` (que é quem preenche o período pela primeira vez). Quando `True`: `maybe_enter_gate` nunca entra no billing gate (mesmo com o saldo avulso do cliente final zerado) e `process_inbound_message` não debita **nenhum** dos dois lados (nem `end_customer_balances`, nem `tenants.credit_balance`) — o tenant absorve o custo do LLM daquele turno, sem teto automático nesta v1.
- ✅ **Lista do WhatsApp com 2 seções** (`_packages_to_sections`, `apps/worker/app/billing_gate.py`): quando o tenant tem ao menos 1 pacote `kind="subscription"` ativo, a lista interativa do billing gate mostra 2 seções ("Pacotes de créditos" + "Assinatura mensal"); sem pacote de assinatura cadastrado, cai numa seção única (comportamento anterior preservado).
- ✅ **Front** (`EndCustomerBillingPanel.tsx`): o seletor "Avulso (créditos)"/"Assinatura mensal (ilimitado)" no formulário de criação de pacote só aparece pra tenants `billing_provider="connect"`; o campo de créditos concedidos fica escondido quando `kind="subscription"` (não se aplica); a listagem de pacotes mostra um badge "Mensal"/"Avulso" por linha.

- **Opt-in por tenant**: toggle `enabled` em `tenant_billing_settings` — sem configurar, o agente responde de graça como hoje, pra todo tenant existente (nenhuma mudança de comportamento).
- **Painel** (`/configuracoes/cobranca-clientes`, branch `billing_provider="standalone"`): o tenant cola a secret key e o webhook secret da própria Stripe e cadastra os próprios pacotes de crédito (CRUD completo — `/api/v1/end-customer-billing/packages`) — a **proporção token/crédito nunca é configurável pelo tenant** (é a `pricing_configs` global, ver "Regra de consumo"; a coluna `end_customer_tokens_per_credit` em `tenant_billing_settings` está **deprecada**, mantida no schema mas não lida mais por `worker`/`api` — ✅ o campo também já foi removido do formulário do painel, e habilitar a cobrança (`PATCH /end-customer-billing/settings`) não exige mais esse valor, só a secret key da Stripe). A tela mostra a **URL do webhook** (`https://<api>/api/v1/webhooks/stripe/tenant/{tenant_id}`) que o tenant precisa colar no Dashboard da própria conta Stripe, evento `checkout.session.completed`.
- ✅ **Habilitar exige pacote ativo**: `PATCH /end-customer-billing/settings` recusa (`400`) `enabled=true` quando o tenant não tem nenhum `EndCustomerCreditPackage` ativo cadastrado — mesmo padrão já usado pra exigir a secret key da Stripe antes de ativar. Evita o cliente final ficar travado, sem saldo e sem nada pra comprar, assim que a feature é ligada. Sem mudança no frontend: o `EndCustomerBillingPanel` já repassa genericamente o `detail` de qualquer erro 400 (mecanismo coberto por teste já existente).
- ✅ **Saldo e consumo dos clientes finais** (`EndCustomerList`, aba "Clientes" da mesma página, só renderiza quando `enabled=true`): tabela com contato, saldo atual, total comprado e total consumido por cliente final — `GET /api/v1/end-customer-billing/customers` agrega `end_customer_balances` + `end_customer_credit_transactions` (soma de `purchase`/`consumption`) por `contact_phone_number`, ordenado por consumo desc. O cliente final em si nunca acessa a web — só interage pelo WhatsApp com a secretária, que já checa saldo e oferece pacotes; esta tela é só para o tenant acompanhar. ✅ **Remoção manual de créditos**: botão "Remover créditos" por contato (`POST /end-customer-billing/customers/{contact_phone_number}/zero-balance`) zera o saldo na hora — se o cliente falar de novo, precisa comprar créditos novamente. Lança uma transação `adjustment` no ledger (auditável, tipo já aceito no schema desde a fundação da wallet unificada, nunca usado até aqui) e trava a linha do saldo (`FOR UPDATE`) antes de zerar, mesmo padrão de lock do `worker` nos débitos.
- **Checkout gerado dinamicamente**: quando o cliente final decide comprar créditos, o billing gate determinístico (`apps/worker/app/billing_gate.py`, ver seção abaixo) chama um endpoint interno do `api` (`POST /api/v1/internal/end-customer-billing/checkout`, autenticado por `INTERNAL_SERVICE_KEY` — chave de serviço própria, direção oposta da `AGENTS_API_KEY`) que cria a Checkout Session **com a secret key do tenant** (`api_key=` explícito em cada chamada — nunca `stripe.api_key` global, que vazaria entre tenants concorrentes) e devolve só a URL; a secret key nunca chega no `agents`.
- **Webhook por tenant** (`POST /api/v1/webhooks/stripe/tenant/{tenant_id}`): o `tenant_id` na URL é só roteamento pra achar o webhook secret certo antes de validar a assinatura (não dá pra "tentar" o secret de todos os tenants contra um payload); tenant inexistente ou assinatura inválida devolvem o mesmo `400` genérico (sem oráculo de enumeração de tenant). Credita `end_customer_balances`, lança `end_customer_credit_transactions` (idempotente por `stripe_payment_id`) e manda uma mensagem de confirmação via WhatsApp (`messages.sender_type="system"`) — best-effort: uma falha ao mandar a confirmação não desfaz o crédito, que já foi commitado antes. ⚠️ Essa compra ainda credita o cliente final **sem debitar o estoque do tenant** (não é uma revenda de verdade — isso é a próxima etapa do plano de wallet unificada, `docs/superpowers/plans/2026-07-17-etapa-2-consumo-ponderado.md`, que documenta a Etapa 1+2 já feitas).
- ✅ **Moeda única no `worker`**: `process_inbound_message` lê o saldo do cliente final antes de chamar o `agents` e decide `customer_funded = enabled and balance > 0` — se `True`, debita **só** `end_customer_balances` (créditos ponderados, `calcular_creditos`, com lock e auditoria); se `False`, debita **só** `tenants.credit_balance`. O gate de saldo esgotado do tenant (`credit_balance <= 0` → silêncio total) **não dispara** quando `customer_funded` é `True` — o turno roda mesmo com o estoque do tenant zerado, porque esse crédito específico não sai mais dali.
- **`/pagamento-confirmado`**: página pública do `web` (sem sessão, sem polling) — destino do `success_url`/`cancel_url` do checkout do cliente final; a confirmação de fato chega pelo WhatsApp via o webhook acima. ✅ `success_url`/`cancel_url` carregam `?status=sucesso`/`?status=cancelado` respectivamente, e a página (`PagamentoConfirmadoContent`) mostra a mensagem certa pra cada caso — sem parâmetro, cai no texto de sucesso (fallback).

#### Billing gate determinístico — ✅ implementado (único mecanismo — sem rollout gradual, sem mecanismo antigo)

> `docs/superpowers/specs/2026-07-22-billing-gate-deterministico-design.md` / `docs/superpowers/plans/2026-07-22-billing-gate-implementacao.md` — desenho original (rollout gradual). `docs/superpowers/specs/2026-07-23-gate-unico-deterministico-design.md` / `docs/superpowers/plans/2026-07-23-gate-unico-deterministico.md` — remoção do mecanismo antigo, que tornou este o único caminho.

Sempre que `tenant_billing_settings.enabled = true`, o funil "sem saldo → escolher pacote → pagar → liberado" nunca passa pelo `agents` (LLM) — é uma máquina de estados determinística, inteiramente no `worker` (`apps/worker/app/billing_gate.py`), usando mensagens nativas do WhatsApp (`interactive`/`list` na Meta, `send-option-list` na Z-API — ver "Paridade entre provedores" logo abaixo), zero custo de LLM. `conversations` tem o terceiro estado `billing_gate` + `billing_gate_step`/`billing_gate_retries`/`billing_gate_checkout_url` (ver Modelo de Dados). Não existe mais um mecanismo alternativo — o antigo (embutido no grafo do `agents`) foi removido de vez.

- ✅ **Paridade entre provedores** (`docs/superpowers/specs/2026-07-29-billing-gate-zapi-paridade-design.md`): o gate funciona igual pra tenants na Meta e na Z-API — `billing_gate.py` roteia o envio por provedor através de `_send_text`/`_send_list`, que decidem a credencial e o formato de payload certos (Meta: `send_interactive_list_message`, com seções nomeadas quando o tenant tem avulso + assinatura; Z-API: `apps/worker/app/clients/zapi.py::send_zapi_option_list`, lista achatada — a Z-API não expõe o conceito de seção, então avulso e assinatura entram na mesma lista, diferenciados só pela `description` de cada opção). A seleção do cliente final é resolvida do mesmo jeito nos dois casos: o texto recebido é comparado contra o nome do pacote (`_resolve_package_by_title`) — a Z-API devolve `listResponseMessage.title` no webhook (`extract_inbound_zapi_message`, `apps/api/app/schemas/whatsapp.py`), que já chega igual ao `list_reply.title` da Meta, sem precisar de nenhuma lógica de resolução por id.

- **Entrada** (`maybe_enter_gate`, checado a cada mensagem em `process_inbound_message`, antes do fluxo normal): cobrança habilitada + não isento + saldo do contato `<= 0` → transiciona `agent`→`billing_gate`.
- **Steps**: `null` (abre o gate — manda texto de boas-vindas + lista interativa de pacotes) → `aguardando_selecao_pacote` (resolve a seleção **pelo título/nome do pacote**, já que o parser do webhook (`extract_inbound_messages`) persiste a resposta de uma lista como `title`, não `id`, e `messages.content` não guarda o `message_type` original; gera o link de pagamento via `POST /internal/end-customer-billing/checkout` e armazena em `billing_gate_checkout_url`) → `aguardando_pagamento` (reenvia o link já armazenado — nunca gera um novo).
- **Retries**: reseta a 0 a cada mudança de step, incrementa só numa resposta não reconhecida dentro do mesmo step; em `MAX_RETRIES = 3` sem sucesso, escala pra `state = "human"`.
- **Falha de envio (WhatsApp/Stripe) dentro do gate**: escala pra `human` também (não só resposta não reconhecida) — sem isso, uma falha de rede deixaria a conversa travada em `billing_gate` pra sempre, já que a válvula de escape por retry só cobria respostas, não exceções.
- **Fechamento do ciclo**: o webhook Stripe do tenant (`process_end_customer_checkout_completed` → `_send_purchase_confirmation`, `apps/api/app/services/end_customer_billing.py`) sempre transiciona a conversa direto de `billing_gate` pra `agent` (sem acionar o `agents`).
- **Fora de escopo**: `apps/web` não tem UI dedicada pro estado `billing_gate` (uma conversa nesse estado aparece como "não humana" no painel).
- ✅ **Auto-recuperação de uma corrida rara com a isenção de cobrança** (ver subseção abaixo): se o tenant isenta um contato no instante exato entre o `worker` ler o contexto (`_load_context`) e comitar a entrada no gate, a conversa pode ficar `state="billing_gate"` com `end_customer_billing_exempt=true` ao mesmo tempo. `maybe_enter_gate` detecta essa combinação na mensagem seguinte (o próprio topo da função, antes de qualquer outra checagem) e sai do gate na hora (`state="agent"`, reset de step/retries) em vez de perpetuar o bloqueio — sem isso, o curto-circuito de reentrada (`state == "billing_gate"` → `return True`) nunca chegaria a checar a isenção.

#### Isenção de cobrança por contato — ✅ implementado

> `docs/superpowers/specs/2026-07-23-isencao-cobranca-cliente-final-design.md` / `docs/superpowers/plans/2026-07-23-isencao-cobranca-cliente-final.md`

O tenant pode isentar um contato específico da cobrança do cliente final — só em conversas **reais** de WhatsApp (conversas de teste não têm esse botão, decisão deliberada). `PATCH /api/v1/conversations/{id}/billing-exemption` (`{exempt: bool}`) liga/desliga `conversations.end_customer_billing_exempt` (ver Modelo de Dados).

- **Quem paga**: o TENANT, sempre, enquanto isento — mesma regra já aplicada hoje pra qualquer tenant sem a cobrança do cliente final habilitada (nunca é "ninguém paga"). No `worker`, `customer_funded` é forçado `false` mesmo com saldo positivo do cliente final.
- **Cancela o gate em andamento**: ligar a isenção com a conversa em `billing_gate` sai na hora pra `agent` (reset de step/retries); um link de pagamento já gerado fica órfão, sem problema.
- **Idempotente**: chamar o endpoint com o valor que a conversa já tem não reenvia aviso nem produz efeito colateral.
- **Aviso ao cliente é best-effort**: envia um texto fixo via WhatsApp avisando da mudança (ligar/desligar têm textos diferentes) — falha no envio (sem número conectado, erro da Graph API) só loga um warning, nunca desfaz a isenção nem retorna erro pro tenant.
- **Botão só aparece com a cobrança habilitada**: `ConversationOut.end_customer_billing_enabled` (calculado a partir de `tenant_billing_settings.enabled`, não do saldo do contato — um contato isento que nunca comprou nada teria saldo `null` mesmo com a cobrança habilitada) é o que o painel usa pra decidir se mostra o switch "Cobrança gratuita" em `/conversas`.
- **Fora de escopo**: sem histórico de quem ligou/desligou (só o estado atual da flag); sem expiração automática; a flag persiste mesmo se a cobrança do cliente final for desabilitada depois (silenciosamente inofensivo, já que nada debita o cliente final com a cobrança desligada de qualquer forma).

⚠️ **Segredos obrigatórios em produção**: `TENANT_STRIPE_KEY_ENCRYPTION_KEY` (Fernet própria) precisa estar setada, senão salvar a secret key de um tenant quebra com `RuntimeError`. `INTERNAL_SERVICE_KEY` precisa ser o **mesmo valor** no `.env` do `api` e do `worker` — se não setada, a verificação do endpoint interno é **pulada** (mesmo padrão já existente do `AGENTS_API_KEY`), então tratar como obrigatória antes de ir ao ar (hoje falha aberto, não fechado).

#### Pendências da cobrança do cliente final
- [x] ~~Nenhuma validação impede habilitar a cobrança sem nenhum pacote ativo cadastrado~~ (feito — `PATCH /end-customer-billing/settings` recusa `enabled=true` sem pelo menos 1 pacote ativo do tenant, ver bullet "Habilitar exige pacote ativo" acima).
- [x] ~~`success_url`/`cancel_url` do checkout do cliente final apontam pra mesma página, sem distinção visual~~ (feito — ver bullet do `/pagamento-confirmado` acima).
- [ ] Sem custo fixo em créditos por tool (mesma pendência da seção "Regra de consumo" acima, replicada aqui porque agora existem dois lados consumindo).
- [ ] A compra do cliente final ainda **não debita o estoque do tenant** (não é uma revenda com conservação de crédito) — vira uma operação `resale` de verdade na próxima etapa do plano de wallet unificada, junto com CRUD de planos de revenda (templates da plataforma + personalizados).
- [ ] Depreciação do modelo `standalone` — pendente até todos os tenants reais migrarem pra Connect (ver spec).

### Configuração da Stripe — ✅ chaves de teste configuradas e testadas ponta a ponta

- **Chave da API**: usar uma **Restricted API Key** (`rk_test_...`/`rk_live_...`), não a Secret Key completa (`sk_...`) — só com a permissão **Checkout Sessions: Write**, que é a única chamada que o `api` faz (`stripe.checkout.Session.create`). Criar em `dashboard.stripe.com/{test,}/apikeys` → "Create restricted key". Vai em `STRIPE_SECRET_KEY` no `.env` (nunca commitado — `.env` é ignorado pelo git).
- **Sem `payment_method_types`**: o checkout **não** fixa `["card"]` — omitir esse parâmetro ativa os *dynamic payment methods* da própria Stripe (escolhe os métodos mais relevantes por transação: moeda, localização, valor; geridos direto no Dashboard, sem deploy). Nunca reintroduzir esse parâmetro (só é válido pra integrações Terminal/presencial).
- **⚠️ Pegadinha do SDK `stripe-python`**: `event["data"]["object"]` (o payload do webhook) é um `StripeObject` de verdade, **não um dict** — não tem método `.get()` (só `[]`/`in`). Usar `.to_dict()` antes de chamar `.get()` em qualquer campo (`process_checkout_completed` em `app/services/billing.py` já faz isso). Os testes unitários mockam esse objeto como dict puro (mascara esse bug) — há um teste de regressão dedicado (`test_cria_tenant_com_stripe_session_real_nao_dict`) que constrói um `StripeObject` real pra pegar isso.

**Ambiente local (dev)**: usar a [Stripe CLI](https://docs.stripe.com/stripe-cli) pra receber webhooks sem expor a máquina:
```bash
stripe login   # autentica com a conta Stripe (uma vez)
stripe listen --forward-to localhost:8000/api/v1/webhooks/stripe
```
O comando imprime um `whsec_...` — copiar pra `STRIPE_WEBHOOK_SECRET` no `.env` e recriar o container `api` (`docker compose up -d api`). Esse `whsec_...` é efêmero por sessão do `stripe listen`; muda toda vez que o comando é reiniciado.

**Produção**: não usar `stripe listen` (é só dev). Criar um endpoint de webhook real no Dashboard (`dashboard.stripe.com/webhooks` → "Add endpoint") apontando pra `https://<domínio via Cloudflare Tunnel>/api/v1/webhooks/stripe`, evento `checkout.session.completed`. O `whsec_...` gerado nesse endpoint (fixo, não expira) vai em `STRIPE_WEBHOOK_SECRET` do `.env` de produção. `STRIPE_SECRET_KEY` de produção é uma RAK separada em modo live (`rk_live_...`), nunca a mesma chave usada em teste.

### Pendências de billing
- [ ] Definir a margem desejada sobre o custo do LLM para calibrar o N (tokens por crédito).
- [ ] Definir custo fixo em créditos de cada tool (geração de documento, etc.).

## Planos de Assinatura — ✅ modelo de dados + enforcement implementados (Etapa 1)

> Segunda dimensão de billing, independente da wallet de créditos acima — governa quantos **agentes**, **arquivos de base de conhecimento** e (reservado pro futuro) **ferramentas extras** cada tenant pode ter. Ver `docs/superpowers/specs/2026-07-21-planos-assinatura-design.md` pro desenho completo.

- **3 planos públicos + 1 plano "Legado"** (`subscription_plans`, seedados na migration `0017`): Essencial (R$ 97/mês, até 5 agentes, até 50 arquivos de KB/250MB, 300 créditos/mês), Profissional (R$ 247, até 12 agentes, até 150 arquivos/750MB, 1.000 créditos/mês), Escritório Completo (R$ 497, até 30 agentes, até 400 arquivos/1,5GB, 3.000 créditos/mês). Números sujeitos a reajuste — a estrutura (5 dimensões escalando junto) é o que importa. "Legado" tem todo teto `NULL` (sem limite) — nunca aparece pra venda, só migra tenants já existentes e provisiona tenants novos até a Etapa 2 existir (ver abaixo).
- **`get_active_subscription`** (`app/services/subscriptions.py`): resolve a assinatura + plano vigente de um tenant — levanta `RuntimeError` se não encontrar (ausência é erro de deploy, mesmo princípio de `get_current_pricing_config`).
- **Enforcement em 2 pontos**: `POST /api/v1/agents` (limite de `max_agents`, contagem fresca a cada chamada) e `POST /api/v1/knowledge-base/files` (limite de `max_knowledge_base_files` por contagem + `max_knowledge_base_storage_bytes` — substituiu o antigo env global `KB_MAX_TOTAL_SIZE_BYTES`, removido). Os dois também recusam (`409`) quando `tenant_subscriptions.status != "active"`.
- **`max_extra_tools` é só reservado** — nenhuma tool extra existe ainda, zero enforcement.
- ✅ **Todo tenant já existente foi migrado pro plano Legado** (backfill na migration `0017`) — zero regressão, ninguém foi bloqueado retroativamente por já ter mais agentes/arquivos do que os planos públicos permitiriam.
- ✅ **Todo tenant NOVO** (via o cadastro self-service atual, ainda baseado em pacote de crédito único) **também recebe o plano Legado por padrão** (`app/services/default_subscription.py`, mesma transação do provisionamento dos 4 agentes padrão) — comportamento provisório até a Etapa 2.

### Pendências / próximas etapas
- [ ] **Etapa 2**: Stripe Subscriptions de verdade — cadastro público passa a vender os 3 planos (não mais pacote de crédito único), webhook de concessão mensal de créditos (`invoice.payment_succeeded`), endpoint de upgrade de plano (com proration, só upgrade nesta v1).
- [ ] **Etapa 3**: frontend (`apps/web`) — seleção de plano no cadastro, tela de upgrade.
- [ ] Downgrade de plano, cancelamento self-service, catálogo de ferramentas extras — fora de escopo de todas as etapas por ora.

## Integração WhatsApp Business

- Canal: **WhatsApp Business Platform (Cloud API)**.
- Onboarding do número: **conexão manual pelo painel** (mesmo modelo usado por Chatwoot/Chatvolt — substituiu o plano de Embedded Signup, que exigia aprovação da Meta como Tech Provider). ✅ **Implementado**: o escritório faz o setup do lado da Meta (cria/acessa um app, adiciona um System User com role Admin, gera um token de acesso permanente com `whatsapp_business_management`/`whatsapp_business_messaging`, adiciona e verifica o número) e cola as credenciais em `/configuracoes/whatsapp` no painel. O `api` (`POST /api/v1/whatsapp/connect`) valida o token/`phone_number_id` na Graph API (`GET /{phone_number_id}`, obtém o `display_phone_number`), registra o número (`POST /{phone_number_id}/register` com o PIN de 2 fatores) e inscreve o app do tenant na WABA (`POST /{waba_id}/subscribed_apps` — sem isso a Meta não entrega os webhooks de mensagem; falha silenciosa descoberta em produção) **antes** de persistir qualquer credencial — nada é salvo se a Meta rejeitar. O PIN nunca é armazenado, só passa pela request. `GET /api/v1/whatsapp/connection` e `POST /api/v1/whatsapp/disconnect` completam o ciclo (número mascarado na resposta; `access_token` nunca aparece em nenhuma resposta da API). A página de setup também exibe as instruções do passo manual de webhook (URL de callback + verify token prontos pra copiar, e a instrução de assinar o campo `messages`), alimentadas por `GET /api/v1/whatsapp/webhook-config` (autenticado; monta a URL a partir da env `API_PUBLIC_URL`). ⚠️ Pendência de segurança: a validação de assinatura `X-Hub-Signature-256` usa um `META_APP_SECRET` único da plataforma, mas no modelo de app-por-tenant cada app tem um App Secret próprio — por ora a validação fica efetivamente desligada em produção (env vazia); o certo é coletar e cifrar o App Secret por tenant no connect e validar por número.
- **1 número por escritório** (relação `tenant_id` ↔ `phone_number_id` — ou `zapi_instance_id`, ver abaixo — é 1:1).
- Credenciais (access token, `phone_number_id`, `waba_id`) armazenadas de forma **criptografada** no Postgres, vinculadas ao `tenant_id`.

### Conexão via Z-API (não-oficial) — ✅ implementada

> `docs/superpowers/specs/2026-07-29-whatsapp-zapi-design.md` — desenho completo (motivação, alternativas descartadas, contrato dos 3 endpoints novos).

Além da via oficial da Meta acima, o escritório pode conectar o WhatsApp via **Z-API** (`api.z-api.io`) — provedor não-oficial que emula o WhatsApp Web, sem exigir aprovação de negócio nem verificação de número pela Meta: o pareamento é por **QR code**, escaneado no aparelho físico que vai atender. `whatsapp_numbers` ganhou uma coluna discriminadora `provider` (`"meta"` default | `"zapi"`, migration `0024`) — mesmo padrão já usado em `tenant_billing_settings.billing_provider`. As colunas antigas (`phone_number_id`, `waba_id`, `access_token_encrypted`) viraram nullable e 4 colunas novas (`zapi_instance_id` — `UNIQUE`, é a chave de resolução do webhook, equivalente ao `phone_number_id` da Meta —, `zapi_instance_token_encrypted`, `zapi_client_token_encrypted` — obrigatório em conexões novas (a Z-API exige em toda conta; a suposição anterior de que seria só quando a conta ativasse "Client-Token por conta" era incorreta — a coluna continua nullable só por causa de linhas gravadas antes dessa correção), `zapi_webhook_secret`) guardam o bloco Z-API; um check constraint (`ck_whatsapp_numbers_provider_fields`) garante que só o bloco do provedor ativo está preenchido (nunca os dois, nunca nenhum).

- **3 endpoints novos** (`/api/v1/whatsapp/*`, mesmo router de `connect`/`connection`/`disconnect`): `POST /connect-zapi` (`ConnectZApiRequest`: `instance_id`/`instance_token`/`client_token`, todos obrigatórios) valida as credenciais na Z-API (`GET .../status`), gera um `zapi_webhook_secret` próprio (`secrets.token_urlsafe(32)`) e **configura o webhook automaticamente via API** (`POST .../webhooks`, `configure_zapi_webhook`) — diferente da Meta, o tenant não precisa colar nenhuma URL manualmente num painel externo; persiste com `status="disconnected"` (ainda não pareado) e `display_phone_number="Aguardando pareamento"`. `GET /zapi-qrcode` busca a imagem do QR code (`GET .../qr-code-image`, já em base64, pronta pra um `<img src=...>`) pra exibir na tela. `GET /zapi-status` é o polling de conexão (front chama a cada 3s) — revalida ao vivo na Z-API (`GET .../status`) e, na primeira vez que detecta `connected=true`, busca o número pareado (`GET .../device`) e promove `status` pra `"connected"` no banco (self-heal parecido com o `resolve_account_status` do Stripe Connect); falha da Z-API durante o polling é best-effort, devolve o último estado conhecido do banco em vez de quebrar a tela.
- **Decisão de formato de chamada** (`apps/api/app/clients/zapi.py`, mesmo raciocínio espelhado em `apps/agents/clients/zapi.py`): a doc oficial da Z-API é inconsistente entre endpoints sobre onde `instanceId`/`token` devem ir — adotado `instanceId`/`token` no **path** da URL (`/instances/{instance_id}/token/{token}/{endpoint}`) pra todos os endpoints, consistente com `send-text` e mais fácil de testar; `Client-Token` continua indo num header, nunca no path.
- **Webhook de entrada** (`POST /api/v1/webhooks/zapi/{webhook_secret}`, `apps/api/app/api/v1/webhooks/zapi.py` → `handle_zapi_webhook`): o segredo fica **no path**, não num header assinado — diferente da Meta (`X-Hub-Signature-256`), a Z-API não assina o payload de forma nenhuma, então o segredo aleatório na própria URL é a única camada de autenticação do endpoint; resolve o tenant por `zapi_instance_id` (equivalente ao lookup por `phone_number_id` da Meta) e confere que o segredo bate com o `zapi_webhook_secret` daquela linha antes de aceitar. Cada POST da Z-API já é **1 mensagem só** (sem lote como o payload da Meta) — `extract_inbound_zapi_message` (`apps/api/app/schemas/whatsapp.py`) ignora eco de mensagem enviada pelo próprio WhatsApp Web conectado (`fromMe=true`); mensagens de mídia (`image`/`audio`/`document`/`video`) são extraídas com `media_url`+`media_type` (a Z-API já entrega a URL pronta no payload, sem chamada extra) e persistidas mesmo sem legenda — o `worker` baixa e ingere as de PDF/DOCX/TXT (ver "Fluxo de mensagem entrante"); dedup por `wa_message_id` reaproveita o mesmo mecanismo já usado pro webhook da Meta. ⚠️ **Bug real corrigido** (confirmado em produção): a Z-API manda `"caption": null` explícito (chave presente, valor `None`) num anexo sem legenda, não omite a chave — `media.get("caption", "")` só cai no default quando a chave não existe, então `content` virava `None` e quebrava a validação do Pydantic (exige `str`) com `500`, descartando a mensagem inteira **antes** de persistir (nenhum rastro em log, nenhuma linha em `messages`, nenhum job enfileirado). Corrigido pra `media.get("caption") or ""` — mesmo padrão defensivo aplicado também no extrator da Meta (`extract_inbound_messages`), preventivo.
- **`ZApiClient` no `agents`** (`apps/agents/clients/zapi.py`): mesma interface pública de `WhatsAppClient` (Meta) — `send_text_message`/`send_document_message`, mesmo formato de retorno (`{success, data, error}`) — pra quem chama (`api/routes.py`, `POST /messages`) não precisar saber qual dos dois está por trás; retry (3 tentativas, só falha transitória) e rate limiting via Redis duplicados deliberadamente de `WhatsAppClient`, mesmo princípio de isolamento por canal já documentado no projeto. `POST /messages` ganhou o campo `whatsapp_provider` (`"meta"` default | `"zapi"`) + os 3 campos `zapi_*`, roteando pro cliente certo em `api/routes.py`. O endpoint de documento da Z-API leva a **extensão do arquivo como segmento de path** (`.../send-document/{extension}`, ex: `pdf`/`docx`/`xlsx` — nunca um literal fixo `"pdf"`, correção feita já durante a Task 8 depois de confirmar a doc real da Z-API); `_infer_extension` deriva a extensão do `filename` (prioridade) ou do `link`, usando `urllib.parse.urlsplit(source).path` — não a string inteira — pra isolar só o path de fato e nunca capturar por engano um `.` do domínio (ex: `exemplo.com`) ou da query string como extensão; sem extensão identificável, cai no fallback `"pdf"` (caso mais comum de documento gerado por tool).
- **`worker` repassa as credenciais certas por provedor**: `InboundContext` (`apps/worker/app/tasks/inbound_context.py`) carrega `whatsapp_provider` + os 3 campos `zapi_*` (cifrados) junto com os campos Meta já existentes; `process_inbound_message` descriptografa o bloco certo (Fernet, mesma chave `WHATSAPP_TOKEN_ENCRYPTION_KEY`) e monta o payload de `POST /messages` (`apps/worker/app/clients/agents.py`) com `whatsapp_provider="zapi"` + `zapi_instance_id`/`zapi_token`/`zapi_client_token` em vez de `phone_number_id`/`access_token` quando o número do tenant é Z-API.
- **`connect`/`disconnect` (Meta) generalizados pra multi-provedor** (bug real encontrado e corrigido durante a Task 4): `POST /whatsapp/connect` agora também reseta `provider="meta"` e limpa os 4 campos `zapi_*` ao reconectar um tenant que antes usava Z-API — sem isso, um tenant que migrasse de Z-API pra Meta ficaria com uma linha inconsistente (`provider="meta"` mas ainda carregando uma instância Z-API órfã). `POST /whatsapp/disconnect` passou a ramificar por `provider`: pra Z-API, chama `disconnect_zapi_instance` (best-effort — falha ao avisar a Z-API não impede a desconexão local, mesmo espírito de outras integrações externas do projeto) antes de marcar `status="disconnected"`.
- **Front** (`WhatsAppConnectionPanel.tsx`): a tela inicial vira um seletor de provedor ("WhatsApp Business oficial" vs "Z-API", com a mesma copy explicando o trade-off — aprovação de negócio vs. simplicidade) quando não há conexão ainda; escolher Z-API mostra o formulário (Instance ID/Token/Client-Token, todos obrigatórios), e um submit bem-sucedido já busca e exibe o QR code na hora, com polling de 3s em `GET /zapi-status` até `status="connected"` (aí fecha o fluxo e mostra o card de resumo, igual ao caminho Meta). O card de resumo mostra "Conectado via WhatsApp Business oficial"/"Conectado via Z-API" (`PROVIDER_LABEL`) e as instruções manuais de webhook da Meta (URL/verify token) só aparecem quando o provedor ativo é `"meta"` — Z-API não precisa desse passo, o webhook já foi configurado automaticamente no `connect-zapi`.
- ✅ **Cobrança do cliente final disponível também via Z-API**: a limitação que existia aqui foi resolvida — ver "Paridade entre provedores" na seção "Billing gate determinístico" (Billing / Créditos) pro desenho completo do roteamento por provedor.

### WhatsApp oficial via Z-API Omni — ✅ implementado (falta teste com canal real)

> `docs/superpowers/plans/2026-11-05-whatsapp-zapi-omni.md`

Terceiro provedor (`whatsapp_numbers.provider = "omni"`, migration `0051`): número **oficial** da Meta conectado pelo **Z-API Omni**, sem o escritório lidar com a Meta. Um único workspace Omni da Advoxs (`OMNI_SECRET_KEY` no `.env`, exigida por `OMNI_ENABLED=true` no `api` e no `worker`); os números ficam no portfólio Meta da Advoxs. A Advoxs conecta o número no painel do Omni e cadastra o canal em `/admin/tenants/{id}` (`AdminTenantWhatsAppOmni.tsx` → `POST /api/v1/platform-admin/tenants/{id}/whatsapp/omni`: `channel_id`, `channel_token`, número e `waba_id` opcionais). O escritório só vê "Conectado via WhatsApp oficial gerenciado pela Advoxs", sem trocar/desconectar. Conexão do próprio escritório (SDK do Omni) fica fora de escopo.

- **Colunas**: `omni_channel_id` (`UNIQUE`), `omni_channel_token_encrypted`, `omni_webhook_id`, `omni_webhook_signing_secret_encrypted`, `omni_webhook_path_secret` (`UNIQUE`). A regra de preenchimento por provedor chama-se de fato `ck_whatsapp_numbers_ck_whatsapp_numbers_provider_fields` (prefixo duplicado pela convenção de nomes); a migration localiza as regras pelo conteúdo. `follow_up_batches.provider` aceita `omni` (usa modelo, como `meta`).
- **Cadastro** (`app/services/omni_connection.py`): lê o canal (`GET /v1/channels/{id}`, só com papel ENTERPRISE; com 422 usa o número/WABA informados), cria o webhook pela API própria (`POST /v1/channels/{id}/webhooks`, `payloadFormat: "Z_API"`, `signing: true`, eventos de mensagem e conexão) apontando pra `/api/v1/webhooks/omni/{path_secret}`, e remove o webhook anterior ao reconectar. Conectar Meta ou Z-API limpa o bloco Omni (e vice-versa).
- **Webhook** (`handle_omni_webhook`): segredo no path **e** assinatura HMAC (`x-webhook-signature` `t=..,v1=..` sobre `t\ntopic\npartition\noffset\nbody`, dados de `x-idempotency-key`, corpo descomprimido se gzip, tolerância de 5 min) — falha devolve 401. Conexão/desconexão atualizam `status`; mensagens seguem o mesmo extrator e gravação da Z-API (`buttonsResponseMessage` também).
- **Envio**: camada de compatibilidade Z-API (`https://zapi.omni.z-api.io/channels/{id}/token/{token}/...`, `Authorization: Bearer OMNI_SECRET_KEY`) — `send_zapi_text_message`/documento com `omni=True` no `api` e no `worker`; no `worker` o canal entra nos campos `zapi_*` do `InboundContext` (`omni`/`usa_api_zapi`). Download de mídia manda o Bearer só pra `*.omni.z-api.io`. O `agents` não muda (entrega pelo `worker`).
- **Billing gate**: o Omni não tem lista de opções; até 3 pacotes com nome de até 20 caracteres vão como botões (`send-button-list`), senão uma lista numerada em texto — a seleção aceita o nome ou o número.
- **Follow-up**: modelos aprovados lidos de `GET /whatsapp/businesses/{waba_id}/templates` (exige `waba_id`; 409 sem ele) e enviados por `POST /v1/channels/{id}/messages` (`content.type=TEMPLATE`); 429/5xx tentam de novo. Cobrado pela Meta.
- **A confirmar com canal real**: nomes dos eventos de conexão no formato Z_API, domínio/autenticação das URLs de mídia, se mensagens do app (coexistência) chegam como eco.

### Fluxo de mensagem entrante (webhook) — ✅ implementado
1. Meta envia webhook para o endpoint único da plataforma: `POST /api/v1/webhooks/whatsapp` (`GET` no mesmo path atende a verificação da Meta via `META_VERIFY_TOKEN`; assinatura `X-Hub-Signature-256` validada quando `META_APP_SECRET` setado).
2. `api` identifica o `tenant_id` a partir do `phone_number_id` recebido no payload (lookup em `whatsapp_numbers`; payloads de número desconhecido, eventos de status e wamids duplicados são ignorados com 200).
3. Mensagem é persistida no Postgres (upsert da conversa + `messages` com `sender_type=contact`) e publicada na fila Arq (`process_inbound_message`) **após o commit** — evita timeout no webhook (Meta exige resposta rápida, ~5s).
4. `worker` consome a fila e verifica o **estado da conversa**:
   - Se `agent` → antes de chamar o `agents`, um eventual **anexo do contato** (PDF/DOCX/TXT) é baixado e ingerido na base de conhecimento pessoal dele (`app/tasks/attachments.py::process_inbound_attachment`, ver bullet ✅ abaixo) — só então descriptografa o access token (Fernet) e repassa para o `agents` service via `POST /messages`; as respostas retornadas são persistidas em `messages` (`sender_type=agent`). Erro transiente no `agents` → retry com backoff (`arq.Retry`); 202 = debounce agrupou a mensagem numa execução em andamento.
   - Se `human` → **não aciona o agente**; mensagem só aparece no Painel de Conversas esperando resposta do usuário do escritório. Anexo (PDF/DOCX/TXT) não é processado nesse caminho (nem no de saldo esgotado) — só no turno em que o agente de fato responde. Exceção: áudio é transcrito também em modo `human` quando `AUDIO_TRANSCRIPTION_ENABLED=true` (ver o bullet "Áudio do contato transcrito" abaixo).
   - ✅ **Anexo do contato (PDF/DOCX/TXT) ingerido na base de conhecimento pessoal dele**: baixado (Meta: `media_id` → 2 chamadas autenticadas na Graph API, `GET /{media_id}` devolve a URL assinada, depois `GET` nela — `app/clients/media.py::download_meta_media`; Z-API: a própria URL do payload, com o `Client-Token` da conta no header — `download_zapi_media`; ⚠️ bug real corrigido: a chamada inicial não mandava esse header, então todo anexo via Z-API falhava silenciosamente no download — a doc de segurança da Z-API exige o token em "todas as requisições HTTP") e ingerido via `POST /documents/users/insert` do `api_rag`, com `conversation_id=contact_phone_number` (não `"kb"` — isolado por conversa; **nunca** o thread_id composto `"{tenant_id}:{contact_phone_number}"`, já que `clients/retrieval.py::retrieval_usuario` do `agents` recebe esse thread_id e faz o split ele mesmo antes de consultar o `api_rag` — usar o composto na ingestão grava o documento numa chave que `bucar_base_conhecimento_usuario` nunca encontra, bug real descoberto em teste manual). Só os 3 formatos que o `api_rag` sabe processar (PDF/DOCX/TXT, por `media_type`); imagem/vídeo (sem OCR) e, com `AUDIO_TRANSCRIPTION_ENABLED=false`, áudio (com a flag ligada, o áudio segue o bullet "Áudio do contato transcrito" abaixo), e falha de download/ingestão/tamanho (teto de 60 MB) viram uma nota de texto anexada à mensagem do usuário antes de chamar o `agents` — best-effort, nunca bloqueia o turno. Sem custo em créditos por ora (mesma pendência de calibração já registrada pra ingestão da base de conhecimento do escritório).
   - ✅ **Áudio do contato transcrito** (migration `0052`, `app/tasks/media.py`, spec `docs/superpowers/specs/2026-11-04-midia-audio-transcricao-design.md`): com `AUDIO_TRANSCRIPTION_ENABLED=true`, o `worker` baixa, valida (magic bytes, até 10 min/25 MB — limite da OpenAI, menor que o teto de 60 MB dos documentos) e transcreve pela OpenAI (`gpt-4o-transcribe`) antes do turno (Meta, Z-API e Z-API Omni), também em modo `human`/`human_only` (não no billing gate nem sem saldo). Estado em `message_media` (idempotente por `message_id`, 3 tentativas em erro transitório), palavras de baixa confiança marcadas `[?palavra?]` para o agente confirmar, débito próprio "Transcrição de áudio" (1 crédito/min, `pricing_configs.transcription_credits_per_minute`). Painel mostra a transcrição na bolha. Operação: `docs/audio-transcricao-operacao.md`.
5. O próprio `agents` envia a resposta automática por Meta ou Z-API com as credenciais recebidas na request. Respostas humanas saem pelo helper do `api`, que escolhe o mesmo provedor configurado no tenant.

### Fluxo de mensagem saindo (agente ou humano)
- Mesma rota de envio para ambos os casos (agente ou takeover humano), diferenciando apenas a origem no registro da conversa (`sender_type: agent | human`).
- ✅ **Roteamento por provedor no `api`** (`app/services/whatsapp_outbound.py::send_text_to_contact`, ponto único reaproveitado pela resposta manual do takeover, pelo aviso de isenção de cobrança e pela confirmação de compra/cancelamento do cliente final): ramifica por `whatsapp_numbers.provider` — `"meta"` usa `send_text_message` (Graph API, como já era); `"zapi"` usa `send_zapi_text_message` (`app/clients/zapi.py`), reempacotando erros da Z-API como `WhatsAppSendError` pra manter um único tipo de exceção nos 3 call sites. Corrigido numa revisão final de branch: antes desse helper, os 3 pontos chamavam `send_text_message` incondicionalmente e quebravam com `AttributeError` pra um tenant Z-API (`phone_number_id`/`access_token_encrypted` são sempre `NULL` nesse caso).
- Suporte a texto e mídia/documentos (ex: agente gerando um PDF e enviando via WhatsApp) — usar endpoint de upload de mídia da Cloud API antes de referenciar no envio.
- Mensagens fora da janela de 24h (sem "mensagem ativa" do usuário) exigem **template pré-aprovado** pela Meta — usado hoje só pelo follow-up manual (ver Frontend/Painel de Conversas); respostas do takeover continuam sendo texto livre.

### Relação com o takeover (painel de conversas)
- Tabela `conversations` com campo de estado (`agent` | `human`) e `tenant_id`.
- Toggle de takeover no painel altera esse estado e é a mesma flag consultada pelo `worker` no passo 4 acima.

### Pendências específicas do WhatsApp
- [x] ~~Definir se haverá suporte a mensagens template (contato proativo) ou só reativo (dentro da janela de 24h).~~ (feito — follow-up manual com modelos aprovados, ver Frontend/Painel de Conversas; envio automático/agendado continua pendente).
- [x] ~~Rate limits da Cloud API por número — throttling na fila de envio.~~ (feito — token bucket simples via Redis em `apps/agents/clients/ratelimit.py`, por `phone_number_id`, teto de espera de 5s; ver seção Agents Service).
- [x] ~~Retry/dead-letter para falhas de envio.~~ (feito, sem dead-letter dedicado — retry curto na Graph API (3 tentativas, só falha transitória) + `messages.delivery_status` (`sent`/`failed`) exposto no painel via badge "Não entregue"; falha ao **chamar** o `agents` na última tentativa vira a conversa pra `human` em vez de desaparecer em silêncio; ver seções Agents Service, Frontend/`/conversas` e Modelo de Dados).

## Agentes por Tenant (`apps/api`) — ✅ implementado

> Modelo de dados + CRUD que cada escritório usa pra definir os próprios agentes de IA (nome, instruções/prompt, quais arquivos de base de conhecimento cada um acessa) — substituiu, a partir da Etapa 2 (2026-07), o conjunto fixo de 4 agentes da plataforma (secretária + 3 especialistas). O motor que efetivamente executa esses agentes (LangGraph, resolução dinâmica do agente ativo) vive no `apps/agents` — ver seção "Agents Service" a seguir.

- **Modelo de dados**: tabelas `agents` e `agent_knowledge_base_files` (ver seção Modelo de Dados acima) — RLS igual às demais tabelas tenant-scoped, aplicada só em `agents` (o vínculo N:N não tem `tenant_id` próprio, isolado via join).
- **CRUD** (`/api/v1/agents`, autenticado e tenant-scoped): `GET` lista os agentes do tenant; `POST` cria (`{name, instructions}`); `PATCH /{agent_id}` atualiza campos parciais (`{name, instructions}`); `DELETE /{agent_id}` apaga — recusa (`409`) apagar o ponto de entrada ou o **último** agente restante do tenant.
- ✅ **Ponto de entrada imutável**: `is_entry_point` não é mais um campo aceito por `AgentCreate`/`AgentUpdate` — enviá-lo no payload de `POST`/`PATCH` é simplesmente ignorado (Pydantic descarta campo não declarado no schema, sem `extra="forbid"`). Só o provisionamento automático do tenant (`build_default_agents`, no cadastro self-service e no `seed_dev.py`) decide quem é o ponto de entrada, uma única vez, pra sempre — nenhuma rota de API consegue criar ou promover um agente como ponto de entrada. A função `_unset_current_entry_point` (que existia pra esse fim) foi removida. O índice único parcial (`uq_agents_tenant_entry_point`) continua garantindo exatamente 1 por tenant, agora sem depender de enforcement de mutação — é o próprio provisionamento que nunca deixa acontecer diferente. Spec/plano: `docs/superpowers/specs/2026-07-21-ponto-de-entrada-imutavel-design.md` / `docs/superpowers/plans/2026-07-21-ponto-de-entrada-imutavel.md`.
- **Anexar/desanexar base de conhecimento** (`/api/v1/agents/{agent_id}/knowledge-base-files`): `POST` cria o vínculo (`{knowledge_base_file_id}`, valida que o arquivo pertence ao mesmo tenant), `DELETE /{file_id}` remove. Um arquivo pode ficar anexado a mais de um agente.
- **Provisionamento automático de 4 agentes padrão** (clones editáveis dos antigos agentes fixos — secretária + condominial + contratos + direito do consumidor, mesmo texto de prompt de origem): `app/services/default_agents.py` (`build_default_agents(tenant_id)`), chamado tanto no cadastro self-service (`_process_signup`, ver Billing/Créditos) quanto no `scripts/seed_dev.py` — todo tenant novo já nasce com esses 4, editáveis livremente depois. Tenants pré-existentes à Etapa 2 foram clonados via backfill na migration `0015` (congelada — conteúdo duplicado deliberadamente de `default_agents.py`, nunca importado de lá, ver docstring do módulo).
- **Upload de base de conhecimento direcionado por agente** (`POST /knowledge-base/files`, ver Frontend/`/base-de-conhecimento`): campo `agent_id` (form, opcional) — quando informado, o arquivo fica anexado a esse agente (valida que pertence ao tenant, `404` caso contrário); omitido, cai no ponto de entrada do tenant (fallback só de robustez do backend — o painel web hoje sempre manda esse campo explicitamente, ver "Base de conhecimento agrupada por agente" abaixo). O vínculo é criado na mesma transação do registro do arquivo.
- ✅ **Painel do escritório (Etapa 3, 2026-07)**: `/agentes` (listar, criar, apagar — com a mesma validação de 409 do backend refletida na UI) e `/agentes/{id}` (editar nome/instruções, resumo somente-leitura da base de conhecimento — ver "Ponto de entrada imutável" e "Base de conhecimento agrupada por agente" pras mudanças posteriores a essa etapa, que substituíram partes do que foi descrito aqui originalmente). Endpoint `GET /api/v1/agents/{id}/knowledge-base-files` lista os arquivos anexados a um agente; o attach duplicado do mesmo arquivo no mesmo agente devolve `409`.
- ✅ **Base de conhecimento agrupada por agente (2026-07-22)**: `/base-de-conhecimento` deixou de ter um `<select>` de agente de destino no topo — virou uma árvore expansível, 1 pasta por agente (`AgentFolder.tsx`, incluindo agentes com 0 arquivos), com upload já escopado por pasta (cada pasta manda seu próprio `agent_id`, sempre explícito). Um arquivo em mais de 1 agente aparece em cada pasta correspondente (N:N preservado). Cada arquivo tem ações: anexar a outro agente (resolve a antiga pendência de "compartilhar com outro agente" citada acima), desanexar deste agente (bloqueado com `409` se for o último vínculo — `DELETE /agents/{id}/knowledge-base-files/{file_id}` agora recusa deixar um arquivo "sem agente", já que isso o tornava invisível pra qualquer busca de RAG), excluir o arquivo, e ✅ **reprocessar** (só visível com `status="error"` — `POST /knowledge-base/files/{file_id}/reprocess` volta o status pra `processing` e reenfileira `ingest_knowledge_base_file`; funciona sem novo upload porque o arquivo temporário só é apagado do volume no caminho de sucesso da ingestão, nunca no de erro). `GET /knowledge-base/files` ganhou o campo `agent_ids: list[uuid.UUID]` por arquivo (join com `agent_knowledge_base_files`, sem migração) — é o dado que a árvore usa pra se montar. `/agentes/{id}` não gerencia mais KB (ver acima) — só mostra a contagem + um link que abre a pasta certa. Spec/plano: `docs/superpowers/specs/2026-07-21-kb-agrupada-por-agente-design.md` / `docs/superpowers/plans/2026-07-21-kb-agrupada-por-agente.md`.

## Árvore da base de conhecimento e pacotes — ✅ implementado (2026-11-10)

> `docs/arvore-base-de-conhecimento.md` — estrutura, pacotes e carga da base central.

- **Pastas A–F e Z** em todo agente (`knowledge_base_files.category`, migration `0053`;
  valores em `apps/api/app/core/knowledge_tree.py` e `apps/web/src/lib/kb-categories.ts`):
  A livros, B artigos, C processos, D matérias, E modelos (+ modelos de contratos e peças
  processuais), F não selecionáveis, Z Constituição (+ 1 legislação específica, 2 decisões de
  tribunais e as pastas da área `area_3`…`area_6`). **Só a F muda o atendimento**: o agente não
  consulta os arquivos dela (`worker` `_load_agents` e `api` `load_agents_for_engine`).
- **`agents.specialty`**: uma das 16 especialidades. Define os nomes de Z.3–Z.6 (só Cível,
  Consumidor, Empresarial, Condominial e Contratos têm) e o pacote do agente.
  `PUT /agents/{id}/specialty`; os 3 especialistas padrão já nascem com ela. Agente criado ou já
  existente com o nome de uma área ("Cível", "Direito Tributário", "Trabalho"…) recebe a
  especialidade pelo nome (`specialty_from_name`, migration `0054` para os existentes; só nome exato,
  sem acento/caixa/"direito do"). A 0054 não entrega pacotes: depois do deploy, rodar o script de
  carga com `--provision` ou usar "Restaurar pacote".
- **Pacotes**: `public_documents` (base central, lida uma vez no `api_rag` sob o tenant
  reservado `advoxs-public`) e `specialty_package_documents`. Definir a especialidade cria no
  escritório uma cópia de cada documento (`knowledge_base_files.public_document_id`), que ele
  pode excluir e que **não conta no limite do plano**. A cópia duplica os trechos já indexados
  (`POST /documents/users/copy`, job `copy_public_document` na fila de ingestão), sem ler o
  arquivo de novo. `POST /agents/{id}/package/restore` ("Restaurar pacote") traz de volta os
  excluídos e atualiza os desatualizados; atualização da central não chega sozinha.
- **Carga**: `apps/api/scripts/load_public_base.py <BASE-PUBLICA>` (pasta do Drive; lê
  `PACOTES/NN_*`, pastas E, Z, Z.1 e Z.2; identidade por SHA-256; `--dry-run`,
  `--provision`). ✅ Carregada em produção em 2026-11-11: 100 documentos distintos (~12 mil páginas,
  ~20 mil trechos) e 1.143 cópias para 48 agentes; um escritório com os 3 agentes padrão recebe 73
  cópias (~10 mil trechos). Documento que sai do pacote sai também dos agentes na próxima
  sincronização ("Restaurar pacote" ou carga com `--provision`).
- **Medição** (local, base real, 18 perguntas de legislação de Consumidor, Condominial e Contratos,
  uma conversa de teste por pergunta): 9/18 acertos sem pacote e 16/18 com pacote, com 16/18
  respostas citando o documento do pacote; os 2 erros são a recepção respondendo sem transferir.
- **Painel**: `/base-de-conhecimento` mostra a árvore completa por agente, a escolha da
  especialidade, "Restaurar pacote" e o selo "base Advoxs". `GET /knowledge-base/files`
  devolve até 500 arquivos.

## Agents Service (`apps/agents`)

> Microserviço interno multi-tenant em produção no fluxo da plataforma. A documentação técnica completa está em `apps/agents/API_AGENTS.md` e deve ser atualizada junto com mudanças de contrato ou comportamento.

**O que já existe e funciona:**
- Microserviço **FastAPI** interno: recebe mensagens já resolvidas pelo `api` via `POST /messages`, faz **debounce de rajada** via Redis, roda um grafo LangGraph e envia respostas pela **Meta Cloud API** ou **Z-API**, conforme `whatsapp_provider`. Com `send_to_whatsapp=false`, usado no playground e nas conversas de teste, apenas devolve o resultado. A resposta inclui textos, tokens de entrada/saída, agente atual, documentos gerados e falhas de entrega para persistência e cobrança pelo chamador. O cliente Meta aplica retry curto e rate limiting defensivo por número.
- ✅ **Motor de agentes dinâmico por tenant (Etapa 2, 2026-07)**: o grafo LangGraph deixou de ter 4 nós fixos (secretária + 3 especialistas hardcoded) e passou a ter **2 nós genéricos**: `agent_node` resolve o agente ativo a partir de `state["agents"]` (a lista de agentes do tenant — id, nome, instruções, `is_entry_point`, `knowledge_base_file_ids` — propagada em cada `POST /messages`, nunca lida diretamente do Postgres principal pelo `agents` service) por `current_agent_id`, com fallback pro agente marcado `is_entry_point`; `tool_node` executa as tools normalmente. A tool `transfer_to_agent` substitui a antiga `transfer_to_specialist` — transfere pra qualquer agente do tenant, validando o `agent_id` contra a lista real (nunca confiando no LLM) antes de fixar a conversa nele (persistido no checkpoint via `current_agent_id`). A lista de agentes do tenant é gerenciada pelo `api` (tabelas `agents`/`agent_knowledge_base_files`, CRUD em `/api/v1/agents`, ver `apps/agents/API_AGENTS.md` §5 para o desenho completo do motor dinâmico).
- Estado da conversa (histórico de mensagens, agente fixado) persistido em **Postgres** via `AsyncPostgresSaver` do LangGraph — o `thread_id` do checkpoint é `"{tenant_id}:{contact_phone_number}"`.
- Tool de RAG `buscar_base_conhecimento_agente` (substitui as antigas 3 tools fixas de categoria + `buscar_base_conhecimento_escritorio`) chama o `api_rag` via HTTP (`RAG_API_URL`) restrita aos arquivos de KB anexados ao **agente ativo** (`knowledge_base_file_ids`, injetados pelo `tool_node` a partir de `state["agents"]` — nunca escolhidos pelo LLM), via `/retrieval/users` com `conversation_id="kb"` + filtro opcional `doc_ids` no `api_rag`. `bucar_base_conhecimento_usuario` (base pessoal do contato, por conversa) é inalterada. O `tool_node` injeta o `conversation_id` do estado do grafo nas tools escopadas por tenant (`STATE_SCOPED_TOOLS`), **nunca** confiando no valor gerado pelo LLM — isolamento multi-tenant.
- **Cobrança do cliente final** (ver seção Billing / Créditos): não é mais tratada dentro do `agents` — o `agents` service não tem nenhuma noção de saldo/pacotes do cliente final. O funil "sem saldo → escolher pacote → pagar → liberado" roda inteiramente no `worker` (billing gate determinístico, `apps/worker/app/billing_gate.py`), fora do grafo, com mensagens nativas do WhatsApp, sem chamar o LLM.
- Sanitização de histórico (`strip_messages`) antes de cada chamada ao LLM: fecha `tool_calls` pendentes (evita erro da OpenAI) e recorta às últimas N mensagens sem quebrar um bloco de tool no meio — N (`num_before_messages`) é `60` (era `35`, aumentado 2026-09 pra dar mais folga a conversas de coleta de dados com muitos campos, ex: `fazer_multa` tem 17).
- ✅ **Encaminhamento ao "advogado responsável" (2026-12)**: a pedido de escritório, o agente não diz mais ao cliente que vai passar para o "atendimento humano" — diz que o caso foi encaminhado ao **advogado responsável**, sem prazo e sem dizer que o advogado já assumiu, e nunca se apresenta como pessoa. A regra fica em `LEGAL_SAFETY_RULE` (`agents/legal_safety.py`, vale também para prompts editados pelo escritório); a descrição e a resposta da tool `solicitar_atendimento_humano` (nome interno mantido) e as orientações das buscas usam o mesmo termo, e o texto fixo `REVIEW_ANSWER` virou "Encaminhei sua dúvida para revisão do advogado responsável". Prompts padrão da recepção e de Consumidor corrigidos em `default_agents.py` e, nos escritórios existentes, pela migration `0058` (`REPLACE`, preserva prompt já editado). Rótulos do painel e e-mail da equipe continuam dizendo "atendimento humano" (só o escritório vê).
- ✅ **Sinalização de urgência (2026-10)**: tool `sinalizar_urgencia(motivo)` vinculada a todo agente + `_URGENCY_RULE` no **início** do prompt (no fim, o modelo a ignorava ao transferir), incluindo as palavras-chave do escritório recebidas em `POST /messages` (`urgency_keywords`). O motivo volta como `urgency` na resposta; `worker`/`api` gravam em `conversations.urgent_*` (ver Frontend/Painel de Conversas).
- ✅ **Arquivos que não puderam ser lidos (2026-11-09)**: `_ATTACHMENT_RULE` (`apps/agents/agents/nodes.py`, em todo prompt) diz o que explicar ao cliente em cada caso, conforme orientação do escritório: qualidade ruim (leitura parcial, foto, digitalização ruim, leitura que não terminou; trechos com carimbo não são lidos) → pedir outra versão; arquivo corrompido → perguntar se tem outra versão; senha → não abre por LGPD, mesmo com a senha, e não repete senha recebida; mais de 3.000 páginas → passa do limite. Mesmo texto na seção 5 do modelo de prompt (Word, fora do repositório). ✅ **Motivo na nota do anexo (2026-11-11)**: a recusa do `api_rag` (400) traz `motivo` (`senha` | `corrompido` | `paginas_demais` | `escaneadas_demais` | `sem_texto`, `DocumentoIlegivel.motivo`); `worker` (`REFUSAL_NOTES` em `app/tasks/attachments.py`) e `api` (conversas de teste, `app/services/test_attachments.py`, mesmo texto) trocam "falha ao processar o documento" pelo aviso com o motivo; prazo estourado vira `leitura_demorada`. Documento lido por OCR sem leitura parcial ganha o aviso de que trechos com carimbo/manchas podem não ter sido lidos (o sistema não detecta carimbo). Pendentes, aguardando decisão: taxa de R$ 1 para mais de 3.000 páginas e exclusão de senha enviada no WhatsApp.
- ✅ **Legislação do pacote buscada à parte (2026-11-10)**: cada agente recebe `reference_file_ids` (cópias do pacote da especialidade, subconjunto de `knowledge_base_file_ids`); `buscar_base_conhecimento_agente` faz duas buscas em paralelo e devolve primeiro os trechos do escritório. Ver "Árvore da base de conhecimento".
- ✅ **Regra de continuidade contra pergunta repetida (2026-09)**: `agent_node` concatena incondicionalmente uma instrução fixa (`_CONTINUITY_RULE`, `apps/agents/agents/nodes.py`) a todo prompt, mandando o agente nunca repetir uma pergunta cuja resposta já esteja no histórico — corrige feedback real de usuário ("toda hora pedia as mesmas informações"), causado por dois problemas encontrados nos prompts: (1) nenhum prompt tinha essa trava; (2) os 3 especialistas padrão (Condominial/Contratos/Direito do Consumidor) tinham "peça uma descrição breve do problema" como primeiro passo da própria triagem, repetindo o que a secretária já perguntou antes de transferir — corrigido em `apps/api/app/services/default_agents.py` (fonte pra tenants novos) e retroativamente nos já provisionados via migration `0029` (`REPLACE` idempotente, mesmo padrão da `0016`, preserva tenant que já customizou essa seção).
- ✅ **Especialista busca na base antes de pedir documento (2026-11)**: `_KNOWLEDGE_BASE_RULE` (todo prompt) diz que a base pode ter contratos, processos e documentos de clientes, e manda consultar `buscar_base_conhecimento_agente` (e a base do contato, se ele enviou arquivo) antes de pedir um documento ou responder sobre contrato, cláusula, prazo, valor, data, pessoa ou processo específico; a instrução de primeira resposta após transferência pede a busca antes do parecer, e a descrição da tool foi alinhada. Motivo: os prompts padrão descrevem a base como "materiais institucionais" e mandam "pedir o documento necessário", então o especialista recém-transferido pedia ao cliente o contrato que já estava na base. Experimento local (4 PDFs de texto, 56 perguntas pela base): acerto das perguntas transferidas de 3/39 para 33/36; total de 16/56 para 49/56. Os prompts padrão em `default_agents.py` não mudaram (a regra vale para todos, inclusive prompts editados pelo escritório). Há um modelo de prompt base para novos agentes (Word, fora do repositório) com as mesmas regras nas seções fixas. ⚠️ Essa validação estava contaminada: o PDF estava anexado também à recepção, que passou a buscar e transferir já com a resposta no histórico. Com o documento **só no especialista** (caso real), o especialista seguia sem buscar (produção, 0/4). ✅ **Busca forçada na chegada do especialista**: na primeira resposta depois de uma transferência, se o agente tem arquivos na base e ainda não buscou no turno, `agent_node` faz `bind_tools(..., tool_choice="buscar_base_conhecimento_agente")`; a instrução de primeira resposta segue valendo na chamada seguinte (apresentação + parecer com o resultado da busca). Não força para a recepção, nos turnos seguintes, sem arquivos ou logo depois de uma busca (`ToolMessage.name`, agora gravado). Validação local com o arquivo só no especialista: transferidas de 3/45 para 42/47; total de 3/56 para 42/56. Pendente: a recepção às vezes responde sem transferir quando não tem o documento. ✅ **Busca forçada também no documento do contato** (2026-11-06): o experimento de anexos mostrou o mesmo problema com o PDF que o próprio cliente envia — lido corretamente (perguntas de controle de 14/50 para 37/50), mas o especialista só buscava na base do escritório e pedia o arquivo de novo (46 de 175 respostas). Na chegada do especialista, se alguma mensagem do contato tem a nota `[Documento recebido e processado` (worker e conversas de teste), a primeira chamada força `bucar_base_conhecimento_usuario`; depois, se o especialista tem arquivos, a busca forçada na base do escritório. Só contam as buscas feitas depois da transferência (`_searched_this_turn`): a da recepção não dispensa a do especialista. Vale só na primeira resposta do especialista; nos turnos seguintes fica a regra do prompt. ✅ **Descrição da busca nos documentos do contato** (2026-11-06): a descrição de `bucar_base_conhecimento_usuario` dizia para usá-la só quando o cliente pedisse explicitamente, e o especialista deixava de buscar no anexo a partir da 2ª pergunta. Agora manda usar sempre que houver documento do contato e a pergunta puder estar nele, e devolve `{status, results, guidance}` como a do escritório (`found`/`empty`/`no_documents`/`unavailable`). O `tool_node` injeta `has_contact_documents`; sem documento, a tool responde sem chamar o `api_rag`. `retrieval_usuario` passou a levantar `RetrievalUnavailableError` em falha técnica, em vez de devolver lista vazia. ✅ **Busca automática nas duas bases** (2026-11-06, `agents/auto_search.py`, `AGENTS_AUTO_SEARCH`, padrão `true`): a cada mensagem do cliente com conteúdo, o `agent_node` busca no documento do cliente e na base do agente atual **antes** de chamar o modelo (chamada montada pelo código, executada pelo `tool_node`, que agora roda as buscas da rodada em paralelo). Texto da busca = o que o cliente escreveu desde a última resposta, sem as notas entre colchetes; mensagens triviais (até 3 palavras, sem `?` nem número) não buscam. Documento do cliente uma vez por mensagem; base do agente uma vez por agente (a da recepção não vale pelo especialista). As buscas automáticas de turnos anteriores saem do contexto. Substitui a busca forçada na chegada do especialista, que só volta com `AGENTS_AUTO_SEARCH=false`. ✅ **Corrigido (2026-11-11)**: a despedida da recepção ao transferir ("um momento... vou te passar pra(o) X") tem texto e `response_sources` e era tratada como resposta final do turno, então o especialista chegava sem pergunta do cliente e **não buscava** (só quando o modelo decidia); mensagem que ainda chama ferramenta não fecha mais o turno (`_is_agent_answer`). Na medição com os pacotes, acertos de 10/18 para 16/18.
- Observabilidade via **Langfuse** (tracing) + **Loguru** (log estruturado, rotação em arquivo se `LOG_FILE` setado).
- Endpoints: `POST /messages`, `GET /agents`, `GET /generated-documents/{doc_id}`, `DELETE /conversations/{thread_id}`, `POST /conversations/{thread_id}/context` e `POST /summaries`.

**Estado atual e limitações conhecidas:**
- ✅ **Chatwoot removido (feito)**: `POST /` (payload do Chatwoot) virou `POST /messages` com contrato interno; `clients/chatwoot.py` substituído por `clients/whatsapp.py` (Graph API, `send_text_message` + `send_document_message` por link); `thread_id` do checkpoint e chaves de debounce no Redis agora escopados como `"{tenant_id}:{contact_phone_number}"`; envs do Chatwoot removidas (novas: `AGENTS_API_KEY`, `GRAPH_API_BASE_URL`, `GRAPH_API_VERSION`). Cobertura em `tests/unit/test_routes.py`.
- ✅ O fluxo de entrada e saída existe para Meta e Z-API; a conexão é configurada manualmente no painel.
- Upload de mídia da Cloud API (para enviar documento gerado por tool sem depender de URL pública) ainda não implementado — `send_document_message` hoje só envia por link.
- ✅ **Agentes fixos por nicho de um único escritório (feito — Etapa 2, 2026-07)**: os 3 especialistas hardcoded (condominial, contratos, direito do consumidor) deixaram de existir como código — cada tenant agora define seus próprios agentes (tabela `agents`, ver "Cadastro de agentes por tenant"), clonados a partir desses 3 + a secretária como ponto de partida editável na migração da Etapa 1.
- ✅ O `worker` respeita os estados `agent`, `human` e `billing_gate`; mensagens do takeover humano são anexadas ao checkpoint pelo endpoint de contexto.
- ✅ **Consumo de créditos instrumentado**: `POST /messages` devolve tokens e custos fixos dos documentos gerados; o `worker` registra o consumo em `messages`/`credit_transactions` e atualiza `tenants.credit_balance`. A consolidação do custo operacional completo continua pendente, conforme o backlog de melhorias.
- ✅ **Tool morta `enviar_documento` removida** (2026-08-18) — tinha `ENDPOINT_URL`/`API_KEY`/`CONVERSATION_ID` hardcoded, nunca esteve bindada a nenhum agente (era resquício do projeto standalone original). As 6 tools de documento reais (`fazer_contrato` etc., ver "Agentes por Tenant" e seção seguinte) já existiam desde a Etapa de geração de documentos; ganharam agora uma restrição: **o ponto de entrada (a "secretária", por padrão) não recebe essas tools** — só os demais agentes do tenant geram documento, decisão de produto (não limitação técnica), configurada em `agent_node` (`apps/agents/agents/nodes.py`).
- ✅ **Documento sem dado inventado (2026-12-11)**: o redator externo (`make_{tipo}_llm`, prompt fora deste repositório) completava dado ausente com exemplo (multa com "Av. Exemplo, 123 – Bairro Central"). `generate_pdf` (`apps/agents/clients/document_generation.py`) tira os campos vazios do pedido, acrescenta regras de redação (só os dados informados; dado ausente é omitido) e procura marcadores no texto redigido (endereço "Exemplo", Fulano, XXX, CPF/CNPJ zerado, `[inserir ...]`). Achou: redige de novo uma vez; se repetir, não gera o PDF e a tool devolve ao agente qual dado pedir ao cliente.
- ✅ **PDF prometido é PDF gerado, e um só (2026-12-14)**: o especialista respondia "vou gerar o contrato em PDF" / "tô gerando, vai aparecer em anexo" sem chamar a ferramenta, e o PDF nunca vinha (GVA, 2026-12-11). `promises_document` (`apps/agents/agents/office_identity.py`) reconhece a promessa (ignora perguntas de confirmação, negação, condição e pedido de dado); o `agent_node` então chama o modelo de novo só com as ferramentas de documento e `tool_choice="required"`, uma vez por turno (não força se já houve chamada de documento no turno, nem no ponto de entrada, nem com pedido de atendimento humano pendente — nesse caso o prompt avisa que a geração está suspensa). **Trava de duplicado** (`apps/agents/services/document_guard.py`, Redis `docguard:{thread_id}:{ferramenta}`): o `tool_node` reserva antes de gerar ("gerando", 5 min) e marca "pronto" por `DOCUMENT_COOLDOWN_SECONDS` (padrão 600; 0 desliga); pedido repetido ("cadê?", "manda o contrato") recebe "já está na conversa" em vez de outro PDF; falha libera na hora; pedido de correção (`asks_for_new_version`: corrige, troca, outro contrato, nova versão…) gera de novo; tipos diferentes não se bloqueiam. Sem Redis, gera sem trava (log de aviso).
- ✅ **Sem reapresentação a cada resposta (2026-12-11)**: as regras acrescentadas a todo prompt (`LEGAL_SAFETY_RULE` em `apps/agents/agents/legal_safety.py` e `identity_rule` em `office_identity.py`, antes "IDENTIDADE OBRIGATÓRIA") não diziam quando se identificar, e o agente repetia nome e escritório em toda resposta. Agora: apresentar-se ao começar a falar com o cliente ou quando ele perguntar com quem fala, sem repetir depois; nunca se passar por pessoa continua valendo. `DOCUMENT_DELIVERY_RULE` pede autorização uma vez só e, se o cliente pedir Word/DOCX, avisa que o documento sai em PDF e gera, sem perguntar de novo. Evitar a expressão "primeira resposta" nessas regras: ela marca a instrução exclusiva dos especialistas (teste `test_ponto_de_entrada_nunca_recebe_instrucao_de_first_run`).
- ⚠️ **`tests/integration/test_prompts.py` desatualizado em relação ao comportamento atual da LLM (pendência, não bloqueia)**: 3 dos 13 cenários (`test_secretaria_transfere_para_condominial`, `_contratos`, `_direito_consumidor`) falham hoje contra a LLM real — a secretária às vezes faz uma pergunta de esclarecimento antes de transferir pro especialista, em vez de transferir direto na primeira mensagem, e o teste espera transferência imediata. Confirmado (2026-07-13) que **já falhava antes da feature de cobrança do cliente final** (mesmo resultado no commit `c5118b8`, anterior a ela) — não é regressão introduzida por nenhuma mudança recente, é o teste ficando pra trás do comportamento real do modelo (`gpt-5-mini`). Precisa de revisão: ajustar a asserção pra aceitar uma pergunta de esclarecimento antes da transferência, ou revisar o prompt da secretária pra ser mais assertivo — fora do escopo de qualquer feature específica.

## RAG Service (`apps/api_rag`)

> Microserviço interno multi-tenant usado pelo `agents` para consulta e pelo `worker` para ingestão da base de conhecimento. A documentação técnica completa está em `apps/api_rag/API.md`.

**O que já existe e funciona:**
- Microserviço **FastAPI** para **ingestão** de documentos (PDF/DOCX/TXT) e **retrieval híbrido**: embedding **denso** (OpenAI `text-embedding-3-small`) + **esparso** (API HTTP própria), fundidos por **RRF** no Qdrant, com expansão de query via **HyDE** (parágrafo hipotético) + extração de keywords (ambos gerados por LLM).
- Ingestão: salva o arquivo cru em disco → grava metadados no Postgres (`documentos_usuario`/`documentos_sistema`) → processa **em lotes**: lê 20 páginas por vez (`pypdfium2`, uma página aberta por vez, numa thread dedicada porque o PDFium não é thread-safe; DOCX/TXT em blocos de 60 mil caracteres) → chunking (`chonkie`) → embeddings denso (OpenAI, 64 por chamada) e esparso (API própria, 32 por chamada) → upsert no Qdrant (64 pontos por chamada) → próximo lote. O último trecho de cada lote vai junto com o lote seguinte, para nenhuma frase ficar partida. Cada ponto guarda `page_start`/`page_end` (só PDF). Memória constante: medido em 2026-11-04 com o api_rag limitado a 1 GB, o N1000 do experimento (1.000 páginas, antes passava de 3 GB e derrubava a VPS) ficou em ~250 MB de pico. Falha no meio desfaz tudo (pontos, arquivo e registro). Recusas com motivo (400): PDF com senha, corrompido, sem texto legível nem com OCR, acima de `MAX_PDF_PAGES` (3.000) ou com mais de `MAX_OCR_PAGES` (300) páginas escaneadas.
- ✅ **OCR de PDFs escaneados e mistos** (2026-11, Tesseract 5 com `por`+`osd` instalado na imagem do `api_rag`; sem OCRmyPDF — o texto é tudo que a busca precisa, e o OCRmyPDF processaria o arquivo inteiro de uma vez): dentro da leitura em lotes, cada página passa por `_precisa_ocr` — sem texto (menos de `OCR_MIN_PAGE_CHARS`) ou embaralhado (mais de 1% de caracteres de controle ou menos de 25% de vogais entre as letras: fonte sem mapa Unicode, como o UM050 do experimento). Só essas páginas viram imagem (`pypdfium2`, 300 dpi, tons de cinza, teto de `OCR_MAX_PIXELS`) e vão ao Tesseract (`--psm 3`, 1 núcleo por leitura, `nice 10`, prazo de `OCR_PAGE_TIMEOUT_SECONDS` por chamada); páginas com texto bom seguem com o texto nativo (PDF misto só faz OCR nas escaneadas). ✅ **OCR em paralelo** (2026-11): as páginas escaneadas de cada lote são lidas ao mesmo tempo (`asyncio.TaskGroup`), limitadas por `OCR_CONCURRENCY` leituras simultâneas no processo (padrão 2, um por núcleo da VPS KVM 2; `1` volta ao modo serial sem deploy, só `.env` + reinício do `api_rag`); cada vaga renderiza e lê uma página por vez, então a memória não cresce. Orientação sob demanda: a página é lida direto e só uma leitura fraca ou vazia (confiança abaixo de `OCR_MIN_CONFIDENCE`) passa por `--psm 0`; quando ele sugere girar, as duas versões são lidas e fica a com mais palavras comuns do português (`_pontuar`, desempate pela confiança). Medido localmente: S050 de 209 s para 113 s e R050 de 195 s para 128 s, mesmas páginas com leitura parcial. Antes de começar, conta as páginas que vão precisar de OCR e recusa acima do limite. Página que nem o OCR lê é pulada (o documento continua); se nenhuma render texto, recusa "nem com OCR". Log `Leitura por OCR | paginas | ocr | sem_texto_mesmo_com_ocr | leitura_fraca` por documento. ✅ **Leitura parcial** (2026-11, migration `0050`): o OCR lê em formato TSV para obter a confiança do Tesseract por palavra; página lida com confiança média abaixo de `OCR_MIN_CONFIDENCE` (75; calibrado no corpus: digitalização boa 94–96, ruim 40–48, foto 54–59) e com pelo menos `OCR_MIN_WORDS_TO_JUDGE` (40) palavras é "leitura fraca"; somada às páginas sem texto nem com OCR, forma as **páginas com leitura parcial**. O `POST /documents/users/insert` devolve `leitura` (`paginas`, `ocr`, `paginas_parciais`), e todos os trechos do documento recebem `partial_pages`/`pages_total` no payload do Qdrant. O documento continua utilizável: o `worker` grava `knowledge_base_files.pages_total`/`partial_pages`, o painel mostra o selo **"leitura parcial"** com as páginas e a orientação de reenviar uma digitalização melhor; o `agents` (`response_sources.py`) acrescenta à busca uma orientação para explicar a limitação e pedir o trecho, sem inventar; anexos de conversa (worker e teste) recebem a nota "processado parcialmente" com as páginas. As fontes da resposta mostram a página de origem (`page`/`page_end`, de `page_start`/`page_end` do trecho — antes o agents lia uma chave `page` inexistente e a página nunca aparecia); arquivos indexados antes da ingestão em lotes não têm página até serem reprocessados. `OCR_ENABLED=false` desliga. Validado em 2026-11-04 com o corpus sintético do experimento de leitura de PDFs (`pdfs-test`, fora do repositório; ~4 s por página escaneada, pico de 422 MB no `api_rag`): a busca encontrou 5/5 fatos plantados no escaneado limpo (S050), no misto (H050) e na fonte sem mapa Unicode (UM050); 1/5 no escaneado com carimbo cinza sobre a linha do fato (Q050 — o OCR perde exatamente a linha carimbada); escaneado ruim (R050, 100 dpi, inclinado e de cabeça para baixo) e foto de celular (F050) têm leitura **parcial** (0/5 com a resposta exata). Pré-tratamento (contraste, mediana, canal de cor) foi testado e não melhorou de forma consistente. ✅ **Anexo grande em conversa** (2026-11): a leitura de um anexo do chat espera até 25 min (`ATTACHMENT_RAG_TIMEOUT_SECONDS`, worker e api). Se passar de 45 s (`ATTACHMENT_NOTICE_AFTER_SECONDS`), o contato recebe um aviso fixo, sem IA e sem créditos ("Recebi seu documento. Ele é grande…"), gravado como mensagem `system` ("Aviso automático" no painel; não sai se um atendente assumiu); o agente responde quando a leitura termina. **WhatsApp**: o próprio turno espera (job `process_inbound_message` com prazo de 30 min, `PROCESSING_LEASE` de 35 min); mensagens que chegam durante a leitura ficam na fila da conversa e, ao terminar, o turno do anexo só grava na memória do agente o pedido + a nota e o aviso (`role=attendant`), e o turno mais recente gera uma resposta única. Quando o aviso saiu, a mensagem ao agente ganha `READING_NOTICE_AGENT_NOTE` (responda agora ao pedido feito junto com o documento), para ele não responder só o "Ok". **Aba Testes**: a requisição espera até 45 s; depois responde com o aviso (`reading=true`) e termina o turno em segundo plano no próprio `api` (`_finish_turn_after_reading`, sessão própria; um reinício do `api` no meio perde esse turno de teste); o painel mostra "Lendo documento…" e bloqueia o envio até a resposta chegar pela atualização periódica. **Limite de tamanho: 60 MB** por arquivo (`KB_MAX_FILE_SIZE_BYTES` no api — base, Drive e anexo de teste; `ATTACHMENT_MAX_BYTES` no worker — anexo do WhatsApp; download do anexo no painel também 60 MB); um escaneado de ~300 páginas tem 30–60 MB, e o teto prático é 100 MB (envio pela Cloudflare e documento do WhatsApp). Fora do escopo: imagens soltas (JPG/PNG) e fotos enviadas no WhatsApp. No máximo `INGEST_CONCURRENCY` (2) documentos ao mesmo tempo no processo; os demais esperam. Parâmetros em `constants.py` (`INGEST_*`, `SPARSE_BATCH`, `DENSE_BATCH`, `QDRANT_UPSERT_BATCH`, `MAX_PDF_PAGES`).
- Duas bases lógicas: **sistema** (base de conhecimento da plataforma, compartilhada, indexada sob o tenant reservado `"system"`, com rastreio de origem via `id_drive`) e **usuário** (documentos por tenant + conversa).
- Endpoints: `POST/DELETE /documents/{system,users}/{insert,delete}`, `POST /retrieval/{system,users}`, `GET /health`.
- Migrations com **Alembic** (mesma ferramenta já prevista para o `api` geral neste `CLAUDE.md`).
- Comandos: `uv run pytest tests/unit`, `uv run ruff check .`, `uv run alembic upgrade head` (dentro de `apps/api_rag`).

**✅ Retrofit multi-tenant feito (2026-07):**
- **Collection única** (`QDRANT_COLLECTION`, provisionada automaticamente no startup com vetores `dense`+`sparse` e índices de payload) com **`tenant_id` obrigatório na camada de acesso**: busca/deleção sem `tenant_id` levantam erro, upsert rejeita ponto sem `tenant_id` no payload. Contrato das rotas atualizado (`/retrieval/users` e `/documents/users/*` exigem `tenant_id`; `/documents/system/insert` usa `base` de verdade no form). O client do `agents` (`clients/retrieval.py`) divide o `thread_id` composto e envia `tenant_id`+`conversation_id`.
- **Bugs do §9 do `API.md` corrigidos**: mismatch `text`/`texto` no retrieval, fluxo de delete (métodos inexistentes + `doc.doc_id`), typo `fild`→`field`, typo `convesation_id` no form, sparse embedding síncrono → `httpx` async, `TOP_K`/`PREFETCH_K` como int, migration inicial vazia preenchida (cadeia Alembic funciona em banco novo).
- Coluna `tenant_id` em `documentos_usuario` (migration `a1b2c3d4e5f6`; nullable por causa de linhas legadas).

**✅ Suporte à base de conhecimento do escritório (2026-07):**
- `.txt` aceito na ingestão (decodificação UTF-8 com fallback latin-1), além de PDF/DOCX.
- `POST /documents/users/insert` aceita `doc_id` opcional (UUID) — quando presente, usado como PK de `documentos_usuario` e no payload do Qdrant; re-ingestão com o mesmo `doc_id` deleta o documento anterior antes de gravar o novo (idempotência para retries do `worker`), com a deleção rodando **antes** da gravação do arquivo novo (evita apagar o arquivo recém-escrito quando os paths coincidem).
- `conversation_id` reservado **`"kb"`**: usado pelo `api`/`worker` do monorepo para a base de conhecimento de cada escritório, reaproveitando `/documents/users/*` e `/retrieval/users` sem rotas novas — mesmo padrão do tenant reservado `"system"`.

**⚠️ O que ainda falta neste serviço:**
- **Decisão tomada**: a autenticação continua por API key única (`API_KEY`) como **serviço interno** — só `agents`/`api`/`worker` chamam, nunca exposto direto ao escritório. O isolamento depende de o chamador enviar o `tenant_id` correto.
- Dados indexados antes do retrofit (collections antigas `COLLECTION_SISTEMA`/`COLLECTION_USERS`) ficam invisíveis — precisam ser **re-ingeridos** na collection única; linhas legadas de `documentos_usuario` estão com `tenant_id` NULL.
- Sem custo em créditos instrumentado (ingestão e retrieval não geram `credit_transactions`).

## Testes

Cada app tem sua própria pasta de testes, isolada e específica:

```
apps/
  web/
    __tests__/            # ou tests/, espelhando a estrutura de src/
  api/
    tests/
      unit/                # testes de função/unidade, com dados mockados
      integration/         # testes que tocam Postgres/Redis (via containers de teste)
  agents/
    tests/
      unit/                # nodes/tools do LangGraph testados isoladamente, com mocks de LLM/Qdrant
      integration/
  worker/
    tests/
      unit/
      integration/
```

- **Python (`api`, `agents`, `worker`)**: `pytest` + `pytest-mock` / `unittest.mock` para mocks; `pytest-asyncio` (stack é async). Nomenclatura: `test_*.py`, funções `def test_*`.
- **Frontend (`web`)**: `Vitest` para unit/component tests; nomenclatura `*.test.ts(x)`, mocks de chamadas de API via `msw` (Mock Service Worker).
- **Regra geral**: testes unitários mockam dependências externas (LLM, Qdrant, Postgres, WhatsApp Cloud API); testes de integração usam containers reais (via `docker-compose.test.yml` ou `testcontainers`).
- **Cobertura mínima**: a definir — sugestão inicial de rodar cobertura no CI só como relatório (não bloquear PR) até o time definir um piso.

## CI/CD

Pipeline em **GitHub Actions**, pensado para o monorepo com múltiplos apps/containers. Estrutura sugerida:

```
.github/
  workflows/
    ci.yml            # lint + testes, roda em toda PR
    build-images.yml  # build e push das imagens Docker (main/tags)
    deploy.yml         # deploy via docker-compose no servidor
```

### `ci.yml` (Pull Request)
1. Detecta quais apps mudaram (usar `turborepo` cache/filtro ou `paths-filter`) — evita rodar tudo a cada PR.
2. Para cada app afetado:
   - `web`: `pnpm lint` + `pnpm test` (Vitest).
   - `api` / `agents` / `worker`: `ruff check` + `ruff format --check` + `pytest`.
3. Falha o PR se qualquer etapa falhar.

### `build-images.yml` (merge na `main` ou tag)
1. Build da imagem Docker de cada app do monorepo (`web`, `api`, `agents`, `worker`, `api_rag`) — não filtra por app alterado hoje, builda os 5 a cada push na `main`.
2. Push pro GitHub Container Registry (`ghcr.io/advoxstech/{app}` — **`advoxstech`, o dono real do repo no GitHub, não `advoxs`**; `docker-compose.yml` precisa referenciar exatamente esse namespace, senão o `docker compose pull` falha com `denied` em produção), taggeado com o SHA do commit (+ `latest` na main).

### `deploy.yml`
1. Conecta ao servidor (SSH action) — **VPS próprio, Ubuntu Linux**, onde o `docker-compose.yml` de produção está. ⚠️ VPS compartilhado com outros projetos (várias redes Docker de outros stacks já presentes — `n8n`, `dockge`, `portainer`, protótipos, etc.), não é dedicado só à Advoxs.
2. `docker compose pull` (novas imagens) → **`docker compose down`** (derruba todos os containers + a rede do compose — não afeta os volumes nomeados, `postgres_data` etc. persistem) → `docker compose up -d postgres redis qdrant` (sobe só a infra, recriando a rede do zero) → espera o Postgres aceitar conexões (`pg_isready`, retry) → roda a migration (Alembic) → `docker compose up -d` (sobe o resto).
3. **Derruba tudo a cada deploy (breve indisponibilidade), de propósito**: um `docker compose run` isolado anterior deixou `postgres`/`redis` presos sem nenhuma rede Docker anexada (`{}` em `NetworkSettings.Networks`), causando `socket.gaierror: Temporary failure in name resolution` em cascata (`worker`→redis, `api_rag`→postgres, ambos em loop de restart). Recriar tudo do zero a cada deploy é a forma simples de garantir que a rede nunca fica num estado parcial/desanexado — mais seguro que tentar recriar seletivamente só quem mudou.

> Nota: esse é um ponto de partida simples e direto pra funcionar com a stack em Docker Compose que já definimos, rodando num único VPS. Se o projeto crescer (múltiplos servidores, necessidade de zero-downtime, auto-scaling), vale reavaliar — mas isso é decisão futura, não bloqueia o início.

### Pendências de CI/CD e testes
- [x] O serviço `agents` inclui Ruff nas dependências de desenvolvimento e o pytest padrão está restrito a `tests/unit`; os testes antigos dependentes de LLM ficam fora da coleta e do lint padrão.
- [ ] Definir cobertura mínima de testes (se/quando bloquear PR).
- [ ] Definir onde roda o Postgres/Redis/Qdrant de teste no CI (containers de serviço do próprio GitHub Actions ou testcontainers).
- [ ] Gestão de secrets (tokens do WhatsApp, Stripe, JWT secret) — GitHub Secrets + `.env` no VPS.
- [ ] Acesso SSH do GitHub Actions ao VPS (chave dedicada, usuário com permissão restrita a `docker compose`, não root).
- [ ] Configuração do `cloudflared` no VPS (fora do Docker) apontando para a porta externa exposta pelos serviços.

## Logging / Observabilidade

- Cada app loga em **`stdout`/`stderr`**, em formato **JSON estruturado** (`timestamp`, `level`, `service`, `tenant_id` quando aplicável, mensagem).
- **Rotação de log via Docker**, não customizada na aplicação: cada serviço no `docker-compose.yml` usa o logging driver `json-file` com `max-size: "10m"` e `max-file: "5"` — arquivo roda automaticamente ao chegar em 10MB, mantendo os últimos 5 arquivos por serviço.
- Sem agregador de logs por enquanto (ex: Grafana Loki) — item futuro, não bloqueia o início.

## Convenções de código

### Nomenclatura
- **TypeScript/Next.js**: componentes em `PascalCase` (`AgentCard.tsx`); hooks em `camelCase` com prefixo `use` (`useTenantContext.ts`); pastas em `kebab-case`.
- **Python/FastAPI**: módulos/arquivos em `snake_case`; classes em `PascalCase`; funções/variáveis em `snake_case`.
- **Banco de dados**: tabelas em `snake_case` plural (`tenants`, `whatsapp_numbers`, `credit_transactions`); toda tabela multi-tenant com `tenant_id`.
- **Rotas de API**: `/api/v1/{recurso}` em `kebab-case`, sempre versionadas.
- **Branches**: `feature/`, `fix/`, `chore/` + `kebab-case`.
- **Commits**: Conventional Commits (`feat:`, `fix:`, `refactor:`...).

### Lint e formatação
- Frontend: ESLint + Prettier.
- Backend: Ruff (lint + format).

## Infraestrutura (Docker Compose)

Serviços no compose da raiz: `web`, `api`, `agents`, `api_rag`, `worker`, `worker-ingestion` (mesma imagem do `worker`, comando `arq app.worker.IngestionWorkerSettings` — fila da base de conhecimento, um arquivo por vez), `postgres`, `qdrant`, `redis`. Limites de memória fixos: `api_rag` 2 GB e `worker-ingestion` 512 MB (`mem_limit`/`memswap_limit`) — a VPS é compartilhada, e um documento problemático derruba só o serviço, que reinicia, nunca a máquina (incidentes de 2026-10-28 e 2026-11-04). A API de vetores esparsos roda fora deste compose (repositório `advoxstech/Api_Sparse_Vectors`), com limite próprio de 2 GB.
Volumes nomeados para persistência: `postgres_data`, `qdrant_data`, `redis_data`, `rag_uploads` (arquivos crus do RAG), `kb_uploads` (arquivos temporários da base de conhecimento, compartilhado entre `api` e `worker` — o `api` grava, o `worker` lê e apaga após ingerir no `api_rag`). Volumes nomeados vivem no storage do Docker (`/var/lib/docker/volumes/advoxs_*`), não na pasta do repo.

- **Postgres: instância única, um database por serviço** — `advoxs` (api/worker, negócio + RLS — três papéis distintos: `advoxs` owner só pra migrations, `advoxs_app`/`advoxs_system` em runtime, ver seção Multi-tenancy e migration `0008`), `advoxs_agents` (checkpoints do LangGraph) e `advoxs_rag` (metadados de documentos). Roles e databases dos outros dois criados por `infra/postgres/init/002-databases.sh` na primeira subida do volume (os papéis do `advoxs` são criados por migration Alembic, não pelo script de init, já que precisam aplicar em bancos já existentes); cada serviço conecta com usuário próprio e `CONNECT` revogado de `PUBLIC` (um serviço comprometido não lê o database dos outros). Senhas: `AGENTS_DB_PASSWORD`/`RAG_DB_PASSWORD`/`APP_DB_PASSWORD`/`SYSTEM_DB_PASSWORD` no `.env`.
- **Portas padronizadas**: web 3000, api 8000, agents 8001 (exposta no `docker-compose.yml` da raiz, não só no override — precisa ser alcançável de fora do servidor pra servir o link dos documentos gerados, ver `AGENTS_PUBLIC_URL` abaixo), api_rag 8002 (host, via override; internamente o api_rag escuta 8000).
- ⚠️ `apps/agents/docker-compose.yml` e `apps/api_rag/docker-compose.yml` são **composes legados** dos projetos standalone (sobem postgres/redis/qdrant próprios e colidem com as portas do compose da raiz) — servem só para rodar o microserviço isolado; candidatos a remoção quando a integração estiver completa.

- Hospedagem: **VPS próprio (Ubuntu Linux)**.
- Exposição/HTTPS: **Cloudflare Tunnel (`cloudflared`)** rodando **direto no VPS** (fora do Docker Compose), apontando para a porta externa que os serviços (`web`/`api`) expõem no host. Não há reverse proxy próprio (Nginx/Caddy) nem serviço `cloudflared` dentro do `docker-compose.yml`.
  - Reavaliar reverse proxy próprio se, no futuro, for necessário algo que o Cloudflare Tunnel não cubra bem (ex: regras de roteamento muito específicas entre os serviços).
  - ⚠️ **Pendência real encontrada em produção (2026-08-14)**: o `agents` nunca teve rota própria no túnel (só `web`/`api` tinham) — sem isso, `AGENTS_PUBLIC_URL` fica sem nenhum endereço de internet válido pra apontar, e o link dos documentos gerados (`GET /generated-documents/{doc_id}`) fica inacessível tanto pelo WhatsApp (que precisa buscar o arquivo pra anexar) quanto por quem clica nele no painel — o PDF é gerado normalmente, só o link quebra. A porta 8001 do `agents` já foi exposta no `docker-compose.yml` da raiz (antes só existia no override de dev); falta criar a rota no painel do Cloudflare Tunnel (mesmo lugar da rota do `api`/`web`) apontando pra essa porta, e então setar `AGENTS_PUBLIC_URL` pro endereço público resultante.

## Pendências / próximos tópicos a detalhar

Itens ainda em aberto, que não bloqueiam o início do desenvolvimento:

- [ ] Papéis/permissões de `users` além de `admin` (ex: papel de atendente).
- [x] ~~Extensões de arquivo suportadas na base de conhecimento, limite total de storage por tenant, status de ingestão no front e comportamento de nome duplicado~~ (feito — ver "Frontend"/`/base-de-conhecimento`: PDF/DOCX/TXT, 60 MB/arquivo (eram 20 MB até 2026-11), 500 MB/tenant, badges `processando`/`pronto`/`erro`, duplicado → 409). Segue pendente: variação do limite por plano, custo em créditos de ingestão/retrieval. ~~Botão "reprocessar" para arquivos em `error`~~ (feito — ver "Base de conhecimento agrupada por agente" acima).
- [x] ~~Mecânica de retorno da conversa de `human` para `agent`~~ (feito — takeover persistente, retorno explícito pelo painel, cancelamento de entregas pendentes e contexto do atendimento humano sincronizado no checkpoint; ver Painel de Conversas).
- [ ] Calibragem da margem sobre custo de LLM (N tokens por crédito) e custo fixo em créditos de cada tool.
- [x] ~~Comportamento quando o saldo de créditos zera~~ (feito — ver "Billing / Créditos": `worker` bloqueia o agente em `credit_balance <= 0`, silêncio total pro cliente final, banner `LowBalanceBanner` no painel).

### Histórico do retrofit multi-tenant — concluído

Os dois microserviços vieram de aplicações single-tenant. A lista abaixo registra o retrofit já concluído; o único item operacional remanescente é a rotação de segredos antigos.

- [x] ~~Remover Chatwoot do `agents` e migrar para Meta Cloud API direta~~ (feito — ver "Agents Service").
- [x] ~~Webhook da Meta no `api` + processamento no `worker`~~ (feito — ver "Fluxo de mensagem entrante").
- [x] ~~Onboarding do número (Embedded Signup)~~ (feito com um modelo mais simples — conexão manual pelo painel em `/configuracoes/whatsapp`, sem exigir aprovação da Meta como Tech Provider; ver "Integração WhatsApp Business").
- [x] ~~Propagar `tenant_id` no `agents`~~ (feito — `thread_id` composto por tenant no checkpoint/debounce/RAG de usuário).
- [x] ~~Definir e propagar `tenant_id` no `api_rag` + unificar as collections~~ (feito — collection única com `tenant_id` obrigatório na camada de acesso; ver "RAG Service". ⚠️ dados antigos precisam ser re-ingeridos).
- [x] ~~Auth do `api_rag`~~ (decisão: continua API key única como serviço interno, nunca exposto direto ao escritório).
- [x] ~~Corrigir bugs conhecidos do `api_rag`~~ (feito — mismatch `text`/`texto`, delete quebrado, typo `fild`→`field`, sparse síncrono, migration inicial vazia; ver §9 de `API.md`).
- [x] ~~Avaliar se os 3 especialistas hardcoded do `agents` (condominial, contratos, direito do consumidor) são o conjunto fixo de agentes de toda a plataforma ou precisam generalizar~~ (feito — cada tenant define os próprios agentes, ver Etapa 2 do plano de agentes por tenant e "Agents Service").
- [x] ~~Remover credenciais/URL hardcoded em `agents/tools.py` (`ENDPOINT_URL`/`API_KEY`/`CONVERSATION_ID` da tool `enviar_documento`)~~ (feito — a tool inteira foi removida, nunca esteve bindada a nenhum agente).
- [x] ~~Instrumentar consumo de créditos por tokens e documentos gerados~~ (feito — `agents` devolve o uso e o `worker` debita; ver "Regra de consumo"). O custo de ingestão/retrieval do `api_rag` ainda não é registrado.
- [ ] Rotacionar os segredos reais presentes nos `.env` trazidos junto com esses dois projetos.

(Ver também "Pendências específicas do WhatsApp", "Pendências de billing", "Pendências da cobrança do cliente final", "Pendências do modelo de dados" e "Pendências de CI/CD e testes" nas seções acima.)
