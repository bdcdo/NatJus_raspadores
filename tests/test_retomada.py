"""Testes de retomada dos raspadores antigos (SP, RJ, MG, DF), sem rede.

Rodar da raiz do repo: uv run --with pytest pytest tests/ -q
"""

import base64
import csv
import importlib.util
import json
import shutil
import sys
from pathlib import Path

import pytest
import requests

REPO = Path(__file__).resolve().parents[1]
PDF = b"%PDF-1.4 teste"


def carregar(nome):
    spec = importlib.util.spec_from_file_location(nome, REPO / f"scrapers/{nome}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Resp:
    def __init__(self, status=200, body=PDF, ctype="application/pdf", data=None):
        self.status_code = status
        self.content = body
        self.headers = {"content-type": ctype}
        self._data = data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code}")

    def iter_content(self, chunk_size=8192):
        yield self.content

    def json(self):
        return self._data

    def close(self):
        pass


class FakeSession:
    def __init__(self, handler):
        self.handler = handler
        self.headers = {}
        self.calls = []

    def get(self, url, **kw):
        self.calls.append(url)
        return self.handler(url, kw)


def linhas(mod):
    with open(mod.CSV_PATH, encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


@pytest.fixture
def ambiente(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("time.sleep", lambda s: None)
    monkeypatch.setattr(sys, "argv", ["raspador"])
    return tmp_path


def rodar(mod, monkeypatch, handler):
    sess = FakeSession(handler)
    monkeypatch.setattr(mod.requests, "Session", lambda: sess)
    return mod.main(), sess


# --- RJ ---


def rj_handler(estado):
    def h(url, kw):
        nome = url.rsplit("/", 1)[-1]
        if estado.get(nome) == "ok":
            return Resp()
        return Resp(status=404, ctype="text/html")
    return h


def rj_lista(mod, monkeypatch, por_ano):
    monkeypatch.setattr(mod, "get_year_urls", lambda s: [(a, f"u{a}") for a in por_ano])

    def parse(session, year, url):
        return [
            {"numero_parecer": "", "ano": str(year), "descricao": "",
             "url_pdf": f"https://x/{n}", "arquivo_local": n, "status_download": ""}
            for n in por_ano[year]
        ]
    monkeypatch.setattr(mod, "parse_year_page", parse)


def test_rj_retomada(ambiente, monkeypatch):
    mod = carregar("raspar_rj")
    rj_lista(mod, monkeypatch, {2019: ["a.pdf", "b.pdf"], 2020: ["c.pdf", "a.pdf"]})
    estado = {"a.pdf": "ok", "b.pdf": "erro", "c.pdf": "ok"}

    code, _ = rodar(mod, monkeypatch, rj_handler(estado))
    assert code == 0
    assert [(r["arquivo_local"], r["status_download"]) for r in linhas(mod)] == [
        ("a.pdf", "sucesso"), ("b.pdf", "erro"), ("c.pdf", "sucesso")]

    # 2ª rodada: b continua com erro (sem linha nova); a e c são pulados sem pedido
    code, sess = rodar(mod, monkeypatch, rj_handler(estado))
    assert code == 0 and len(linhas(mod)) == 3
    assert [c.rsplit("/", 1)[-1] for c in sess.calls] == ["b.pdf"]  # 404 não é repetido

    # 3ª: b volta; só a mudança vira linha
    estado["b.pdf"] = "ok"
    rodar(mod, monkeypatch, rj_handler(estado))
    assert [r["status_download"] for r in linhas(mod)][-1] == "sucesso" and len(linhas(mod)) == 4

    # Clone novo: CSV marca sucesso, PDFs ausentes -> baixa de novo, sem linha nova
    shutil.rmtree(mod.PDF_DIR)
    code, sess = rodar(mod, monkeypatch, rj_handler(estado))
    assert code == 0 and len(sess.calls) == 3 and len(linhas(mod)) == 4
    assert sorted(p.name for p in mod.PDF_DIR.iterdir()) == ["a.pdf", "b.pdf", "c.pdf"]


def test_rj_ano_vazio_falha(ambiente, monkeypatch):
    mod = carregar("raspar_rj")
    rj_lista(mod, monkeypatch, {2019: ["a.pdf"], 2020: []})
    code, _ = rodar(mod, monkeypatch, rj_handler({"a.pdf": "ok"}))
    assert code == 1
    assert [r["arquivo_local"] for r in linhas(mod)] == ["a.pdf"]  # os outros anos seguem


def test_rj_ano_corrente_vazio_so_avisa(ambiente, monkeypatch):
    from datetime import date
    mod = carregar("raspar_rj")
    rj_lista(mod, monkeypatch, {2019: ["a.pdf"], date.today().year: []})
    assert rodar(mod, monkeypatch, rj_handler({"a.pdf": "ok"}))[0] == 0


def test_rj_hub_vazio_falha(ambiente, monkeypatch):
    mod = carregar("raspar_rj")
    rj_lista(mod, monkeypatch, {})
    assert rodar(mod, monkeypatch, rj_handler({}))[0] == 1


def test_rj_link_quebrado_nao_dispara_disjuntor(ambiente, monkeypatch):
    mod = carregar("raspar_rj")
    nomes = [f"p{i}.pdf" for i in range(25)]
    rj_lista(mod, monkeypatch, {2019: nomes})
    code, sess = rodar(mod, monkeypatch, rj_handler({}))  # tudo 404
    assert code == 0 and len(linhas(mod)) == 25
    assert len(sess.calls) == 25  # 4xx não é repetido


def test_rj_fora_do_ar_dispara_disjuntor(ambiente, monkeypatch):
    mod = carregar("raspar_rj")
    nomes = [f"p{i}.pdf" for i in range(25)]
    rj_lista(mod, monkeypatch, {2019: nomes})
    rodar(mod, monkeypatch, rj_handler({}))  # 1ª rodada: todos com erro (404)

    def fora(url, kw):
        raise requests.ConnectionError("fora do ar")
    code, _ = rodar(mod, monkeypatch, fora)
    assert code == 1  # mesmo com os itens já marcados como erro


def test_rj_ano_com_erro_http_segue(ambiente, monkeypatch):
    mod = carregar("raspar_rj")
    rj_lista(mod, monkeypatch, {2019: ["a.pdf"], 2020: ["c.pdf"]})
    parse = mod.parse_year_page

    def parse_falha(session, year, url):
        if year == 2019:
            raise requests.RequestException("500")
        return parse(session, year, url)
    monkeypatch.setattr(mod, "parse_year_page", parse_falha)
    code, _ = rodar(mod, monkeypatch, rj_handler({"c.pdf": "ok"}))
    assert code == 1 and [r["arquivo_local"] for r in linhas(mod)] == ["c.pdf"]


# --- MG ---


def mg_setup(mod, monkeypatch, uuids, links):
    monkeypatch.setattr(mod, "get_pdf_link", lambda s, u: links[u])

    def h(url, kw):
        if "discover" in url:
            objs = [{"_embedded": {"indexableObject": {"uuid": u, "name": u, "metadata": {}}}}
                    for u in uuids]
            return Resp(data={"_embedded": {"searchResult": {
                "page": {"totalPages": 1 if uuids else 0, "totalElements": len(uuids)},
                "_embedded": {"objects": objs}}}})
        return Resp() if url.endswith("ok") else Resp(status=500)
    return h


def test_mg_retomada(ambiente, monkeypatch):
    mod = carregar("raspar_mg")
    links = {"u1": "https://x/ok", "u2": "https://x/falha", "u3": "", "u4": None}
    h = mg_setup(mod, monkeypatch, ["u1", "u2", "u3", "u4", "u1"], links)
    assert rodar(mod, monkeypatch, h)[0] == 0
    assert [(r["uuid"], r["status_download"]) for r in linhas(mod)] == [
        ("u1", "sucesso"), ("u2", "erro"), ("u3", "sem_pdf"), ("u4", "erro")]

    assert rodar(mod, monkeypatch, h)[0] == 0
    assert len(linhas(mod)) == 4  # nada mudou, nada gravado

    links["u2"] = "https://x/ok"
    rodar(mod, monkeypatch, h)
    assert linhas(mod)[-1]["uuid"] == "u2" and linhas(mod)[-1]["status_download"] == "sucesso"

    shutil.rmtree(mod.PDF_DIR)
    rodar(mod, monkeypatch, h)
    assert (mod.PDF_DIR / "u1.pdf").exists() and (mod.PDF_DIR / "u2.pdf").exists()
    assert len(linhas(mod)) == 5


def test_mg_disjuntor_ignora_erros_antigos(ambiente, monkeypatch):
    mod = carregar("raspar_mg")
    uuids = [f"u{i}" for i in range(25)]
    h = mg_setup(mod, monkeypatch, uuids, {u: "https://x/falha" for u in uuids})
    assert rodar(mod, monkeypatch, h)[0] == 1 and len(linhas(mod)) == 20
    # Os 20 que já davam erro não contam: segue até o fim (5 novos < 20)
    assert rodar(mod, monkeypatch, h)[0] == 0 and len(linhas(mod)) == 25


def test_mg_lista_vazia_falha(ambiente, monkeypatch):
    mod = carregar("raspar_mg")
    assert rodar(mod, monkeypatch, mg_setup(mod, monkeypatch, [], {}))[0] == 1


def test_mg_limite(ambiente, monkeypatch):
    mod = carregar("raspar_mg")
    monkeypatch.setattr(sys, "argv", ["raspador", "--limite", "2"])
    links = {u: "https://x/ok" for u in ["u1", "u2", "u3"]}
    assert rodar(mod, monkeypatch, mg_setup(mod, monkeypatch, list(links), links))[0] == 0
    assert [r["uuid"] for r in linhas(mod)] == ["u1", "u2"]


# --- SP ---


def sp_setup(mod, monkeypatch, ids, estado):
    itens = [{"Id": i, "Cids": [], "TipoAcao": "", "Tecnologia": ""} for i in ids]
    monkeypatch.setattr(
        mod, "fetch_page", lambda s, start, length=None: (itens if start == 0 else [], len(itens)))

    def h(url, kw):
        i = int(url.rsplit("/", 1)[-1])
        if estado.get(i) == "ok":
            inner = {"AnexoConteudo": {"Conteudo": base64.b64encode(PDF).decode()},
                     "NomeArquivo": f"{i}.pdf"}
            return Resp(data={"ListaRetorno": json.dumps(inner)})
        return Resp(status=500)
    return h


def test_sp_retomada(ambiente, monkeypatch):
    mod = carregar("raspar_sp")
    estado = {1: "ok", 2: "erro"}
    h = sp_setup(mod, monkeypatch, [1, 2, 1], estado)
    assert rodar(mod, monkeypatch, h)[0] == 0
    assert [(r["id"], r["status_download"]) for r in linhas(mod)] == [("1", "sucesso"), ("2", "erro")]

    _, sess = rodar(mod, monkeypatch, h)
    assert len(linhas(mod)) == 2 and all(c.endswith("/2") for c in sess.calls)

    estado[2] = "ok"
    rodar(mod, monkeypatch, h)
    ultima = linhas(mod)[-1]
    assert (ultima["id"], ultima["status_download"]) == ("2", "sucesso")

    shutil.rmtree(mod.PDF_DIR)
    _, sess = rodar(mod, monkeypatch, h)
    assert len(sess.calls) == 2 and len(linhas(mod)) == 3
    assert not list(mod.PDF_DIR.glob("*.tmp"))


def test_sp_lista_vazia_falha(ambiente, monkeypatch):
    mod = carregar("raspar_sp")
    assert rodar(mod, monkeypatch, sp_setup(mod, monkeypatch, [], {}))[0] == 1


def test_sp_disjuntor(ambiente, monkeypatch):
    mod = carregar("raspar_sp")
    h = sp_setup(mod, monkeypatch, list(range(1, 30)), {})
    assert rodar(mod, monkeypatch, h)[0] == 1
    assert len(linhas(mod)) == 20


# --- DF ---


def df_handler(existentes, fora=()):
    def h(url, kw):
        if url.endswith("/view"):
            return Resp(body=b"", ctype="text/html")
        i = int(url.rsplit("/", 1)[-1].removesuffix(".pdf"))
        if i in fora:
            raise requests.ConnectionError("fora do ar")
        if i in existentes:
            return Resp()
        return Resp(status=404, ctype="application/json")
    return h


def test_df_retomada(ambiente, monkeypatch):
    mod = carregar("raspar_df")
    monkeypatch.setattr(mod, "get_title", lambda s, i: f"t{i}")
    base = mod.ID_MIN
    existentes = {base, base + 2, base + 150}  # lacuna > 100 depois do 3º
    code, sess = rodar(mod, monkeypatch, df_handler(existentes, fora={base + 1}))
    assert code == 0
    assert [(r["id"], r["status_download"]) for r in linhas(mod)] == [
        (str(base), "sucesso"), (str(base + 1), "erro"), (str(base + 2), "sucesso")]
    # números sem PDF nunca registrados ficam fora do CSV

    # erro vira sem_pdf (registrado, porque mudou); pulados não geram pedido
    code, sess = rodar(mod, monkeypatch, df_handler(existentes))
    assert code == 0
    assert linhas(mod)[-1]["id"] == str(base + 1) and linhas(mod)[-1]["status_download"] == "sem_pdf"
    assert not any(c.endswith(f"/{base}.pdf") for c in sess.calls)

    # clone novo: baixa de novo sem linhas novas
    shutil.rmtree(mod.PDF_DIR)
    n = len(linhas(mod))
    code, sess = rodar(mod, monkeypatch, df_handler(existentes))
    assert code == 0 and len(linhas(mod)) == n and (mod.PDF_DIR / f"{base}.pdf").exists()


def df_semear(mod, ids, com_pdf):
    """Registra ids como baixados no CSV (e, com com_pdf, põe os PDFs no disco)."""
    mod.PDF_DIR.mkdir(parents=True)
    for i in ids:
        mod.append_csv({"id": i, "status_download": "sucesso"})
        if com_pdf:
            (mod.PDF_DIR / f"{i}.pdf").write_bytes(PDF)


def test_df_passa_do_antigo_teto(ambiente, monkeypatch):
    mod = carregar("raspar_df")
    monkeypatch.setattr(mod, "get_title", lambda s, i: "")
    existentes = set(range(4790, 4803))
    # pré-registra os anteriores como já baixados para não varrer 933..4789
    df_semear(mod, range(mod.ID_MIN, 4790), com_pdf=True)
    code, _ = rodar(mod, monkeypatch, df_handler(existentes))
    assert code == 0
    assert linhas(mod)[-1]["id"] == "4802"


def test_df_site_mudou_falha(ambiente, monkeypatch):
    mod = carregar("raspar_df")
    # CSV diz que 933 existe, mas agora nada devolve PDF (clone novo)
    df_semear(mod, [mod.ID_MIN], com_pdf=False)
    assert rodar(mod, monkeypatch, df_handler(set()))[0] == 1


def test_df_sem_csv_e_sem_pdf_falha(ambiente, monkeypatch):
    mod = carregar("raspar_df")
    assert rodar(mod, monkeypatch, df_handler(set()))[0] == 1


def test_df_disjuntor(ambiente, monkeypatch):
    mod = carregar("raspar_df")
    fora = set(range(mod.ID_MIN, mod.ID_MIN + 50))
    assert rodar(mod, monkeypatch, df_handler(set(), fora=fora))[0] == 1
    assert len(linhas(mod)) == 20


# --- raspadores novos: listagem vazia ---


@pytest.mark.parametrize("nome,func", [
    ("raspar_ce", "list_items"), ("raspar_rr", "listar_arquivos"),
    ("raspar_trf3", "build_items"), ("raspar_trf4_curitiba", "parse_lista"),
    ("raspar_trf4_londrina", "parse_lista"), ("raspar_trf4_telessaude", "parse_lista"),
    ("raspar_rn", "listar_notas"),
])
def test_novos_lista_vazia_falha(ambiente, monkeypatch, nome, func):
    mod = carregar(nome)
    monkeypatch.setattr(mod, func, lambda *a, **k: [])
    assert rodar(mod, monkeypatch, lambda u, k: Resp())[0] == 1
