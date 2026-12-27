"""Raspador das notas técnicas do NatJus Federal/PR - Londrina (TRF4).

Baixa todas as notas técnicas listadas em:
https://www.trf4.jus.br/trf4/controlador.php?acao=pagina_visualizar&id_pagina=2736

A página é uma lista estática de links (blocos "wp-block-file") para PDFs
hospedados em https://www.trf4.jus.br/trf4/upload/jfpr/...

Uso: uv run python scrapers/raspar_trf4_londrina.py [--limite N] [--reconferir]
"""

import re
import sys
import unicodedata
from itertools import product
from pathlib import Path
from urllib.parse import quote, unquote, urljoin, urlsplit, urlunsplit

import requests
from _acervo import (
    ERRO,
    SEM_PDF,
    SUCESSO,
    Base,
    Coleta,
    baixar_pdf,
    log,
    pdf_local_valido,
    pedir,
)
from bs4 import BeautifulSoup

# --- Configuração ---

BASE_URL = "https://www.trf4.jus.br/trf4/"
LISTA_URL = BASE_URL + "controlador.php?acao=pagina_visualizar&id_pagina=2736"

BASE = Base(
    nome="TRF4 Londrina",
    pasta=Path("output/trf4_londrina"),
    user_agent="NatJus-TRF4-LONDRINA-Scraper/1.0 (pesquisa academica)",
    colunas=[
        "id",
        "numero_nota",
        "titulo",
        "tecnologia",
        "ano_mes_upload",
        "url_origem",
        "url_pdf",
        "caminho_local",
        "status_download",
    ],
)

# Alguns nomes de arquivo foram gravados com acentos decompostos (letra +
# diacrítico combinante, NFD). Como esses diacríticos não existem em
# ISO-8859-1, a página os troca por "?". Para recuperar a URL real, testamos
# os diacríticos mais comuns no português no lugar de cada "?" (que na URL
# montada por build_pdf_url aparece como "%3F").
DIACRITICOS = ["\u0301", "\u0302", "\u0303", "\u0300", "\u0327"]
MAX_INTERROGACOES = 3

# --- Funções auxiliares ---


def build_pdf_url(href: str) -> str:
    """Monta a URL absoluta do PDF, codificando o caminho em UTF-8.

    O servidor espera o caminho percent-encoded em UTF-8, não em ISO-8859-1.
    O href nunca tem query string: um "?" nele é caractere perdido no nome.
    """
    href = href.strip().replace("?", "%3F")
    parts = urlsplit(urljoin(BASE_URL, href))
    path = quote(parts.path, safe="/%")
    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def slugify(text: str) -> str:
    text = unicodedata.normalize("NFKD", text)
    text = text.encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"[^A-Za-z0-9]+", "_", text).strip("_")
    return text.lower()


def id_do_upload(url_pdf: str) -> str:
    """Id a partir da pasta AAAA/MM do upload e do nome do arquivo.

    ".../upload/jfpr/2020/05/NT-01-Exemplo.pdf" -> "2020-05-nt_01_exemplo". O "?"
    sai antes do slug, para o id não depender da correção da URL.
    """
    caminho = unquote(urlsplit(url_pdf).path).replace("?", "").split("/upload/", 1)[-1]
    partes = caminho.rsplit(".", 1)[0].split("/")[1:]  # sem a pasta do órgão (jfpr)
    return "-".join(slugify(p) for p in partes)


def tecnologia_de(titulo: str) -> str:
    return re.sub(r"[_\s]+", " ", titulo).strip()


def resolve_interrogacoes(
    session: requests.Session, url_pdf: str, titulo: str, filepath: Path
) -> tuple[str, str, str]:
    """Acha a URL real de um PDF com "?" no lugar de diacríticos combinantes.

    Testa as combinações (uma tentativa cada) e já grava em `filepath` o PDF da
    que der certo. Retorna (status, url_pdf, titulo): `sucesso` com a URL e o
    título corrigidos; `sem_pdf` se toda combinação teve resposta sem PDF;
    `erro` se alguma falhou sem resposta ou se há "?" demais para testar.
    """
    n = url_pdf.count("%3F")
    if n > MAX_INTERROGACOES:
        return ERRO, url_pdf, titulo
    resultado = SEM_PDF
    for combo in product(DIACRITICOS, repeat=n):
        candidato = url_pdf
        for d in combo:
            candidato = candidato.replace("%3F", quote(d), 1)
        status = baixar_pdf(session, candidato, filepath, tentativas=1)
        if status == SUCESSO:
            if titulo.count("?") == n:
                for d in combo:
                    titulo = titulo.replace("?", d, 1)
            return SUCESSO, candidato, unicodedata.normalize("NFC", titulo)
        if status == ERRO:
            resultado = ERRO
    return resultado, url_pdf, titulo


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
    for el in conteudo.find_all("div", class_="wp-block-file"):
        a = el.find("a", href=True)
        if not a or not a["href"].lower().endswith(".pdf"):
            continue

        href = a["href"].strip()
        stem = href.rsplit("/", 1)[-1][: -len(".pdf")]

        titulo = a.get_text(strip=True) or stem
        url_pdf = build_pdf_url(href)
        m_nt = re.match(r"NT\s*0*(\d+)", stem, re.IGNORECASE)
        m_data = re.search(r"upload/[^/]+/(\d{4})/(\d{2})/", href)

        entries.append(
            {
                "id": id_do_upload(url_pdf),
                "numero_nota": m_nt.group(1) if m_nt else "",
                "titulo": titulo,
                "tecnologia": tecnologia_de(titulo),
                "ano_mes_upload": f"{m_data.group(1)}-{m_data.group(2)}" if m_data else "",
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
        filepath = coleta.pdf(entry["id"])
        if "%3F" not in entry["url_pdf"] or pdf_local_valido(filepath):
            coleta.baixar(entry, entry["url_pdf"])
            continue
        status, entry["url_pdf"], entry["titulo"] = resolve_interrogacoes(
            coleta.sessao, entry["url_pdf"], entry["titulo"], filepath
        )
        if status == SUCESSO:
            entry["tecnologia"] = tecnologia_de(entry["titulo"])
        else:
            log.warning(f"  Não foi possível recuperar a URL de {entry['url_pdf']}")
        coleta.registrar(entry, status)
    return coleta.concluir()


if __name__ == "__main__":
    sys.exit(main())
