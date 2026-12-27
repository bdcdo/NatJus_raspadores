"""Raspador das notas técnicas do NatJus Federal/PR - Curitiba (TRF4).

Baixa todas as notas técnicas listadas em:
https://www.trf4.jus.br/trf4/controlador.php?acao=pagina_visualizar&id_pagina=2616

A página é uma lista estática de links (blocos "wp-block-file") para PDFs
hospedados em https://www.trf4.jus.br/trf4/upload/jfpr/...

Uso: uv run python scrapers/raspar_trf4_curitiba.py [--limite N]
"""

import argparse
import csv
import logging
import re
import sys
import time
import unicodedata
from pathlib import Path
from urllib.parse import quote, unquote, urljoin, urlsplit, urlunsplit

import requests
from bs4 import BeautifulSoup

# --- Configuração ---

BASE_URL = "https://www.trf4.jus.br/trf4/"
LISTA_URL = BASE_URL + "controlador.php?acao=pagina_visualizar&id_pagina=2616"

OUTPUT_DIR = Path("output/trf4_curitiba")
PDF_DIR = OUTPUT_DIR / "pdfs"
CSV_PATH = OUTPUT_DIR / "metadados.csv"

DELAY = 0.5
MAX_RETRIES = 3
MAX_ERROS_SEGUIDOS = 20
TIMEOUT = 30
USER_AGENT = "NatJus-TRF4-CURITIBA-Scraper/1.0 (pesquisa academica)"

CSV_COLUMNS = [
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
]

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger(__name__)


# --- Funções auxiliares ---


def fetch_with_retry(session: requests.Session, url: str) -> requests.Response:
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            resp = session.get(url, timeout=TIMEOUT)
            resp.raise_for_status()
            return resp
        except requests.RequestException as e:
            log.warning(f"  Tentativa {attempt}/{MAX_RETRIES} falhou para {url}: {e}")
            if attempt < MAX_RETRIES:
                time.sleep(2**attempt)
    raise requests.RequestException(f"Falhou após {MAX_RETRIES} tentativas: {url}")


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
    resp = fetch_with_retry(session, LISTA_URL)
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
            resp = session.get(url, timeout=TIMEOUT, stream=True)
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
    parser.add_argument("--limite", type=int, help="processa só os N primeiros itens")
    args = parser.parse_args()

    setup()
    status_anterior = load_already_downloaded()
    log.info(f"{len(status_anterior)} itens já registrados no CSV")

    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT})

    entries = parse_lista(session)
    time.sleep(DELAY)
    # Descarta ids repetidos, mantendo a primeira ocorrência
    unicos: dict[str, dict] = {}
    for e in entries:
        unicos.setdefault(e["id"], e)
    if len(unicos) < len(entries):
        log.warning(f"{len(entries) - len(unicos)} ids repetidos descartados")
    entries = list(unicos.values())
    if not entries:
        log.error("A listagem veio vazia: a página do TRF4 mudou ou está fora do ar.")
        return 1
    if args.limite:
        entries = entries[: args.limite]

    totals = {"sucesso": 0, "ja_existia": 0, "erro": 0, "pulado": 0}
    total = len(entries)
    erros_seguidos = 0
    interrompido = False

    for i, entry in enumerate(entries, 1):
        anterior = status_anterior.get(entry["id"])
        filepath = PDF_DIR / f"{entry['id']}.pdf"
        # O CSV é versionado e os PDFs não: sem o arquivo, baixa de novo
        if anterior in ("sucesso", "ja_existia") and pdf_local_valido(filepath):
            totals["pulado"] += 1
            log.info(f"  [{i}/{total}] {entry['id']} — já processado")
            continue

        status = download_pdf(session, entry["url_pdf"], filepath)
        entry["status_download"] = status
        if status in ("sucesso", "ja_existia"):
            entry["caminho_local"] = filepath.as_posix()
        totals[status] += 1
        # Repetir o erro de execuções anteriores não acrescenta linha
        if status != anterior:
            append_csv(entry)
        status_anterior[entry["id"]] = status
        log.info(f"  [{i}/{total}] {entry['id']} — {status}")

        if status != "ja_existia":
            time.sleep(DELAY)

        erros_seguidos = erros_seguidos + 1 if status == "erro" else 0
        if erros_seguidos >= MAX_ERROS_SEGUIDOS:
            log.error(
                f"{erros_seguidos} erros seguidos; o site do TRF4 parece fora do ar. "
                "Interrompendo (rode de novo depois para retomar)."
            )
            interrompido = True
            break

    log.info("=" * 60)
    log.info("INCOMPLETO!" if interrompido else "CONCLUÍDO!")
    log.info(
        f"  Baixados: {totals['sucesso']} | Já existiam: {totals['ja_existia']} | "
        f"Pulados (CSV): {totals['pulado']} | Erros: {totals['erro']}"
    )
    log.info(f"  PDFs em: {PDF_DIR.resolve()}")
    log.info(f"  CSV em: {CSV_PATH.resolve()}")
    return 1 if interrompido else 0


if __name__ == "__main__":
    sys.exit(main())
