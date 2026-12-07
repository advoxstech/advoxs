"""prompts padrão encaminham ao advogado responsável, não ao "atendimento humano"

Feedback de escritório (2026-12-01): "vou passar para o atendimento humano"
evidencia ao cliente que ele fala com uma IA. Os prompts padrão da recepção e do
especialista de Direito do Consumidor passam a dizer que o caso será encaminhado
ao advogado responsável. A regra geral, que vale também para prompts editados
pelo escritório, fica no `agents` (`agents/legal_safety.py`), em tempo de
execução — não depende do que está gravado aqui.

Mesmo padrão das migrations 0016 e 0029 (`REPLACE`, idempotente): só altera
linhas de `agents.instructions` que ainda contêm o trecho antigo exato; um
escritório que já reescreveu esse trecho não é tocado. O `default_agents.py`,
fonte para escritórios novos, foi corrigido à parte.

Revision ID: 0058
Revises: 0057
Create Date: 2026-12-01
"""

from sqlalchemy import text

from alembic import op

revision = "0058"
down_revision = "0057"
branch_labels = None
depends_on = None

_PAIRS = [
    (
        "diga que vai encaminhar pro atendimento humano (ver Exceção)",
        "diga que vai encaminhar para o advogado responsável (ver Exceção)",
    ),
    (
        "então informe que o caso será direcionado pra atendimento humano, e não tente "
        "enquadrar à força.",
        "então informe que o caso será encaminhado ao advogado responsável, e não tente "
        "enquadrar à força.",
    ),
    (
        "CHAMAR um humano! e informar que foi chamado.",
        "encaminhar ao advogado responsável e informar o cliente que o caso foi encaminhado.",
    ),
]


def upgrade() -> None:
    bind = op.get_bind()
    for old, new in _PAIRS:
        bind.execute(
            text("UPDATE agents SET instructions = REPLACE(instructions, :old, :new)"),
            {"old": old, "new": new},
        )


def downgrade() -> None:
    bind = op.get_bind()
    for old, new in _PAIRS:
        bind.execute(
            text("UPDATE agents SET instructions = REPLACE(instructions, :new, :old)"),
            {"old": old, "new": new},
        )
