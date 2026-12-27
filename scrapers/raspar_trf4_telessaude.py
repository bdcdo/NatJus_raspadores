"""Raspador das notas técnicas do NatJus/Telessaúde-RS divulgadas pelo TRF4.

A lista fica em (página única de ~3 MB, ISO-8859-1):
https://www.trf4.jus.br/trf4/controlador.php?acao=pagina_visualizar&id_pagina=3574

Cada item da lista é um <p> com o link da nota no e-NatJus (CNJ) e os campos
"Data de conclusão", "Diagnóstico" e "Princípio Ativo"/"Descrição". Os links
têm dois formatos:
  - notaTecnica-dados.php?idNotaTecnica=<id> (página HTML da nota)
  - notaTecnica-dados.php?output=pdf&token=nt:<id>:<ts>:<hash> (PDF direto)

Para cada nota, abrimos a página HTML pública do e-NatJus pelo id, que traz o
link do PDF (com token assinado), o CID, o tipo de tecnologia e a conclusão
(favorável/não favorável). Se a página falhar, usamos o token da lista, quando
houver.

Uso: uv run python scrapers/raspar_trf4_telessaude.py [--limite N]
"""

import argparse
import csv
import logging
import re
import sys
import time
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

# --- Configuração ---

LISTA_URL = (
    "https://www.trf4.jus.br/trf4/controlador.php?acao=pagina_visualizar&id_pagina=3574"
)
ENATJUS_URL = "https://www.pje.jus.br/e-natjus/notaTecnica-dados.php"

OUTPUT_DIR = Path("output/trf4_telessaude")
PDF_DIR = OUTPUT_DIR / "pdfs"
CSV_PATH = OUTPUT_DIR / "metadados.csv"

DELAY = 0.5
MAX_RETRIES = 3
TIMEOUT = 30
TIMEOUT_LISTA = 120  # a página da lista tem ~3 MB
# Interrompe a coleta após tantos erros seguidos (e-NatJus fora do ar ou bloqueio)
MAX_ERROS_SEGUIDOS = 20
USER_AGENT = "NatJus-TRF4-TELESSAUDE-Scraper/1.0 (pesquisa academica)"

CSV_COLUMNS = [
    "id",
    "titulo",
    "data_conclusao",
    "ano",
    "doenca",
    "cid",
    "tecnologia",
    "tipo_tecnologia",
    "conclusao",
    "status_nota",
    "url_origem",
    "url_nota",
    "url_pdf",
    "caminho_local",
    "status_download",
]

# Rótulos usados na lista para a tecnologia, em ordem de preferência
ROTULOS_TECNOLOGIA = [
    "princípio ativo",
    "descrição",
    "pdescrição",
    "procedimento",
    "tecnologia",
    "tipo da tecnologia",
    "tipo de tecnologia",
]

RE_DATA = re.compile(r"\b(\d{2}/\d{2}/\d{4})\b")
RE_CID = re.compile(r"^\s*([A-Z]\d{2}(?:\.\d+)?)\s*-")

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger(__name__)


# --- Funções auxiliares ---


def fetch_with_retry(
    session: requests.Session, url: str, params=None, timeout: int = TIMEOUT
) -> requests.Response:
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            resp = session.get(url, params=params, timeout=timeout)
            resp.raise_for_status()
            return resp
        except requests.RequestException as e:
            log.warning(f"  Tentativa {attempt}/{MAX_RETRIES} falhou para {url}: {e}")
            if attempt < MAX_RETRIES:
                time.sleep(2**attempt)
    raise requests.RequestException(f"Falhou após {MAX_RETRIES} tentativas: {url}")


def limpa(texto: str) -> str:
    return re.sub(r"\s+", " ", texto.replace("\xa0", " ")).strip()


def extrai_id(href: str, texto_link: str) -> str:
    m = re.search(r"idNotaTecnica=(\d+)", href) or re.search(r"token=nt:(\d+):", href)
    if m:
        return m.group(1)
    m = re.search(r"(\d+)\s*$", texto_link)
    return m.group(1) if m else ""


def parse_paragrafo(p) -> dict:
    """Extrai data, diagnóstico e tecnologia do <p> de um item da lista."""
    for br in p.find_all("br"):
        br.replace_with("\n")
    linhas = [limpa(linha) for linha in p.get_text().split("\n")]
    linhas = [linha for linha in linhas[1:] if linha]  # a 1ª linha é o link

    campos = {}
    data = ""
    for linha in linhas:
        m = re.match(r"([^:]{2,40}?)\s*:\s*(.*)$", linha)
        if m:
            rotulo = m.group(1).strip().lower()
            campos.setdefault(rotulo, m.group(2).strip())
        if not data and (not m or "data" in m.group(1).lower()):
            m_data = RE_DATA.search(linha)
            if m_data:
                data = m_data.group(1)

    doenca = campos.get("diagnóstico") or campos.get("cid") or ""
    tecnologia = next((campos[r] for r in ROTULOS_TECNOLOGIA if campos.get(r)), "")
    return {"data_conclusao": data, "doenca": doenca, "tecnologia": tecnologia}


# --- Scraping ---


def parse_lista(session: requests.Session) -> list[dict]:
    """Baixa a página da lista e retorna um item por nota (sem repetir id)."""
    log.info(f"Buscando lista: {LISTA_URL}")
    resp = fetch_with_retry(session, LISTA_URL, timeout=TIMEOUT_LISTA)
    # O portal do TRF4 serve ISO-8859-1
    soup = BeautifulSoup(resp.content.decode("iso-8859-1"), "html.parser")
    conteudo = soup.find(id="divConteudo") or soup

    entries = []
    vistos = set()
    n_links = 0
    for a in conteudo.find_all("a", href=True):
        if "notaTecnica-dados" not in a["href"]:
            continue
        n_links += 1
        # Alguns hrefs trazem anotações internas depois de um TAB
        href = a["href"].split()[0]
        titulo = limpa(a.get_text())
        item_id = extrai_id(href, titulo)
        if not item_id or item_id in vistos:
            continue
        vistos.add(item_id)

        p = a.find_parent("p")
        campos = parse_paragrafo(p) if p else {}
        m_cid = RE_CID.match(campos.get("doenca", ""))

        entry = {c: "" for c in CSV_COLUMNS}
        entry.update(
            {
                "id": item_id,
                "titulo": titulo,
                "data_conclusao": campos.get("data_conclusao", ""),
                "doenca": campos.get("doenca", ""),
                "cid": m_cid.group(1) if m_cid else "",
                "tecnologia": campos.get("tecnologia", ""),
                "url_origem": LISTA_URL,
                "url_nota": href,
            }
        )
        entries.append(entry)

    log.info(f"  {n_links} links na página, {len(entries)} notas únicas")
    return entries


def get_dados_enatjus(session: requests.Session, item_id: str) -> dict | None:
    """Abre a página pública da nota no e-NatJus e extrai PDF e metadados.

    Retorna None se a página não puder ser obtida.
    """
    try:
        resp = fetch_with_retry(session, ENATJUS_URL, params={"idNotaTecnica": item_id})
    except requests.RequestException as e:
        log.warning(f"  Página do e-NatJus indisponível para {item_id}: {e}")
        return None
    soup = BeautifulSoup(resp.text, "html.parser")
    dados = {}

    a = soup.find("a", href=re.compile(r"output=pdf&token=nt:"))
    if a:
        dados["url_pdf"] = urljoin(resp.url, a["href"])

    opt = soup.select_one("#txtCid option")
    if opt:
        dados["cid_texto"] = limpa(opt.get_text())

    # Tabela-resumo: Nota | Tecnologia | Conclusão | Status
    tbody = soup.find("tbody")
    tds = [limpa(td.get_text()) for td in tbody.find_all("td")] if tbody else []
    if len(tds) >= 4:
        tipo, _, tec = tds[1].partition(" - ")
        dados["tipo_tecnologia"] = tipo
        dados["tecnologia"] = tec
        dados["conclusao"] = tds[2]
        dados["status_nota"] = tds[3]
    return dados


def completa_entry(entry: dict, dados: dict):
    """Preenche a entrada com os dados do e-NatJus sem apagar os da lista."""
    m = RE_CID.match(dados.get("cid_texto", ""))
    if m:
        entry["cid"] = m.group(1)
        if not entry["doenca"]:
            entry["doenca"] = dados["cid_texto"][m.end():].strip()
    entry["tipo_tecnologia"] = dados.get("tipo_tecnologia", "")
    entry["conclusao"] = dados.get("conclusao", "")
    entry["status_nota"] = dados.get("status_nota", "")
    if not entry["tecnologia"]:
        entry["tecnologia"] = dados.get("tecnologia", "")
    if not entry["data_conclusao"]:
        m = RE_DATA.search(entry["status_nota"])
        if m:
            entry["data_conclusao"] = m.group(1)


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
    if not entries:
        log.error("A listagem veio vazia: a página do TRF4 mudou ou está fora do ar.")
        return 1
    if args.limite:
        entries = entries[: args.limite]

    totals = {"sucesso": 0, "ja_existia": 0, "erro": 0, "sem_pdf": 0, "pulado": 0}
    total = len(entries)
    erros_seguidos = 0
    interrompido = False

    for i, entry in enumerate(entries, 1):
        anterior = status_anterior.get(entry["id"])
        filepath = PDF_DIR / f"nt_{entry['id']}.pdf"
        pdf_ok = pdf_local_valido(filepath)
        # O CSV é versionado e os PDFs não: sem o arquivo, baixa de novo
        if anterior in ("sucesso", "ja_existia") and pdf_ok:
            totals["pulado"] += 1
            log.info(f"  [{i}/{total}] {entry['id']} — já processado")
            continue

        dados = get_dados_enatjus(session, entry["id"])
        time.sleep(DELAY)
        if dados:
            completa_entry(entry, dados)
            entry["url_pdf"] = dados.get("url_pdf", "")
        if not entry["url_pdf"] and "token=nt:" in entry["url_nota"]:
            # Fallback: o próprio link da lista já é o PDF
            entry["url_pdf"] = entry["url_nota"]

        if pdf_ok:
            status = "ja_existia"
        elif entry["url_pdf"]:
            status = download_pdf(session, entry["url_pdf"], filepath)
        else:
            status = "sem_pdf"
        if status in ("sucesso", "ja_existia"):
            entry["caminho_local"] = filepath.as_posix()
        if dados is None:
            # Sem a página do e-NatJus faltam CID, conclusão etc.: fica como
            # erro para a retomada buscar de novo (o PDF, se veio, fica no disco)
            status = "erro"

        entry["ano"] = entry["data_conclusao"][-4:] if entry["data_conclusao"] else ""
        entry["status_download"] = status
        totals[status] += 1

        # Repetir erro/sem_pdf de execuções anteriores não acrescenta linha
        if status != anterior:
            append_csv(entry)
        status_anterior[entry["id"]] = status
        log.info(f"  [{i}/{total}] {entry['id']} — {status}")

        if status == "sucesso":
            time.sleep(DELAY)

        erros_seguidos = erros_seguidos + 1 if status == "erro" else 0
        if erros_seguidos >= MAX_ERROS_SEGUIDOS:
            log.error(
                f"{erros_seguidos} erros seguidos; o e-NatJus parece fora do ar. "
                "Interrompendo (rode de novo depois para retomar)."
            )
            interrompido = True
            break

    log.info("=" * 60)
    log.info("INCOMPLETO!" if interrompido else "CONCLUÍDO!")
    log.info(
        f"  Baixados: {totals['sucesso']} | Já existiam: {totals['ja_existia']} | "
        f"Pulados (CSV): {totals['pulado']} | Sem PDF: {totals['sem_pdf']} | "
        f"Erros: {totals['erro']}"
    )
    log.info(f"  PDFs em: {PDF_DIR.resolve()}")
    log.info(f"  CSV em: {CSV_PATH.resolve()}")
    return 1 if interrompido else 0


if __name__ == "__main__":
    sys.exit(main())
