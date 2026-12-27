"""Raspador de pareceres do NatJus SP (TJSP).

Usage:
    uv run python scrapers/raspar_sp.py [--limite N]
"""

import argparse
import base64
import csv
import json
import logging
import sys
import time
from pathlib import Path

import requests

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger(__name__)

SEARCH_URL = "https://www.tjsp.jus.br/RHF/NatJus/Apresentacao/Pesquisar"
ANEXO_URL = "https://www.tjsp.jus.br/RHF/NatJus/Administracao/Documento/ObterAnexo/"
OUTPUT_DIR = Path("output/sp_tjsp")
PDF_DIR = OUTPUT_DIR / "pdfs"
CSV_PATH = OUTPUT_DIR / "metadados.csv"
CSV_COLUMNS = [
    "id", "cid", "doenca", "tipo_acao", "tecnologia",
    "nome_arquivo", "url_pdf", "caminho_local", "status_download",
]
PAGE_SIZE = 500
DELAY = 0.5
DELAY_PDF = 1.0
# Interrompe a coleta após tantos erros seguidos (site fora do ar ou bloqueio)
MAX_ERROS_SEGUIDOS = 20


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


def fetch_page(session, start, length=PAGE_SIZE):
    """Busca uma página de resultados da API. Retorna (itens, total)."""
    for attempt in range(3):
        try:
            resp = session.post(SEARCH_URL, data={
                "draw": 1,
                "start": start,
                "length": length,
                "Cid": "",
                "Doenca": "",
                "TipoAcao": "",
                "Tecnologia": "",
                "AnexoString": "",
            }, timeout=60)
            resp.raise_for_status()
            data = resp.json()
            lista = data.get("ListaRetorno", "")
            if not lista or lista == "[]":
                return [], int(data.get("Total", 0))
            items = json.loads(lista)
            total = int(data.get("Total", 0))
            return items, total
        except (requests.RequestException, json.JSONDecodeError, ValueError) as e:
            if attempt < 2:
                log.warning("Erro na página start=%d, tentativa %d: %s", start, attempt + 1, e)
                time.sleep(2 ** attempt)
            else:
                log.error("FALHA ao buscar página start=%d: %s", start, e)
                raise


def parse_item(raw):
    """Transforma item da API em dict plano para o CSV."""
    cids = raw.get("Cids") or []
    cod_list = [c.get("Cod", "") for c in cids if c.get("Cod")]
    desc_list = [c.get("Descricao", "") for c in cids if c.get("Descricao")]

    tecnologia = (raw.get("Tecnologia") or "").replace("\n", " ").strip()

    return {
        "id": str(raw["Id"]),
        "cid": "; ".join(cod_list),
        "doenca": "; ".join(desc_list),
        "tipo_acao": raw.get("TipoAcao", ""),
        "tecnologia": tecnologia,
        "nome_arquivo": "",
        "url_pdf": ANEXO_URL + str(raw["Id"]),
        "caminho_local": "",
        "status_download": "",
    }


def download_pdf(session, doc_id):
    """Baixa um PDF via API (base64 em JSON). Retorna (caminho, nome_arquivo) ou (None, None)."""
    url = ANEXO_URL + str(doc_id)

    for attempt in range(3):
        try:
            resp = session.get(url, timeout=120)
            resp.raise_for_status()
            data = resp.json()

            lista = data.get("ListaRetorno", "")
            if not lista:
                log.warning("AVISO: %s sem ListaRetorno, pulando", doc_id)
                return None, None

            inner = json.loads(lista)

            anexo = inner.get("AnexoConteudo") or {}
            conteudo_b64 = anexo.get("Conteudo")
            if not conteudo_b64:
                log.warning("AVISO: %s sem conteúdo base64, pulando", doc_id)
                return None, None

            pdf_bytes = base64.b64decode(conteudo_b64)

            if not pdf_bytes[:5].startswith(b"%PDF"):
                log.warning("AVISO: %s não parece ser PDF, pulando", doc_id)
                return None, None

            nome_arquivo = inner.get("NomeArquivo", "")
            filepath = PDF_DIR / f"{doc_id}.pdf"
            # Grava em .tmp e renomeia: a retomada confia no PDF que está no disco
            tmp_path = filepath.with_suffix(".tmp")
            tmp_path.write_bytes(pdf_bytes)
            tmp_path.rename(filepath)

            return str(filepath), nome_arquivo

        except (requests.RequestException, json.JSONDecodeError, Exception) as e:
            if attempt < 2:
                log.warning("Erro no PDF %s, tentativa %d: %s", doc_id, attempt + 1, e)
                time.sleep(2 ** attempt)
            else:
                log.error("FALHA ao baixar PDF %s: %s", doc_id, e)
                return None, None

    return None, None


def append_csv(item):
    """Adiciona uma linha ao CSV de metadados."""
    write_header = not CSV_PATH.exists()
    with open(CSV_PATH, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
        if write_header:
            writer.writeheader()
        writer.writerow(item)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--limite", type=int, help="processa só os N primeiros itens (teste)"
    )
    args = parser.parse_args()

    setup()
    status_anterior = load_already_downloaded()
    session = requests.Session()
    session.headers.update({
        "User-Agent": "Mozilla/5.0 (research bot - levantamento NatJus)",
        "Referer": "https://www.tjsp.jus.br/RHF/natjus",
    })

    log.info("=== Raspador NatJus SP (TJSP) ===")

    # Fase 1: coletar todos os metadados
    log.info("Fase 1: Coletando metadados...")
    all_items = []
    start = 0
    total = None

    while True:
        items, reported_total = fetch_page(
            session, start, min(PAGE_SIZE, args.limite) if args.limite else PAGE_SIZE
        )
        if total is None:
            total = reported_total
            log.info("Total reportado pela API: %d registros", total)

        if not items:
            break

        all_items.extend(items)
        log.info("Coletados: %d/%d", len(all_items), total)

        start += PAGE_SIZE
        if start >= total or (args.limite and len(all_items) >= args.limite):
            break
        time.sleep(DELAY)

    log.info("Fase 1 concluída: %d itens coletados.", len(all_items))
    if not all_items:
        log.error("A API do TJSP não devolveu nenhum parecer (total informado: %d).", total)
        return 1

    # Descarta ids repetidos (a paginação pode deslocar itens entre páginas),
    # mantendo a primeira ocorrência
    unicos = {}
    for raw in all_items:
        unicos.setdefault(str(raw["Id"]), raw)
    if len(unicos) < len(all_items):
        log.warning("%d ids repetidos descartados", len(all_items) - len(unicos))
    itens = list(unicos.values())
    if args.limite:
        itens = itens[: args.limite]
    elif len(itens) != total:
        log.warning("A listagem trouxe %d itens distintos, a API informa %d.", len(itens), total)

    # Fase 2: baixar PDFs. O CSV é versionado e os PDFs não: um id marcado como
    # baixado, mas sem o PDF no disco, é baixado de novo.
    novos = [
        raw for raw in itens
        if not (
            status_anterior.get(str(raw["Id"])) in ("sucesso", "ja_existia")
            and pdf_local_valido(PDF_DIR / f"{raw['Id']}.pdf")
        )
    ]
    total_novos = len(novos)

    log.info("Fase 2: Baixando PDFs...")
    log.info("%d já baixados, pulando.", len(itens) - total_novos)
    log.info("%d para baixar.", total_novos)

    baixados = 0
    erros = 0
    erros_seguidos = 0
    interrompido = False

    for i, raw in enumerate(novos, 1):
        item = parse_item(raw)
        anterior = status_anterior.get(item["id"])
        filepath, nome_arquivo = download_pdf(session, item["id"])

        if filepath:
            item["caminho_local"] = filepath
            item["nome_arquivo"] = nome_arquivo or ""
            item["status_download"] = "sucesso"
            baixados += 1
            log.info("[%d/%d] %s - %s", i, total_novos, item["id"], item["tecnologia"][:60])
        else:
            item["status_download"] = "erro"
            erros += 1

        if item["status_download"] != anterior:
            append_csv(item)
        status_anterior[item["id"]] = item["status_download"]

        erros_seguidos = erros_seguidos + 1 if item["status_download"] == "erro" else 0
        if erros_seguidos >= MAX_ERROS_SEGUIDOS:
            log.error(
                "%d erros seguidos; o site do TJSP parece fora do ar. "
                "Interrompendo (rode de novo depois para retomar).", erros_seguidos,
            )
            interrompido = True
            break

        time.sleep(DELAY_PDF)

    log.info(
        "%s %d novos PDFs baixados, %d erros, %d itens na listagem.",
        "Interrompido!" if interrompido else "Concluído!", baixados, erros, len(itens),
    )
    return 1 if interrompido else 0


if __name__ == "__main__":
    sys.exit(main())
