"""Sessão simulada e ambiente isolado para os testes dos raspadores (sem rede)."""

import csv
import importlib.util
import sys
from pathlib import Path

import pytest
import requests

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scrapers"))  # os raspadores importam o _acervo da própria pasta
sys.path.insert(0, str(REPO / "tests"))

import _acervo

PDF = b"%PDF-1.4 teste"


def carregar(nome):
    spec = importlib.util.spec_from_file_location(nome, REPO / f"scrapers/{nome}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Resp:
    def __init__(self, status=200, body=PDF, ctype="application/pdf", data=None, url="https://x/"):
        self.status_code = status
        self.content = body
        self.text = body.decode("latin-1")
        self.headers = {"content-type": ctype}
        self.url = url
        self._data = data

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code}", response=self)

    def iter_content(self, chunk_size=8192):
        yield self.content

    def json(self):
        if self._data is None:
            raise ValueError("sem JSON")
        return self._data

    def close(self):
        pass


class FakeSession:
    def __init__(self, handler):
        self.handler = handler
        self.headers = {}
        self.calls = []

    def request(self, method, url, **kw):
        self.calls.append(url)
        return self.handler(url, kw)

    def get(self, url, **kw):
        return self.request("GET", url, **kw)


def linhas(mod):
    with open(mod.BASE.csv, encoding=mod.BASE.codificacao) as f:
        return list(csv.DictReader(f))


@pytest.fixture
def ambiente(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("time.sleep", lambda s: None)
    monkeypatch.setattr(sys, "argv", ["raspador"])
    return tmp_path


def rodar(mod, monkeypatch, handler, *args):
    sess = FakeSession(handler)
    monkeypatch.setattr(_acervo, "criar_sessao", lambda base: sess)
    monkeypatch.setattr(sys, "argv", ["raspador", *args])
    return mod.main(), sess
