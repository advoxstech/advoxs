"""Trava contra PDF duplicado na mesma conversa.

Caso: o cliente autoriza, o agente gera e, antes de o PDF chegar, o cliente pede de
novo ("cadê?", "manda o contrato") — o agente chamava a ferramenta outra vez e saíam
dois PDFs iguais. Cada (conversa, ferramenta) tem uma chave no Redis:

- "gerando": reservada antes de gerar (SET NX), expira sozinha se o processo cair;
- "pronto": gravada depois do PDF, vale por DOCUMENT_COOLDOWN_SECONDS;
- falha na geração apaga a chave, para o cliente poder pedir de novo na hora.

Pedido de correção ("corrige o CNPJ", "faz outro contrato") passa por cima da trava.
Sem Redis, a geração segue (log de aviso): um PDF a mais é melhor que nenhum.
"""

import json
import os
import time

import redis.asyncio as aioredis
from dotenv import load_dotenv
from loguru import logger

from core.safe_logging import safe_error

load_dotenv()

REDIS_HOST = os.getenv("REDIS_HOST")
REDIS_PORT = os.getenv("REDIS_PORT")
REDIS_PASSWORD = os.getenv("REDIS_PASSWORD")

# Tempo máximo de uma geração (redação + LaTeX + compilação) antes de a reserva expirar.
GENERATING_TTL_SECONDS = 300


def cooldown_seconds() -> int:
    try:
        return max(0, int(os.getenv("DOCUMENT_COOLDOWN_SECONDS", "600")))
    except ValueError:
        return 600


def _key(conversation_id: str, tool_name: str) -> str:
    return f"docguard:{conversation_id}:{tool_name}"


def _client() -> aioredis.Redis:
    return aioredis.Redis(
        host=REDIS_HOST, port=REDIS_PORT, password=REDIS_PASSWORD, decode_responses=True
    )


async def reserve(conversation_id: str, tool_name: str, *, new_version: bool) -> dict | None:
    """Reserva a geração. Devolve None se pode gerar, ou o registro que bloqueia
    ({"status": "gerando" | "pronto", "at": epoch})."""
    if cooldown_seconds() == 0:
        return None
    value = json.dumps({"status": "gerando", "at": time.time()})
    r = _client()
    try:
        key = _key(conversation_id, tool_name)
        if new_version:
            await r.set(key, value, ex=GENERATING_TTL_SECONDS)
            return None
        if await r.set(key, value, ex=GENERATING_TTL_SECONDS, nx=True):
            return None
        current = await r.get(key)
        if current is None:  # expirou entre as duas chamadas
            await r.set(key, value, ex=GENERATING_TTL_SECONDS)
            return None
        return json.loads(current)
    except Exception as exc:  # noqa: BLE001 — Redis fora não pode impedir o documento
        logger.warning(
            "Trava de documento indisponível; gerando sem trava | erro={}", safe_error(exc)
        )
        return None
    finally:
        await r.aclose()


async def finish(conversation_id: str, tool_name: str, *, generated: bool) -> None:
    if cooldown_seconds() == 0:
        return
    r = _client()
    try:
        key = _key(conversation_id, tool_name)
        if generated:
            value = json.dumps({"status": "pronto", "at": time.time()})
            await r.set(key, value, ex=cooldown_seconds())
        else:
            await r.delete(key)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Trava de documento indisponível ao concluir | erro={}", safe_error(exc))
    finally:
        await r.aclose()


def blocked_message(record: dict) -> str:
    if record.get("status") == "gerando":
        return (
            "Geração não repetida: este documento já está sendo gerado nesta conversa e "
            "será anexado automaticamente. Avise o cliente que ele chega em instantes; "
            "não gere outro."
        )
    minutes = max(1, round((time.time() - float(record.get("at", time.time()))) / 60))
    return (
        f"Geração não repetida: este documento já foi gerado há cerca de {minutes} min "
        "e anexado a esta conversa. Diga ao cliente que o PDF já está na conversa; não "
        "gere outro. Só gere de novo se ele pedir uma correção ou um documento diferente."
    )
