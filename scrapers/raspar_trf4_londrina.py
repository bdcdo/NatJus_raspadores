"""Raspador das notas técnicas do NatJus Federal/PR - Londrina (TRF4).

Baixa todas as notas técnicas listadas em:
https://www.trf4.jus.br/trf4/controlador.php?acao=pagina_visualizar&id_pagina=2736

A página é uma lista estática de links (blocos "wp-block-file") para PDFs
hospedados em https://www.trf4.jus.br/trf4/upload/jfpr/...

Uso: uv run python scrapers/raspar_trf4_londrina.py [--limite N]
"""

import argparse
import csv
import logging
import re
import sys
import time
import unicodedata
from itertools import product
from pathlib import Path
from urllib.parse import quote, unquote, urljoin, urlsplit, urlunsplit

import requests
from bs4 import BeautifulSoup

# --- Configuração ---

BASE_URL = "https://www.trf4.jus.br/trf4/"
LISTA_URL = BASE_URL + "controlador.php?acao=pagina_visualizar&id_pagina=2736"

OUTPUT_DIR = Path("output/trf4_londrina")
PDF_DIR = OUTPUT_DIR / "pdfs"
CSV_PATH = OUTPUT_DIR / "metadados.csv"

DELAY = 0.5
MAX_RETRIES = 3
MAX_ERROS_SEGUIDOS = 20
TIMEOUT = 30
USER_AGENT = "NatJus-TRF4-LONDRINA-Scraper/1.0 (pesquisa academica)"

CSV_COLUMNS = [
    "id",
    "numero_nota",
    "titulo",
    "tecnologia",
    "ano_mes_upload",
    "url_origem",
    "url_pdf",
    "caminho_local",
    "status_download",
]

# Alguns nomes de arquivo foram gravados com acentos decompostos (letra +
# diacrítico combinante, NFD). Como esses diacríticos não existem em
# ISO-8859-1, a página os troca por "?". Para recuperar a URL real, testamos
# os diacríticos mais comuns no português no lugar de cada "?" (que na URL
# montada por build_pdf_url aparece como "%3F").
DIACRITICOS = ["\u0301", "\u0302", "\u0303", "\u0300", "\u0327"]
MAX_INTERROGACOES = 3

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

    O servidor espera o caminho percent-encoded em UTF-8, não em ISO-8859-1.
    O href nunca tem query string: um "?" nele é caractere perdido no nome.
    """
    href = href.strip().replace("?", "%3F")
    parts = urlsplit(urljoin(BASE_URL, href))
    path = quote(parts.path, safe="/%")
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


def tecnologia_de(titulo: str) -> str:
    return re.sub(r"[_\s]+", " ", titulo).strip()


def baixar_se_pdf(session: requests.Session, url: str, filepath: Path) -> bool:
    """Uma tentativa de GET; grava o arquivo só se a resposta começar com %PDF."""
    tmp_path = filepath.with_suffix(".tmp")
    try:
        with session.get(url, timeout=TIMEOUT, stream=True) as resp:
            if resp.status_code != 200:
                return False
            chunks = resp.iter_content(chunk_size=8192)
            primeiro = next(chunks, b"")
            if not primeiro.startswith(b"%PDF"):
                return False
            with open(tmp_path, "wb") as f:
                f.write(primeiro)
                for chunk in chunks:
                    f.write(chunk)
    except requests.RequestException:
        tmp_path.unlink(missing_ok=True)
        return False
    tmp_path.rename(filepath)
    return True


def resolve_interrogacoes(
    session: requests.Session, url_pdf: str, titulo: str, filepath: Path
) -> tuple[str, str] | None:
    """Acha a URL real de um PDF com "?" no lugar de diacríticos combinantes.

    Testa as combinações com GET e já grava em `filepath` o PDF da que der
    certo. Retorna (url_pdf, titulo_corrigido) ou None se nenhuma existir.
    """
    n = url_pdf.count("%3F")
    if n > MAX_INTERROGACOES:
        return None
    for combo in product(DIACRITICOS, repeat=n):
        candidato = url_pdf
        for d in combo:
            candidato = candidato.replace("%3F", quote(d), 1)
        achou = baixar_se_pdf(session, candidato, filepath)
        time.sleep(DELAY)
        if achou:
            if titulo.count("?") == n:
                for d in combo:
                    titulo = titulo.replace("?", d, 1)
            return candidato, unicodedata.normalize("NFC", titulo)
    return None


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
    for el in conteudo.find_all("div", class_="wp-block-file"):
        a = el.find("a", href=True)
        if not a or not a["href"].lower().endswith(".pdf"):
            continue

        href = a["href"].strip()
        stem = href.rsplit("/", 1)[-1][: -len(".pdf")]

        titulo = a.get_text(strip=True) or stem
        url_pdf = build_pdf_url(href)
        m_nt = re.match(r"NT\s*0*(\d+)", stem, re.IGNORECASE)
        m_data = re.search(r"upload/[^/]+/(\d{4})/(\d{2})/", href)

        entries.append(
            {
                "id": id_do_upload(url_pdf),
                "numero_nota": m_nt.group(1) if m_nt else "",
                "titulo": titulo,
                "tecnologia": tecnologia_de(titulo),
                "ano_mes_upload": f"{m_data.group(1)}-{m_data.group(2)}" if m_data else "",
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
        pdf_ok = pdf_local_valido(filepath)
        # O CSV é versionado e os PDFs não: sem o arquivo, baixa de novo
        if anterior in ("sucesso", "ja_existia") and pdf_ok:
            totals["pulado"] += 1
            log.info(f"  [{i}/{total}] {entry['id']} — já processado")
            continue

        if pdf_ok:
            status = "ja_existia"
        elif "%3F" in entry["url_pdf"]:
            resolvido = resolve_interrogacoes(
                session, entry["url_pdf"], entry["titulo"], filepath
            )
            if resolvido:
                entry["url_pdf"], entry["titulo"] = resolvido
                entry["tecnologia"] = tecnologia_de(entry["titulo"])
                status = "sucesso"
            else:
                log.warning(f"  Não foi possível recuperar a URL de {entry['url_pdf']}")
                status = "erro"
        else:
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
