"""Raspador de pareceres do NatJus RJ (TRF2).

Baixa todos os pareceres técnicos de:
https://www10.trf2.jus.br/comite-estadual-de-saude-rj/nat-jus/pareceres/

Uso: uv run python scrapers/raspar_rj.py [--limite N] [--reconferir]
"""

import re
import sys
from datetime import date
from pathlib import Path
from urllib.parse import urljoin

import requests
from _acervo import SEM_PDF, SUCESSO, Base, Coleta, baixar_pdf, log, pedir
from bs4 import BeautifulSoup

# --- Configuração ---

BASE_URL = "https://www10.trf2.jus.br"
HUB_URL = BASE_URL + "/comite-estadual-de-saude-rj/nat-jus/pareceres/"

BASE = Base(
    nome="TRF2",
    pasta=Path("output/rj_trf2"),
    user_agent="NatJus-RJ-Scraper/1.0 (pesquisa academica)",
    coluna_id="arquivo_local",
    nome_pdf=str,  # o id já é o nome do arquivo
    colunas=[
        "numero_parecer",
        "ano",
        "descricao",
        "url_pdf",
        "arquivo_local",
        "status_download",
    ],
)

# --- Funções auxiliares ---


def normalize_url(href: str) -> str:
    """Normaliza URLs em 3 formatos: protocol-relative, relativo e absoluto."""
    href = href.strip()
    if href.startswith("//"):
        return "https:" + href
    if href.startswith("/"):
        return BASE_URL + href
    if href.startswith("http"):
        return href
    return urljoin(BASE_URL + "/", href)


def extract_description(tag) -> str:
    """Extrai a descrição do parecer a partir do <dd> que segue o <dt> pai.

    Estrutura HTML: <dt><a href="...">parecer-XXXX</a></dt><dd>descrição</dd>
    """
    # O <a> está dentro de um <dt>; a descrição está no <dd> seguinte
    dt = tag.parent
    if dt and dt.name == "dt":
        dd = dt.find_next_sibling("dd")
        if dd:
            return dd.get_text(strip=True)

    # Fallback: texto adjacente ao link
    text_parts = []
    for sibling in tag.next_siblings:
        if hasattr(sibling, "name") and sibling.name == "a":
            break
        t = sibling.string if hasattr(sibling, "string") else str(sibling)
        if t:
            text_parts.append(t.strip())

    desc = " ".join(text_parts).strip()
    desc = re.sub(r"^[\s\-\+–—:]+", "", desc).strip()
    return desc


def extract_parecer_number(filename: str) -> str:
    """Extrai o número do parecer do nome do arquivo."""
    # Padrão principal: parecer-XXXX-YYYY.pdf
    m = re.search(r"parecer-(\d+)-\d{4}", filename)
    if m:
        return m.group(1)
    # Padrão 2017 alternativo: pt_XXXX_...
    m = re.search(r"pt_(\d+)_", filename)
    if m:
        return m.group(1)
    return ""


# --- Scraping ---


def get_year_urls(session: requests.Session) -> list[tuple[int, str]]:
    """Busca a página hub e retorna lista de (ano, url) das páginas por ano."""
    log.info("Buscando página hub...")
    resp = pedir(session, HUB_URL)

    soup = BeautifulSoup(resp.text, "html.parser")
    year_urls = []

    for a in soup.find_all("a", href=True):
        href = a["href"]
        m = re.search(r"pareceres-(\d{4})", href)
        if m:
            year = int(m.group(1))
            url = normalize_url(href)
            # Garantir trailing slash
            if not url.endswith("/"):
                url += "/"
            year_urls.append((year, url))

    # Deduplica e ordena por ano
    seen = set()
    unique = []
    for year, url in sorted(year_urls):
        if year not in seen:
            seen.add(year)
            unique.append((year, url))

    log.info(f"Encontrados {len(unique)} anos: {[y for y, _ in unique]}")
    return unique


def parse_year_page(
    session: requests.Session, year: int, url: str
) -> list[dict]:
    """Parseia uma página de ano e retorna lista de dicts com metadados."""
    log.info(f"Parseando página de {year}...")
    resp = pedir(session, url)
    resp.encoding = resp.apparent_encoding

    soup = BeautifulSoup(resp.text, "html.parser")
    entries = []

    for a in soup.find_all("a", href=True):
        href = a["href"]
        if not href.lower().endswith(".pdf"):
            continue

        pdf_url = normalize_url(href)
        filename = pdf_url.rsplit("/", 1)[-1]
        numero = extract_parecer_number(filename)
        descricao = extract_description(a)

        entries.append(
            {
                "numero_parecer": numero,
                "ano": str(year),
                "descricao": descricao,
                "url_pdf": pdf_url,
                "arquivo_local": filename,
                "status_download": "",
            }
        )

    log.info(f"  {year}: {len(entries)} pareceres encontrados")
    return entries


# --- Download ---


def url_candidatas(url: str) -> list[str]:
    """URLs a tentar para um mesmo documento: a registrada e a de grafia corrigida.

    A listagem do TRF2 grafa o ano com um zero à esquerda em parte dos href de
    2025, `parecer-0232-02025.pdf`, e dois nomes trazem espaços antes da extensão.
    O `parse_year_page` copia o href sem normalizar, então o 404 que volta é do
    nosso endereço e não do documento: um quinto dos 911 erros deste acervo é
    disso, e não de link morto. Ver a issue 0062 do repositório
    bdcdo/NatJus_raspadores.

    **A original vem primeiro de propósito.** Se o TRF2 um dia servir mesmo um
    arquivo com ano de cinco dígitos, o comportamento de hoje fica preservado, e
    a correção só entra como fallback do que já falhou.

    O nome de arquivo não é corrigido junto, e isso é decisão e não descuido: o
    `metadados.csv` é append-only e a dedupe chaveia por `arquivo_local`, então
    gravar o nome corrigido daria duas chaves ao mesmo parecer e inflaria o
    `listado` do acervo. Corrige-se o endereço, preserva-se a chave.
    """
    base, _, nome = url.rpartition("/")
    corrigido = re.sub(r"\s+\.pdf$", ".pdf", nome)
    corrigido = re.sub(r"-0(\d{4})\.pdf$", r"-\1.pdf", corrigido)
    if corrigido == nome:
        return [url]
    return [url, f"{base}/{corrigido}"]


# --- Main ---


def baixar_parecer(coleta: Coleta, entry: dict) -> str:
    """Baixa o parecer pelas URLs candidatas (`url_candidatas`) e devolve o status.

    A candidata seguinte só entra se a anterior respondeu sem PDF; a URL que
    serviu fica no CSV, para a proveniência dizer de onde o arquivo veio.
    """
    nome = entry["arquivo_local"]
    for url in url_candidatas(entry["url_pdf"]):
        status = baixar_pdf(
            coleta.sessao, url, coleta.pdf(nome), tentativas=coleta.tentativas(nome)
        )
        if status != SEM_PDF:
            if status == SUCESSO:
                entry["url_pdf"] = url
            break
    return status


def main() -> int:
    coleta = Coleta(BASE, __doc__)
    year_urls = get_year_urls(coleta.sessao)
    if not year_urls:
        coleta.falhar("A página hub não trouxe nenhum link de ano: o site mudou?")

    # Um ano passado sem nenhum PDF é listagem quebrada (as páginas de 2020 em
    # diante chegaram a mostrar "Pasta ou arquivo inválido." no lugar da lista);
    # o ano corrente pode estar vazio de verdade, em janeiro.
    anos_vazios = []
    entries = []
    for year, url in year_urls:
        try:
            achados = parse_year_page(coleta.sessao, year, url)
        except requests.RequestException as e:
            log.error(f"  {year}: {e}")
            achados = []
        if not achados:
            log.warning(f"  {year}: página sem nenhum PDF ({url})")
            if year < date.today().year:
                anos_vazios.append(year)
        entries += achados
        if coleta.limite and len({e["arquivo_local"] for e in entries}) >= coleta.limite:
            break
    if anos_vazios:
        coleta.falhar(
            f"Anos sem nenhum PDF na listagem: {anos_vazios}. A página do ano falhou, "
            "está quebrada ou o site mudou; os pareceres desses anos não foram coletados."
        )

    for entry in coleta.itens(entries):
        coleta.registrar(entry, baixar_parecer(coleta, entry))
    return coleta.concluir()


if __name__ == "__main__":
    sys.exit(main())
