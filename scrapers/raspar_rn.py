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

Uso: uv run python scrapers/raspar_rn.py [--limite N] [--reconferir]
"""

import re
import sys
from pathlib import Path

import requests
from _acervo import ERRO, Base, Coleta, baixar_pdf, log, pedir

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

PAGE_SIZE = 100
# Para de tentar PDFs na execução após tantos retornos seguidos que não são PDF
# (servidor de PDFs fora do ar ou redirecionando para a home)
MAX_NAO_PDF_SEGUIDOS = 3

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

BASE = Base(
    nome="JFRN",
    pasta=Path("output/rn_jfrn"),
    user_agent="NatJus-RN-Scraper/1.0 (pesquisa academica)",
    colunas=CSV_COLUMNS,
    nome_pdf="jfrn_{}.pdf".format,
)
TEXTO_DIR = BASE.pasta / "textos"

MESES = {
    "janeiro": 1, "fevereiro": 2, "março": 3, "marco": 3, "abril": 4,
    "maio": 5, "junho": 6, "julho": 7, "agosto": 8, "setembro": 9,
    "outubro": 10, "novembro": 11, "dezembro": 12,
}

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
        dados = pedir(session, API_URL, params=params, headers=headers, como_json=True)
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


# --- Main ---


def main() -> int:
    coleta = Coleta(BASE, __doc__)
    TEXTO_DIR.mkdir(parents=True, exist_ok=True)
    itens = listar_notas(coleta.sessao, coleta.limite)
    log.info(f"Total na listagem: {len(itens)}")
    if not itens:
        coleta.falhar("A listagem veio vazia: a API da JFRN mudou ou está fora do ar.")

    textos = {str(item["id"]): item.get("textoParecer") or "" for item in itens}
    nao_pdf_seguidos = 0
    for entry in coleta.itens([montar_entrada(item, textos[str(item["id"])]) for item in itens]):
        item_id = entry["id"]
        texto_path = TEXTO_DIR / f"jfrn_{item_id}.txt"
        if salvar_texto(textos[item_id], texto_path):
            entry["caminho_texto"] = texto_path.as_posix()

        if nao_pdf_seguidos >= MAX_NAO_PDF_SEGUIDOS:
            coleta.registrar(entry, ERRO, tentou=False)
            continue
        # Aqui a resposta que não é PDF é o servidor inteiro redirecionando para a
        # home da JFRN, falha temporária: fica como erro, e não sem_pdf
        status = baixar_pdf(
            coleta.sessao, entry["url_pdf"], coleta.pdf(item_id),
            tentativas=coleta.tentativas(item_id), nao_pdf=ERRO,
        )
        nao_pdf_seguidos = nao_pdf_seguidos + 1 if status == ERRO else 0
        if nao_pdf_seguidos == MAX_NAO_PDF_SEGUIDOS:
            log.warning(
                f"{MAX_NAO_PDF_SEGUIDOS} tentativas seguidas sem PDF: os demais itens "
                "ficam com status 'erro' e só o texto integral (textos/) é salvo; "
                "quando o servidor voltar, rodar de novo baixa os PDFs"
            )
        coleta.registrar(entry, status)
    log.info(f"  Textos em: {TEXTO_DIR.resolve()}")
    return coleta.concluir()


if __name__ == "__main__":
    sys.exit(main())
