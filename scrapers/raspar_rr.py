"""Raspador de notas técnicas do NatJus RR (TJRR).

As notas ficam no portal de transparência do TJRR, publicadas pelo plugin
Joomla Dropfiles (pastas do Google Drive espelhadas pelo site):
https://transparencia.tjrr.jus.br/index.php/natjus

A API JSON do Dropfiles lista subcategorias (`view=frontcategories`) e arquivos
(`view=frontfiles`). A categoria raiz do NatJus é 7853; abaixo dela ficam
"Notas Técnicas" e uma subcategoria por ano. O campo `link` de cada arquivo
redireciona (303) para `task=frontfile.download`, que devolve o próprio PDF
(com `Content-Disposition: attachment`), sem passar pela tela do Google Drive.

Uso: uv run python scrapers/raspar_rr.py [--limite N]
"""

import argparse
import csv
import logging
import re
import sys
import time
from pathlib import Path

import requests

# --- Configuração ---

API_URL = "https://transparencia.tjrr.jus.br/index.php"
PAGINA_NATJUS = "https://transparencia.tjrr.jus.br/index.php/natjus"
CATEGORIA_RAIZ = "7853"

OUTPUT_DIR = Path("output/rr_tjrr")
PDF_DIR = OUTPUT_DIR / "pdfs"
CSV_PATH = OUTPUT_DIR / "metadados.csv"

DELAY = 0.5
MAX_RETRIES = 3
# Interrompe a coleta após tantos erros seguidos (site fora do ar ou bloqueio)
MAX_ERROS_SEGUIDOS = 20
TIMEOUT = 30
USER_AGENT = "NatJus-RR-Scraper/1.0 (pesquisa academica)"

CSV_COLUMNS = [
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
]

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger(__name__)


# --- HTTP ---


def fetch_with_retry(
    session: requests.Session, url: str, params: dict | None = None
) -> requests.Response:
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            resp = session.get(url, params=params, timeout=TIMEOUT)
            resp.raise_for_status()
            return resp
        except requests.RequestException as e:
            log.warning(f"  Tentativa {attempt}/{MAX_RETRIES} falhou para {url}: {e}")
            if attempt < MAX_RETRIES:
                time.sleep(2**attempt)
    raise requests.RequestException(f"Falhou após {MAX_RETRIES} tentativas: {url}")


def dropfiles_json(session: requests.Session, view: str, cat_id: str) -> dict:
    params = {"option": "com_dropfiles", "format": "json", "view": view, "id": cat_id}
    resp = fetch_with_retry(session, API_URL, params=params)
    time.sleep(DELAY)
    return resp.json()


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


def limpar(texto: str) -> str:
    texto = RE_MARCAS.sub("", texto).strip(" ,.-;")
    if texto.count("(") > texto.count(")"):
        texto += ")"
    return texto


def parse_titulo(titulo: str) -> dict:
    """Extrai número, ano, assunto e, quando explícitos, doença e tecnologia.

    O título só traz o objeto do pedido; a doença aparece em poucos casos
    (sigla TEA/TDAH no início ou "para tratamento de ..."), senão fica vazia.
    """
    titulo = re.sub(r"\s+", " ", titulo).strip()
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
        "doenca": limpar(doenca),
        "tecnologia": limpar(tecnologia),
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


def pdf_path(item_id: str) -> Path:
    # Os ids são ids de arquivo do Google Drive ([A-Za-z0-9_-]); sanitiza por garantia.
    return PDF_DIR / (re.sub(r"[^A-Za-z0-9_-]", "_", item_id) + ".pdf")


# --- Download ---


def pdf_local_valido(filepath: Path) -> bool:
    if filepath.exists() and filepath.stat().st_size > 0:
        with open(filepath, "rb") as f:
            return f.read(4) == b"%PDF"
    return False


def download_pdf(session: requests.Session, url: str, filepath: Path) -> str:
    """Baixa um PDF com retries. Retorna status: sucesso/erro/ja_existia."""
    if pdf_local_valido(filepath):
        return "ja_existia"

    tmp_path = filepath.with_suffix(".tmp")
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            with session.get(url, timeout=TIMEOUT, stream=True) as resp:
                resp.raise_for_status()
                with open(tmp_path, "wb") as f:
                    for chunk in resp.iter_content(chunk_size=8192):
                        f.write(chunk)

            with open(tmp_path, "rb") as f:
                magic = f.read(4)
            if magic != b"%PDF":
                tmp_path.unlink(missing_ok=True)
                log.warning(f"  Arquivo inválido (não é PDF): {url}")
                return "erro"

            tmp_path.rename(filepath)
            return "sucesso"
        except requests.RequestException as e:
            log.warning(f"  Tentativa {attempt}/{MAX_RETRIES} falhou: {e}")
            tmp_path.unlink(missing_ok=True)
            if attempt < MAX_RETRIES:
                time.sleep(2**attempt)
    return "erro"


# --- CSV ---


def setup():
    PDF_DIR.mkdir(parents=True, exist_ok=True)
    if not CSV_PATH.exists():
        with open(CSV_PATH, "w", encoding="utf-8-sig", newline="") as f:
            csv.DictWriter(f, fieldnames=CSV_COLUMNS).writeheader()


def load_already_downloaded() -> dict[str, str]:
    """Último status registrado de cada id no CSV (para retomada)."""
    if not CSV_PATH.exists():
        return {}
    with open(CSV_PATH, "r", encoding="utf-8-sig", newline="") as f:
        return {row["id"]: row["status_download"] for row in csv.DictReader(f)}


def append_csv(entry: dict):
    with open(CSV_PATH, "a", encoding="utf-8-sig", newline="") as f:
        csv.DictWriter(f, fieldnames=CSV_COLUMNS).writerow(entry)


# --- Main ---


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--limite", type=int, help="processa só os N primeiros itens (teste)"
    )
    args = parser.parse_args()

    setup()
    status_anterior = load_already_downloaded()

    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT})

    log.info(f"Listando categoria raiz {CATEGORIA_RAIZ} e subcategorias...")
    entradas = [montar_entrada(f) for f in listar_arquivos(session, CATEGORIA_RAIZ)]
    entradas.sort(key=lambda e: (e["ano"], int(e["numero_parecer"] or 0), e["id"]))
    # Descarta ids repetidos, mantendo a primeira ocorrência
    unicos: dict[str, dict] = {}
    for e in entradas:
        unicos.setdefault(e["id"], e)
    if len(unicos) < len(entradas):
        log.warning(f"{len(entradas) - len(unicos)} ids repetidos descartados")
    entradas = list(unicos.values())
    log.info(f"Total de notas técnicas na listagem: {len(entradas)}")
    if not entradas:
        log.error("A listagem veio vazia: o portal do TJRR mudou ou está fora do ar.")
        return 1
    if args.limite:
        entradas = entradas[: args.limite]

    totals = {"sucesso": 0, "ja_existia": 0, "erro": 0, "sem_pdf": 0, "pulado": 0}
    erros_seguidos = 0
    interrompido = False
    for i, entry in enumerate(entradas, 1):
        rotulo = f"[{i}/{len(entradas)}] NT {entry['numero_parecer']} ({entry['id']})"
        anterior = status_anterior.get(entry["id"])
        filepath = pdf_path(entry["id"])
        # O CSV é versionado e os PDFs não: sem o arquivo, baixa de novo
        if anterior in ("sucesso", "ja_existia") and pdf_local_valido(filepath):
            totals["pulado"] += 1
            log.info(f"  {rotulo} — já processado")
            continue

        if entry["url_pdf"]:
            status = download_pdf(session, entry["url_pdf"], filepath)
        else:
            status = "sem_pdf"
        entry["status_download"] = status
        if status in ("sucesso", "ja_existia"):
            entry["caminho_local"] = filepath.as_posix()
        totals[status] += 1
        # Repetir erro/sem_pdf de execuções anteriores não acrescenta linha
        if status != anterior:
            append_csv(entry)
        status_anterior[entry["id"]] = status
        log.info(f"  {rotulo} — {status}")

        if status in ("sucesso", "erro"):
            time.sleep(DELAY)

        erros_seguidos = erros_seguidos + 1 if status == "erro" else 0
        if erros_seguidos >= MAX_ERROS_SEGUIDOS:
            log.error(
                f"{erros_seguidos} erros seguidos; o portal do TJRR parece fora do ar. "
                "Interrompendo (rode de novo depois para retomar)."
            )
            interrompido = True
            break

    log.info("=" * 60)
    log.info("INCOMPLETO!" if interrompido else "CONCLUÍDO!")
    log.info(
        f"  Baixados: {totals['sucesso']} | Já existiam: {totals['ja_existia']} | "
        f"Pulados (CSV): {totals['pulado']} | Erros: {totals['erro']} | "
        f"Sem PDF: {totals['sem_pdf']}"
    )
    log.info(f"  Total processado: {sum(totals.values())}")
    log.info(f"  PDFs em: {PDF_DIR.resolve()}")
    log.info(f"  CSV em: {CSV_PATH.resolve()}")
    return 1 if interrompido else 0


if __name__ == "__main__":
    sys.exit(main())
