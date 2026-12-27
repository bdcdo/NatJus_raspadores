"""Máquina comum dos raspadores NatJus: sessão, download de PDF, CSV e retomada.

Cada raspador lista os itens da sua base e monta as entradas do CSV; este
módulo faz o resto, com as mesmas regras em todas as bases (ver AGENTS.md):

- o CSV é incremental: linha nova só quando o status de um id muda, e a
  última linha de cada id é a que vale;
- a retomada pula o id baixado (`sucesso`/`ja_existia`) cujo PDF está no disco
  (o CSV vai para o git, os PDFs não) e o id `sem_pdf`, que só volta à fila
  com `--reconferir`;
- resposta 4xx (menos 401, 403, 407, 408 e 429) e resposta que não é PDF são falhas
  definitivas do item: `sem_pdf`, com um pedido só;
- erro 5xx ou de rede é `erro`: três tentativas com espera crescente, ou uma
  só se o item já estava com erro;
- 20 erros seguidos em itens que não estavam com erro param a coleta (portal
  fora do ar). Essa parada e toda falha registrada com `Coleta.falhar`
  (listagem vazia ou quebrada) fazem o script sair com código 1.
"""

import argparse
import csv
import logging
import re
import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

import requests

SUCESSO = "sucesso"
JA_EXISTIA = "ja_existia"
ERRO = "erro"
SEM_PDF = "sem_pdf"
BAIXADO = (SUCESSO, JA_EXISTIA)

INTERVALO = 0.5  # segundos entre dois pedidos da mesma sessão
TENTATIVAS = 3
TIMEOUT = 30
MAX_ERROS_SEGUIDOS = 20

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("natjus")


# --- HTTP ---


class Sessao(requests.Session):
    """Sessão com User-Agent descritivo e intervalo mínimo entre dois pedidos."""

    def __init__(self, user_agent: str, intervalo: float = INTERVALO, headers: dict | None = None):
        super().__init__()
        self.headers.update({"User-Agent": user_agent, **(headers or {})})
        self.intervalo = intervalo
        self._ultimo = float("-inf")

    def request(self, *args, **kwargs) -> requests.Response:
        espera = self._ultimo + self.intervalo - time.monotonic()
        if espera > 0:
            time.sleep(espera)
        try:
            return super().request(*args, **kwargs)
        finally:
            self._ultimo = time.monotonic()


# 4xx que não falam do item: bloqueio ou autenticação (401, 403, 407), que pode
# atingir a coleta inteira e precisa contar no disjuntor, e pedido de espera (408, 429)
NAO_DEFINITIVAS = {401, 403, 407, 408, 429}


def falha_definitiva(status_code: int) -> bool:
    """4xx é a resposta da origem sobre o item, e repetir não a muda (salvo `NAO_DEFINITIVAS`)."""
    return 400 <= status_code < 500 and status_code not in NAO_DEFINITIVAS


def e_definitiva(erro: Exception) -> bool:
    """Diz se a exceção de `pedir` é uma falha definitiva (4xx), e não do portal."""
    resp = getattr(erro, "response", None)
    return resp is not None and falha_definitiva(resp.status_code)


def pedir(
    session: requests.Session,
    url: str,
    *,
    metodo: str = "GET",
    como_json: bool = False,
    timeout: float = TIMEOUT,
    tentativas: int = TENTATIVAS,
    **kwargs,
):
    """Faz um pedido com retry e devolve a resposta (ou o JSON, com `como_json`).

    A falha definitiva (`e_definitiva`) levanta `requests.HTTPError` na hora, sem
    repetir; as outras levantam `requests.RequestException` depois das tentativas.
    """
    erro: Exception | None = None
    for tentativa in range(1, tentativas + 1):
        try:
            resp = session.request(metodo, url, timeout=timeout, **kwargs)
            resp.raise_for_status()
            return resp.json() if como_json else resp
        except requests.HTTPError as e:
            if e_definitiva(e):
                raise
            erro = e
        except (requests.RequestException, ValueError) as e:
            erro = e
        log.warning(f"  Tentativa {tentativa}/{tentativas} falhou para {url}: {erro}")
        if tentativa < tentativas:
            time.sleep(2**tentativa)
    raise requests.RequestException(f"Falhou após {tentativas} tentativas: {url}") from erro


# --- Texto e arquivos ---


def limpar(texto: str | None) -> str:
    """Troca cada sequência de espaços (inclusive quebra de linha e \\xa0) por um espaço e apara."""
    return re.sub(r"\s+", " ", texto or "").strip()


def gravar_arquivo(conteudo: bytes, caminho: Path):
    """Grava em `.tmp` e renomeia: um arquivo pela metade nunca fica com o nome final."""
    tmp = caminho.with_suffix(".tmp")
    tmp.write_bytes(conteudo)
    tmp.replace(caminho)


# --- PDF ---


def pdf_local_valido(caminho: Path) -> bool:
    if caminho.exists() and caminho.stat().st_size > 0:
        with open(caminho, "rb") as f:
            return f.read(4) == b"%PDF"
    return False


def gravar_pdf(conteudo: bytes, caminho: Path) -> bool:
    """Grava o PDF (`gravar_arquivo`), porque a retomada confia no PDF do disco. False se não é PDF."""
    if not conteudo.startswith(b"%PDF"):
        return False
    gravar_arquivo(conteudo, caminho)
    return True


def baixar_pdf(
    session: requests.Session,
    url: str,
    caminho: Path,
    *,
    tentativas: int = TENTATIVAS,
    timeout: float = TIMEOUT,
    nao_pdf: str = SEM_PDF,
) -> str:
    """Baixa o PDF de `url` em `caminho` e devolve o status do item.

    `ja_existia` se o PDF já está no disco (sem pedido); `sem_pdf` na falha
    definitiva e na resposta que não é PDF (ou `nao_pdf`, na base em que isso é
    falha do servidor inteiro); `erro` depois das tentativas.
    """
    if pdf_local_valido(caminho):
        return JA_EXISTIA
    tmp = caminho.with_suffix(".tmp")
    for tentativa in range(1, tentativas + 1):
        try:
            with session.get(url, timeout=timeout, stream=True) as resp:
                if falha_definitiva(resp.status_code):
                    log.warning(f"  HTTP {resp.status_code}, sem PDF na origem: {url}")
                    _ = resp.content  # lê o corpo (curto) para a conexão voltar ao pool
                    return SEM_PDF
                resp.raise_for_status()
                pedacos = resp.iter_content(chunk_size=8192)
                primeiro = next(pedacos, b"")
                # Só o começo diz se é PDF: a página HTML não é baixada inteira
                if not primeiro.startswith(b"%PDF"):
                    log.warning(f"  A resposta não é PDF (final em {resp.url}): {url}")
                    return nao_pdf
                with open(tmp, "wb") as f:
                    f.write(primeiro)
                    f.writelines(pedacos)
        except requests.RequestException as e:
            tmp.unlink(missing_ok=True)
            log.warning(f"  Tentativa {tentativa}/{tentativas} falhou: {e}")
            if tentativa < tentativas:
                time.sleep(2**tentativa)
            continue
        tmp.replace(caminho)
        return SUCESSO
    return ERRO


# --- Base e CSV ---


@dataclass(frozen=True)
class Base:
    """Uma base: onde grava, as colunas do CSV e como falar com o portal."""

    nome: str  # nas mensagens: "TJMG"
    pasta: Path
    colunas: list[str]
    user_agent: str
    coluna_id: str = "id"
    codificacao: str = "utf-8-sig"
    intervalo: float = INTERVALO
    headers: dict = field(default_factory=dict)
    nome_pdf: Callable[[str], str] = "{}.pdf".format

    @property
    def pdfs(self) -> Path:
        return self.pasta / "pdfs"

    @property
    def csv(self) -> Path:
        return self.pasta / "metadados.csv"


def ler_csv(base: Base) -> dict[str, dict]:
    """Última linha de cada id no CSV."""
    if not base.csv.exists():
        return {}
    with open(base.csv, encoding=base.codificacao, newline="") as f:
        return {linha[base.coluna_id]: linha for linha in csv.DictReader(f)}


def acrescentar_csv(base: Base, entrada: dict):
    novo = not base.csv.exists() or base.csv.stat().st_size == 0
    with open(base.csv, "a", encoding=base.codificacao, newline="") as f:
        escritor = csv.DictWriter(f, fieldnames=base.colunas)
        if novo:
            escritor.writeheader()
        escritor.writerow(entrada)


def criar_sessao(base: Base) -> requests.Session:
    return Sessao(base.user_agent, base.intervalo, base.headers)


# --- Coleta ---


def _positivo(valor: str) -> int:
    n = int(valor)
    if n < 1:
        raise argparse.ArgumentTypeError("o limite precisa ser 1 ou mais")
    return n


class Coleta:
    """Uma rodada de coleta de uma base: argumentos, retomada, registro e saída.

    Uso típico, no `main()` de um raspador:

        coleta = Coleta(BASE, __doc__)
        entradas = listar(coleta.sessao, coleta.limite)
        if not entradas:
            coleta.falhar("A listagem veio vazia: o portal mudou ou está fora do ar.")
        for entrada in coleta.itens(entradas):
            coleta.baixar(entrada, entrada["url_pdf"])
        return coleta.concluir()
    """

    def __init__(self, base: Base, descricao: str, argv: list[str] | None = None):
        parser = argparse.ArgumentParser(description=descricao.strip().splitlines()[0])
        parser.add_argument(
            "--limite", type=_positivo, help="processa só os N primeiros itens (teste)"
        )
        parser.add_argument(
            "--reconferir", action="store_true",
            help="pede de novo os itens registrados como sem_pdf",
        )
        args = parser.parse_args(argv)
        self.base = base
        self.limite: int | None = args.limite
        self.reconferir: bool = args.reconferir
        base.pdfs.mkdir(parents=True, exist_ok=True)
        self.registro = ler_csv(base)
        self.sessao = criar_sessao(base)
        self.totais: Counter = Counter()
        self.falhas: list[str] = []
        self.interrompido = False
        self.posicao = ""
        self._erros_seguidos = 0
        log.info(f"=== Raspador NatJus {base.nome} ===")
        if self.registro:
            log.info(f"Retomada: {len(self.registro)} itens já registrados no CSV")

    def pdf(self, item_id: str) -> Path:
        return self.base.pdfs / self.base.nome_pdf(item_id)

    def anterior(self, item_id: str) -> dict:
        """A última linha do id no CSV (vazia se o id é novo)."""
        return self.registro.get(item_id, {})

    def status_anterior(self, item_id: str) -> str | None:
        return self.anterior(item_id).get("status_download")

    def tentativas(self, item_id: str) -> int:
        """Uma tentativa só para o item que já estava com erro (falha da origem que se repete)."""
        return 1 if self.status_anterior(item_id) == ERRO else TENTATIVAS

    def resolvido(self, item_id: str) -> bool:
        """Se a retomada pula o item: baixado com o PDF no disco, ou sem PDF na origem."""
        status = self.status_anterior(item_id)
        if status in BAIXADO:
            return pdf_local_valido(self.pdf(item_id))
        return status == SEM_PDF and not self.reconferir

    def pular(self, item_id: str, posicao: str | None = None) -> bool:
        """Marca a posição do item no log e diz se a retomada o pula (contado em `pulado`)."""
        self.posicao = posicao or item_id
        if self.resolvido(item_id):
            self.totais["pulado"] += 1
            return True
        return False

    def itens(self, entradas: Iterable[dict], total: int | None = None) -> Iterator[dict]:
        """Os itens a processar: sem id repetido, até o `--limite`, sem os já resolvidos.

        `entradas` pode ser um gerador (a listagem que pagina enquanto baixa); o
        laço para quando a coleta é interrompida pelo disjuntor.
        """
        if total is None and hasattr(entradas, "__len__"):
            total = len(entradas)
        if self.limite and total:
            total = min(total, self.limite)
        vistos: set[str] = set()
        repetidos = 0
        for entrada in entradas:
            item_id = entrada[self.base.coluna_id]
            if item_id in vistos:
                repetidos += 1
                continue
            if self.limite and len(vistos) >= self.limite:
                break
            vistos.add(item_id)
            if self.pular(item_id, f"[{len(vistos)}/{total or '?'}] {item_id}"):
                continue
            yield entrada
            if self.interrompido:
                break
        if repetidos:
            log.warning(f"{repetidos} ids repetidos descartados")

    def registrar(self, entrada: dict, status: str, *, tentou: bool = True, gravar: bool = True):
        """Registra o status do item: CSV (se mudou), contagem, log e disjuntor.

        `tentou=False` para o item que não foi pedido (não conta no disjuntor);
        `gravar=False` para guardar a linha e gravá-la depois com `gravar`.
        """
        item_id = entrada[self.base.coluna_id]
        anterior = self.status_anterior(item_id)
        entrada["status_download"] = status
        if status in BAIXADO and "caminho_local" in self.base.colunas:
            entrada["caminho_local"] = self.pdf(item_id).as_posix()
        self.totais[status] += 1
        if gravar:
            self.gravar(entrada)
        log.info(f"  {self.posicao or item_id} — {status}")
        if not tentou:
            return
        if status != ERRO:
            self._erros_seguidos = 0
        elif anterior != ERRO:
            self._erros_seguidos += 1
        if self._erros_seguidos >= MAX_ERROS_SEGUIDOS and not self.interrompido:
            self.interrompido = True
            self.falhar(
                f"{self._erros_seguidos} erros seguidos; o portal ({self.base.nome}) parece fora "
                "do ar. Interrompendo (rode de novo depois para retomar)."
            )

    def obter(self, entrada: dict, url: str, **kwargs) -> str:
        """Baixa o PDF do item (`baixar_pdf`) sem registrar e devolve o status.

        O PDF já no disco é `ja_existia`, com ou sem `url`; sem `url`, `sem_pdf`.
        """
        caminho = self.pdf(entrada[self.base.coluna_id])
        if not url and not pdf_local_valido(caminho):
            return SEM_PDF
        tentativas = self.tentativas(entrada[self.base.coluna_id])
        return baixar_pdf(self.sessao, url, caminho, tentativas=tentativas, **kwargs)

    def baixar(self, entrada: dict, url: str, **kwargs) -> str:
        """`obter` + `registrar`: baixa, registra e devolve o status."""
        status = self.obter(entrada, url, **kwargs)
        self.registrar(entrada, status, tentou=bool(url))
        return status

    def gravar(self, entrada: dict):
        """Acrescenta a linha ao CSV se o status do id mudou."""
        item_id = entrada[self.base.coluna_id]
        if self.status_anterior(item_id) == entrada["status_download"]:
            return
        acrescentar_csv(self.base, entrada)
        self.registro[item_id] = dict(entrada)

    def falhar(self, motivo: str):
        """Registra uma falha da rodada: o script sai com código 1."""
        log.error(motivo)
        self.falhas.append(motivo)

    def concluir(self) -> int:
        """Log final; devolve o código de saída."""
        t = self.totais
        log.info("=" * 60)
        log.info("INCOMPLETO!" if self.falhas else "CONCLUÍDO!")
        log.info(
            f"  Baixados: {t[SUCESSO]} | Já existiam: {t[JA_EXISTIA]} | "
            f"Pulados (CSV): {t['pulado']} | Sem PDF: {t[SEM_PDF]} | Erros: {t[ERRO]}"
        )
        log.info(f"  PDFs em: {self.base.pdfs.resolve()}")
        log.info(f"  CSV em: {self.base.csv.resolve()}")
        for motivo in self.falhas:
            log.error(motivo)
        return 1 if self.falhas else 0
