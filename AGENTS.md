# Convenções para Raspadores NatJus

Guia de padronização para criar novos raspadores neste projeto. Seguir estas convenções garante consistência, facilita manutenção e permite retomada automática em caso de interrupção.

## Estrutura de arquivos

```
scrapers/_acervo.py                    # Módulo comum (download, CSV, retomada)
scrapers/_trf4.py                      # Peças comuns aos raspadores do portal do TRF4
scrapers/raspar_{sigla_estado}.py      # Script do raspador
output/{sigla}_{tribunal}/metadados.csv # Metadados coletados
output/{sigla}_{tribunal}/pdfs/         # PDFs baixados
```

Exemplos:
- `scrapers/raspar_sp.py` -> `output/sp_tjsp/`
- `scrapers/raspar_rj.py` -> `output/rj_trf2/`
- `scrapers/raspar_mg.py` -> `output/mg_tjmg/`

## O módulo comum: `scrapers/_acervo.py`

Tudo o que não é da base fica no `_acervo.py`, igual para todas: sessão HTTP, download do PDF, CSV incremental, retomada, disjuntor, argumentos (`--limite`, `--reconferir`), códigos de saída e log final. Um raspador declara a sua `Base` e escreve só a listagem e a montagem das entradas:

```python
from _acervo import Base, Coleta, log, pedir

BASE = Base(
    nome="TJXX",                                   # aparece nas mensagens
    pasta=Path("output/xx_tjxx"),
    user_agent="NatJus-XX-Scraper/1.0 (pesquisa academica)",
    colunas=["id", "titulo", "url_pdf", "caminho_local", "status_download"],
    # opcionais: coluna_id, codificacao, intervalo, headers, nome_pdf
)


def main() -> int:
    coleta = Coleta(BASE, __doc__)
    entradas = listar(coleta.sessao, coleta.limite)   # da base
    if not entradas:
        coleta.falhar("A listagem veio vazia: o portal mudou ou está fora do ar.")
    for entrada in coleta.itens(entradas):            # tira repetidos, aplica --limite, pula os resolvidos
        coleta.baixar(entrada, entrada["url_pdf"])    # baixa, registra no CSV, conta no disjuntor
    return coleta.concluir()


if __name__ == "__main__":
    sys.exit(main())
```

| Peça | Para quê |
|------|----------|
| `pedir(session, url, ...)` | Pedido da listagem com retry (`como_json=True` devolve o JSON). Não repete a falha definitiva (4xx) |
| `baixar_pdf(session, url, caminho, ...)` | Download com retry, `.tmp` e renomeação, conferência de `%PDF`; devolve o status |
| `gravar_pdf(conteudo, caminho)` | Grava um PDF que já veio em memória (base64 do TJSP) |
| `gravar_arquivo(conteudo, caminho)` | Escrita atômica (`.tmp` e renomeação) de qualquer arquivo (textos da JFRN) |
| `limpar(texto)` | Junta os espaços (quebras de linha, `\xa0`) num só e apara as pontas |
| `Coleta.itens(entradas)` | Os itens a processar; aceita gerador (a listagem que pagina enquanto baixa, como no MG) |
| `Coleta.obter(entrada, url)` | `baixar_pdf` com o caminho e as tentativas do item, sem registrar (para a base que mexe na entrada antes) |
| `Coleta.baixar(entrada, url)` | `obter` + `registrar`; sem URL, `sem_pdf` |
| `Coleta.pular(id)` | Se a retomada pula o item (para a base que não usa `itens`, como o TJDFT) |
| `Coleta.registrar(entrada, status)` | CSV (só se o status mudou), contagem, log e disjuntor |
| `Coleta.falhar(motivo)` | Falha da rodada: o script termina com código 1 |
| `Coleta.tentativas(id)` | 1 para o item que já estava com erro, 3 para os outros |

Os três raspadores do portal do TRF4 (Curitiba, Londrina, Telessaúde) usam também o `_trf4.py`: `conteudo_da_pagina` (pede a página, decodifica ISO-8859-1 e devolve o `divConteudo`), `build_pdf_url` (caminho do PDF em UTF-8), `id_do_upload` e `ano_mes_do_upload`.

O que é da base continua no raspador: paginação, parsing, colunas extras, o nome do PDF (`nome_pdf`) e os casos especiais (URLs candidatas do TRF2, sondagem por número do TJDFT, base64 do TJSP, texto integral da JFRN, página do e-NatJus na Telessaúde, interrogações nos nomes de Londrina, painel Power BI do TRF3). Os testes importam o módulo da mesma pasta (`tests/conftest.py`).

## CSV — colunas mínimas obrigatórias

Toda base deve ter pelo menos estas colunas no CSV:

```
id, titulo, url_pdf, caminho_local, status_download
```

- `id`: Identificador único do item na base de origem
- `titulo`: Título ou descrição do parecer/nota técnica
- `url_pdf`: URL de onde o PDF foi baixado
- `caminho_local`: Caminho relativo do PDF salvo (vazio se falhou)
- `status_download`: `sucesso`, `erro`, `ja_existia`, ou `sem_pdf`

Colunas extras por base são incentivadas:

| Coluna | Quando usar |
|--------|-------------|
| `cid` | Quando a base fornece código CID |
| `doenca` | Descrição da doença/condição |
| `data_emissao` | Data de emissão do parecer |
| `resumo` | Resumo/abstract do documento |
| `tecnologia` | Medicamento ou tecnologia em saúde |
| `tipo_acao` | Tipo de ação judicial |
| `ano` | Ano do parecer |
| `numero_parecer` | Número oficial do parecer |

## Padrões técnicos

O `_acervo.py` já aplica estes padrões; não os reimplemente no raspador.

- **HTTP:** `requests.Session` com User-Agent descritivo (`NatJus-{ESTADO}-Scraper/1.0 (pesquisa academica)`), nunca o de um navegador. O TJDFT e o TJSP aceitam o descritivo (conferido em 26/12/2026).
- **Ritmo:** a sessão espera `intervalo` segundos (padrão 0,5; 1,0 no TJSP) entre dois pedidos, em qualquer parte do raspador. Não ponha `time.sleep` no raspador.
- **Retry:** 3 tentativas, com espera de 2 s e 4 s, timeout de 30 s. 4xx (menos 401, 403, 407, 408 e 429) não é repetido.
- **Download:** stream para `.tmp`, conferência de `%PDF`, renomeação. A retomada confia no PDF que está no disco.
- **Logging:** `log` do `_acervo` (`log.info()`, `log.warning()`, `log.error()`), nunca `print()`.
- **Caminhos:** `pathlib.Path`, relativos à raiz do projeto (a `Base` monta `pdfs/` e `metadados.csv` a partir de `pasta`).

## Retomada e falhas

- O CSV é incremental: linha nova só quando o status de um id muda, e a última linha de cada id é a que vale.
- A retomada pula o id `sucesso`/`ja_existia` cujo PDF está no disco (os CSVs vão para o git, os PDFs não: num clone novo, o raspador baixa tudo de novo) e o id `sem_pdf`. `--reconferir` devolve os `sem_pdf` à fila.
- **Falha definitiva do item:** resposta 4xx (menos 401, 403 e 407, que são bloqueio ou autenticação e podem atingir a coleta inteira, e 408 e 429, que pedem espera) e resposta que não é PDF viram `sem_pdf`, com um pedido só. Exceção: na JFRN a resposta que não é PDF é o servidor inteiro redirecionando para a home, falha temporária; lá ela é `erro` (`nao_pdf=ERRO`), e o raspador deixa de pedir PDFs depois de 3 seguidas, mas continua salvando os textos.
- **Falha do portal:** erro 5xx ou de rede é `erro`. O item que já estava com `erro` ganha uma tentativa só, reaproveitando o que o CSV já tem (no MG, o link do PDF), e não conta para o disjuntor.
- **Disjuntor:** 20 erros seguidos em itens que não estavam com erro param a coleta (portal fora do ar), com código 1.
- **Listagem vazia é site quebrado ou mudado**, não acervo vazio: `coleta.falhar(...)` e código 1 (no TRF2, cada página de ano passado sem PDF; no TJDFT, a busca que para antes do maior número já baixado). Listagem com menos itens do que o site informa só gera aviso.
- TJDFT: os números sem PDF entre dois PDFs entram no CSV como `sem_pdf`; os 100 números depois do último PDF ficam fora do CSV e são testados em toda rodada (é ali que aparecem as notas novas).

## Definição de pronto da área

A área de coleta está pronta, e uma sessão nova não precisa reabri-la, quando:

1. todo raspador usa o `_acervo.py` e não reimplementa download, CSV, retomada, disjuntor, retry, pausa ou argumentos;
2. a política acima vale em todas as bases, e a exceção de uma base está escrita aqui, com o motivo;
3. uma segunda rodada sem mudança na origem não grava linha nova e só pede: a listagem, os itens com `erro` (uma vez cada) e, no TJDFT, os 100 números depois do último PDF;
4. `uv run --with pytest pytest tests/ -q` e `uvx ruff check scrapers/ tests/` passam, e cada regra nova tem teste em `tests/test_acervo.py` (módulo) ou `tests/test_retomada.py` (base);
5. nenhum helper se repete entre raspadores: o que serve a dois ou mais vai para o `_acervo.py` (ou para o `_trf4.py`, se é só do portal do TRF4). O teste `test_raspadores_nao_repetem_helpers` recusa a função comum redefinida num raspador e a função copiada com o mesmo corpo em dois arquivos;
6. o que falta coletar está na tabela "O que ficou faltando" do README, com a causa e o que resolveria.

Mudança de política (o que é falha definitiva, o que a retomada pula) é decisão do Bruno: muda aqui, no `_acervo.py` e nos testes, num PR só.

## O que NÃO padronizar

Cada base tem sua própria estrutura. Estas coisas variam e devem ser implementadas conforme necessário:

- Lógica de paginação (offset, page number, cursor, etc.)
- Parsing de HTML/JSON específico do site
- Campos de metadados extras além dos obrigatórios
- Tratamento de edge cases (base64, tokens dinâmicos, bundles, etc.)
- Uso de Playwright vs requests (depende do anti-scraping da base)

## Como rodar

```bash
uv run python scrapers/raspar_{estado}.py [--limite N] [--reconferir]
```

Testes (sessão simulada, sem rede):

```bash
uv run --with pytest pytest tests/ -q
```

Os scripts usam caminhos relativos ao diretório raiz do projeto. Sempre rodar a partir da raiz.

## Modelo de referência

`scrapers/raspar_ce.py` é o raspador mais simples sobre o `_acervo.py` (uma listagem, um PDF por item). Para casos especiais, veja `raspar_rj.py` (URLs candidatas, anos vazios), `raspar_mg.py` (listagem como gerador) e `raspar_df.py` (sondagem por número).
