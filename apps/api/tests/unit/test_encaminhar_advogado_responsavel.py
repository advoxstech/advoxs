"""Prompts padrão falam em advogado responsável, e a migration 0058 casa com eles."""

import importlib.util
import uuid
from pathlib import Path

from app.services.default_agents import build_default_agents

VERSIONS = Path(__file__).resolve().parents[2] / "alembic" / "versions"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, VERSIONS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _default_instructions() -> str:
    return "\n".join(agent.instructions for agent in build_default_agents(uuid.uuid4()))


def test_prompts_padrao_nao_falam_em_atendimento_humano():
    texto = _default_instructions()
    assert "atendimento humano" not in texto
    assert "CHAMAR um humano" not in texto
    assert "advogado responsável" in texto


def test_migration_0058_troca_o_texto_que_os_escritorios_antigos_tem():
    pares = _load("0058_encaminhar_advogado_responsavel")._PAIRS
    # Escritórios provisionados antes receberam o texto congelado da migration 0015.
    antigo = (VERSIONS / "0015_agentes_por_tenant.py").read_text(encoding="utf-8")
    atual = _default_instructions()
    for old, new in pares:
        assert old in antigo
        assert new in atual
