"""Raspador de pareceres do NatJus DF (TJDFT).

A listagem paginada do site so exibe ~50 itens, mas os PDFs existem
para IDs a partir de 933. Este script itera pelos IDs ate encontrar
100 seguidos sem PDF, baixa os PDFs e extrai o titulo de cada um via
pagina /view.

Usage:
    uv run python scrapers/raspar_df.py [--limite N]
"""

import argparse
import csv
import itertools
import logging
import sys
import time
from pathlib import Path

import requests
from bs4 import BeautifulSoup

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger(__name__)

BASE_URL = "https://www.tjdft.jus.br/informacoes/notas-laudos-e-pareceres/natjus-df"
OUTPUT_DIR = Path("output/df_tjdft")
PDF_DIR = OUTPUT_DIR / "pdfs"
CSV_PATH = OUTPUT_DIR / "metadados.csv"
CSV_FIELDS = ["id", "titulo", "url_pdf", "caminho_local", "status_download"]
ID_MIN = 933
# A busca termina depois de tantos IDs seguidos sem PDF
MAX_SEM_PDF_SEGUIDOS = 100
# Interrompe a coleta após tantos erros seguidos (site fora do ar ou bloqueio)
MAX_ERROS_SEGUIDOS = 20
DELAY = 0.3


def setup():
    PDF_DIR.mkdir(parents=True, exist_ok=True)


def load_already_downloaded():
    """Último status de cada id no CSV, para retomar."""
    status = {}
    if CSV_PATH.exists():
        with open(CSV_PATH, newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                status[row["id"]] = row["status_download"]
    return status


def pdf_local_valido(filepath):
    if filepath.exists() and filepath.stat().st_size > 0:
        with open(filepath, "rb") as f:
            return f.read(4) == b"%PDF"
    return False


def get_title(session, pdf_id):
    """Extrai o titulo do parecer via pagina /view."""
    try:
        r = session.get(f"{BASE_URL}/{pdf_id}.pdf/view", timeout=15)
        if r.status_code == 200 and "text/html" in r.headers.get("content-type", ""):
            soup = BeautifulSoup(r.text, "html.parser")
            h1 = soup.find("h1")
            if h1:
                return h1.get_text(strip=True)
    except requests.RequestException:
        pass
    return ""


def download_pdf(session, pdf_id):
    """Tenta baixar o PDF. Retorna (filepath, True) se OK, (None, False) se nao existe, ou levanta excecao."""
    url = f"{BASE_URL}/{pdf_id}.pdf"
    resp = session.get(url, timeout=60, stream=True)

    if resp.status_code == 404:
        resp.close()
        return None

    resp.raise_for_status()
    ct = resp.headers.get("content-type", "")
    if "pdf" not in ct:
        resp.close()
        return None

    content = resp.content
    if not content[:5].startswith(b"%PDF"):
        return None

    filepath = PDF_DIR / f"{pdf_id}.pdf"
    tmp_path = filepath.with_suffix(".tmp")
    tmp_path.write_bytes(content)
    tmp_path.rename(filepath)
    return str(filepath)


def append_csv(row):
    write_header = not CSV_PATH.exists()
    with open(CSV_PATH, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        if write_header:
            writer.writeheader()
        writer.writerow(row)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--limite", type=int, help="testa só os N primeiros IDs (teste)"
    )
    args = parser.parse_args()

    setup()
    status_anterior = load_already_downloaded()
    session = requests.Session()
    session.headers.update({
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    })

    # Maior ID já baixado: se a busca parar antes dele, o site mudou ou caiu
    maior_conhecido = max(
        (int(i) for i, s in status_anterior.items() if s in ("sucesso", "ja_existia")),
        default=None,
    )
    ultimo_com_pdf = None
    total_new = 0
    total_skip = 0
    total_miss = 0
    total_erro = 0
    consecutive_miss = 0
    erros_seguidos = 0
    interrompido = False

    log.info("Raspagem NatJus DF -- IDs a partir de %d", ID_MIN)
    if status_anterior:
        log.info("  %d IDs ja registrados no CSV, retomando.", len(status_anterior))

    ids = itertools.count(ID_MIN)
    if args.limite:
        ids = itertools.islice(ids, args.limite)

    for pdf_id in ids:
        str_id = str(pdf_id)
        anterior = status_anterior.get(str_id)
        url_pdf = f"{BASE_URL}/{str_id}.pdf"

        # O CSV é versionado e os PDFs não: sem o arquivo no disco, baixa de novo
        if anterior in ("sucesso", "ja_existia") and pdf_local_valido(PDF_DIR / f"{str_id}.pdf"):
            total_skip += 1
            consecutive_miss = 0
            ultimo_com_pdf = pdf_id
            continue

        filepath = None
        status = "sem_pdf"
        for attempt in range(3):
            try:
                filepath = download_pdf(session, str_id)
                if filepath:
                    status = "sucesso"
                break
            except requests.RequestException as e:
                if attempt < 2:
                    time.sleep(2 ** (attempt + 1))
                else:
                    log.warning("  FALHA %s: %s", str_id, e)
                    status = "erro"

        if status == "sucesso":
            consecutive_miss = 0
            ultimo_com_pdf = pdf_id
            titulo = get_title(session, str_id)
            total_new += 1
            label = f"{titulo[:55]}" if titulo else "(sem titulo)"
            log.info("  [%d] %s -- %s", total_new + total_skip, str_id, label)
        else:
            titulo = ""
            if status == "erro":
                total_erro += 1
            else:
                total_miss += 1
                consecutive_miss += 1

        # O CSV só ganha linha quando o status muda; IDs nunca registrados que não
        # têm PDF (números não usados) ficam fora do CSV, como antes.
        if status != anterior and (anterior or status != "sem_pdf"):
            append_csv({
                "id": str_id,
                "titulo": titulo,
                "url_pdf": url_pdf,
                "caminho_local": filepath or "",
                "status_download": status,
            })
            status_anterior[str_id] = status

        # ID que já falhava antes não conta para o disjuntor
        if status != "erro":
            erros_seguidos = 0
        elif anterior != "erro":
            erros_seguidos += 1
        if erros_seguidos >= MAX_ERROS_SEGUIDOS:
            log.error(
                "%d erros seguidos; o site do TJDFT parece fora do ar. "
                "Interrompendo (rode de novo depois para retomar).", erros_seguidos,
            )
            interrompido = True
            break

        if consecutive_miss >= MAX_SEM_PDF_SEGUIDOS:
            log.info(
                "  %d IDs consecutivos sem PDF apos ID %d, encerrando.",
                MAX_SEM_PDF_SEGUIDOS, pdf_id,
            )
            break

        if status == "sucesso":
            time.sleep(DELAY)

    log.info(
        "%s %d novos, %d ja baixados, %d IDs sem PDF, %d erros.",
        "Interrompido!" if interrompido else "Concluido!",
        total_new, total_skip, total_miss, total_erro,
    )
    if interrompido:
        return 1
    if not args.limite and (
        ultimo_com_pdf is None
        or (maior_conhecido is not None and ultimo_com_pdf < maior_conhecido)
    ):
        log.error(
            "A busca terminou sem chegar ao maior ID ja baixado (%s); ultimo ID com PDF "
            "nesta rodada: %s. O endereco dos PDFs do TJDFT mudou ou o site caiu.",
            maior_conhecido, ultimo_com_pdf,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
