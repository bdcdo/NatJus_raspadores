"""Raspador de notas técnicas do NatJus CE (TJCE).

Baixa as notas técnicas listadas em:
https://www.tjce.jus.br/nota-tecnica/

A tabela da página é um DataTables server-side que chama
`wp-admin/admin-ajax.php` (action `SS_Nota_Tecnica`). Esse endpoint devolve
JSON com ID, título e URL direta do PDF e não exige token de reCAPTCHA (o
plugin de reCAPTCHA do portal está carregado, mas sem formulários protegidos
nesta página). Os PDFs ficam em `portal.tjce.jus.br/uploads/AAAA/MM/`.

Uso: uv run python scrapers/raspar_ce.py [--limite N]
"""

import argparse
import csv
import logging
import re
import time
from pathlib import Path

import requests

# --- Configuração ---

PAGE_URL = "https://www.tjce.jus.br/nota-tecnica/"
AJAX_URL = "https://www.tjce.jus.br/wp-admin/admin-ajax.php"
AJAX_ACTION = "SS_Nota_Tecnica"
PAGE_SIZE = 100

OUTPUT_DIR = Path("output/ce_tjce")
PDF_DIR = OUTPUT_DIR / "pdfs"
CSV_PATH = OUTPUT_DIR / "metadados.csv"

DELAY = 0.5
MAX_RETRIES = 3
TIMEOUT = 30
USER_AGENT = "NatJus-CE-Scraper/1.0 (pesquisa academica)"

CSV_COLUMNS = [
    "id",
    "titulo",
    "tecnologia",
    "ano",
    "mes",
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


# --- Setup / CSV ---


def setup():
    PDF_DIR.mkdir(parents=True, exist_ok=True)
    if not CSV_PATH.exists():
        with open(CSV_PATH, "w", encoding="utf-8-sig", newline="") as f:
            csv.DictWriter(f, fieldnames=CSV_COLUMNS).writeheader()


def load_already_downloaded() -> set[str]:
    """IDs já processados com sucesso (sucesso/ja_existia) no CSV."""
    done = set()
    if CSV_PATH.exists():
        with open(CSV_PATH, "r", encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                if row.get("status_download") in ("sucesso", "ja_existia"):
                    done.add(row["id"])
    return done


def load_sem_pdf() -> set[str]:
    """IDs já registrados como sem_pdf (para não repetir a linha a cada execução)."""
    ids = set()
    if CSV_PATH.exists():
        with open(CSV_PATH, "r", encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                if row.get("status_download") == "sem_pdf":
                    ids.add(row["id"])
    return ids


def append_csv(entry: dict):
    with open(CSV_PATH, "a", encoding="utf-8-sig", newline="") as f:
        csv.DictWriter(f, fieldnames=CSV_COLUMNS).writerow(entry)


# --- Listagem ---


def post_with_retry(session: requests.Session, url: str, data: dict) -> dict:
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            resp = session.post(url, data=data, timeout=TIMEOUT)
            resp.raise_for_status()
            return resp.json()
        except (requests.RequestException, ValueError) as e:
            log.warning(f"  Tentativa {attempt}/{MAX_RETRIES} falhou para {url}: {e}")
            if attempt < MAX_RETRIES:
                time.sleep(2**attempt)
    raise requests.RequestException(f"Falhou após {MAX_RETRIES} tentativas: {url}")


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
    return post_with_retry(session, AJAX_URL, data)


def list_items(session: requests.Session, limite: int | None) -> list[dict]:
    """Percorre a paginação do DataTables e devolve os itens brutos."""
    items: list[dict] = []
    seen: set[int] = set()
    start = 0
    total = None
    while total is None or start < total:
        page = fetch_page(session, start, PAGE_SIZE)
        if total is None:
            total = int(page.get("recordsFiltered") or page.get("recordsTotal") or 0)
            log.info(f"Acervo informado pelo site: {total} notas técnicas")
        data = page.get("data") or []
        if not data:
            break
        for item in data:
            # A ordenação é por título; se o acervo mudar durante a coleta,
            # um item pode reaparecer na página seguinte
            if item["ID"] in seen:
                continue
            seen.add(item["ID"])
            items.append(item)
        log.info(f"  Listagem: {len(items)}/{total}")
        start += len(data)
        if limite and len(items) >= limite:
            break
        time.sleep(DELAY)
    if total is not None and not limite and len(items) != total:
        log.warning(f"Listagem trouxe {len(items)} itens, site informa {total}")
    return items[:limite] if limite else items


def normalize_pdf_url(url: str) -> str:
    url = (url or "").strip()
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
    titulo = re.sub(r"\s+", " ", item.get("post_title") or "").strip()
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


# --- Main ---


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--limite", type=int, default=None,
        help="processa só os N primeiros itens da listagem (para teste)",
    )
    args = parser.parse_args()

    setup()
    done = load_already_downloaded()
    sem_pdf = load_sem_pdf()
    if done:
        log.info(f"Retomada: {len(done)} itens já processados no CSV")

    session = requests.Session()
    session.headers.update({
        "User-Agent": USER_AGENT,
        "Referer": PAGE_URL,
    })

    items = list_items(session, args.limite)
    time.sleep(DELAY)

    totals = {"sucesso": 0, "ja_existia": 0, "erro": 0, "sem_pdf": 0, "pulado": 0}
    n = len(items)

    for i, item in enumerate(items, 1):
        entry = build_entry(item)
        item_id = entry["id"]

        if item_id in done:
            totals["pulado"] += 1
            log.info(f"  [{i}/{n}] {item_id} — já processado")
            continue

        if not entry["url_pdf"]:
            entry["status_download"] = "sem_pdf"
            totals["sem_pdf"] += 1
            if item_id not in sem_pdf:
                append_csv(entry)
            log.info(f"  [{i}/{n}] {item_id} — sem_pdf")
            continue

        filepath = PDF_DIR / f"{item_id}.pdf"
        status = download_pdf(session, entry["url_pdf"], filepath)
        entry["status_download"] = status
        if status in ("sucesso", "ja_existia"):
            entry["caminho_local"] = filepath.as_posix()
        totals[status] += 1
        append_csv(entry)
        log.info(f"  [{i}/{n}] {item_id} — {status}")

        if status != "ja_existia":
            time.sleep(DELAY)

    log.info("=" * 60)
    log.info("CONCLUÍDO!")
    log.info(
        f"  Baixados: {totals['sucesso']} | Já existiam: {totals['ja_existia']} | "
        f"Pulados (CSV): {totals['pulado']} | Sem PDF: {totals['sem_pdf']} | "
        f"Erros: {totals['erro']}"
    )
    log.info(f"  PDFs em: {PDF_DIR.resolve()}")
    log.info(f"  CSV em: {CSV_PATH.resolve()}")


if __name__ == "__main__":
    main()
