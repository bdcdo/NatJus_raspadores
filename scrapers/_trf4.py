"""Peças comuns aos raspadores do portal do TRF4 (Curitiba, Londrina e Telessaúde).

As três listas são páginas do portal, servidas em ISO-8859-1; os PDFs de
Curitiba e Londrina ficam na pasta de upload do portal
(https://www.trf4.jus.br/trf4/upload/jfpr/AAAA/MM/<nome>.pdf).
"""

import re
import unicodedata
from urllib.parse import quote, unquote, urljoin, urlsplit, urlunsplit

import requests
from _acervo import log, pedir
from bs4 import BeautifulSoup

BASE_URL = "https://www.trf4.jus.br/trf4/"


def conteudo_da_pagina(session: requests.Session, url: str, **kwargs):
    """Pede a página do portal e devolve o miolo (`divConteudo`), ou a página toda."""
    log.info(f"Buscando lista: {url}")
    resp = pedir(session, url, **kwargs)
    soup = BeautifulSoup(resp.content.decode("iso-8859-1"), "html.parser")
    return soup.find(id="divConteudo") or soup


def build_pdf_url(href: str) -> str:
    """Monta a URL absoluta do PDF, codificando o caminho em UTF-8.

    Os nomes de arquivo têm acentos (ex.: ÁCIDO-ZOLEDRÔNICO.pdf) e o servidor
    espera o caminho percent-encoded em UTF-8, não em ISO-8859-1. O href nunca
    tem query string: um "?" nele é caractere perdido no nome (ver
    `resolve_interrogacoes` em Londrina) e fica como "%3F".
    """
    href = href.strip().replace("?", "%3F")
    parts = urlsplit(urljoin(BASE_URL, href))
    path = quote(unicodedata.normalize("NFC", parts.path), safe="/%")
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


def ano_mes_do_upload(url_pdf: str) -> str:
    """Ano e mês ("AAAA-MM") da pasta do upload, a data de publicação no portal; vazio se não há."""
    m = re.search(r"/upload/[^/]+/(\d{4})/(\d{2})/", url_pdf)
    return f"{m.group(1)}-{m.group(2)}" if m else ""
