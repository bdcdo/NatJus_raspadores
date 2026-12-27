"""Raspador de notas técnicas do NatJus CE (TJCE).

Baixa as notas técnicas listadas em:
https://www.tjce.jus.br/nota-tecnica/

A tabela da página é um DataTables server-side que chama
`wp-admin/admin-ajax.php` (action `SS_Nota_Tecnica`). Esse endpoint devolve
JSON com ID, título e URL direta do PDF e não exige token de reCAPTCHA (o
plugin de reCAPTCHA do portal está carregado, mas sem formulários protegidos
nesta página). Os PDFs ficam em `portal.tjce.jus.br/uploads/AAAA/MM/`.

Uso: uv run python scrapers/raspar_ce.py [--limite N] [--reconferir]
"""

import html
import re
import sys
from pathlib import Path

import requests
from _acervo import Base, Coleta, log, pedir

# --- Configuração ---

PAGE_URL = "https://www.tjce.jus.br/nota-tecnica/"
AJAX_URL = "https://www.tjce.jus.br/wp-admin/admin-ajax.php"
AJAX_ACTION = "SS_Nota_Tecnica"
# O endpoint serve o acervo inteiro (2.452 notas, ~0,8 MB) numa página só em ~5 s
# (medido em 26/12/2026). Uma página evita também que a ordenação por título,
# que tem empates, desloque itens entre páginas.
PAGE_SIZE = 3000

BASE = Base(
    nome="TJCE",
    pasta=Path("output/ce_tjce"),
    user_agent="NatJus-CE-Scraper/1.0 (pesquisa academica)",
    headers={"Referer": PAGE_URL},
    colunas=[
        "id",
        "titulo",
        "tecnologia",
        "ano",
        "mes",
        "url_pdf",
        "url_origem",
        "caminho_local",
        "status_download",
    ],
)


# --- Listagem ---


def fetch_page(session: requests.Session, start: int, length: int) -> dict:
    data = {
        "action": AJAX_ACTION,
        "draw": 1,
        "start": start,
        "length": length,
        "search[value]": "",
        "columns[0][data]": "post_title",
        "order[0][column]": 0,
        "order[0][dir]": "asc",
    }
    return pedir(session, AJAX_URL, metodo="POST", data=data, como_json=True)


def list_items(session: requests.Session, limite: int | None) -> list[dict]:
    """Lê a listagem numa requisição só e devolve os itens brutos."""
    page = fetch_page(session, 0, min(PAGE_SIZE, limite) if limite else PAGE_SIZE)
    total = int(page.get("recordsFiltered") or page.get("recordsTotal") or 0)
    log.info(f"Acervo informado pelo site: {total} notas técnicas")
    # Descarta IDs repetidos, mantendo a primeira ocorrência
    items = list({item["ID"]: item for item in page.get("data") or []}.values())
    if not limite and len(items) != total:
        log.warning(f"Listagem trouxe {len(items)} itens, site informa {total}")
    return items


def normalize_pdf_url(url: str) -> str:
    url = url.strip()
    if url.startswith("http://"):
        url = "https://" + url[len("http://"):]
    return url


def extract_tecnologia(titulo: str) -> str:
    """Heurística: trecho do título antes do primeiro 'PARA'.

    Os títulos seguem em geral o padrão 'MEDICAMENTO (MARCA®) PARA PACIENTE
    COM DOENÇA'; quando não há 'PARA', devolve vazio.
    """
    m = re.split(r"\bPARA\b", titulo, maxsplit=1)
    return m[0].strip(" ,-") if len(m) == 2 else ""


def build_entry(item: dict) -> dict:
    titulo = re.sub(r"\s+", " ", html.unescape(item.get("post_title") or "")).strip()
    url_pdf = normalize_pdf_url(item.get("reply_file") or "")
    # Ano/mês da pasta de upload do WordPress (data de publicação no portal,
    # não necessariamente a data de emissão da nota)
    m = re.search(r"/uploads/(\d{4})/(\d{2})/", url_pdf)
    return {
        "id": str(item["ID"]),
        "titulo": titulo,
        "tecnologia": extract_tecnologia(titulo),
        "ano": m.group(1) if m else "",
        "mes": m.group(2) if m else "",
        "url_pdf": url_pdf,
        "url_origem": PAGE_URL,
        "caminho_local": "",
        "status_download": "",
    }


# --- Main ---


def main() -> int:
    coleta = Coleta(BASE, __doc__)
    items = list_items(coleta.sessao, coleta.limite)
    if not items:
        coleta.falhar("A listagem veio vazia: o endpoint do TJCE mudou ou está fora do ar.")

    for entry in coleta.itens([build_entry(item) for item in items]):
        coleta.baixar(entry, entry["url_pdf"])
    return coleta.concluir()


if __name__ == "__main__":
    sys.exit(main())
