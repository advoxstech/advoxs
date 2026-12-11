import base64
from unittest.mock import MagicMock

import httpx
import pytest

import clients.document_generation as document_generation_module
from clients.document_generation import DocumentGenerationError, generate_pdf


class FakeAsyncClient:
    """Substitui httpx.AsyncClient, respondendo por endpoint chamado."""

    responses: dict
    calls: list

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def post(self, url, **kwargs):
        FakeAsyncClient.calls.append((url, kwargs))
        endpoint = url.rsplit("/", 1)[-1]
        response = FakeAsyncClient.responses[endpoint]
        # Uma lista responde chamadas sucessivas ao mesmo endpoint, em ordem.
        return response.pop(0) if isinstance(response, list) else response


def _ok_response(
    json_body: dict | None = None, content: bytes | None = None, text: str | None = None
) -> MagicMock:
    response = MagicMock()
    response.raise_for_status.return_value = None
    if json_body is not None:
        response.json.return_value = json_body
    if content is not None:
        response.content = content
    if text is not None:
        response.text = text
    return response


@pytest.fixture(autouse=True)
def fake_httpx(monkeypatch):
    FakeAsyncClient.calls = []
    monkeypatch.setattr(document_generation_module.httpx, "AsyncClient", FakeAsyncClient)


async def test_generate_pdf_encadeia_as_3_chamadas():
    FakeAsyncClient.responses = {
        "make_multa_llm": _ok_response(json_body={"multa": "texto da multa"}),
        "make_latex": _ok_response(text="\\documentclass..."),
        "compile_latex": _ok_response(content=b"%PDF-1.4 conteudo"),
    }

    pdf_bytes = await generate_pdf("multa", "campo: valor")

    assert pdf_bytes == b"%PDF-1.4 conteudo"
    called_endpoints = [url.rsplit("/", 1)[-1] for url, _ in FakeAsyncClient.calls]
    assert called_endpoints == ["make_multa_llm", "make_latex", "compile_latex"]
    # A cadeia repassa o texto redigido/latex de uma etapa pra outra.
    _, latex_kwargs = FakeAsyncClient.calls[1]
    assert latex_kwargs["json"] == {"text": "texto da multa"}
    _, compile_kwargs = FakeAsyncClient.calls[2]
    assert compile_kwargs["content"] == b"\\documentclass..."


async def test_generate_pdf_usa_endpoint_de_timbrado_quando_disponivel():
    FakeAsyncClient.responses = {
        "make_multa_llm": _ok_response(json_body={"multa": "texto"}),
        "make_latex": _ok_response(text="latex"),
        "compile_latex_with_letterhead": _ok_response(content=b"%PDF-1.4 timbrado"),
    }
    result = await generate_pdf("multa", "campo: valor", letterhead_pdf=b"%PDF-1.4 arte")
    assert result == b"%PDF-1.4 timbrado"
    _, kwargs = FakeAsyncClient.calls[-1]
    assert kwargs["json"]["letterhead_base64"] == base64.b64encode(b"%PDF-1.4 arte").decode()
    assert kwargs["json"]["latex"] == "latex"


async def test_generate_pdf_contrato_usa_endpoint_ingles():
    # "contrato" é o único tipo cujo endpoint real diverge da chave interna —
    # o serviço expõe "make_contract_llm" (inglês), não "make_contrato_llm".
    FakeAsyncClient.responses = {
        "make_contract_llm": _ok_response(json_body={"contract": "texto"}),
        "make_latex": _ok_response(text="latex"),
        "compile_latex": _ok_response(content=b"pdf"),
    }

    await generate_pdf("contrato", "campo: valor")

    called_endpoints = [url.rsplit("/", 1)[-1] for url, _ in FakeAsyncClient.calls]
    assert called_endpoints[0] == "make_contract_llm"


async def test_generate_pdf_usa_endpoint_certo_por_tipo():
    FakeAsyncClient.responses = {
        "make_oficio_llm": _ok_response(json_body={"oficio": "texto"}),
        "make_latex": _ok_response(text="latex"),
        "compile_latex": _ok_response(content=b"pdf"),
    }

    await generate_pdf("oficio", "campo: valor")

    called_endpoints = [url.rsplit("/", 1)[-1] for url, _ in FakeAsyncClient.calls]
    assert called_endpoints[0] == "make_oficio_llm"


async def test_erro_http_na_redacao_vira_document_generation_error():
    response = MagicMock()
    response.raise_for_status.side_effect = httpx.HTTPStatusError(
        "erro", request=MagicMock(), response=MagicMock()
    )
    FakeAsyncClient.responses = {"make_aviso_llm": response}

    with pytest.raises(DocumentGenerationError):
        await generate_pdf("aviso", "campo: valor")


async def test_resposta_sem_campo_esperado_vira_document_generation_error():
    FakeAsyncClient.responses = {
        "make_oficio_llm": _ok_response(json_body={"campo_errado": "texto"}),
    }

    with pytest.raises(DocumentGenerationError):
        await generate_pdf("oficio", "campo: valor")


async def test_pdf_vazio_vira_document_generation_error():
    FakeAsyncClient.responses = {
        "make_edital_convocacao_llm": _ok_response(json_body={"edital": "texto"}),
        "make_latex": _ok_response(text="latex"),
        "compile_latex": _ok_response(content=b""),
    }

    with pytest.raises(DocumentGenerationError):
        await generate_pdf("edital_convocacao", "campo: valor")


async def test_make_latex_vazio_vira_document_generation_error():
    FakeAsyncClient.responses = {
        "make_aviso_llm": _ok_response(json_body={"aviso": "texto"}),
        "make_latex": _ok_response(text=""),
    }

    with pytest.raises(DocumentGenerationError):
        await generate_pdf("aviso", "campo: valor")


def _llm_payloads() -> list[str]:
    return [kwargs["json"]["text"] for url, kwargs in FakeAsyncClient.calls if url.endswith("_llm")]


async def test_redacao_recebe_regras_e_nao_recebe_campos_vazios():
    FakeAsyncClient.responses = {
        "make_multa_llm": _ok_response(json_body={"multa": "texto da multa"}),
        "make_latex": _ok_response(text="latex"),
        "compile_latex": _ok_response(content=b"%PDF-1.4"),
    }

    await generate_pdf(
        "multa", "Condomínio: Residencial Atalaia\nArtigo infringido: \nValor: R$ 450"
    )

    (payload,) = _llm_payloads()
    assert "Condomínio: Residencial Atalaia" in payload
    assert "Valor: R$ 450" in payload
    assert "Artigo infringido" not in payload
    assert "Não invente endereço" in payload


async def test_endereco_inventado_faz_redigir_de_novo():
    FakeAsyncClient.responses = {
        "make_multa_llm": [
            _ok_response(json_body={"multa": "Residencial Atalaia\nAv. Exemplo, 123 – Bairro"}),
            _ok_response(json_body={"multa": "Residencial Atalaia\nAracaju/SE"}),
        ],
        "make_latex": _ok_response(text="latex"),
        "compile_latex": _ok_response(content=b"%PDF-1.4"),
    }

    assert await generate_pdf("multa", "Condomínio: Residencial Atalaia") == b"%PDF-1.4"

    first, second = _llm_payloads()
    assert "versão anterior trouxe dado que não foi informado (Av. Exemplo)" in second
    assert "versão anterior" not in first
    _, latex_kwargs = FakeAsyncClient.calls[2]
    assert latex_kwargs["json"] == {"text": "Residencial Atalaia\nAracaju/SE"}


async def test_dado_inventado_duas_vezes_nao_gera_o_pdf():
    inventado = _ok_response(json_body={"multa": "Morador: Fulano de Tal, CPF 000.000.000-00"})
    FakeAsyncClient.responses = {"make_multa_llm": [inventado, inventado]}

    with pytest.raises(DocumentGenerationError, match="Peça esse dado ao cliente"):
        await generate_pdf("multa", "Unidade: 302")

    assert len(FakeAsyncClient.calls) == 2  # nenhuma chamada a make_latex


@pytest.mark.parametrize(
    "texto",
    [
        "Fica eleito o foro de Aracaju/SE. Rua das Flores, 45.",
        "Por exemplo, armazene água na véspera.",
        "Valor: R$ 3.000,00; CPF 123.456.789-00.",
    ],
)
async def test_texto_legitimo_nao_e_marcado_como_inventado(texto):
    FakeAsyncClient.responses = {
        "make_aviso_llm": _ok_response(json_body={"aviso": texto}),
        "make_latex": _ok_response(text="latex"),
        "compile_latex": _ok_response(content=b"%PDF-1.4"),
    }
    await generate_pdf("aviso", "Assunto: caixa d água")
    assert len(_llm_payloads()) == 1
