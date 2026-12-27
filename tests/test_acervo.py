"""Testes do módulo comum (_acervo): política de falha, pedidos e CSV, sem rede."""

import ast

import _acervo
import _trf4
import pytest
import requests
from conftest import PDF, REPO, FakeSession, Resp


@pytest.fixture(autouse=True)
def sem_espera(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)


def sessao(*respostas):
    fila = list(respostas)

    def h(url, kw):
        r = fila.pop(0)
        if isinstance(r, Exception):
            raise r
        return r
    return FakeSession(h)


@pytest.mark.parametrize("resposta,esperado,pedidos", [
    (Resp(), "sucesso", 1),
    (Resp(status=404), "sem_pdf", 1),  # 4xx: definitivo, sem repetir
    (Resp(status=410), "sem_pdf", 1),
    (Resp(status=403), "erro", 3),  # bloqueio: conta no disjuntor
    (Resp(body=b"<html>", ctype="text/html"), "sem_pdf", 1),  # não é PDF
    (Resp(status=500), "erro", 3),
    (Resp(status=429), "erro", 3),  # 429 pede nova tentativa
    (requests.ConnectionError("fora"), "erro", 3),
])
def test_baixar_pdf_politica(tmp_path, resposta, esperado, pedidos):
    sess = sessao(*[resposta] * 3)
    assert _acervo.baixar_pdf(sess, "https://x/a", tmp_path / "a.pdf") == esperado
    assert len(sess.calls) == pedidos
    assert (tmp_path / "a.pdf").exists() == (esperado == "sucesso")
    assert not list(tmp_path.glob("*.tmp"))


def test_baixar_pdf_tentativa_unica_e_nao_pdf_como_erro(tmp_path):
    sess = sessao(Resp(status=500))
    assert _acervo.baixar_pdf(sess, "u", tmp_path / "a.pdf", tentativas=1) == "erro"
    assert len(sess.calls) == 1
    sess = sessao(Resp(body=b"<html>"))
    assert _acervo.baixar_pdf(sess, "u", tmp_path / "a.pdf", nao_pdf="erro") == "erro"


def test_baixar_pdf_ja_existia_sem_pedido(tmp_path):
    (tmp_path / "a.pdf").write_bytes(PDF)
    sess = sessao()
    assert _acervo.baixar_pdf(sess, "u", tmp_path / "a.pdf") == "ja_existia"
    assert sess.calls == []


def test_pedir_nao_repete_4xx(tmp_path):
    sess = sessao(Resp(status=404))
    with pytest.raises(requests.HTTPError) as exc:
        _acervo.pedir(sess, "u")
    assert _acervo.e_definitiva(exc.value) and len(sess.calls) == 1

    sess = sessao(Resp(status=500), Resp(status=500), Resp(data={"ok": 1}))
    assert _acervo.pedir(sess, "u", como_json=True) == {"ok": 1}
    assert len(sess.calls) == 3

    sess = sessao(*[Resp(status=503)] * 3)
    with pytest.raises(requests.RequestException) as exc:
        _acervo.pedir(sess, "u")
    assert not _acervo.e_definitiva(exc.value)


def base(tmp_path):
    return _acervo.Base(nome="X", pasta=tmp_path / "x", colunas=["id", "caminho_local",
                        "status_download"], user_agent="teste")


def test_coleta_reconferir_e_gravacao(tmp_path, monkeypatch):
    b = base(tmp_path)
    monkeypatch.setattr(_acervo, "criar_sessao", lambda base: FakeSession(None))
    coleta = _acervo.Coleta(b, "doc", [])
    for item_id, st in [("1", "sem_pdf"), ("2", "erro"), ("3", "sucesso")]:
        coleta.registrar({"id": item_id, "caminho_local": ""}, st)
    coleta.registrar({"id": "2", "caminho_local": ""}, "erro")  # repetido: sem linha nova
    assert len(b.csv.read_text().splitlines()) == 4  # cabeçalho + 3

    # Nova rodada: sem_pdf pulado; erro com uma tentativa; sucesso sem PDF no disco volta
    coleta = _acervo.Coleta(b, "doc", [])
    itens = [{"id": i} for i in ("1", "2", "3", "3")]
    assert [e["id"] for e in coleta.itens(itens)] == ["2", "3"]
    assert coleta.tentativas("2") == 1 and coleta.tentativas("3") == 3

    coleta = _acervo.Coleta(b, "doc", ["--reconferir", "--limite", "2"])
    assert [e["id"] for e in coleta.itens(itens)] == ["1", "2"]


def test_limite_zero_recusado(tmp_path):
    with pytest.raises(SystemExit):
        _acervo.Coleta(base(tmp_path), "doc", ["--limite", "0"])


def test_coleta_caminho_local(tmp_path, monkeypatch):
    b = base(tmp_path)
    monkeypatch.setattr(_acervo, "criar_sessao", lambda base: FakeSession(None))
    coleta = _acervo.Coleta(b, "doc", [])
    entrada = {"id": "7", "caminho_local": ""}
    coleta.registrar(entrada, "sucesso")
    assert entrada["caminho_local"] == (b.pdfs / "7.pdf").as_posix()
    assert coleta.concluir() == 0


def test_sessao_respeita_intervalo(monkeypatch):
    esperas = []
    monkeypatch.setattr("time.sleep", esperas.append)
    monkeypatch.setattr(requests.Session, "request", lambda self, *a, **k: Resp())
    s = _acervo.Sessao("teste", intervalo=10)
    s.get("u")
    s.get("u")
    assert len(esperas) == 1 and 9 < esperas[0] <= 10
    assert s.headers["User-Agent"] == "teste"


def test_limpar_e_gravar_arquivo(tmp_path):
    assert _acervo.limpar(" a\xa0\xa0b\n\tc ") == "a b c"
    assert _acervo.limpar(None) == ""
    _acervo.gravar_arquivo(b"x", tmp_path / "a.txt")
    assert (tmp_path / "a.txt").read_bytes() == b"x" and not list(tmp_path.glob("*.tmp"))


@pytest.mark.parametrize("href,url", [
    (" /trf4/upload/jfpr/2019/12/ÁCIDO ZOLEDRÔNICO.pdf ",
     "https://www.trf4.jus.br/trf4/upload/jfpr/2019/12/%C3%81CIDO%20ZOLEDR%C3%94NICO.pdf"),
    ("upload/jfpr/2020/05/Ca?psula.pdf",  # "?" é caractere perdido, não query string
     "https://www.trf4.jus.br/trf4/upload/jfpr/2020/05/Ca%3Fpsula.pdf"),
    ("upload/jfpr/2020/05/Ca\u0301psula.pdf",  # NFC
     "https://www.trf4.jus.br/trf4/upload/jfpr/2020/05/C%C3%A1psula.pdf"),
])
def test_trf4_build_pdf_url(href, url):
    assert _trf4.build_pdf_url(href) == url


def test_trf4_id_nao_depende_da_correcao_da_url():
    sem_correcao = _trf4.build_pdf_url("upload/jfpr/2020/05/NT 01 Ca?psula.pdf")
    corrigida = sem_correcao.replace("%3F", "%CC%81")
    assert _trf4.id_do_upload(sem_correcao) == _trf4.id_do_upload(corrigida) == "2020-05-nt_01_capsula"


def funcoes(arquivo) -> dict[str, str]:
    """Funções do módulo: nome -> argumentos e corpo sem a docstring, para achar cópias renomeadas."""
    resultado = {}
    for no in ast.parse(arquivo.read_text(encoding="utf-8")).body:
        if isinstance(no, ast.FunctionDef):
            corpo = no.body[1:] if ast.get_docstring(no) is not None else no.body
            resultado[no.name] = ast.dump(no.args) + ast.dump(ast.Module(body=corpo, type_ignores=[]))
    return resultado


def test_raspadores_nao_repetem_helpers():
    """Helper repetido entre raspadores vai para _acervo.py ou _trf4.py (AGENTS.md)."""
    pasta = REPO / "scrapers"
    comuns = funcoes(pasta / "_acervo.py") | funcoes(pasta / "_trf4.py")
    vistos = {corpo: f"_acervo/_trf4.{nome}" for nome, corpo in comuns.items()}
    for arquivo in sorted(pasta.glob("raspar_*.py")):
        for nome, corpo in funcoes(arquivo).items():
            assert nome not in comuns, f"{arquivo.name} redefine {nome}, que já é comum"
            assert corpo not in vistos, f"{arquivo.name}.{nome} repete {vistos[corpo]}"
            vistos[corpo] = f"{arquivo.stem}.{nome}"
