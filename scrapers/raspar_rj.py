"""Raspador de pareceres do NatJus RJ (TRF2).

Baixa todos os pareceres técnicos de:
https://www10.trf2.jus.br/comite-estadual-de-saude-rj/nat-jus/pareceres/

Uso: uv run python scrapers/raspar_rj.py [--limite N]
"""

import argparse
import csv
import logging
import re
import sys
import time
from datetime import date
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

# --- Configuração ---

BASE_URL = "https://www10.trf2.jus.br"
HUB_URL = BASE_URL + "/comite-estadual-de-saude-rj/nat-jus/pareceres/"

OUTPUT_DIR = Path("output/rj_trf2")
PDF_DIR = OUTPUT_DIR / "pdfs"
CSV_PATH = OUTPUT_DIR / "metadados.csv"

DELAY = 0.5
MAX_RETRIES = 3
# Interrompe a coleta após tantos erros seguidos (site fora do ar ou bloqueio)
MAX_ERROS_SEGUIDOS = 20
TIMEOUT = 30
USER_AGENT = "NatJus-RJ-Scraper/1.0 (pesquisa academica)"

CSV_COLUMNS = [
    "numero_parecer",
    "ano",
    "descricao",
    "url_pdf",
    "arquivo_local",
    "status_download",
]

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger(__name__)


# --- Funções auxiliares ---


def normalize_url(href: str) -> str:
    """Normaliza URLs em 3 formatos: protocol-relative, relativo e absoluto."""
    href = href.strip()
    if href.startswith("//"):
        return "https:" + href
    if href.startswith("/"):
        return BASE_URL + href
    if href.startswith("http"):
        return href
    return urljoin(BASE_URL + "/", href)


def extract_description(tag) -> str:
    """Extrai a descrição do parecer a partir do <dd> que segue o <dt> pai.

    Estrutura HTML: <dt><a href="...">parecer-XXXX</a></dt><dd>descrição</dd>
    """
    # O <a> está dentro de um <dt>; a descrição está no <dd> seguinte
    dt = tag.parent
    if dt and dt.name == "dt":
        dd = dt.find_next_sibling("dd")
        if dd:
            return dd.get_text(strip=True)

    # Fallback: texto adjacente ao link
    text_parts = []
    for sibling in tag.next_siblings:
        if hasattr(sibling, "name") and sibling.name == "a":
            break
        t = sibling.string if hasattr(sibling, "string") else str(sibling)
        if t:
            text_parts.append(t.strip())

    desc = " ".join(text_parts).strip()
    desc = re.sub(r"^[\s\-\+–—:]+", "", desc).strip()
    return desc


def extract_parecer_number(filename: str) -> str:
    """Extrai o número do parecer do nome do arquivo."""
    # Padrão principal: parecer-XXXX-YYYY.pdf
    m = re.search(r"parecer-(\d+)-\d{4}", filename)
    if m:
        return m.group(1)
    # Padrão 2017 alternativo: pt_XXXX_...
    m = re.search(r"pt_(\d+)_", filename)
    if m:
        return m.group(1)
    return ""


# --- Scraping ---


def get_year_urls(session: requests.Session) -> list[tuple[int, str]]:
    """Busca a página hub e retorna lista de (ano, url) das páginas por ano."""
    log.info("Buscando página hub...")
    resp = fetch_with_retry(session, HUB_URL)

    soup = BeautifulSoup(resp.text, "html.parser")
    year_urls = []

    for a in soup.find_all("a", href=True):
        href = a["href"]
        m = re.search(r"pareceres-(\d{4})", href)
        if m:
            year = int(m.group(1))
            url = normalize_url(href)
            # Garantir trailing slash
            if not url.endswith("/"):
                url += "/"
            year_urls.append((year, url))

    # Deduplica e ordena por ano
    seen = set()
    unique = []
    for year, url in sorted(year_urls):
        if year not in seen:
            seen.add(year)
            unique.append((year, url))

    log.info(f"Encontrados {len(unique)} anos: {[y for y, _ in unique]}")
    return unique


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


def parse_year_page(
    session: requests.Session, year: int, url: str
) -> list[dict]:
    """Parseia uma página de ano e retorna lista de dicts com metadados."""
    log.info(f"Parseando página de {year}...")
    resp = fetch_with_retry(session, url)
    resp.encoding = resp.apparent_encoding

    soup = BeautifulSoup(resp.text, "html.parser")
    entries = []

    for a in soup.find_all("a", href=True):
        href = a["href"]
        if not href.lower().endswith(".pdf"):
            continue

        pdf_url = normalize_url(href)
        filename = pdf_url.rsplit("/", 1)[-1]
        numero = extract_parecer_number(filename)
        descricao = extract_description(a)

        entries.append(
            {
                "numero_parecer": numero,
                "ano": str(year),
                "descricao": descricao,
                "url_pdf": pdf_url,
                "arquivo_local": filename,
                "status_download": "",
            }
        )

    log.info(f"  {year}: {len(entries)} pareceres encontrados")
    return entries


# --- Download ---


def pdf_local_valido(filepath: Path) -> bool:
    if filepath.exists() and filepath.stat().st_size > 0:
        with open(filepath, "rb") as f:
            return f.read(4) == b"%PDF"
    return False


def url_candidatas(url: str) -> list[str]:
    """URLs a tentar para um mesmo documento: a registrada e a de grafia corrigida.

    A listagem do TRF2 grafa o ano com um zero à esquerda em parte dos href de
    2025, `parecer-0232-02025.pdf`, e dois nomes trazem espaços antes da extensão.
    O `parse_year_page` copia o href sem normalizar, então o 404 que volta é do
    nosso endereço e não do documento: um quinto dos 911 erros deste acervo é
    disso, e não de link morto. Ver a issue 0062 do repositório
    bdcdo/NatJus_raspadores.

    **A original vem primeiro de propósito.** Se o TRF2 um dia servir mesmo um
    arquivo com ano de cinco dígitos, o comportamento de hoje fica preservado, e
    a correção só entra como fallback do que já falhou.

    O nome de arquivo não é corrigido junto, e isso é decisão e não descuido: o
    `metadados.csv` é append-only e a dedupe chaveia por `arquivo_local`, então
    gravar o nome corrigido daria duas chaves ao mesmo parecer e inflaria o
    `listado` do acervo. Corrige-se o endereço, preserva-se a chave.
    """
    base, _, nome = url.rpartition("/")
    corrigido = re.sub(r"\s+\.pdf$", ".pdf", nome)
    corrigido = re.sub(r"-0(\d{4})\.pdf$", r"-\1.pdf", corrigido)
    if corrigido == nome:
        return [url]
    return [url, f"{base}/{corrigido}"]


def download_pdf(
    session: requests.Session, urls: list[str], filepath: Path
) -> tuple[str, str]:
    """Baixa um PDF com retries. Retorna (status, url_que_serviu).

    Status: sucesso/erro/ja_existia/link_quebrado. Recebe lista de candidatas,
    não uma URL: ver `url_candidatas`. Resposta 4xx passa à candidata seguinte;
    se todas dão 4xx, o status é `link_quebrado`, definitivo.
    """
    if pdf_local_valido(filepath):
        return "ja_existia", urls[0]

    tmp_path = filepath.with_suffix(".tmp")

    for url in urls:
        for attempt in range(1, MAX_RETRIES + 1):
            try:
                resp = session.get(url, timeout=TIMEOUT, stream=True)
                if 400 <= resp.status_code < 500:
                    log.warning(f"  HTTP {resp.status_code}, link quebrado na origem: {url}")
                    _ = resp.content  # lê o corpo para a conexão voltar ao pool
                    break
                resp.raise_for_status()

                with open(tmp_path, "wb") as f:
                    for chunk in resp.iter_content(chunk_size=8192):
                        f.write(chunk)

                with open(tmp_path, "rb") as f:
                    magic = f.read(4)

                if magic != b"%PDF":
                    tmp_path.unlink(missing_ok=True)
                    log.warning(f"  Arquivo inválido (não é PDF): {url}")
                    return "erro", url

                tmp_path.rename(filepath)
                return "sucesso", url

            except requests.RequestException as e:
                log.warning(f"  Tentativa {attempt}/{MAX_RETRIES} falhou: {e}")
                tmp_path.unlink(missing_ok=True)
                if attempt < MAX_RETRIES:
                    time.sleep(2**attempt)
        else:
            return "erro", urls[0]

    return "link_quebrado", urls[0]


# --- CSV ---


def load_already_downloaded() -> dict[str, str]:
    """Último status registrado de cada arquivo_local no CSV (para retomada)."""
    if not CSV_PATH.exists():
        return {}
    with open(CSV_PATH, "r", encoding="utf-8-sig") as f:
        return {row["arquivo_local"]: row["status_download"] for row in csv.DictReader(f)}


def init_csv():
    """Cria o CSV com cabeçalho se não existir."""
    if not CSV_PATH.exists():
        with open(CSV_PATH, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
            writer.writeheader()


def append_csv(entry: dict):
    """Adiciona uma linha ao CSV."""
    with open(CSV_PATH, "a", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
        writer.writerow(entry)


# --- Main ---


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--limite", type=int, help="processa só os N primeiros pareceres (teste)"
    )
    args = parser.parse_args()

    PDF_DIR.mkdir(parents=True, exist_ok=True)
    init_csv()

    status_anterior = load_already_downloaded()

    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT})

    year_urls = get_year_urls(session)
    time.sleep(DELAY)
    if not year_urls:
        log.error("A página hub não trouxe nenhum link de ano: o site mudou?")
        return 1

    # Um ano passado sem nenhum PDF é listagem quebrada (as páginas de 2020 em
    # diante chegaram a mostrar "Pasta ou arquivo inválido." no lugar da lista);
    # o ano corrente pode estar vazio de verdade, em janeiro.
    anos_vazios = []
    por_arquivo = {}
    repetidos = 0
    for year, url in year_urls:
        try:
            entries = parse_year_page(session, year, url)
        except requests.RequestException as e:
            log.error(f"  {year}: {e}")
            entries = []
        time.sleep(DELAY)
        if not entries and year >= date.today().year:
            log.warning(f"  {year}: página sem nenhum PDF ({url})")
        elif not entries:
            anos_vazios.append(year)
            log.error(f"  {year}: página sem nenhum PDF ({url})")
        # Descarta arquivos repetidos, mantendo a primeira ocorrência
        for entry in entries:
            if entry["arquivo_local"] in por_arquivo:
                repetidos += 1
            por_arquivo.setdefault(entry["arquivo_local"], entry)
        if args.limite and len(por_arquivo) >= args.limite:
            break
    if repetidos:
        log.warning(f"{repetidos} arquivos repetidos descartados")
    entries = list(por_arquivo.values())[: args.limite]

    totals = {"sucesso": 0, "ja_existia": 0, "erro": 0, "pulado": 0}
    n = len(entries)
    erros_seguidos = 0
    interrompido = False

    for i, entry in enumerate(entries, 1):
        filename = entry["arquivo_local"]
        filepath = PDF_DIR / filename
        anterior = status_anterior.get(filename)

        # O CSV é versionado e os PDFs não: sem o arquivo no disco, baixa de novo
        if anterior in ("sucesso", "ja_existia") and pdf_local_valido(filepath):
            totals["pulado"] += 1
            log.info(f"  [{i}/{n}] {filename} — já processado")
            continue

        status, entry["url_pdf"] = download_pdf(
            session, url_candidatas(entry["url_pdf"]), filepath
        )
        # Link quebrado (4xx) é erro definitivo da origem: fica como "erro" no
        # CSV, mas não conta para o disjuntor, que mede site fora do ar
        link_quebrado = status == "link_quebrado"
        if link_quebrado:
            status = "erro"
        entry["status_download"] = status
        totals[status] += 1
        if status != anterior:
            append_csv(entry)
        status_anterior[filename] = status
        log.info(f"  [{i}/{n}] {filename} — {status}")

        if status != "ja_existia":
            time.sleep(DELAY)

        if status != "erro":
            erros_seguidos = 0
        elif not link_quebrado:
            erros_seguidos += 1
        if erros_seguidos >= MAX_ERROS_SEGUIDOS:
            log.error(
                f"{erros_seguidos} erros seguidos; o site do TRF2 parece fora do ar. "
                "Interrompendo (rode de novo depois para retomar)."
            )
            interrompido = True
            break

    log.info("=" * 60)
    incompleto = interrompido or bool(anos_vazios)
    log.info("INCOMPLETO!" if incompleto else "CONCLUÍDO!")
    log.info(
        f"  Baixados: {totals['sucesso']} | "
        f"Já existiam: {totals['ja_existia']} | "
        f"Pulados (CSV): {totals['pulado']} | "
        f"Erros: {totals['erro']}"
    )
    log.info(f"  PDFs em: {PDF_DIR.resolve()}")
    log.info(f"  CSV em: {CSV_PATH.resolve()}")
    if anos_vazios:
        log.error(
            f"Anos sem nenhum PDF na listagem: {anos_vazios}. A página do ano falhou, "
            "está quebrada ou o site mudou; os pareceres desses anos não foram coletados."
        )
    return 1 if incompleto else 0


if __name__ == "__main__":
    sys.exit(main())
