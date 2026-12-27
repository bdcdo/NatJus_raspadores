"""Raspador de pareceres do NatJus DF (TJDFT).

A listagem paginada do site so exibe ~50 itens, mas os PDFs existem
para IDs a partir de 933. Este script itera pelos IDs ate encontrar
100 seguidos sem PDF, baixa os PDFs e extrai o titulo de cada um via
pagina /view.

Os números sem PDF entre dois PDFs (notas retiradas ou números não usados)
entram no CSV como `sem_pdf` e não são pedidos de novo (a não ser com
`--reconferir`). Os 100 números depois do último PDF ficam fora do CSV:
é ali que aparecem as notas novas, e cada rodada os testa de novo.

Usage:
    uv run python scrapers/raspar_df.py [--limite N] [--reconferir]
"""

import itertools
import sys
from pathlib import Path

import requests
from _acervo import BAIXADO, SEM_PDF, SUCESSO, Base, Coleta, baixar_pdf, log
from bs4 import BeautifulSoup

BASE_URL = "https://www.tjdft.jus.br/informacoes/notas-laudos-e-pareceres/natjus-df"
BASE = Base(
    nome="TJDFT",
    pasta=Path("output/df_tjdft"),
    user_agent="NatJus-DF-Scraper/1.0 (pesquisa academica)",
    codificacao="utf-8",
    colunas=["id", "titulo", "url_pdf", "caminho_local", "status_download"],
)
ID_MIN = 933
# A busca termina depois de tantos IDs seguidos sem PDF
MAX_SEM_PDF_SEGUIDOS = 100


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


def main() -> int:
    coleta = Coleta(BASE, __doc__)
    # Maior ID já baixado: se a busca parar antes dele, o site mudou ou caiu
    maior_conhecido = max(
        (int(i) for i, linha in coleta.registro.items() if linha["status_download"] in BAIXADO),
        default=ID_MIN,
    )
    # Último ID que não veio vazio (com PDF, já baixado ou com erro de rede)
    ultimo_alcancado = ID_MIN - 1
    # Números sem PDF desde o último PDF: vão para o CSV quando aparece um PDF depois
    lacunas: list[dict] = []
    sem_pdf_seguidos = 0
    log.info("IDs a partir de %d", ID_MIN)

    ids = itertools.count(ID_MIN)
    if coleta.limite:
        ids = itertools.islice(ids, coleta.limite)

    for pdf_id in ids:
        str_id = str(pdf_id)
        coleta.posicao = str_id
        entrada = None
        if coleta.resolvido(str_id):
            coleta.totais["pulado"] += 1
            status = coleta.status_anterior(str_id)
        else:
            entrada = {
                "id": str_id,
                "titulo": "",
                "url_pdf": f"{BASE_URL}/{str_id}.pdf",
                "caminho_local": "",
                "status_download": "",
            }
            status = baixar_pdf(
                coleta.sessao, entrada["url_pdf"], coleta.pdf(str_id),
                tentativas=coleta.tentativas(str_id), timeout=60,
            )
            if status == SUCESSO:
                entrada["titulo"] = get_title(coleta.sessao, str_id)

        if status == SEM_PDF:
            sem_pdf_seguidos += 1
            if entrada:
                lacunas.append(entrada)
        else:
            ultimo_alcancado = pdf_id
        # Só um PDF depois deles prova que os números sem PDF são lacunas, e não o
        # fim do acervo (um erro de rede no meio não prova nada)
        if status in BAIXADO:
            sem_pdf_seguidos = 0
            for lacuna in lacunas:
                coleta.gravar(lacuna)
            lacunas.clear()
        if entrada:
            coleta.registrar(entrada, status, gravar=status != SEM_PDF)

        if coleta.interrompido:
            break
        if sem_pdf_seguidos >= MAX_SEM_PDF_SEGUIDOS:
            log.info(
                "  %d IDs consecutivos sem PDF apos ID %d, encerrando (ficam fora do CSV).",
                MAX_SEM_PDF_SEGUIDOS, ultimo_alcancado,
            )
            break

    if not coleta.limite and not coleta.interrompido and ultimo_alcancado < maior_conhecido:
        coleta.falhar(
            f"A busca terminou sem chegar ao maior ID ja baixado ({maior_conhecido}); ultimo "
            f"ID alcancado nesta rodada: {ultimo_alcancado}. O endereco dos PDFs do TJDFT "
            "mudou ou o site caiu."
        )
    return coleta.concluir()


if __name__ == "__main__":
    sys.exit(main())
