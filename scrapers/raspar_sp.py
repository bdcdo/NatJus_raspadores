"""Raspador de pareceres do NatJus SP (TJSP).

Usage:
    uv run python scrapers/raspar_sp.py [--limite N] [--reconferir]
"""

import base64
import binascii
import json
import sys
from pathlib import Path

import requests
from _acervo import (
    ERRO,
    JA_EXISTIA,
    SEM_PDF,
    SUCESSO,
    Base,
    Coleta,
    e_definitiva,
    gravar_pdf,
    log,
    pdf_local_valido,
    pedir,
)

SEARCH_URL = "https://www.tjsp.jus.br/RHF/NatJus/Apresentacao/Pesquisar"
ANEXO_URL = "https://www.tjsp.jus.br/RHF/NatJus/Administracao/Documento/ObterAnexo/"
PAGE_SIZE = 500

BASE = Base(
    nome="TJSP",
    pasta=Path("output/sp_tjsp"),
    user_agent="NatJus-SP-Scraper/1.0 (pesquisa academica)",
    headers={"Referer": "https://www.tjsp.jus.br/RHF/natjus"},
    intervalo=1.0,
    codificacao="utf-8",
    colunas=[
        "id", "cid", "doenca", "tipo_acao", "tecnologia",
        "nome_arquivo", "url_pdf", "caminho_local", "status_download",
    ],
)


def fetch_page(session, start, length=PAGE_SIZE):
    """Busca uma página de resultados da API. Retorna (itens, total)."""
    data = pedir(session, SEARCH_URL, metodo="POST", timeout=60, como_json=True, data={
        "draw": 1,
        "start": start,
        "length": length,
        "Cid": "",
        "Doenca": "",
        "TipoAcao": "",
        "Tecnologia": "",
        "AnexoString": "",
    })
    total = int(data.get("Total", 0))
    lista = data.get("ListaRetorno", "")
    if not lista or lista == "[]":
        return [], total
    return json.loads(lista), total


def parse_item(raw):
    """Transforma item da API em dict plano para o CSV."""
    cids = raw.get("Cids") or []
    cod_list = [c.get("Cod", "") for c in cids if c.get("Cod")]
    desc_list = [c.get("Descricao", "") for c in cids if c.get("Descricao")]

    tecnologia = (raw.get("Tecnologia") or "").replace("\n", " ").strip()

    return {
        "id": str(raw["Id"]),
        "cid": "; ".join(cod_list),
        "doenca": "; ".join(desc_list),
        "tipo_acao": raw.get("TipoAcao", ""),
        "tecnologia": tecnologia,
        "nome_arquivo": "",
        "url_pdf": ANEXO_URL + str(raw["Id"]),
        "caminho_local": "",
        "status_download": "",
    }


def baixar_anexo(session, doc_id, filepath, tentativas):
    """Baixa o PDF de um documento (base64 dentro de JSON). Retorna (status, nome_arquivo).

    Anexo sem conteúdo ou que não é PDF é resposta da origem sobre o documento:
    `sem_pdf`. Resposta sem `ListaRetorno` legível (envelope de erro, corpo
    truncado) é falha do portal: `erro`.
    """
    if pdf_local_valido(filepath):
        return JA_EXISTIA, ""
    try:
        data = pedir(
            session, ANEXO_URL + doc_id, timeout=120, tentativas=tentativas, como_json=True
        )
    except requests.RequestException as e:
        log.error("FALHA ao baixar PDF %s: %s", doc_id, e)
        return (SEM_PDF if e_definitiva(e) else ERRO), ""
    try:
        inner = json.loads(data["ListaRetorno"])
        conteudo = (inner.get("AnexoConteudo") or {}).get("Conteudo") or ""
    except (KeyError, TypeError, ValueError, AttributeError):
        log.error("FALHA ao ler o anexo de %s: resposta sem ListaRetorno legível", doc_id)
        return ERRO, ""
    try:
        pdf = base64.b64decode(conteudo)
    except (ValueError, binascii.Error):
        pdf = b""
    if not gravar_pdf(pdf, filepath):
        log.warning("AVISO: o anexo de %s veio vazio ou não é PDF", doc_id)
        return SEM_PDF, ""
    return SUCESSO, inner.get("NomeArquivo", "")


def main() -> int:
    coleta = Coleta(BASE, __doc__)

    # Fase 1: coletar todos os metadados
    log.info("Fase 1: Coletando metadados...")
    all_items = []
    start = 0
    total = None
    length = min(PAGE_SIZE, coleta.limite) if coleta.limite else PAGE_SIZE
    while True:
        items, reported_total = fetch_page(coleta.sessao, start, length)
        if total is None:
            total = reported_total
            log.info("Total reportado pela API: %d registros", total)
        if not items:
            break
        all_items.extend(items)
        log.info("Coletados: %d/%d", len(all_items), total)
        start += PAGE_SIZE
        if start >= total or (coleta.limite and len(all_items) >= coleta.limite):
            break

    log.info("Fase 1 concluída: %d itens coletados.", len(all_items))
    if not all_items:
        coleta.falhar(f"A API do TJSP não devolveu nenhum parecer (total informado: {total}).")
    distintos = len({raw["Id"] for raw in all_items})
    if not coleta.limite and all_items and distintos != total:
        log.warning("A listagem trouxe %d itens distintos, a API informa %d.", distintos, total)

    # Fase 2: baixar PDFs
    log.info("Fase 2: Baixando PDFs...")
    for item in coleta.itens([parse_item(raw) for raw in all_items]):
        status, nome_arquivo = baixar_anexo(
            coleta.sessao, item["id"], coleta.pdf(item["id"]), coleta.tentativas(item["id"])
        )
        # PDF já no disco: o nome do arquivo é o que o CSV já tinha
        item["nome_arquivo"] = nome_arquivo or coleta.anterior(item["id"]).get("nome_arquivo", "")
        coleta.registrar(item, status)
    return coleta.concluir()


if __name__ == "__main__":
    sys.exit(main())
