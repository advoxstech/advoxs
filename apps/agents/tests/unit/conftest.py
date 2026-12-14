import os

# Envs mínimas para importar os módulos em testes unitários (LLM sempre mockado).
# Só nos unit: os testes de integração usam a chave real do .env.
os.environ.setdefault("OPENAI_API_KEY", "test-key")

import pytest  # noqa: E402


class FakeGuardRedis:
    """Redis em memória para a trava de documento (services/document_guard.py)."""

    def __init__(self):
        self.store: dict[str, str] = {}

    async def set(self, key, value, ex=None, nx=False):
        if nx and key in self.store:
            return None
        self.store[key] = value
        return True

    async def get(self, key):
        return self.store.get(key)

    async def delete(self, key):
        self.store.pop(key, None)

    async def aclose(self):
        pass


@pytest.fixture(autouse=True)
def guard_redis(monkeypatch):
    import services.document_guard as document_guard

    fake = FakeGuardRedis()
    monkeypatch.setattr(document_guard, "_client", lambda: fake)
    return fake
