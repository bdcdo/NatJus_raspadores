# NatJus Raspadores ⚖️📋

**Coleta automatizada de pareceres e notas técnicas dos NatJus de tribunais brasileiros**

---

## 📖 O que é o NatJus?

Os **NatJus** (Núcleos de Apoio Técnico do Judiciário) são órgãos que produzem **pareceres e notas técnicas** para auxiliar magistrados em decisões judiciais envolvendo saúde. Cada tribunal pode ter sua própria base de dados, com milhares de documentos sobre medicamentos, tratamentos e tecnologias em saúde.

Este projeto automatiza a coleta desses documentos a partir das bases próprias de cada tribunal, organizando metadados em CSVs e baixando os PDFs dos pareceres.

---

## 📊 Dados coletados

| Base | Tribunal | Documentos | PDFs baixados | Taxa de sucesso |
|------|----------|------------|---------------|-----------------|
| 🏛️ SP | TJSP | 24.370 | 24.369 | 99,99% |
| 🏛️ RJ | TRF2 | 12.550 | 11.639 | 92,7% |
| 🏛️ TRF4 Telessaúde (inclui SC) | TRF4 / e-NatJus | 5.149 | 5.143 | 99,9% |
| 🏛️ MG | TJMG | 4.735 | 4.637 | 97,9% |
| 🏛️ DF | TJDFT | 3.272 | 3.272 | 100% |
| 🏛️ CE | TJCE | 2.452 | 2.451 | 99,96% |
| 🏛️ RN | JFRN | 550 | 0 | 0% (texto integral) |
| 🏛️ RR | TJRR | 199 | 199 | 100% |
| 🏛️ TRF4 Curitiba | TRF4 | 54 | 54 | 100% |
| 🏛️ TRF4 Londrina | TRF4 | 53 | 53 | 100% |
| | **Total** | **53.384** | **51.817** | **97,1%** |

Coleta das bases novas (CE, RN, RR e TRF4) em 23/12/2026; SP, RJ, MG e DF coletadas de novo em 26/12/2026.

### Observações por base

- **TRF3 (SP/MS):** `raspar_trf3.py` lê o acervo pela API pública do painel Power BI (2.899 itens em 23/12/2026: 2.706 notas técnicas e 193 complementares). O download não foi feito porque o site do TRF3 estava fora do ar; rode o script quando ele voltar.
- **RN (JFRN):** o servidor de PDFs (`judsaude.jfrn.jus.br`) redireciona todo acesso para a página inicial da JFRN. O raspador guarda o texto integral de cada nota, que a API devolve, em `output/rn_jfrn/textos/`, fora do git porque traz nome de paciente e número de processo. Quando o servidor voltar, rodar de novo baixa os PDFs.
- **SC (JFSC):** o portal antigo da JFSC redireciona para o TRF4, e as notas da JFSC estão na página "Notas Técnicas - Telessaúde e e-NatJus" do TRF4, coberta por `raspar_trf4_telessaude.py`.
- **CE (TJCE):** a lista vem do endpoint da tabela do portal, sem captcha. O acervo parou em 11/2025, quando o NatJus-CE passou a atender pelo e-NatJus do CNJ.
- **DF (TJDFT):** o raspador testa os números das notas em sequência, a partir do 933, até achar 100 seguidos sem PDF. Na coleta de 26/12/2026 ele ainda parava num teto fixo, o nº 4800; entre 933 e 4800, 596 números não devolveram PDF, e o site não diz se são notas retiradas ou números nunca usados. Esses números ficam fora do CSV, então cada rodada os testa de novo.
- **RR (TJRR):** os PDFs são imagens das páginas, sem camada de texto; para ler o conteúdo é preciso OCR.
- **TRF4 Telessaúde:** os metadados vêm da lista do TRF4 e da página pública de cada nota no e-NatJus (CID, conclusão, tipo de tecnologia). O raspador não guarda idade, sexo nem cidade do paciente, que aparecem nessa página.
- **Sites que recusam IP estrangeiro:** a página do TRF4 não respondeu a uma VM fora do Brasil; rode os raspadores do TRF4 de um IP brasileiro.

### O que ficou faltando e por quê (situação em 26/12/2026)

| Base | O que falta | Por quê | Como resolver |
|------|-------------|---------|---------------|
| TRF3 | os 2.772 PDFs (e o CSV no git) | `www.trf3.jus.br` não responde desde 23/12/2026, nem de IP brasileiro (erro HTTP/2 na borda Akamai). O CSV fica fora do git porque liga cada nota ao nº do processo, processo SEI e vara | rodar `raspar_trf3.py` quando o site voltar; o CSV completo vai para o Drive |
| RN (JFRN) | os 550 PDFs | `judsaude.jfrn.jus.br` redireciona qualquer acesso para a página inicial da JFRN, também no navegador | o texto integral está em `textos/` (Drive); rodar `raspar_rn.py` de novo quando o servidor voltar ou pedir os PDFs à JFRN |
| RN (JFRN) | `data_emissao` em 348 das 550 notas | o texto das notas antigas não traz data reconhecível | ler a data no PDF, quando houver |
| CE (TJCE) | 1 PDF (id 519, trastuzumabe entansina) | o link da origem dá 404 | nenhum pelo raspador |
| TRF4 Telessaúde | 5 PDFs (ids 502339, 503911, 573932, 578143, 591229) | a página da nota no e-NatJus não tem link de PDF (`sem_pdf`) | rodar de novo depois: o raspador volta a tentar |
| TRF4 Telessaúde | 1 nota (id 16773, de 2020) | a nota não existe mais no e-NatJus, e o link antigo da lista não devolve PDF | nenhum pelo raspador |
| SC (JFSC) | separar as notas da JFSC | a página do TRF4 não diz de qual seção judiciária veio cada nota | nenhum pelo raspador |
| RR (TJRR) | notas anteriores à nº 1496 | o portal só publica as de 2025 em diante | pedido ao TJRR |
| RR (TJRR) | texto dos PDFs | os PDFs são imagens, sem camada de texto | OCR |
| SP (TJSP) | 1 PDF (id 776290920) | o anexo devolvido pela API não é PDF | nenhum pelo raspador |
| RJ (TRF2) | lista de pareceres de 2020 em diante | as páginas de ano 2020-2026 do TRF2 mostram "Pasta ou arquivo inválido." desde 26/12/2026; `raspar_rj.py` coleta os outros anos e termina com erro (código 1), apontando os anos sem nenhum PDF. Os PDFs desses anos foram baixados pelos links do CSV anterior, que continuam no ar, então pareceres novos publicados depois da coleta anterior não entraram | rodar `raspar_rj.py` quando o TRF2 consertar as páginas |
| RJ (TRF2) | 911 PDFs | o link do PDF não devolve o arquivo (404); já era assim na coleta anterior. Cada rodada tenta esses links de novo, com um pedido para cada | nenhum pelo raspador |
| MG (TJMG) | 74 PDFs | o repositório do TJMG responde erro 500 ao pedir o arquivo | rodar `raspar_mg.py` de novo depois: ele volta a tentar os itens com erro |
| MG (TJMG) | 24 documentos sem PDF | o item só tem Word, RTF ou a imagem da capa (JPEG); o raspador só aceita PDF | os 24 arquivos estão no Drive, em `mg_tjmg/outros/<uuid>.<ext>` |
| DF (TJDFT) | notas acima do nº 4800 | o raspador parava num teto fixo, o nº 4800; em 26/12/2026 os nºs 4801, 4802 e 4810 já devolviam PDF | rodar `raspar_df.py`: agora a busca só para depois de 100 números seguidos sem PDF |

### Onde estão os PDFs

Os PDFs e os textos da JFRN ficam fora do git, no Google Drive do projeto (`Meu Drive/Pesquisa/NatJus e judicialização da saúde/NatJus - documentos raspados/<base>/`), com a mesma estrutura de `output/`.

---

## 🚀 Instalação

Requer **Python 3.12+** e [uv](https://docs.astral.sh/uv/):

```bash
uv sync
```

---

## 💻 Como rodar

Cada raspador é um script independente. Rode a partir da **raiz do projeto**:

```bash
uv run python scrapers/raspar_sp.py    # São Paulo (TJSP)
uv run python scrapers/raspar_mg.py    # Minas Gerais (TJMG)
uv run python scrapers/raspar_rj.py    # Rio de Janeiro (TRF2)
uv run python scrapers/raspar_df.py    # Distrito Federal (TJDFT)
uv run python scrapers/raspar_ce.py    # Ceará (TJCE)
uv run python scrapers/raspar_rn.py    # Rio Grande do Norte (JFRN)
uv run python scrapers/raspar_rr.py    # Roraima (TJRR)
uv run python scrapers/raspar_trf3.py  # TRF3 (SP/MS)
uv run python scrapers/raspar_trf4_curitiba.py
uv run python scrapers/raspar_trf4_londrina.py
uv run python scrapers/raspar_trf4_telessaude.py
```

Todos os raspadores suportam **retomada automática**: se interrompidos, basta rodar novamente que continuam de onde pararam. O CSV versionado não basta para pular um item: o raspador só pula o que está marcado como baixado **e** tem o PDF no disco, então num clone novo ele baixa os PDFs de novo (ou traga-os do Drive antes).

Todos aceitam `--limite N` para testar com poucos itens. O script termina com código 1 quando a listagem vem vazia ou um pedido dela falha (site fora do ar ou com outra estrutura) e quando para depois de 20 erros seguidos. Listagem com menos itens do que o site informa só gera aviso.

---

## 📁 Estrutura do output

```
output/
├── sp_tjsp/
│   ├── metadados.csv     # Metadados de todos os pareceres
│   └── pdfs/             # PDFs baixados (~17k arquivos)
├── mg_tjmg/
├── rj_trf2/
├── df_tjdft/
├── ce_tjce/
├── rn_jfrn/
│   ├── metadados.csv
│   ├── pdfs/
│   └── textos/           # texto integral das notas (fora do git)
├── rr_tjrr/
├── trf3/
├── trf4_curitiba/
├── trf4_londrina/
└── trf4_telessaude/
```

Cada pasta tem `metadados.csv` e `pdfs/`.

Os **CSVs são versionados** no repositório. Os PDFs são excluídos via `.gitignore` por serem muito grandes (~20GB+), assim como os textos da JFRN.

Cada CSV contém pelo menos as colunas: `id`, `titulo`, `url_pdf`, `caminho_local`, `status_download`. Colunas extras variam por base (ex: `cid`, `doenca`, `tecnologia`).

---

## 🔧 Criando novos raspadores

Consulte o [`AGENTS.md`](AGENTS.md) para as convenções de padronização — nomes de funções, colunas CSV obrigatórias, padrões técnicos e modelo de referência.

---

## 📦 Dependências

- [requests](https://docs.python-requests.org/) — cliente HTTP
- [beautifulsoup4](https://www.crummy.com/software/BeautifulSoup/) — parsing de HTML

---

## 👥 Equipe

- [Bruno Oliveira](https://github.com/bdcdo)
- [Mariana Püschel](https://github.com/mapuschel)

---

## Licença

O código é distribuído sob a [licença MIT](LICENSE). Os raspadores de MG e DFT partiram dos repositórios da Mariana Püschel, também sob MIT. Os de RN, RR, TRF3 e TRF4 (Curitiba, Londrina e Telessaúde) foram reescritos a partir dos raspadores que ela levantou para essas bases.
