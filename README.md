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
| 🏛️ RJ | TRF2 | 12.550 | 11.807 | 94,1% |
| 🏛️ TRF4 Telessaúde (inclui SC) | TRF4 / e-NatJus | 5.149 | 5.143 | 99,9% |
| 🏛️ MG | TJMG | 4.735 | 4.637 | 97,9% |
| 🏛️ DF | TJDFT | 3.328 | 3.328 | 100% |
| 🏛️ CE | TJCE | 2.452 | 2.451 | 99,96% |
| 🏛️ RN | JFRN | 550 | 0 | 0% (texto integral) |
| 🏛️ RR | TJRR | 199 | 199 | 100% |
| 🏛️ TRF4 Curitiba | TRF4 | 54 | 54 | 100% |
| 🏛️ TRF4 Londrina | TRF4 | 53 | 53 | 100% |
| | **Total** | **53.440** | **52.041** | **97,4%** |

Coleta das bases novas (CE, RN, RR e TRF4) em 23/12/2026; SP, RJ, MG e DF coletadas de novo em 26/12/2026 (as notas do DF acima do nº 4800 numa segunda rodada, no mesmo dia). Em 27/12/2026 os itens com erro foram pedidos de novo, uma vez cada, para a política de `sem_pdf` (ver "Como rodar"); 168 PDFs do RJ vieram nessa rodada.

### Observações por base

- **TRF3 (SP/MS):** `raspar_trf3.py` lê o acervo pela API pública do painel Power BI (2.899 itens em 23/12/2026: 2.706 notas técnicas e 193 complementares). O download não foi feito porque o site do TRF3 estava fora do ar; rode o script quando ele voltar.
- **RN (JFRN):** o servidor de PDFs (`judsaude.jfrn.jus.br`) redireciona todo acesso para a página inicial da JFRN. O raspador guarda o texto integral de cada nota, que a API devolve, em `output/rn_jfrn/textos/`, fora do git porque traz nome de paciente e número de processo. Quando o servidor voltar, rodar de novo baixa os PDFs.
- **SC (JFSC):** o portal antigo da JFSC redireciona para o TRF4, e as notas da JFSC estão na página "Notas Técnicas - Telessaúde e e-NatJus" do TRF4, coberta por `raspar_trf4_telessaude.py`.
- **CE (TJCE):** a lista vem do endpoint da tabela do portal, sem captcha. O acervo parou em 11/2025, quando o NatJus-CE passou a atender pelo e-NatJus do CNJ.
- **DF (TJDFT):** o raspador testa os números das notas em sequência, a partir do 933, até achar 100 seguidos sem PDF. Em 26/12/2026 a última nota era a nº 4947; entre 933 e 4947, 687 números não devolveram PDF, e o site não diz se são notas retiradas ou números nunca usados. Desde 27/12/2026 esses números ficam no CSV como `sem_pdf` (não contam na tabela acima) e não são testados de novo; os 100 números depois da última nota ficam fora do CSV e são testados em toda rodada. O título vem da página `/view` de cada nota, com três tentativas (uma, se a nota já estava com erro); se ela falhar mesmo assim, a nota fica `sucesso` com o título vazio, e a retomada não o pede de novo (em 27/12/2026, nenhuma das 3.328 notas estava assim; para refazer, apague as linhas da nota no CSV e o PDF).
- **RR (TJRR):** os PDFs são imagens das páginas, sem camada de texto; para ler o conteúdo é preciso OCR.
- **TRF4 Telessaúde:** os metadados vêm da lista do TRF4 e da página pública de cada nota no e-NatJus (CID, conclusão, tipo de tecnologia). O raspador não guarda idade, sexo nem cidade do paciente, que aparecem nessa página.
- **Sites que recusam IP estrangeiro:** a página do TRF4 não respondeu a uma VM fora do Brasil; rode os raspadores do TRF4 de um IP brasileiro.

### O que ficou faltando e por quê (situação em 26/12/2026)

| Base | O que falta | Por quê | Como resolver |
|------|-------------|---------|---------------|
| TRF3 | os 2.772 PDFs (e o CSV no git) | `www.trf3.jus.br` não responde desde 23/12/2026, nem de IP brasileiro (erro HTTP/2 na borda Akamai). O CSV fica fora do git porque liga cada nota ao nº do processo, processo SEI e vara | rodar `raspar_trf3.py` quando o site voltar; o CSV completo vai para o Drive |
| RN (JFRN) | os 550 PDFs | `judsaude.jfrn.jus.br` redireciona qualquer acesso para a página inicial da JFRN, também no navegador | o texto integral está em `textos/` (Drive); rodar `raspar_rn.py` de novo quando o servidor voltar ou pedir os PDFs à JFRN |
| RN (JFRN) | `data_emissao` em 348 das 550 notas | o texto das notas antigas não traz data reconhecível | ler a data no PDF, quando houver |
| CE (TJCE) | 1 PDF (id 519, trastuzumabe entansina) | o link da origem dá 404 (`sem_pdf`) | nenhum pelo raspador |
| TRF4 Telessaúde | 5 PDFs (ids 502339, 503911, 573932, 578143, 591229) | a página da nota no e-NatJus não tem link de PDF (`sem_pdf`) | rodar com `--reconferir` para pedir de novo |
| TRF4 Telessaúde | 1 nota (id 16773, de 2020) | a nota não existe mais no e-NatJus, e o link antigo da lista não devolve PDF (`sem_pdf`) | nenhum pelo raspador |
| SC (JFSC) | separar as notas da JFSC | a página do TRF4 não diz de qual seção judiciária veio cada nota | nenhum pelo raspador |
| RR (TJRR) | notas anteriores à nº 1496 | o portal só publica as de 2025 em diante | pedido ao TJRR |
| RR (TJRR) | texto dos PDFs | os PDFs são imagens, sem camada de texto | OCR |
| SP (TJSP) | 1 PDF (id 776290920) | o anexo devolvido pela API não é PDF (`sem_pdf`) | nenhum pelo raspador |
| RJ (TRF2) | lista de pareceres de 2020 em diante | as páginas de ano 2020-2026 do TRF2 mostram "Pasta ou arquivo inválido." desde 26/12/2026; `raspar_rj.py` coleta os outros anos e termina com erro (código 1), apontando os anos sem nenhum PDF. Os PDFs desses anos foram baixados pelos links do CSV anterior, que continuam no ar, então pareceres novos publicados depois da coleta anterior não entraram | rodar `raspar_rj.py` quando o TRF2 consertar as páginas |
| RJ (TRF2) | 743 PDFs | o link do PDF responde 404 (`sem_pdf`); já era assim na coleta anterior. Dos 911 erros antigos, 194 eram link com a grafia errada na listagem (ano com zero à esquerda, espaços antes de `.pdf`); o raspador agora tenta também a grafia corrigida, e 168 deles vieram em 27/12/2026 | nenhum pelo raspador |
| MG (TJMG) | 74 PDFs | o repositório do TJMG responde erro 500 ao pedir o arquivo (de novo em 27/12/2026) | rodar `raspar_mg.py` de novo depois: ele volta a tentar os itens com erro, um pedido para cada |
| MG (TJMG) | 24 documentos sem PDF | o item só tem Word, RTF ou a imagem da capa (JPEG); o raspador só aceita PDF (`sem_pdf`) | os 24 arquivos estão no Drive, em `mg_tjmg/outros/<uuid>.<ext>` |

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

O item cujo link responde 4xx (404, 410...; 401 e 403, que costumam ser bloqueio, contam como erro) ou devolve algo que não é PDF fica como `sem_pdf` e não é pedido de novo; `--reconferir` pede esses itens outra vez. O item com erro do servidor (5xx) ou de rede fica como `erro` e é tentado de novo em toda rodada, uma vez. A exceção é a JFRN, cujo servidor de PDFs redireciona tudo para a home: lá a resposta que não é PDF continua `erro`. As regras estão no [`AGENTS.md`](AGENTS.md), e a máquina comum dos raspadores, em `scrapers/_acervo.py`.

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

Consulte o [`AGENTS.md`](AGENTS.md): um raspador novo declara a sua base e escreve só a listagem e a montagem das entradas; download, CSV, retomada e disjuntor vêm do módulo comum `scrapers/_acervo.py`.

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

O código é distribuído sob a [licença MIT](LICENSE). Os raspadores de MG e DFT partiram dos repositórios da Mariana Püschel, também sob MIT; parte desse código (download, retomada) passou para o módulo comum `scrapers/_acervo.py` em 27/12/2026, e as peças repetidas dos raspadores do TRF4, para `scrapers/_trf4.py`. Os de RN, RR, TRF3 e TRF4 (Curitiba, Londrina e Telessaúde) foram reescritos a partir dos raspadores que ela levantou para essas bases.
