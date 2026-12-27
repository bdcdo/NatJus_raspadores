"""Raspador de pareceres do NatJus MG (TJMG).

Coleta metadados e PDFs da coleção NatJus no repositório DSpace do TJMG.
API: https://bd.tjmg.jus.br/server/api

Uso: uv run python scrapers/raspar_mg.py [--limite N] [--reconferir]
"""

import sys
from pathlib import Path

import requests
from _acervo import ERRO, Base, Coleta, e_definitiva, log, pedir

# --- Configuração ---

BASE_URL = "https://bd.tjmg.jus.br/server/api"
COLLECTION_UUID = "910e3664-1f94-4f35-99d8-2d0747ec4ddc"
PAGE_SIZE = 40

BASE = Base(
    nome="TJMG",
    pasta=Path("output/mg_tjmg"),
    user_agent="NatJus-MG-Scraper/1.0 (pesquisa academica)",
    coluna_id="uuid",
    codificacao="utf-8",
    colunas=[
        "uuid",
        "titulo",
        "data_emissao",
        "resumo",
        "link_portal",
        "link_pdf",
        "caminho_local",
        "status_download",
    ],
)

# --- Funções auxiliares ---


def get_metadata_value(metadata, key):
    """Extrai o valor de um campo de metadados se ele existir."""
    if key in metadata and len(metadata[key]) > 0:
        return metadata[key][0].get("value", "")
    return ""


def get_pdf_link(session, item_uuid, tentativas):
    """Busca o link direto do PDF no bundle 'ORIGINAL'.

    Devolve "" se o item não tem PDF (ou não existe mais) e None se a consulta falhou.
    """
    try:
        bundles_url = f"{BASE_URL}/core/items/{item_uuid}/bundles"
        bundles_data = pedir(session, bundles_url, como_json=True, tentativas=tentativas)

        bundles = bundles_data.get("_embedded", {}).get("bundles", [])
        for bundle in bundles:
            if bundle.get("name") == "ORIGINAL":
                bitstreams_url = (
                    bundle.get("_links", {}).get("bitstreams", {}).get("href")
                )
                if bitstreams_url:
                    bitstreams_data = pedir(session, bitstreams_url, como_json=True, tentativas=tentativas)
                    bitstreams = (
                        bitstreams_data.get("_embedded", {}).get("bitstreams", [])
                    )
                    if bitstreams:
                        return bitstreams[0].get("_links", {}).get("content", {}).get(
                            "href"
                        ) or ""
    except requests.RequestException as e:
        log.warning(f"  Erro ao buscar PDF link para {item_uuid}: {e}")
        return "" if e_definitiva(e) else None
    return ""


# --- Main ---


def buscar_pagina(session, page: int, size: int) -> dict:
    """Uma página da busca da coleção (o `searchResult` do DSpace)."""
    data = pedir(session, f"{BASE_URL}/discover/search/objects", como_json=True, params={
        "scope": COLLECTION_UUID,
        "page": page,
        "size": size,
        "sort": "dc.date.accessioned,DESC",
    })
    return data.get("_embedded", {}).get("searchResult", {})


def montar_entrada(obj: dict) -> dict:
    item = obj.get("_embedded", {}).get("indexableObject", {})
    metadata = item.get("metadata", {})
    return {
        "uuid": item.get("uuid"),
        "titulo": item.get("name"),
        "data_emissao": get_metadata_value(metadata, "dc.date.issued"),
        "resumo": get_metadata_value(metadata, "dc.description.abstract"),
        "link_portal": get_metadata_value(metadata, "dc.identifier.uri"),
        "link_pdf": "",
        "caminho_local": "",
        "status_download": "",
    }


def objetos(resultado: dict) -> list[dict]:
    return resultado.get("_embedded", {}).get("objects", [])


def main() -> int:
    coleta = Coleta(BASE, __doc__)
    log.info(f"Coleção: {COLLECTION_UUID}")
    size = min(PAGE_SIZE, coleta.limite) if coleta.limite else PAGE_SIZE
    try:
        primeira = buscar_pagina(coleta.sessao, 0, size)
    except requests.RequestException as e:
        coleta.falhar(f"Erro na página 0 da listagem: {e}")
        return coleta.concluir()
    total_pages = primeira.get("page", {}).get("totalPages", 1)
    total_elements = primeira.get("page", {}).get("totalElements", 0)
    log.info(f"Total de itens: {total_elements} ({total_pages} páginas)")
    if not objetos(primeira):
        coleta.falhar("A listagem da coleção veio vazia: o repositório do TJMG mudou?")

    def entradas():
        """As entradas, página a página: a busca segue enquanto os PDFs são baixados."""
        resultado = primeira
        for page in range(total_pages):
            if page:
                log.info(f"Buscando página {page}...")
                try:
                    resultado = buscar_pagina(coleta.sessao, page, size)
                except requests.RequestException as e:
                    coleta.falhar(f"Erro na página {page} da listagem: {e}")
                    return
            if not objetos(resultado):
                log.warning(f"Página {page} veio vazia antes do fim informado ({total_pages} páginas)")
                return
            yield from (montar_entrada(obj) for obj in objetos(resultado))

    for entry in coleta.itens(entradas(), total=total_elements):
        uuid = entry["uuid"]
        anterior = coleta.anterior(uuid)
        # O item que já estava com erro tem o link do PDF no CSV: não pede os bundles de novo
        if anterior.get("status_download") == ERRO and anterior.get("link_pdf"):
            link = anterior["link_pdf"]
        else:
            link = get_pdf_link(coleta.sessao, uuid, coleta.tentativas(uuid))
        if link is None:
            coleta.registrar(entry, ERRO)
        else:
            entry["link_pdf"] = link
            coleta.baixar(entry, link)
    return coleta.concluir()


if __name__ == "__main__":
    sys.exit(main())
