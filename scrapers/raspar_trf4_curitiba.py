"""Raspador das notas técnicas do NatJus Federal/PR - Curitiba (TRF4).

Baixa todas as notas técnicas listadas em:
https://www.trf4.jus.br/trf4/controlador.php?acao=pagina_visualizar&id_pagina=2616

A página é uma lista estática de links (blocos "wp-block-file") para PDFs
hospedados em https://www.trf4.jus.br/trf4/upload/jfpr/...

Uso: uv run python scrapers/raspar_trf4_curitiba.py [--limite N] [--reconferir]
"""

import re
import sys
import unicodedata
from pathlib import Path
from urllib.parse import quote, unquote, urljoin, urlsplit, urlunsplit

import requests
from _acervo import Base, Coleta, log, pedir
from bs4 import BeautifulSoup

# --- Configuração ---

BASE_URL = "https://www.trf4.jus.br/trf4/"
LISTA_URL = BASE_URL + "controlador.php?acao=pagina_visualizar&id_pagina=2616"

BASE = Base(
    nome="TRF4 Curitiba",
    pasta=Path("output/trf4_curitiba"),
    user_agent="NatJus-TRF4-CURITIBA-Scraper/1.0 (pesquisa academica)",
    colunas=[
        "id",
        "titulo",
        "tecnologia",
        "doenca",
        "secao",
        "ano_mes_upload",
        "url_origem",
        "url_pdf",
        "caminho_local",
        "status_download",
    ],
)

# --- Funções auxiliares ---


def build_pdf_url(href: str) -> str:
    """Monta a URL absoluta do PDF, codificando o caminho em UTF-8.

    Os nomes de arquivo têm acentos (ex.: ÁCIDO-ZOLEDRÔNICO.pdf) e o servidor
    espera o caminho percent-encoded em UTF-8, não em ISO-8859-1.
    """
    parts = urlsplit(urljoin(BASE_URL, href.strip()))
    path = quote(unicodedata.normalize("NFC", parts.path), safe="/%")
    return urlunsplit((parts.scheme, parts.netloc, path, parts.query, ""))


def slugify(text: str) -> str:
    text = unicodedata.normalize("NFKD", text)
    text = text.encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"[^A-Za-z0-9]+", "_", text).strip("_")
    return text.lower()


def id_do_upload(url: str) -> str:
    """Id a partir da pasta AAAA/MM do upload e do nome do arquivo.

    ".../upload/jfpr/2019/12/ABIRATERONA.pdf" -> "2019-12-abiraterona"
    """
    caminho = unquote(urlsplit(url).path).split("/upload/", 1)[-1]
    partes = caminho.rsplit(".", 1)[0].split("/")[1:]  # sem a pasta do órgão (jfpr)
    return "-".join(slugify(p) for p in partes)


def split_titulo(titulo: str) -> tuple[str, str]:
    """Separa "Medicamento-para-Doença" em (tecnologia, doença)."""
    partes = re.split(r"-para-", titulo, maxsplit=1, flags=re.IGNORECASE)
    tecnologia = re.sub(r"[-_\s]+", " ", partes[0]).strip()
    doenca = re.sub(r"[-_\s]+", " ", partes[1]).strip() if len(partes) > 1 else ""
    return tecnologia, doenca


# --- Scraping ---


def parse_lista(session: requests.Session) -> list[dict]:
    """Baixa a página da lista e retorna os itens (um por PDF)."""
    log.info(f"Buscando lista: {LISTA_URL}")
    resp = pedir(session, LISTA_URL)
    # O portal do TRF4 serve ISO-8859-1
    html = resp.content.decode("iso-8859-1")
    soup = BeautifulSoup(html, "html.parser")
    conteudo = soup.find(id="divConteudo") or soup

    entries = []
    secao = ""
    for el in conteudo.find_all(["p", "div"]):
        if el.name == "p" and el.find("strong") and not el.find("a"):
            secao = el.get_text(strip=True)
            continue
        if "wp-block-file" not in (el.get("class") or []):
            continue
        a = el.find("a", href=True)
        if not a or not a["href"].lower().endswith(".pdf"):
            continue

        url_pdf = build_pdf_url(a["href"])
        stem = Path(urlsplit(a["href"]).path).stem

        titulo = a.get_text(strip=True) or stem
        tecnologia, doenca = split_titulo(titulo)
        m = re.search(r"/upload/[^/]+/(\d{4})/(\d{2})/", url_pdf)

        entries.append(
            {
                "id": id_do_upload(url_pdf),
                "titulo": titulo,
                "tecnologia": tecnologia,
                "doenca": doenca,
                "secao": secao,
                "ano_mes_upload": f"{m.group(1)}-{m.group(2)}" if m else "",
                "url_origem": LISTA_URL,
                "url_pdf": url_pdf,
                "caminho_local": "",
                "status_download": "",
            }
        )

    log.info(f"  {len(entries)} notas técnicas encontradas")
    return entries


# --- Main ---


def main() -> int:
    coleta = Coleta(BASE, __doc__)
    entries = parse_lista(coleta.sessao)
    if not entries:
        coleta.falhar("A listagem veio vazia: a página do TRF4 mudou ou está fora do ar.")

    for entry in coleta.itens(entries):
        coleta.baixar(entry, entry["url_pdf"])
    return coleta.concluir()


if __name__ == "__main__":
    sys.exit(main())
