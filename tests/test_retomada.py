"""Testes de retomada dos raspadores, sem rede.

Rodar da raiz do repo: uv run --with pytest pytest tests/ -q
"""

import base64
import json
import shutil

import _acervo
import pytest
import requests
from conftest import PDF, FakeSession, Resp, carregar, linhas, rodar


def status(mod):
    return [(r[mod.BASE.coluna_id], r["status_download"]) for r in linhas(mod)]


# --- RJ ---


def rj_handler(estado):
    def h(url, kw):
        nome = url.rsplit("/", 1)[-1]
        if estado.get(nome) == "ok":
            return Resp()
        if estado.get(nome) == "fora":
            return Resp(status=500, ctype="text/html")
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
    estado = {"a.pdf": "ok", "c.pdf": "ok"}  # b dá 404

    code, _ = rodar(mod, monkeypatch, rj_handler(estado))
    assert code == 0
    assert status(mod) == [("a.pdf", "sucesso"), ("b.pdf", "sem_pdf"), ("c.pdf", "sucesso")]

    # 2ª rodada: nada é pedido (baixados com PDF no disco, b sem PDF na origem)
    code, sess = rodar(mod, monkeypatch, rj_handler(estado))
    assert code == 0 and len(linhas(mod)) == 3 and sess.calls == []

    # --reconferir pede b de novo; só a mudança vira linha
    estado["b.pdf"] = "ok"
    _, sess = rodar(mod, monkeypatch, rj_handler(estado), "--reconferir")
    assert sess.calls == ["https://x/b.pdf"]
    assert status(mod)[-1] == ("b.pdf", "sucesso") and len(linhas(mod)) == 4

    # Clone novo: CSV marca sucesso, PDFs ausentes -> baixa de novo, sem linha nova
    shutil.rmtree(mod.BASE.pdfs)
    code, sess = rodar(mod, monkeypatch, rj_handler(estado))
    assert code == 0 and len(sess.calls) == 3 and len(linhas(mod)) == 4
    assert sorted(p.name for p in mod.BASE.pdfs.iterdir()) == ["a.pdf", "b.pdf", "c.pdf"]


def test_rj_url_corrigida(ambiente, monkeypatch):
    mod = carregar("raspar_rj")
    rj_lista(mod, monkeypatch, {2025: ["parecer-0232-02025.pdf"]})
    code, sess = rodar(mod, monkeypatch, rj_handler({"parecer-0232-2025.pdf": "ok"}))
    assert code == 0
    assert [c.rsplit("/", 1)[-1] for c in sess.calls] == [
        "parecer-0232-02025.pdf", "parecer-0232-2025.pdf"]
    # A chave continua o nome publicado; a URL gravada é a que serviu
    linha = linhas(mod)[0]
    assert linha["arquivo_local"] == "parecer-0232-02025.pdf"
    assert linha["url_pdf"] == "https://x/parecer-0232-2025.pdf"
    assert linha["status_download"] == "sucesso"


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
    assert {s for _, s in status(mod)} == {"sem_pdf"}


def test_rj_fora_do_ar_dispara_disjuntor(ambiente, monkeypatch):
    mod = carregar("raspar_rj")
    nomes = [f"p{i}.pdf" for i in range(25)]
    rj_lista(mod, monkeypatch, {2019: nomes})
    code, sess = rodar(mod, monkeypatch, rj_handler(dict.fromkeys(nomes, "fora")))
    assert code == 1 and len(linhas(mod)) == 20
    assert len(sess.calls) == 60  # 3 tentativas por item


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


def mg_setup(mod, monkeypatch, uuids, links, pedidos_link=None):
    def get_pdf_link(session, uuid, tentativas):
        if pedidos_link is not None:
            pedidos_link.append(uuid)
        return links[uuid]
    monkeypatch.setattr(mod, "get_pdf_link", get_pdf_link)

    def h(url, kw):
        if "discover" in url:
            objs = [{"_embedded": {"indexableObject": {"uuid": u, "name": u, "metadata": {}}}}
                    for u in uuids]
            return Resp(data={"_embedded": {"searchResult": {
                "page": {"totalPages": 1 if uuids else 0, "totalElements": len(uuids)},
                "_embedded": {"objects": objs}}}})
        if url.endswith("ok"):
            return Resp()
        if url.endswith("docx"):
            return Resp(body=b"PK\x03\x04", ctype="application/msword")
        return Resp(status=500)
    return h


def test_mg_retomada(ambiente, monkeypatch):
    mod = carregar("raspar_mg")
    links = {"u1": "https://x/ok", "u2": "https://x/falha", "u3": "", "u4": None,
             "u5": "https://x/a.docx"}
    pedidos_link = []
    h = mg_setup(mod, monkeypatch, ["u1", "u2", "u3", "u4", "u5", "u1"], links, pedidos_link)
    assert rodar(mod, monkeypatch, h)[0] == 0
    assert status(mod) == [
        ("u1", "sucesso"), ("u2", "erro"), ("u3", "sem_pdf"), ("u4", "erro"), ("u5", "sem_pdf")]

    # 2ª rodada: só os erros são pedidos, uma vez cada; o u2 usa o link do CSV
    pedidos_link.clear()
    _, sess = rodar(mod, monkeypatch, h)
    assert len(linhas(mod)) == 5  # nada mudou, nada gravado
    assert pedidos_link == ["u4"]
    assert [c for c in sess.calls if "discover" not in c] == ["https://x/falha"]

    shutil.rmtree(mod.BASE.pdfs)
    rodar(mod, monkeypatch, h)
    assert (mod.BASE.pdfs / "u1.pdf").exists() and len(linhas(mod)) == 5


def test_mg_disjuntor_ignora_erros_antigos(ambiente, monkeypatch):
    mod = carregar("raspar_mg")
    uuids = [f"u{i}" for i in range(25)]
    h = mg_setup(mod, monkeypatch, uuids, {u: "https://x/falha" for u in uuids})
    assert rodar(mod, monkeypatch, h)[0] == 1 and len(linhas(mod)) == 20
    # Os 20 que já davam erro não contam (e têm uma tentativa só): segue até o fim
    code, sess = rodar(mod, monkeypatch, h)
    assert code == 0 and len(linhas(mod)) == 25
    assert len([c for c in sess.calls if "discover" not in c]) == 20 + 5 * 3


def test_mg_lista_vazia_falha(ambiente, monkeypatch):
    mod = carregar("raspar_mg")
    assert rodar(mod, monkeypatch, mg_setup(mod, monkeypatch, [], {}))[0] == 1


def test_mg_limite(ambiente, monkeypatch):
    mod = carregar("raspar_mg")
    links = {u: "https://x/ok" for u in ["u1", "u2", "u3"]}
    h = mg_setup(mod, monkeypatch, list(links), links)
    assert rodar(mod, monkeypatch, h, "--limite", "2")[0] == 0
    assert [r["uuid"] for r in linhas(mod)] == ["u1", "u2"]


# --- SP ---


def sp_setup(mod, monkeypatch, ids, estado):
    itens = [{"Id": i, "Cids": [], "TipoAcao": "", "Tecnologia": ""} for i in ids]
    monkeypatch.setattr(
        mod, "fetch_page", lambda s, start, length=None: (itens if start == 0 else [], len(itens)))

    def h(url, kw):
        i = int(url.rsplit("/", 1)[-1])
        if estado.get(i) in ("ok", "nao_pdf"):
            conteudo = PDF if estado[i] == "ok" else b"<html>"
            inner = {"AnexoConteudo": {"Conteudo": base64.b64encode(conteudo).decode()},
                     "NomeArquivo": f"{i}.pdf"}
            return Resp(data={"ListaRetorno": json.dumps(inner)})
        if estado.get(i) == "404":
            return Resp(status=404)
        if estado.get(i) == "envelope":
            return Resp(data={"Sucesso": False, "Mensagem": "erro interno"})
        return Resp(status=500)
    return h


def test_sp_retomada(ambiente, monkeypatch):
    mod = carregar("raspar_sp")
    estado = {1: "ok", 2: "erro", 3: "nao_pdf", 4: "404", 5: "envelope"}
    h = sp_setup(mod, monkeypatch, [1, 2, 1, 3, 4, 5], estado)
    assert rodar(mod, monkeypatch, h)[0] == 0
    assert status(mod) == [
        ("1", "sucesso"), ("2", "erro"), ("3", "sem_pdf"), ("4", "sem_pdf"), ("5", "erro")]
    estado[5] = "404"
    assert linhas(mod)[0]["nome_arquivo"] == "1.pdf"

    _, sess = rodar(mod, monkeypatch, h)
    assert sess.calls == [mod.ANEXO_URL + "2", mod.ANEXO_URL + "5"]  # uma tentativa cada
    assert len(linhas(mod)) == 6

    estado[2] = "ok"
    rodar(mod, monkeypatch, h)
    assert status(mod)[-1] == ("2", "sucesso")

    shutil.rmtree(mod.BASE.pdfs)
    _, sess = rodar(mod, monkeypatch, h)
    assert len(sess.calls) == 2 and len(linhas(mod)) == 7
    assert linhas(mod)[0]["nome_arquivo"] == "1.pdf"
    assert not list(mod.BASE.pdfs.glob("*.tmp"))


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
    monkeypatch.setattr(mod, "get_title", lambda s, i, t: f"t{i}")
    base = mod.ID_MIN
    existentes = {base, base + 2, base + 150}  # lacuna > 100 depois do 3º
    code, sess = rodar(mod, monkeypatch, df_handler(existentes, fora={base + 1}))
    assert code == 0
    assert status(mod) == [(str(base), "sucesso"), (str(base + 1), "erro"), (str(base + 2), "sucesso")]
    # os 100 números depois do último PDF ficam fora do CSV

    # o erro vira sem_pdf (lacuna antes de um PDF, registrada); pulados não geram pedido
    code, sess = rodar(mod, monkeypatch, df_handler(existentes))
    assert code == 0
    assert status(mod)[-1] == (str(base + 1), "sem_pdf")
    assert not any(c.endswith(f"/{base}.pdf") for c in sess.calls)

    # 3ª rodada: a lacuna não é pedida de novo; só os 100 do fim
    _, sess = rodar(mod, monkeypatch, df_handler(existentes))
    assert not any(c.endswith(f"/{base + 1}.pdf") for c in sess.calls)
    assert len(sess.calls) == 100

    # clone novo: baixa de novo sem linhas novas
    shutil.rmtree(mod.BASE.pdfs)
    n = len(linhas(mod))
    code, sess = rodar(mod, monkeypatch, df_handler(existentes))
    assert code == 0 and len(linhas(mod)) == n and (mod.BASE.pdfs / f"{base}.pdf").exists()


def test_df_titulo_com_retry(ambiente):
    """O título vem da página /view com retry: uma falha passageira não o deixa vazio de vez."""
    mod = carregar("raspar_df")
    fila = [Resp(status=500), Resp(body=b"<html><h1> Nota 933 </h1></html>", ctype="text/html")]
    sess = FakeSession(lambda u, k: fila.pop(0))
    assert mod.get_title(sess, "933", 3) == "Nota 933"
    assert len(sess.calls) == 2


def test_df_titulo_de_pdf_ja_no_disco(ambiente, monkeypatch):
    """O PDF que já estava no disco (`ja_existia`) também ganha título; o do CSV não é pedido de novo."""
    mod = carregar("raspar_df")
    pedidos = []
    monkeypatch.setattr(mod, "get_title", lambda s, i, t: pedidos.append(i) or f"t{i}")
    base = mod.ID_MIN
    mod.BASE.pdfs.mkdir(parents=True)
    (mod.BASE.pdfs / f"{base}.pdf").write_bytes(PDF)
    rodar(mod, monkeypatch, df_handler({base}))
    assert linhas(mod)[0]["titulo"] == f"t{base}" and pedidos == [str(base)]

    shutil.rmtree(mod.BASE.pdfs)  # clone novo: baixa o PDF, mas o título vem do CSV
    rodar(mod, monkeypatch, df_handler({base}))
    assert pedidos == [str(base)]


def test_df_lacunas_entram_no_csv(ambiente, monkeypatch):
    mod = carregar("raspar_df")
    monkeypatch.setattr(mod, "get_title", lambda s, i, t: "")
    base = mod.ID_MIN
    rodar(mod, monkeypatch, df_handler({base, base + 3}))
    assert status(mod) == [
        (str(base), "sucesso"), (str(base + 1), "sem_pdf"),
        (str(base + 2), "sem_pdf"), (str(base + 3), "sucesso")]


def test_df_erro_nao_prova_lacuna(ambiente, monkeypatch):
    """Números sem PDF seguidos de um erro de rede não entram no CSV: podem ser o fim do acervo."""
    mod = carregar("raspar_df")
    monkeypatch.setattr(mod, "get_title", lambda s, i, t: "")
    base = mod.ID_MIN
    rodar(mod, monkeypatch, df_handler({base}, fora={base + 3}))
    assert status(mod) == [(str(base), "sucesso"), (str(base + 3), "erro")]


def df_semear(mod, ids, com_pdf):
    """Registra ids como baixados no CSV (e, com com_pdf, põe os PDFs no disco)."""
    mod.BASE.pdfs.mkdir(parents=True)
    for i in ids:
        _acervo.acrescentar_csv(mod.BASE, {"id": i, "status_download": "sucesso"})
        if com_pdf:
            (mod.BASE.pdfs / f"{i}.pdf").write_bytes(PDF)


def test_df_passa_do_antigo_teto(ambiente, monkeypatch):
    mod = carregar("raspar_df")
    monkeypatch.setattr(mod, "get_title", lambda s, i, t: "")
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
    assert status(mod) == [(str(mod.ID_MIN), "sucesso")]  # o sucesso antigo não vira sem_pdf


def test_df_sem_csv_e_sem_pdf_falha(ambiente, monkeypatch):
    mod = carregar("raspar_df")
    assert rodar(mod, monkeypatch, df_handler(set()))[0] == 1


def test_df_disjuntor(ambiente, monkeypatch):
    mod = carregar("raspar_df")
    fora = set(range(mod.ID_MIN, mod.ID_MIN + 50))
    assert rodar(mod, monkeypatch, df_handler(set(), fora=fora))[0] == 1
    assert len(linhas(mod)) == 20


# --- RN ---


def test_rn_nao_pdf_fica_erro(ambiente, monkeypatch):
    """Na JFRN a resposta que não é PDF é o servidor inteiro fora: erro, e para depois de 3."""
    mod = carregar("raspar_rn")
    itens = [{"id": i, "textoParecer": f"texto {i}"} for i in range(1, 6)]
    monkeypatch.setattr(mod, "listar_notas", lambda s, limite=None: itens)
    code, sess = rodar(mod, monkeypatch, lambda u, k: Resp(body=b"<html>", ctype="text/html"))
    assert code == 0
    assert {s for _, s in status(mod)} == {"erro"} and len(linhas(mod)) == 5
    assert len(sess.calls) == 3
    assert (mod.TEXTO_DIR / "jfrn_5.txt").read_text() == "texto 5"


# --- listagem vazia ---


@pytest.mark.parametrize("nome,func", [
    ("raspar_ce", "list_items"), ("raspar_rr", "listar_arquivos"),
    ("raspar_trf3", "build_items"), ("raspar_trf4_curitiba", "parse_lista"),
    ("raspar_trf4_londrina", "parse_lista"), ("raspar_trf4_telessaude", "parse_lista"),
    ("raspar_rn", "listar_notas"),
])
def test_lista_vazia_falha(ambiente, monkeypatch, nome, func):
    mod = carregar(nome)
    monkeypatch.setattr(mod, func, lambda *a, **k: [])
    assert rodar(mod, monkeypatch, lambda u, k: Resp())[0] == 1
