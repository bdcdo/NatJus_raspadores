"""Raspador das notas técnicas do NatJus da Justiça Federal da 3ª Região (TRF3, SP/MS).

As notas ficam num painel Power BI público ("Publish to web"):
https://app.powerbi.com/view?r=eyJrIjoiMTVkM2Y2NTctYjZkOS00NzExLWJhYmUtM2EzMmRiMTRhMTgwIiwidCI6IjExMjBlOWFjLTRmMGUtNDkxOS1hZDY4LTU4ZTU5YzIwNDZjZiJ9

Em vez de rolar as tabelas do painel, o raspador consulta a mesma API pública
que o painel usa (`/public/reports/querydata`), autenticada só pelo
`X-PowerBI-ResourceKey` (o `k` do parâmetro `r` da URL, decodificado em base64).
O modelo tem três tabelas de interesse, ligadas pela coluna de ID do processo:

- `Tabela_URLs`: ID, nº do processo, data e URL do PDF da nota técnica;
- `Tabela_URLs_Notas_Complementares`: idem para as notas complementares;
- `Tabela_Geral`: metadados por processo (medicamento, patologia, CID,
  resposta técnica, vara, situação etc.), com `PROCESSO` = ID.

Os PDFs ficam em www.trf3.jus.br/documentos/natjus/.

Uso: uv run python scrapers/raspar_trf3.py [--limite N]
"""

import argparse
import base64
import csv
import hashlib
import json
import logging
import re
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import requests

# --- Configuração ---

PAINEL_URL = (
    "https://app.powerbi.com/view?r=eyJrIjoiMTVkM2Y2NTctYjZkOS00NzExLWJhYmUt"
    "M2EzMmRiMTRhMTgwIiwidCI6IjExMjBlOWFjLTRmMGUtNDkxOS1hZDY4LTU4ZTU5YzIwNDZjZiJ9"
)
# Cluster do Power BI que hospeda o relatório (visto nas requisições do painel).
# Se o relatório migrar de cluster, atualizar aqui.
CLUSTER_URL = "https://wabi-brazil-south-d-primary-api.analysis.windows.net"

OUTPUT_DIR = Path("output/trf3")
PDF_DIR = OUTPUT_DIR / "pdfs"
CSV_PATH = OUTPUT_DIR / "metadados.csv"

DELAY = 0.5
MAX_RETRIES = 3
TIMEOUT = 30
PAGE_SIZE = 500
# Interrompe a coleta após tantos erros seguidos (site fora do ar ou bloqueio)
MAX_ERROS_SEGUIDOS = 20
USER_AGENT = "NatJus-TRF3-Scraper/1.0 (pesquisa academica)"

# Colunas de Tabela_Geral -> nome no CSV. "Dose - Frasco - Forma " na prática
# guarda quem elaborou a nota (NatJus TJSP, E-Natjus, AC Camargo...).
COLUNAS_GERAL = {
    "MEDICAMENTO": "tecnologia",
    "NOME COMERCIAL": "nome_comercial",
    "PATOLOGIA": "doenca",
    "CID": "cid",
    "Correspondente  ao CID": "descricao_cid",
    "RESPOSTA TÉCNICA": "resposta_tecnica",
    "CUSTO MEDICAÇÃO": "custo_medicacao",
    "PERIODICIDADE": "periodicidade",
    "Dose - Frasco - Forma ": "elaborador",
    "ANVISA": "anvisa",
    "SUS": "sus",
    "SITUAÇÃO": "situacao_processo",
    "TUTELA": "tutela",
    "SENTENÇA": "sentenca",
    "RECURSO 2º GRAU": "recurso_2grau",
    "DATA Solicitação Vara": "data_solicitacao_vara",
    "Data Envio Complementação": "data_envio_complementacao",
    "Data NT TJ": "data_nt_tj",
    "Vara": "vara",
    "Nº do Prcesso": "numero_processo_geral",
    "Processo SEI": "processo_sei",
    "Notas Complemetares": "obs_notas_complementares",
}
COLUNAS_DATA_GERAL = {
    "data_solicitacao_vara",
    "data_envio_complementacao",
    "data_nt_tj",
}

CSV_COLUMNS = [
    "id",
    "tipo_documento",
    "titulo",
    "url_pdf",
    "caminho_local",
    "status_download",
    "id_painel",
    "numero_processo",
    "data_emissao",
    "ano",
    "numero_parecer",
    "tecnologia",
    "nome_comercial",
    "doenca",
    "cid",
    "descricao_cid",
    "resposta_tecnica",
    "custo_medicacao",
    "periodicidade",
    "elaborador",
    "anvisa",
    "sus",
    "situacao_processo",
    "tutela",
    "sentenca",
    "recurso_2grau",
    "data_solicitacao_vara",
    "data_envio_complementacao",
    "data_nt_tj",
    "vara",
    "processo_sei",
    "obs_notas_complementares",
    "url_origem",
]

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger(__name__)


# --- Power BI ---


def resource_key() -> str:
    """Extrai a chave pública (`k`) do parâmetro `r` da URL do painel."""
    r = PAINEL_URL.split("r=", 1)[1]
    r += "=" * (-len(r) % 4)
    return json.loads(base64.b64decode(r))["k"]


def request_with_retry(session, method, url, **kwargs) -> requests.Response:
    """Requisição com retry e backoff exponencial."""
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            resp = session.request(method, url, timeout=TIMEOUT, **kwargs)
            resp.raise_for_status()
            return resp
        except requests.RequestException as e:
            log.warning(f"  Tentativa {attempt}/{MAX_RETRIES} falhou para {url}: {e}")
            if attempt < MAX_RETRIES:
                time.sleep(2**attempt)
    raise requests.RequestException(f"Falhou após {MAX_RETRIES} tentativas: {url}")


def get_model_info(session: requests.Session) -> dict:
    """Descobre modelId, datasetId e reportId do relatório publicado."""
    url = (
        f"{CLUSTER_URL}/public/reports/{resource_key()}/modelsAndExploration"
        "?preferReadOnlySession=true"
    )
    headers = {"X-PowerBI-ResourceKey": resource_key()}
    data = request_with_retry(session, "GET", url, headers=headers).json()
    model = data["models"][0]
    info = {
        "model_id": model["id"],
        "dataset_id": model["dbName"],
        "report_id": data["exploration"]["report"]["objectId"],
    }
    log.info(
        f"Modelo Power BI {info['model_id']} "
        f"(última atualização: {model.get('LastRefreshTime', '?')})"
    )
    return info


def _col(prop: str) -> dict:
    return {"Column": {"Expression": {"SourceRef": {"Source": "t"}}, "Property": prop}}


def build_query(info: dict, entity: str, props: list[str], order_by: str,
                restart_tokens=None) -> dict:
    """Monta a consulta semântica (mesmo formato que o painel envia)."""
    query = {
        "Version": 2,
        "From": [{"Name": "t", "Entity": entity, "Type": 0}],
        "Select": [{**_col(p), "Name": f"{entity}.{p}"} for p in props],
        "OrderBy": [{"Direction": 1, "Expression": _col(order_by)}],
    }
    window = {"Count": PAGE_SIZE}
    if restart_tokens:
        window["RestartTokens"] = restart_tokens
    command = {
        "SemanticQueryDataShapeCommand": {
            "Query": query,
            "Binding": {
                "Primary": {"Groupings": [{"Projections": list(range(len(props)))}]},
                "DataReduction": {"DataVolume": 3, "Primary": {"Window": window}},
                "Version": 1,
            },
            "ExecutionMetricsKind": 1,
        }
    }
    return {
        "version": "1.0.0",
        "queries": [{
            "Query": {"Commands": [command]},
            "QueryId": "",
            "ApplicationContext": {
                "DatasetId": info["dataset_id"],
                "Sources": [{"ReportId": info["report_id"]}],
            },
        }],
        "cancelQueries": [],
        "modelId": info["model_id"],
    }


def decode_dsr(data: dict) -> tuple[list[list], list | None, bool]:
    """Decodifica a resposta comprimida (DSR) do Power BI.

    Cada linha traz em "C" só os valores que mudaram; "R" é uma máscara de bits
    das colunas repetidas da linha anterior e "Ø" das colunas nulas. Colunas de
    texto com "DN" vêm como índice num dicionário de valores (ValueDicts).
    Retorna (linhas, restart_tokens, completo).
    """
    result = data["results"][0]["result"]["data"]
    dsr = result.get("dsr")
    if not dsr or "DS" not in dsr:
        raise ValueError(f"Resposta inesperada do Power BI: {json.dumps(result)[:500]}")
    ds = dsr["DS"][0]
    if "odata.error" in ds:
        raise ValueError(f"Erro do Power BI: {json.dumps(ds['odata.error'])[:500]}")
    value_dicts = ds.get("ValueDicts", {})
    rows = ds["PH"][0].get("DM0", [])

    schema, prev, out = None, None, []
    for row in rows:
        if "S" in row:
            schema = row["S"]
        repeated, nulls = row.get("R", 0), row.get("Ø", 0)
        compressed = iter(row.get("C", []))
        values = []
        for i, col in enumerate(schema):
            if repeated >> i & 1:
                values.append(prev[i])
                continue
            if nulls >> i & 1:
                values.append(None)
                continue
            v = next(compressed) if "C" in row else row.get(col["N"])
            if "DN" in col and isinstance(v, int):
                v = value_dicts[col["DN"]][v]
            values.append(v)
        prev = values
        out.append(values)
    return out, ds.get("RT"), bool(ds.get("IC"))


def fetch_table(session, info, entity: str, props: list[str], key: str) -> list[dict]:
    """Baixa todas as linhas de uma tabela, paginando com RestartTokens."""
    api = f"{CLUSTER_URL}/public/reports/querydata?synchronous=true"
    headers = {"X-PowerBI-ResourceKey": resource_key()}
    rows_by_key: dict = {}
    restart = None
    while True:
        body = build_query(info, entity, props, key, restart)
        resp = request_with_retry(session, "POST", api, json=body, headers=headers)
        rows, restart, complete = decode_dsr(resp.json())
        # A página seguinte repete a última linha da anterior; o dict deduplica
        for values in rows:
            rows_by_key[tuple(values)] = dict(zip(props, values))
        time.sleep(DELAY)
        if complete or not restart or len(rows) < PAGE_SIZE:
            break
    log.info(f"  {entity}: {len(rows_by_key)} linhas")
    return list(rows_by_key.values())


# --- Montagem dos itens ---


def ms_to_date(value) -> str:
    """Converte data do Power BI (ms desde a época, UTC) para AAAA-MM-DD."""
    if value in (None, ""):
        return ""
    # Datas fora do intervalo suportado (erros de digitação como "0202-07-31")
    # vêm como texto ISO; mantém o texto
    if isinstance(value, str):
        return value[:10]
    return datetime.fromtimestamp(int(value) / 1000, tz=timezone.utc).strftime("%Y-%m-%d")


def clean(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float):
        return f"{value:.2f}"
    text = str(value).strip()
    # Custos vêm como texto com ruído de ponto flutuante ("77929.149999999994")
    if re.fullmatch(r"-?\d+\.\d{3,}", text):
        return f"{float(text):.2f}"
    return text


def extract_numero(url: str) -> str:
    """Número/ano da nota a partir do nome do arquivo (ex.: NT_3480_2025_... -> 3480/2025).

    O modelo do painel não traz o número oficial, só o arquivo o tem.
    """
    nome = url.rsplit("/", 1)[-1]
    m = re.match(
        r"(?:NT|RT)(?:_COMPL)?[_\s-]*(\d{1,6})(?:[_-]A)?(?:[_-](\d{4}))?(?=[_-])", nome, re.I
    )
    if not m:
        return ""
    if m.group(2):
        return f"{int(m.group(1))}/{m.group(2)}"
    # Notas recentes do e-NatJus: só o número do sistema (5-6 dígitos), sem ano
    return m.group(1) if len(m.group(1)) >= 5 else ""


def safe_name(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", text).strip("_")


def build_items(session: requests.Session) -> list[dict]:
    info = get_model_info(session)
    time.sleep(DELAY)

    log.info("Consultando tabelas do painel...")
    geral = fetch_table(
        session, info, "Tabela_Geral", ["PROCESSO", *COLUNAS_GERAL], "PROCESSO"
    )
    notas = fetch_table(
        session, info, "Tabela_URLs",
        ["ID", "Processo", "Data_Nota_Tecnica", "URLs"], "ID",
    )
    complementares = fetch_table(
        session, info, "Tabela_URLs_Notas_Complementares",
        ["ID", "Processo", "Data_Nota_Complementar", "URL_Nota_Complementar"], "ID",
    )

    geral_por_id = {g["PROCESSO"]: g for g in geral}
    geral_por_processo = {}
    for g in geral:
        geral_por_processo.setdefault(clean(g["Nº do Prcesso"]), g)

    def metadados(id_painel, processo) -> dict:
        g = geral_por_id.get(id_painel)
        # Algumas complementares têm ID que não existe na Tabela_Geral; cai no nº do processo
        if g is None or clean(g["Nº do Prcesso"]) != processo:
            g = geral_por_processo.get(processo, g)
        if g is None:
            return {}
        meta = {}
        for orig, dest in COLUNAS_GERAL.items():
            v = g.get(orig)
            meta[dest] = ms_to_date(v) if dest in COLUNAS_DATA_GERAL else clean(v)
        meta.pop("numero_processo_geral")
        return meta

    items = []
    fontes = [
        ("nota_tecnica", "nt", notas, "Data_Nota_Tecnica", "URLs"),
        ("nota_complementar", "nc", complementares,
         "Data_Nota_Complementar", "URL_Nota_Complementar"),
    ]
    for tipo, prefixo, linhas, col_data, col_url in fontes:
        por_id = Counter(linha["ID"] for linha in linhas)
        for linha in sorted(linhas, key=lambda r: (r["ID"], clean(r[col_url]))):
            id_painel = linha["ID"]
            processo = clean(linha["Processo"])
            url = clean(linha[col_url])
            # Se um ID tiver mais de um PDF, todos ganham sufixo derivado da URL,
            # para o id não mudar quando o painel incluir outro PDF no mesmo ID
            item_id = f"{prefixo}-{id_painel}"
            if por_id[id_painel] > 1:
                item_id += "-" + hashlib.sha1(url.encode()).hexdigest()[:8]
            data = ms_to_date(linha[col_data])
            item = {c: "" for c in CSV_COLUMNS}
            item.update(metadados(id_painel, processo))
            rotulo = "Nota técnica" if tipo == "nota_tecnica" else "Nota complementar"
            assunto = " - ".join(x for x in (item["tecnologia"], item["doenca"]) if x)
            item.update({
                "id": item_id,
                "tipo_documento": tipo,
                "titulo": f"{rotulo}: {assunto}" if assunto else (
                    url.rsplit("/", 1)[-1] if url else rotulo
                ),
                "url_pdf": url,
                "id_painel": str(id_painel),
                "numero_processo": processo,
                "data_emissao": data,
                "ano": data[:4],
                "numero_parecer": extract_numero(url) if url else "",
                "url_origem": PAINEL_URL,
            })
            items.append(item)
    return items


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
    PDF_DIR.mkdir(parents=True, exist_ok=True)
    if not CSV_PATH.exists():
        with open(CSV_PATH, "w", encoding="utf-8-sig", newline="") as f:
            csv.DictWriter(f, fieldnames=CSV_COLUMNS).writeheader()


def load_ids_by_status(*statuses: str) -> set[str]:
    """IDs com linha no CSV em algum dos status indicados."""
    ids = set()
    if CSV_PATH.exists():
        with open(CSV_PATH, "r", encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                if row["status_download"] in statuses:
                    ids.add(row["id"])
    return ids


def load_already_downloaded() -> set[str]:
    """IDs já baixados (sucesso/ja_existia) no CSV."""
    return load_ids_by_status("sucesso", "ja_existia")


def append_csv(entry: dict):
    with open(CSV_PATH, "a", encoding="utf-8-sig", newline="") as f:
        csv.DictWriter(f, fieldnames=CSV_COLUMNS).writerow(entry)


def compact_csv():
    """Mantém só a última linha de cada id (reexecuções reanexam os que deram erro)."""
    with open(CSV_PATH, "r", encoding="utf-8-sig") as f:
        rows = {row["id"]: row for row in csv.DictReader(f)}
    tmp = CSV_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        writer.writerows(rows.values())
    tmp.rename(CSV_PATH)


# --- Main ---


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--limite", type=int, help="processa só os N primeiros itens")
    args = parser.parse_args()

    setup()
    done = load_already_downloaded()
    sem_pdf = load_ids_by_status("sem_pdf")

    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT})

    items = build_items(session)
    total_pdfs = sum(1 for i in items if i["url_pdf"])
    log.info(
        f"Acervo: {len(items)} itens "
        f"({sum(i['tipo_documento'] == 'nota_tecnica' for i in items)} notas técnicas, "
        f"{sum(i['tipo_documento'] == 'nota_complementar' for i in items)} complementares), "
        f"{total_pdfs} com PDF"
    )
    if args.limite:
        items = items[: args.limite]

    totals = {"sucesso": 0, "ja_existia": 0, "erro": 0, "sem_pdf": 0}
    erros_seguidos = 0
    for i, item in enumerate(items, 1):
        ja_baixado = item["id"] in done
        if ja_baixado or (item["id"] in sem_pdf and not item["url_pdf"]):
            totals["ja_existia" if ja_baixado else "sem_pdf"] += 1
            log.info(f"  [{i}/{len(items)}] {item['id']} — já processado")
            continue

        if not item["url_pdf"]:
            item["status_download"] = "sem_pdf"
        else:
            filepath = PDF_DIR / f"{safe_name(item['id'])}.pdf"
            status = download_pdf(session, item["url_pdf"], filepath)
            item["status_download"] = status
            if status in ("sucesso", "ja_existia"):
                item["caminho_local"] = filepath.as_posix()
            if status != "ja_existia":
                time.sleep(DELAY)
        totals[item["status_download"]] += 1
        append_csv(item)
        log.info(f"  [{i}/{len(items)}] {item['id']} — {item['status_download']}")

        erros_seguidos = erros_seguidos + 1 if item["status_download"] == "erro" else 0
        if erros_seguidos >= MAX_ERROS_SEGUIDOS:
            log.error(
                f"{erros_seguidos} erros seguidos; www.trf3.jus.br parece fora do ar. "
                "Interrompendo (rode de novo depois para retomar)."
            )
            break

    compact_csv()

    log.info("=" * 60)
    log.info("CONCLUÍDO!")
    log.info(
        f"  Baixados: {totals['sucesso']} | Já existiam: {totals['ja_existia']} | "
        f"Sem PDF: {totals['sem_pdf']} | Erros: {totals['erro']}"
    )
    log.info(f"  PDFs em: {PDF_DIR.resolve()}")
    log.info(f"  CSV em: {CSV_PATH.resolve()}")


if __name__ == "__main__":
    main()
