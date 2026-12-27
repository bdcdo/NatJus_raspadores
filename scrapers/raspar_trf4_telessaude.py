"""Raspador das notas técnicas do NatJus/Telessaúde-RS divulgadas pelo TRF4.

A lista fica em (página única de ~3 MB, ISO-8859-1):
https://www.trf4.jus.br/trf4/controlador.php?acao=pagina_visualizar&id_pagina=3574

Cada item da lista é um <p> com o link da nota no e-NatJus (CNJ) e os campos
"Data de conclusão", "Diagnóstico" e "Princípio Ativo"/"Descrição". Os links
têm dois formatos:
  - notaTecnica-dados.php?idNotaTecnica=<id> (página HTML da nota)
  - notaTecnica-dados.php?output=pdf&token=nt:<id>:<ts>:<hash> (PDF direto)

Para cada nota, abrimos a página HTML pública do e-NatJus pelo id, que traz o
link do PDF (com token assinado), o CID, o tipo de tecnologia e a conclusão
(favorável/não favorável). Se a página falhar, usamos o token da lista, quando
houver.

Uso: uv run python scrapers/raspar_trf4_telessaude.py [--limite N] [--reconferir]
"""

import re
import sys
from pathlib import Path
from urllib.parse import urljoin

import requests
from _acervo import (
    ERRO,
    SEM_PDF,
    Base,
    Coleta,
    baixar_pdf,
    e_definitiva,
    log,
    pdf_local_valido,
    pedir,
)
from bs4 import BeautifulSoup

# --- Configuração ---

LISTA_URL = (
    "https://www.trf4.jus.br/trf4/controlador.php?acao=pagina_visualizar&id_pagina=3574"
)
ENATJUS_URL = "https://www.pje.jus.br/e-natjus/notaTecnica-dados.php"

TIMEOUT_LISTA = 120  # a página da lista tem ~3 MB

BASE = Base(
    nome="e-NatJus / TRF4 Telessaúde",
    pasta=Path("output/trf4_telessaude"),
    user_agent="NatJus-TRF4-TELESSAUDE-Scraper/1.0 (pesquisa academica)",
    nome_pdf="nt_{}.pdf".format,
    colunas=[
        "id",
        "titulo",
        "data_conclusao",
        "ano",
        "doenca",
        "cid",
        "tecnologia",
        "tipo_tecnologia",
        "conclusao",
        "status_nota",
        "url_origem",
        "url_nota",
        "url_pdf",
        "caminho_local",
        "status_download",
    ],
)

# Rótulos usados na lista para a tecnologia, em ordem de preferência
ROTULOS_TECNOLOGIA = [
    "princípio ativo",
    "descrição",
    "pdescrição",
    "procedimento",
    "tecnologia",
    "tipo da tecnologia",
    "tipo de tecnologia",
]

RE_DATA = re.compile(r"\b(\d{2}/\d{2}/\d{4})\b")
RE_CID = re.compile(r"^\s*([A-Z]\d{2}(?:\.\d+)?)\s*-")

# --- Funções auxiliares ---


def limpa(texto: str) -> str:
    return re.sub(r"\s+", " ", texto.replace("\xa0", " ")).strip()


def extrai_id(href: str, texto_link: str) -> str:
    m = re.search(r"idNotaTecnica=(\d+)", href) or re.search(r"token=nt:(\d+):", href)
    if m:
        return m.group(1)
    m = re.search(r"(\d+)\s*$", texto_link)
    return m.group(1) if m else ""


def parse_paragrafo(p) -> dict:
    """Extrai data, diagnóstico e tecnologia do <p> de um item da lista."""
    for br in p.find_all("br"):
        br.replace_with("\n")
    linhas = [limpa(linha) for linha in p.get_text().split("\n")]
    linhas = [linha for linha in linhas[1:] if linha]  # a 1ª linha é o link

    campos = {}
    data = ""
    for linha in linhas:
        m = re.match(r"([^:]{2,40}?)\s*:\s*(.*)$", linha)
        if m:
            rotulo = m.group(1).strip().lower()
            campos.setdefault(rotulo, m.group(2).strip())
        if not data and (not m or "data" in m.group(1).lower()):
            m_data = RE_DATA.search(linha)
            if m_data:
                data = m_data.group(1)

    doenca = campos.get("diagnóstico") or campos.get("cid") or ""
    tecnologia = next((campos[r] for r in ROTULOS_TECNOLOGIA if campos.get(r)), "")
    return {"data_conclusao": data, "doenca": doenca, "tecnologia": tecnologia}


# --- Scraping ---


def parse_lista(session: requests.Session) -> list[dict]:
    """Baixa a página da lista e retorna um item por nota (sem repetir id)."""
    log.info(f"Buscando lista: {LISTA_URL}")
    resp = pedir(session, LISTA_URL, timeout=TIMEOUT_LISTA)
    # O portal do TRF4 serve ISO-8859-1
    soup = BeautifulSoup(resp.content.decode("iso-8859-1"), "html.parser")
    conteudo = soup.find(id="divConteudo") or soup

    entries = []
    vistos = set()
    n_links = 0
    for a in conteudo.find_all("a", href=True):
        if "notaTecnica-dados" not in a["href"]:
            continue
        n_links += 1
        # Alguns hrefs trazem anotações internas depois de um TAB
        href = a["href"].split()[0]
        titulo = limpa(a.get_text())
        item_id = extrai_id(href, titulo)
        if not item_id or item_id in vistos:
            continue
        vistos.add(item_id)

        p = a.find_parent("p")
        campos = parse_paragrafo(p) if p else {}
        m_cid = RE_CID.match(campos.get("doenca", ""))

        entry = dict.fromkeys(BASE.colunas, "")
        entry.update(
            {
                "id": item_id,
                "titulo": titulo,
                "data_conclusao": campos.get("data_conclusao", ""),
                "doenca": campos.get("doenca", ""),
                "cid": m_cid.group(1) if m_cid else "",
                "tecnologia": campos.get("tecnologia", ""),
                "url_origem": LISTA_URL,
                "url_nota": href,
            }
        )
        entries.append(entry)

    log.info(f"  {n_links} links na página, {len(entries)} notas únicas")
    return entries


def get_dados_enatjus(session: requests.Session, item_id: str, tentativas: int) -> dict | None:
    """Abre a página pública da nota no e-NatJus e extrai PDF e metadados.

    Retorna {} se a página não existe (4xx) e None se não pôde ser obtida.
    """
    try:
        resp = pedir(
            session, ENATJUS_URL, params={"idNotaTecnica": item_id}, tentativas=tentativas
        )
    except requests.RequestException as e:
        log.warning(f"  Página do e-NatJus indisponível para {item_id}: {e}")
        return {} if e_definitiva(e) else None
    soup = BeautifulSoup(resp.text, "html.parser")
    dados = {}

    a = soup.find("a", href=re.compile(r"output=pdf&token=nt:"))
    if a:
        dados["url_pdf"] = urljoin(resp.url, a["href"])

    opt = soup.select_one("#txtCid option")
    if opt:
        dados["cid_texto"] = limpa(opt.get_text())

    # Tabela-resumo: Nota | Tecnologia | Conclusão | Status
    tbody = soup.find("tbody")
    tds = [limpa(td.get_text()) for td in tbody.find_all("td")] if tbody else []
    if len(tds) >= 4:
        tipo, _, tec = tds[1].partition(" - ")
        dados["tipo_tecnologia"] = tipo
        dados["tecnologia"] = tec
        dados["conclusao"] = tds[2]
        dados["status_nota"] = tds[3]
    return dados


def completa_entry(entry: dict, dados: dict):
    """Preenche a entrada com os dados do e-NatJus sem apagar os da lista."""
    m = RE_CID.match(dados.get("cid_texto", ""))
    if m:
        entry["cid"] = m.group(1)
        if not entry["doenca"]:
            entry["doenca"] = dados["cid_texto"][m.end():].strip()
    entry["tipo_tecnologia"] = dados.get("tipo_tecnologia", "")
    entry["conclusao"] = dados.get("conclusao", "")
    entry["status_nota"] = dados.get("status_nota", "")
    if not entry["tecnologia"]:
        entry["tecnologia"] = dados.get("tecnologia", "")
    if not entry["data_conclusao"]:
        m = RE_DATA.search(entry["status_nota"])
        if m:
            entry["data_conclusao"] = m.group(1)


# --- Main ---


def main() -> int:
    coleta = Coleta(BASE, __doc__)
    entries = parse_lista(coleta.sessao)
    if not entries:
        coleta.falhar("A listagem veio vazia: a página do TRF4 mudou ou está fora do ar.")

    for entry in coleta.itens(entries):
        item_id = entry["id"]
        tentativas = coleta.tentativas(item_id)
        dados = get_dados_enatjus(coleta.sessao, item_id, tentativas)
        if dados:
            completa_entry(entry, dados)
            entry["url_pdf"] = dados.get("url_pdf", "")
        if not entry["url_pdf"] and "token=nt:" in entry["url_nota"]:
            # Fallback: o próprio link da lista já é o PDF
            entry["url_pdf"] = entry["url_nota"]
        entry["ano"] = entry["data_conclusao"][-4:] if entry["data_conclusao"] else ""

        filepath = coleta.pdf(item_id)
        if entry["url_pdf"] or pdf_local_valido(filepath):
            status = baixar_pdf(coleta.sessao, entry["url_pdf"], filepath, tentativas=tentativas)
        else:
            status = SEM_PDF
        if dados is None:
            # Sem a página do e-NatJus faltam CID, conclusão etc.: fica como
            # erro para a retomada buscar de novo (o PDF, se veio, fica no disco)
            if pdf_local_valido(filepath):
                entry["caminho_local"] = filepath.as_posix()
            status = ERRO
        coleta.registrar(entry, status)
    return coleta.concluir()


if __name__ == "__main__":
    sys.exit(main())
