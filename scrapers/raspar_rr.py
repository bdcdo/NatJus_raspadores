"""Raspador de notas técnicas do NatJus RR (TJRR).

As notas ficam no portal de transparência do TJRR, publicadas pelo plugin
Joomla Dropfiles (pastas do Google Drive espelhadas pelo site):
https://transparencia.tjrr.jus.br/index.php/natjus

A API JSON do Dropfiles lista subcategorias (`view=frontcategories`) e arquivos
(`view=frontfiles`). A categoria raiz do NatJus é 7853; abaixo dela ficam
"Notas Técnicas" e uma subcategoria por ano. O campo `link` de cada arquivo
redireciona (303) para `task=frontfile.download`, que devolve o próprio PDF
(com `Content-Disposition: attachment`), sem passar pela tela do Google Drive.

Uso: uv run python scrapers/raspar_rr.py [--limite N] [--reconferir]
"""

import re
import sys
from pathlib import Path

import requests
from _acervo import Base, Coleta, limpar, log, pedir

# --- Configuração ---

API_URL = "https://transparencia.tjrr.jus.br/index.php"
PAGINA_NATJUS = "https://transparencia.tjrr.jus.br/index.php/natjus"
CATEGORIA_RAIZ = "7853"

BASE = Base(
    nome="TJRR",
    pasta=Path("output/rr_tjrr"),
    user_agent="NatJus-RR-Scraper/1.0 (pesquisa academica)",
    # Os ids são ids de arquivo do Google Drive ([A-Za-z0-9_-]); sanitiza por garantia.
    nome_pdf=lambda item_id: re.sub(r"[^A-Za-z0-9_-]", "_", item_id) + ".pdf",
    colunas=[
        "id",
        "titulo",
        "numero_parecer",
        "ano",
        "assunto",
        "doenca",
        "tecnologia",
        "data_publicacao",
        "categoria",
        "tamanho_bytes",
        "url_pdf",
        "url_origem",
        "caminho_local",
        "status_download",
    ],
)

# --- HTTP ---


def dropfiles_json(session: requests.Session, view: str, cat_id: str) -> dict:
    params = {"option": "com_dropfiles", "format": "json", "view": view, "id": cat_id}
    return pedir(session, API_URL, params=params, como_json=True)


# --- Parsing do título ---

# Ex.: "Nota Técnica n.º 2064 (2026) - Pedido de cuidados em Home Care. (GEAP)"
RE_TITULO = re.compile(
    r"^\s*Nota\s+T[ée]cnica\s+n\.?\s*[º°o]?\s*(\d+)\s*(?:\((\d{4})\))?\s*-?\s*(.*)$",
    re.IGNORECASE,
)
# Siglas de diagnóstico que abrem o assunto: "TEA - ...", "TEA e TDAH - ..."
RE_SIGLA = re.compile(r"^((?:TEA|TDAH|DI)(?:\s+e\s+(?:TEA|TDAH|DI))?)\s*-\s*(.*)$")
RE_TRATAMENTO = re.compile(
    r"^(.*?)\s*,?\s*\b(?:para\s+(?:o\s+)?tratamento\s+(?:de|da|do)"
    r"|(?:com|de)\s+diagn[óo]stico\s+(?:cong[êe]nito\s+)?de)\s+(?:paciente\s+com\s+)?(.+)$",
    re.IGNORECASE,
)
RE_PREFIXO = re.compile(
    r"^(?:pedido\s+de\s+|solicita[çc][ãa]o\s+de\s+|fornecimento\s+d[eoa]s?\s+"
    r"|realiza[çc][ãa]o\s+d[eoa]s?\s+|medicamentos?\s+(?!e\s))+",
    re.IGNORECASE,
)
# Destinatário genérico no fim do pedido: "... para JOVEM", "... em favor de infante"
RE_DESTINATARIO = re.compile(
    r"[\s,]+(?:para|em\s+favor\s+d[eoa])\s+(?:o\s+|a\s+)?"
    r"(?:jovem|crian[çc]a|infante|paciente|menor)\b.*$",
    re.IGNORECASE,
)
# Marcas administrativas no fim do título, uma ou mais em sequência:
# "2º Grau", "24h", "GEAP", "(Justiça Federal)"
RE_MARCAS = re.compile(
    r"(?:[\s.,(-]*(?:2[º°]\s*Grau|\d+\s*h|GEAP|Justi[çc]a\s+Federal)[\s.)]*)+$",
    re.IGNORECASE,
)


def tirar_marcas(texto: str) -> str:
    """Tira as marcas administrativas do fim (`RE_MARCAS`) e fecha o parêntese aberto."""
    texto = RE_MARCAS.sub("", texto).strip(" ,.-;")
    if texto.count("(") > texto.count(")"):
        texto += ")"
    return texto


def parse_titulo(titulo: str) -> dict:
    """Extrai número, ano, assunto e, quando explícitos, doença e tecnologia.

    O título só traz o objeto do pedido; a doença aparece em poucos casos
    (sigla TEA/TDAH no início ou "para tratamento de ..."), senão fica vazia.
    """
    titulo = limpar(titulo)
    m = RE_TITULO.match(titulo)
    if not m:
        return {
            "numero_parecer": "",
            "ano": "",
            "assunto": titulo,
            "doenca": "",
            "tecnologia": "",
        }

    numero, ano, assunto = m.group(1), m.group(2) or "", m.group(3).strip(" -")
    doenca = ""
    resto = assunto

    sig = RE_SIGLA.match(resto)
    if sig:
        doenca = sig.group(1)
        resto = sig.group(2)

    trat = RE_TRATAMENTO.match(resto)
    if trat:
        resto = trat.group(1)
        doenca = doenca or trat.group(2)

    tecnologia = RE_DESTINATARIO.sub("", RE_PREFIXO.sub("", resto))
    return {
        "numero_parecer": numero,
        "ano": ano,
        "assunto": assunto,
        "doenca": tirar_marcas(doenca),
        "tecnologia": tirar_marcas(tecnologia),
    }


# --- Coleta ---


def listar_arquivos(
    session: requests.Session, cat_id: str, visitados: set | None = None
) -> list[dict]:
    """Devolve os arquivos da categoria e de todas as subcategorias (recursivo)."""
    visitados = visitados if visitados is not None else set()
    if cat_id in visitados:
        return []
    visitados.add(cat_id)

    dados = dropfiles_json(session, "frontfiles", cat_id)
    titulo_cat = (dados.get("category") or {}).get("title", "")
    # Mesma âncora usada pelo site do TJRR para abrir a pasta do ano (ex.: #7855-2025)
    url_origem = (
        f"{PAGINA_NATJUS}#{cat_id}-{re.sub(r'\s+', '-', titulo_cat.strip().lower())}"
    )
    arquivos = []
    for f in dados.get("files") or []:
        f["_categoria"] = titulo_cat
        f["_url_origem"] = url_origem
        arquivos.append(f)
    log.info(f"Categoria {cat_id} ({titulo_cat}): {len(arquivos)} arquivos")

    for sub in (
        dropfiles_json(session, "frontcategories", cat_id).get("categories") or []
    ):
        arquivos += listar_arquivos(session, str(sub["id"]), visitados)
    return arquivos


def montar_entrada(f: dict) -> dict:
    parsed = parse_titulo(f.get("title", ""))
    if not parsed["ano"] and re.fullmatch(r"\d{4}", f["_categoria"]):
        parsed["ano"] = f["_categoria"]
    return {
        "id": f["id"],
        "titulo": f.get("title", "").strip(),
        **parsed,
        "data_publicacao": f.get("created_time", ""),
        "categoria": f["_categoria"],
        "tamanho_bytes": f.get("size", ""),
        "url_pdf": f.get("link", ""),
        "url_origem": f["_url_origem"],
        "caminho_local": "",
        "status_download": "",
    }


# --- Main ---


def main() -> int:
    coleta = Coleta(BASE, __doc__)
    log.info(f"Listando categoria raiz {CATEGORIA_RAIZ} e subcategorias...")
    entradas = [montar_entrada(f) for f in listar_arquivos(coleta.sessao, CATEGORIA_RAIZ)]
    entradas.sort(key=lambda e: (e["ano"], int(e["numero_parecer"] or 0), e["id"]))
    log.info(f"Total de notas técnicas na listagem: {len(entradas)}")
    if not entradas:
        coleta.falhar("A listagem veio vazia: o portal do TJRR mudou ou está fora do ar.")

    for entry in coleta.itens(entradas):
        coleta.baixar(entry, entry["url_pdf"])
    return coleta.concluir()


if __name__ == "__main__":
    sys.exit(main())
