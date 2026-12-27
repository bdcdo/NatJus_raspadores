"""Raspador das notas técnicas do NatJus/Câmara Técnica de Saúde da JFRN.

Página pública (SPA Angular, sem conteúdo no HTML):
https://www.jfrn.jus.br/jud-saude/nota-tecnica

A página consome uma API REST/JSON paginada (Spring), que este script usa direto:
https://servicos.jfrn.jus.br/siteApi/camarastecnicas/?pagina=0&qtd=100&...

Cada item traz id, CID, doença, tipo de tratamento, tratamento solicitado e o
texto integral da nota (campo `textoParecer`). O link de PDF que a página
monta é https://judsaude.jfrn.jus.br/judsaude/exibirNotaTecnica?idNotaTecnica=<id>;
em 12/2026 esse host redirecionava todo acesso para a home da JFRN (também no
navegador), então o script tenta o PDF e, de qualquer forma, guarda o texto
integral em `textos/jfrn_<id>.txt`.

Uso: uv run python scrapers/raspar_rn.py [--limite N]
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

PAGINA_URL = "https://www.jfrn.jus.br/jud-saude/nota-tecnica"
API_URL = "https://servicos.jfrn.jus.br/siteApi/camarastecnicas/"
PDF_URL = "https://judsaude.jfrn.jus.br/judsaude/exibirNotaTecnica?idNotaTecnica={id}"

# Token fixo e público embutido no bundle JS do site (é o JWT de exemplo do
# jwt.io); a página o envia em toda chamada à siteApi.
API_TOKEN = (
    "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
    "eyJzdWIiOiIxMjM0NTY3ODkwIiwibmFtZSI6IkpvaG4gRG9lIiwiaWF0IjoxNTE2MjM5MDIyfQ."
    "6_quVm8Fyc4yXO3qeOIgfia0-7RnoDtJj0n6N_L-LdE"
)

OUTPUT_DIR = Path("output/rn_jfrn")
PDF_DIR = OUTPUT_DIR / "pdfs"
TEXTO_DIR = OUTPUT_DIR / "textos"
CSV_PATH = OUTPUT_DIR / "metadados.csv"

PAGE_SIZE = 100
# Para de tentar PDFs na execução após tantos retornos seguidos que não são PDF
# (servidor de PDFs fora do ar ou redirecionando para a home)
MAX_NAO_PDF_SEGUIDOS = 3
DELAY = 0.5
MAX_RETRIES = 3
TIMEOUT = 30
USER_AGENT = "NatJus-RN-Scraper/1.0 (pesquisa academica)"

CSV_COLUMNS = [
    "id",
    "titulo",
    "numero_nota",
    "data_emissao",
    "ano",
    "cid",
    "doenca",
    "tipo_tecnologia",
    "tecnologia",
    "url_origem",
    "url_api",
    "url_pdf",
    "caminho_local",
    "caminho_texto",
    "status_download",
]

MESES = {
    "janeiro": 1, "fevereiro": 2, "março": 3, "marco": 3, "abril": 4,
    "maio": 5, "junho": 6, "julho": 7, "agosto": 8, "setembro": 9,
    "outubro": 10, "novembro": 11, "dezembro": 12,
}

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger(__name__)


# --- Funções auxiliares ---


def limpar(texto: str | None) -> str:
    return re.sub(r"\s+", " ", texto or "").strip()


def extrair_data(texto: str) -> str:
    """Data de emissão (AAAA-MM-DD) a partir do texto integral da nota.

    Notas do formulário novo trazem "Data de conclusão: dd/mm/aaaa"; as antigas
    terminam com o local e a data ("Natal, 5 de março de 2017", "Natal(RN),
    11 de junho de 2015", "Natal, 07/03/2018") ou só com a assinatura
    eletrônica ("Data e hora da assinatura: dd/mm/aaaa"). Sem nenhum, fica vazio.
    """
    t = limpar(texto)

    def data_rotulada(rotulo: str) -> str:
        """Data dd/mm/aaaa logo após "<rótulo>:", em AAAA-MM-DD."""
        m = re.search(rotulo + r":\s*(\d{2})/(\d{2})/(\d{4})", t)
        return f"{m.group(3)}-{m.group(2)}-{m.group(1)}" if m else ""

    data = data_rotulada(r"Data de conclus[ãa]o")
    if data:
        return data
    datas = re.findall(
        r"Natal\s*(?:[/(-]?\s*RN\s*\)?)?\s*,?\s*(\d{1,2})\s*º?\s*"
        r"(?:de\s+([a-zç]+)\s+de\s+|/\s*(\d{1,2})\s*/\s*)(\d{4})",
        t,
        re.IGNORECASE,
    )
    if datas:
        dia, mes_extenso, mes_num, ano = datas[-1]
        num_mes = MESES.get(mes_extenso.lower()) if mes_extenso else int(mes_num)
        if num_mes and 1 <= num_mes <= 12:
            return f"{ano}-{num_mes:02d}-{int(dia):02d}"
    return data_rotulada("Data e hora da assinatura")


def extrair_numero_nota(texto: str) -> str:
    """Número da nota no formulário novo ("Nota Técnica 168" no cabeçalho)."""
    m = re.search(r"Nota T[ée]cnica\s+(\d+)", (texto or "")[:300])
    return m.group(1) if m else ""


# --- Coleta ---


def get_json_with_retry(
    session: requests.Session, url: str, params: dict, headers: dict
) -> dict:
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            resp = session.get(url, params=params, headers=headers, timeout=TIMEOUT)
            resp.raise_for_status()
            return resp.json()
        except (requests.RequestException, ValueError) as e:
            log.warning(f"  Tentativa {attempt}/{MAX_RETRIES} falhou para {url}: {e}")
            if attempt < MAX_RETRIES:
                time.sleep(2**attempt)
    raise requests.RequestException(f"Falhou após {MAX_RETRIES} tentativas: {url}")


def listar_notas(session: requests.Session, limite: int | None = None) -> list[dict]:
    """Percorre a API paginada e devolve os itens (com texto), ordenados por id.

    Com `limite`, para de paginar assim que juntar itens suficientes e devolve
    só os `limite` primeiros.
    """
    headers = {"Authorization": f"Bearer {API_TOKEN}"}
    itens: dict[int, dict] = {}
    pagina = 0
    total = None
    while True:
        params = {
            "pagina": pagina,
            "qtd": PAGE_SIZE,
            "texto": "",
            "tratamento": "",
            "doenca": "",
            "cid": "",
        }
        dados = get_json_with_retry(session, API_URL, params, headers)
        total = dados.get("totalElements")
        for item in dados.get("content") or []:
            itens[item["id"]] = item
        log.info(
            f"Página {pagina + 1}/{dados.get('totalPages')}: "
            f"{len(dados.get('content') or [])} itens (acumulado {len(itens)}/{total})"
        )
        if dados.get("last", True) or (limite and len(itens) >= limite):
            break
        pagina += 1
        time.sleep(DELAY)

    # A API não ordena os resultados; se a ordem mudar entre páginas, pode
    # faltar ou repetir item. Avisa para rodar de novo (a retomada cuida do resto).
    if not limite and total is not None and len(itens) != total:
        log.warning(f"API informou {total} itens, mas vieram {len(itens)} ids distintos")
    ordenados = [itens[k] for k in sorted(itens)]
    return ordenados[:limite] if limite else ordenados


def montar_entrada(item: dict, texto: str) -> dict:
    item_id = str(item["id"])
    doenca = item.get("doenca") or {}
    tipo = (item.get("tipoTratamento") or {}).get("descricao") or ""
    data = extrair_data(texto)
    cid = limpar(doenca.get("cid"))
    nome_doenca = limpar(doenca.get("nome"))
    return {
        "id": item_id,
        "titulo": f"Nota técnica JFRN {item_id} - {tipo} - {cid} {nome_doenca}".strip(),
        "numero_nota": extrair_numero_nota(texto),
        "data_emissao": data,
        "ano": data[:4],
        "cid": cid,
        "doenca": nome_doenca,
        "tipo_tecnologia": tipo,
        "tecnologia": limpar(item.get("tratamento")),
        "url_origem": PAGINA_URL,
        "url_api": f"{API_URL}{item_id}",
        "url_pdf": PDF_URL.format(id=item_id),
        "caminho_local": "",
        "caminho_texto": "",
        "status_download": "",
    }


# --- Download / gravação ---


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
                log.warning(f"  Não veio PDF (final em {resp.url}): {url}")
                return "erro"

            tmp_path.rename(filepath)
            return "sucesso"

        except requests.RequestException as e:
            log.warning(f"  Tentativa {attempt}/{MAX_RETRIES} falhou: {e}")
            tmp_path.unlink(missing_ok=True)
            if attempt < MAX_RETRIES:
                time.sleep(2**attempt)

    return "erro"


def salvar_texto(texto: str, filepath: Path) -> bool:
    """Grava o texto integral da nota (escrita atômica). Retorna se há arquivo."""
    if not texto.strip():
        return False
    if filepath.exists() and filepath.stat().st_size > 0:
        return True
    tmp_path = filepath.with_suffix(".tmp")
    tmp_path.write_text(texto, encoding="utf-8")
    tmp_path.rename(filepath)
    return True


# --- CSV ---


def setup():
    PDF_DIR.mkdir(parents=True, exist_ok=True)
    TEXTO_DIR.mkdir(parents=True, exist_ok=True)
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
    parser.add_argument("--limite", type=int, default=None, help="processa só os N primeiros itens")
    args = parser.parse_args()

    setup()
    status_anterior = load_already_downloaded()
    log.info(f"Já registrados no CSV: {len(status_anterior)}")

    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT})

    itens = listar_notas(session, args.limite)
    log.info(f"Total na listagem: {len(itens)}")
    if not itens:
        log.error("A listagem veio vazia: a API da JFRN mudou ou está fora do ar.")
        return 1

    totals = {"sucesso": 0, "ja_existia": 0, "erro": 0, "pulado": 0}
    nao_pdf_seguidos = 0

    for i, item in enumerate(itens, 1):
        item_id = str(item["id"])
        anterior = status_anterior.get(item_id)
        filepath = PDF_DIR / f"jfrn_{item_id}.pdf"
        # O CSV é versionado e os PDFs não: sem o arquivo, baixa de novo
        if anterior in ("sucesso", "ja_existia") and pdf_local_valido(filepath):
            totals["pulado"] += 1
            log.info(f"  [{i}/{len(itens)}] {item_id} — já processado")
            continue

        texto = item.get("textoParecer") or ""
        entry = montar_entrada(item, texto)
        texto_path = TEXTO_DIR / f"jfrn_{item_id}.txt"
        if salvar_texto(texto, texto_path):
            entry["caminho_texto"] = texto_path.as_posix()

        if nao_pdf_seguidos < MAX_NAO_PDF_SEGUIDOS:
            status = download_pdf(session, entry["url_pdf"], filepath)
            if status != "ja_existia":
                time.sleep(DELAY)
            nao_pdf_seguidos = nao_pdf_seguidos + 1 if status == "erro" else 0
            if nao_pdf_seguidos == MAX_NAO_PDF_SEGUIDOS:
                log.warning(
                    f"{MAX_NAO_PDF_SEGUIDOS} tentativas seguidas sem PDF: os demais itens "
                    "ficam com status 'erro' e só o texto integral (textos/) é salvo; "
                    "quando o servidor voltar, rodar de novo baixa os PDFs"
                )
        else:
            status = "erro"

        entry["status_download"] = status
        if status in ("sucesso", "ja_existia"):
            entry["caminho_local"] = filepath.as_posix()
        totals[status] += 1
        # Repetir o erro de execuções anteriores não acrescenta linha
        if status != anterior:
            append_csv(entry)
        status_anterior[item_id] = status
        log.info(f"  [{i}/{len(itens)}] {item_id} — {status}")

    log.info("=" * 60)
    log.info("CONCLUÍDO!")
    log.info(
        f"  Baixados: {totals['sucesso']} | Já existiam: {totals['ja_existia']} | "
        f"Pulados (CSV): {totals['pulado']} | Erros: {totals['erro']}"
    )
    log.info(f"  PDFs em: {PDF_DIR.resolve()}")
    log.info(f"  Textos em: {TEXTO_DIR.resolve()}")
    log.info(f"  CSV em: {CSV_PATH.resolve()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
