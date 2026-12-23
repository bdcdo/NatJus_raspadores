"""Raspador das notas técnicas do NatJus Federal/PR - Curitiba (TRF4).

Baixa todas as notas técnicas listadas em:
https://www.trf4.jus.br/trf4/controlador.php?acao=pagina_visualizar&id_pagina=2616

A página é uma lista estática de links (blocos "wp-block-file") para PDFs
hospedados em https://www.trf4.jus.br/trf4/upload/jfpr/...

Uso: uv run python scrapers/raspar_trf4_curitiba.py [--limite N]
"""

import argparse
import csv
import hashlib
import logging
import re
import time
import unicodedata
from collections import Counter
from pathlib import Path
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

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
    """Fetch com retry e backoff exponencial."""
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
    """Converte texto em identificador ASCII seguro para nome de arquivo."""
    text = unicodedata.normalize("NFKD", text)
    text = text.encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"[^A-Za-z0-9]+", "_", text).strip("_")
    return text.lower()


def split_titulo(titulo: str) -> tuple[str, str]:
    """Separa "Medicamento-para-Doença" em (tecnologia, doença)."""
    partes = re.split(r"-para-", titulo, maxsplit=1, flags=re.IGNORECASE)
    tecnologia = partes[0].replace("-", " ").replace("_", " ").strip()
    doenca = partes[1].replace("-", " ").replace("_", " ").strip() if len(partes) > 1 else ""
    return re.sub(r"\s+", " ", tecnologia), re.sub(r"\s+", " ", doenca)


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
        item_id = slugify(stem)

        titulo = a.get_text(strip=True) or stem
        tecnologia, doenca = split_titulo(titulo)
        m = re.search(r"/upload/[^/]+/(\d{4})/(\d{2})/", url_pdf)

        entries.append(
            {
                "id": item_id,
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

    # Nomes de arquivo que dão o mesmo slug: todos ganham sufixo derivado da
    # URL, para o id não depender da ordem dos links na página
    contagem = Counter(e["id"] for e in entries)
    for e in entries:
        if contagem[e["id"]] > 1:
            e["id"] += "_" + hashlib.sha1(e["url_pdf"].encode()).hexdigest()[:8]

    log.info(f"  {len(entries)} notas técnicas encontradas")
    return entries


# --- Download ---


def download_pdf(session: requests.Session, url: str, filepath: Path) -> str:
    """Baixa um PDF com retries. Retorna status: sucesso/erro/ja_existia."""
    if filepath.exists() and filepath.stat().st_size > 0:
        with open(filepath, "rb") as f:
            if f.read(4) == b"%PDF":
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
    """Cria diretórios de saída e o CSV com cabeçalho, se não existir."""
    PDF_DIR.mkdir(parents=True, exist_ok=True)
    if not CSV_PATH.exists():
        with open(CSV_PATH, "w", encoding="utf-8-sig", newline="") as f:
            csv.DictWriter(f, fieldnames=CSV_COLUMNS).writeheader()


def load_already_downloaded() -> set[str]:
    """IDs já processados com sucesso (para retomada)."""
    done = set()
    if CSV_PATH.exists():
        with open(CSV_PATH, "r", encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                if row.get("status_download") in ("sucesso", "ja_existia"):
                    done.add(row["id"])
    return done


def append_csv(entry: dict):
    """Adiciona uma linha ao CSV."""
    with open(CSV_PATH, "a", encoding="utf-8-sig", newline="") as f:
        csv.DictWriter(f, fieldnames=CSV_COLUMNS).writerow(entry)


# --- Main ---


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--limite", type=int, help="processa só os N primeiros itens")
    args = parser.parse_args()

    setup()
    done = load_already_downloaded()
    log.info(f"{len(done)} itens já processados no CSV")

    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT})

    entries = parse_lista(session)
    time.sleep(DELAY)
    if args.limite:
        entries = entries[: args.limite]

    totals = {"sucesso": 0, "ja_existia": 0, "erro": 0, "pulado": 0}
    total = len(entries)

    for i, entry in enumerate(entries, 1):
        if entry["id"] in done:
            totals["pulado"] += 1
            log.info(f"  [{i}/{total}] {entry['id']} — já processado")
            continue

        filepath = PDF_DIR / f"{entry['id']}.pdf"
        status = download_pdf(session, entry["url_pdf"], filepath)
        entry["status_download"] = status
        if status in ("sucesso", "ja_existia"):
            entry["caminho_local"] = filepath.as_posix()
        totals[status] += 1

        append_csv(entry)
        log.info(f"  [{i}/{total}] {entry['id']} — {status}")

        if status != "ja_existia":
            time.sleep(DELAY)

    log.info("=" * 60)
    log.info("CONCLUÍDO!")
    log.info(
        f"  Baixados: {totals['sucesso']} | Já existiam: {totals['ja_existia']} | "
        f"Pulados (CSV): {totals['pulado']} | Erros: {totals['erro']}"
    )
    log.info(f"  PDFs em: {PDF_DIR.resolve()}")
    log.info(f"  CSV em: {CSV_PATH.resolve()}")


if __name__ == "__main__":
    main()
