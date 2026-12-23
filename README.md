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
| 🏛️ SP | TJSP | 17.443 | 17.443 | 100% |
| 🏛️ RJ | TRF2 | 12.589 | 11.546 | 91,7% |
| 🏛️ TRF4 Telessaúde (inclui SC) | TRF4 / e-NatJus | 5.149 | 5.143 | 99,9% |
| 🏛️ MG | TJMG | 3.911 | 3.887 | 99,4% |
| 🏛️ DF | TJDFT | 3.213 | 3.213 | 100% |
| 🏛️ CE | TJCE | 2.452 | 2.451 | 99,96% |
| 🏛️ RN | JFRN | 550 | 0 | 0% (texto integral) |
| 🏛️ RR | TJRR | 199 | 199 | 100% |
| 🏛️ TRF4 Curitiba | TRF4 | 54 | 54 | 100% |
| 🏛️ TRF4 Londrina | TRF4 | 53 | 53 | 100% |
| | **Total** | **45.613** | **43.989** | **96,4%** |

Coleta das bases novas (CE, RN, RR e TRF4) em 23/12/2026.

### Observações por base

- **TRF3 (SP/MS):** `raspar_trf3.py` lê o acervo pela API pública do painel Power BI (2.899 itens em 23/12/2026: 2.706 notas técnicas e 193 complementares). O download não foi feito porque o site do TRF3 estava fora do ar; rode o script quando ele voltar.
- **RN (JFRN):** o servidor de PDFs (`judsaude.jfrn.jus.br`) redireciona todo acesso para a página inicial da JFRN. O raspador guarda o texto integral de cada nota, que a API devolve, em `output/rn_jfrn/textos/`, fora do git porque traz nome de paciente e número de processo. Quando o servidor voltar, rodar de novo baixa os PDFs.
- **SC (JFSC):** o portal antigo da JFSC redireciona para o TRF4, e as notas da JFSC estão na página "Notas Técnicas - Telessaúde e e-NatJus" do TRF4, coberta por `raspar_trf4_telessaude.py`.
- **CE (TJCE):** a lista vem do endpoint da tabela do portal, sem captcha. O acervo parou em 11/2025, quando o NatJus-CE passou a atender pelo e-NatJus do CNJ.
- **RR (TJRR):** os PDFs são imagens das páginas, sem camada de texto; para ler o conteúdo é preciso OCR.
- **TRF4 Telessaúde:** os metadados vêm da lista do TRF4 e da página pública de cada nota no e-NatJus (CID, conclusão, tipo de tecnologia). O raspador não guarda idade, sexo nem cidade do paciente, que aparecem nessa página.
- **Sites que recusam IP estrangeiro:** a página do TRF4 não respondeu a uma VM fora do Brasil; rode os raspadores do TRF4 de um IP brasileiro.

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

Todos os raspadores suportam **retomada automática**: se interrompidos, basta rodar novamente que continuam de onde pararam.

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

O código é distribuído sob a [licença MIT](LICENSE). Os raspadores de MG e DFT partiram dos repositórios da Mariana Püschel, também sob MIT. Os de CE, RN, RR, TRF3 e TRF4 (Curitiba, Londrina e Telessaúde) foram reescritos a partir dos raspadores que ela levantou para essas bases.
