"""Raspador de pareceres do NatJus MG (TJMG).

Coleta metadados e PDFs da coleção NatJus no repositório DSpace do TJMG.
API: https://bd.tjmg.jus.br/server/api

Uso: uv run python scrapers/raspar_mg.py [--limite N]
"""

import argparse
import csv
import logging
import sys
import time
from pathlib import Path

import requests

# --- Configuração ---

BASE_URL = "https://bd.tjmg.jus.br/server/api"
COLLECTION_UUID = "910e3664-1f94-4f35-99d8-2d0747ec4ddc"
PAGE_SIZE = 40
DELAY = 0.5
MAX_RETRIES = 3
# Interrompe a coleta após tantos erros seguidos (site fora do ar ou bloqueio)
MAX_ERROS_SEGUIDOS = 20
TIMEOUT = 30

OUTPUT_DIR = Path("output/mg_tjmg")
PDF_DIR = OUTPUT_DIR / "pdfs"
CSV_PATH = OUTPUT_DIR / "metadados.csv"

CSV_COLUMNS = [
    "uuid",
    "titulo",
    "data_emissao",
    "resumo",
    "link_portal",
    "link_pdf",
    "caminho_local",
    "status_download",
]

USER_AGENT = "NatJus-MG-Scraper/1.0 (pesquisa academica)"

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger(__name__)


# --- Funções auxiliares ---


def setup():
    """Cria diretórios de output."""
    PDF_DIR.mkdir(parents=True, exist_ok=True)


def load_already_downloaded():
    """Último status de cada UUID no CSV, para retomar."""
    status = {}
    if CSV_PATH.exists():
        with open(CSV_PATH, "r", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                status[row["uuid"]] = row["status_download"]
    return status


def fetch_with_retry(session, url, params=None):
    """GET com retry e backoff exponencial."""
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


def get_metadata_value(metadata, key):
    """Extrai o valor de um campo de metadados se ele existir."""
    if key in metadata and len(metadata[key]) > 0:
        return metadata[key][0].get("value", "")
    return ""


def get_pdf_link(session, item_uuid):
    """Busca o link direto do PDF no bundle 'ORIGINAL'.

    Devolve "" se o item não tem PDF e None se a consulta falhou.
    """
    try:
        bundles_url = f"{BASE_URL}/core/items/{item_uuid}/bundles"
        resp = fetch_with_retry(session, bundles_url)
        bundles_data = resp.json()

        bundles = bundles_data.get("_embedded", {}).get("bundles", [])
        for bundle in bundles:
            if bundle.get("name") == "ORIGINAL":
                bitstreams_url = (
                    bundle.get("_links", {}).get("bitstreams", {}).get("href")
                )
                if bitstreams_url:
                    b_resp = fetch_with_retry(session, bitstreams_url)
                    bitstreams_data = b_resp.json()
                    bitstreams = (
                        bitstreams_data.get("_embedded", {}).get("bitstreams", [])
                    )
                    if bitstreams:
                        return bitstreams[0].get("_links", {}).get("content", {}).get(
                            "href"
                        ) or ""
    except requests.RequestException as e:
        log.warning(f"  Erro ao buscar PDF link para {item_uuid}: {e}")
        return None
    return ""


def pdf_local_valido(filepath):
    if filepath.exists() and filepath.stat().st_size > 0:
        with open(filepath, "rb") as f:
            return f.read(4) == b"%PDF"
    return False


def download_pdf(session, url, filepath):
    """Baixa um PDF com retry. Retorna status: sucesso/erro/ja_existia."""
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


def append_csv(entry):
    """Adiciona uma linha ao CSV de metadados."""
    write_header = not CSV_PATH.exists() or CSV_PATH.stat().st_size == 0
    with open(CSV_PATH, "a", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
        if write_header:
            writer.writeheader()
        writer.writerow(entry)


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

    log.info("=== Raspador NatJus MG (TJMG) ===")
    log.info(f"Coleção: {COLLECTION_UUID}")
    if status_anterior:
        log.info(f"Retomada: {len(status_anterior)} itens já registrados no CSV")

    page = 0
    total_pages = 1
    total_elements = 0
    totals = {"sucesso": 0, "ja_existia": 0, "erro": 0, "sem_pdf": 0, "pulado": 0}
    processed = 0
    erros_seguidos = 0
    vistos = set()
    falha = None  # motivo de uma parada antes do fim da listagem

    while page < total_pages and not falha:
        log.info(f"Buscando página {page}...")

        search_url = f"{BASE_URL}/discover/search/objects"
        params = {
            "scope": COLLECTION_UUID,
            "page": page,
            "size": min(PAGE_SIZE, args.limite) if args.limite else PAGE_SIZE,
            "sort": "dc.date.accessioned,DESC",
        }

        try:
            resp = fetch_with_retry(session, search_url, params=params)
            data = resp.json()
        except requests.RequestException as e:
            falha = f"Erro na página {page} da listagem: {e}"
            break

        search_result = data.get("_embedded", {}).get("searchResult", {})

        if page == 0:
            total_pages = search_result.get("page", {}).get("totalPages", 1)
            total_elements = search_result.get("page", {}).get("totalElements", 0)
            log.info(f"Total de itens: {total_elements} ({total_pages} páginas)")

        objects = search_result.get("_embedded", {}).get("objects", [])
        if not objects:
            if page == 0:
                falha = "A listagem da coleção veio vazia: o repositório do TJMG mudou?"
            else:
                log.warning(
                    f"Página {page} veio vazia antes do fim informado ({total_pages} páginas)"
                )
            break

        for obj in objects:
            if args.limite and processed >= args.limite:
                break
            item = obj.get("_embedded", {}).get("indexableObject", {})
            uuid = item.get("uuid")
            if uuid in vistos:  # a paginação pode repetir itens
                continue
            vistos.add(uuid)
            anterior = status_anterior.get(uuid)
            filepath = PDF_DIR / f"{uuid}.pdf"

            # O CSV é versionado e os PDFs não: sem o arquivo no disco, baixa de novo
            if anterior in ("sucesso", "ja_existia") and pdf_local_valido(filepath):
                totals["pulado"] += 1
                processed += 1
                continue

            name = item.get("name")
            metadata = item.get("metadata", {})
            date = get_metadata_value(metadata, "dc.date.issued")
            abstract = get_metadata_value(metadata, "dc.description.abstract")
            uri = get_metadata_value(metadata, "dc.identifier.uri")

            pdf_link = get_pdf_link(session, uuid)
            time.sleep(DELAY)

            entry = {
                "uuid": uuid,
                "titulo": name,
                "data_emissao": date,
                "resumo": abstract,
                "link_portal": uri,
                "link_pdf": pdf_link,
                "caminho_local": "",
                "status_download": "",
            }

            if pdf_link:
                status = download_pdf(session, pdf_link, filepath)
                entry["caminho_local"] = str(filepath) if status != "erro" else ""
            else:
                # Sem link: a consulta falhou (None) ou o item não tem PDF ("")
                status = "erro" if pdf_link is None else "sem_pdf"
            entry["status_download"] = status
            totals[status] += 1

            # O CSV só ganha linha quando o status muda, para a nova tentativa não repetir erros.
            if anterior != status:
                append_csv(entry)
            status_anterior[uuid] = status
            processed += 1

            log.info(
                f"  [{processed}/{total_elements}] {uuid[:8]}... "
                f"{status} — {(name or '')[:60]}"
            )
            time.sleep(DELAY)

            # Item que já falhava antes não conta para o disjuntor: o TJMG tem
            # arquivos que dão erro 500 sempre (74 seguidos na coleta de 26/12/2026)
            if status != "erro":
                erros_seguidos = 0
            elif anterior != "erro":
                erros_seguidos += 1
            if erros_seguidos >= MAX_ERROS_SEGUIDOS:
                falha = (
                    f"{erros_seguidos} erros seguidos; o repositório do TJMG parece fora "
                    "do ar. Interrompendo (rode de novo depois para retomar)."
                )
                break

        log.info(f"  Página {page} concluída.")
        page += 1
        if args.limite and processed >= args.limite:
            break

    log.info("=" * 60)
    log.info("INCOMPLETO!" if falha else "CONCLUÍDO!")
    log.info(
        f"  Baixados: {totals['sucesso']} | "
        f"Já existiam: {totals['ja_existia']} | "
        f"Pulados (CSV): {totals['pulado']} | "
        f"Erros: {totals['erro']} | "
        f"Sem PDF: {totals['sem_pdf']}"
    )
    log.info(f"  Total processado: {processed}")
    log.info(f"  PDFs em: {PDF_DIR.resolve()}")
    log.info(f"  CSV em: {CSV_PATH.resolve()}")
    if falha:
        log.error(falha)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
