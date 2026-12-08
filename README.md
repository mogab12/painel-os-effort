# Painel MEH — OS e indicadores da Engenharia Clínica (Effort)

Painel web que lê o Effort (Globalthings), guarda os dados num SQLite e mostra a fila de OS de cada técnico, os indicadores do mês, os indicadores por equipamento e o histórico dos cadastros. Só lê o Effort; nunca altera nada lá. Só mostra dados: as decisões ficam com a equipe.

![Arquitetura](docs/arquitetura.png)

Os números do desenho são a ordem em que os dados passam: **1** coleta do Effort, **2** gravação em `dados/`, **3** regras e cálculos, **4** o que a equipe vê. Fonte editável: [docs/arquitetura.dot](docs/arquitetura.dot).

## Primeiros 15 minutos

```bash
python -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt pytest
python -m painel.coletar --demo     # 1. cria dados fictícios (não acessa o Effort)
streamlit run app.py                # 2. abre o painel em http://localhost:8501
pytest                              # 3. roda os testes (cada teste é um exemplo de regra)
```

4. Abra `regras.yaml`, mude a facilidade de uma pendência, recarregue a página e veja a OS mudar de grupo na Fila.
5. Use o desenho acima e a tabela abaixo para achar o arquivo de cada parte.

Para usar com o Effort de verdade, copie `.env.example` para `.env` e preencha o usuário de serviço. Instalação no servidor e cuidados: [docs/OPERACAO.md](docs/OPERACAO.md).

## Scripts

| Script | Recebe | Faz | Devolve | Ligado a |
|---|---|---|---|---|
| `app.py` | `.env` (senha, flags) | monta o menu e chama a página escolhida | o painel no navegador | `paginas/*.py` |
| `paginas/fila.py` | `painel.db` | fila de OS por técnico, gráficos, filtros, botão "Atualizar agora" | página Fila de OS, CSV | `regras.py`, `coletar.py` |
| `painel/coletar.py` | `.env` (usuário do Effort) | roda uma coleta de OS e grava (`--demo`: dados fictícios) | linhas novas em `painel.db` | `coletor.py`, `banco.py`, `demo.py` |
| `painel/coletor.py` | site do Effort | navega como uma pessoa (Playwright) e lê a grade de OS e os prazos | tabela de OS abertas e pendentes | usado por `coletar.py` e `snapshot.py` |
| `painel/regras.py` | OS coletadas + `regras.yaml` | classifica quem age, facilidade, idade, prazo e duplicidade | OS classificadas | `fila.py`, `emails.py` |
| `painel/banco.py` | dados lidos | cria e lê as tabelas do SQLite, trava para não haver duas coletas juntas | `dados/painel.db` | todos os que leem ou gravam dados |
| `painel/snapshot.py` | site do Effort | registro mensal: exporta cadastros e lê o detalhe das OS fechadas | tabelas `hist_*`, Excel em `dados/snapshots/` | `diff.py`, `pastas.py`, `banco.py` |
| `painel/diff.py` | dois registros de um cadastro | compara: o que entrou, saiu e mudou | lista de mudanças | `snapshot.py` |
| `painel/pastas.py` | `painel.db` | monta uma pasta HTML por equipamento e por OS | zip de pastas | `aba_historico.py`, `historico_os.py` |
| `painel/alertas.py` | cadastros + `alertas.yaml` | confere contratos e qualidade do cadastro | tabelas de alerta | `aba_historico.py` |
| `painel/indicadores.py` | cópia do `painel.db` + `indicadores.yaml` | calcula os KPIs mensais (só com `--teste`) | `painel_teste.db`, Excel do mês | `equipamentos.py`, `aba_indicadores.py` |
| `painel/equipamentos.py` | OS preparadas por `indicadores.py` | KPIs por equipamento e modelo (12 meses) | tabelas `eq_*` no banco de teste | `aba_equipamentos.py` |
| `painel/relatorio_ia.py` | banco de teste | junta o mês em Markdown, só dados e definições | arquivo `.md` para baixar | `aba_indicadores.py` |
| `painel/aba_indicadores.py` | `painel_teste.db` | página Indicadores: cartões, mapa, evolução | página + downloads | `indicadores.py`, `relatorio_ia.py` |
| `painel/aba_equipamentos.py` | `painel_teste.db` | página Equipamentos: gráfico e tabelas | página + Excel | `equipamentos.py` |
| `painel/aba_historico.py` | `painel.db` | página Histórico: cadastros, mudanças, relatórios | página + Excel + zip | `pastas.py`, `alertas.py` |
| `painel/emails.py` | `painel.db` + `emails.yaml` + `destinatarios.yaml` | manda o aviso diário de pendências vencidas | e-mails | `regras.py`, agendado pelo `agendador.py` |
| `painel/agendador.py` | horários do `.env` | dispara coleta, registro mensal e e-mails | — | `coletar.py`, `snapshot.py`, `emails.py` |
| `painel/config.py` | `.env` | lê as variáveis de ambiente num lugar só | constantes (caminhos, horários, flags) | todos |
| `painel/estilo.py` | — | cores e CSS do painel | CSS | páginas |
| `painel/demo.py` | — | gera OS fictícias | tabela de OS | `coletar.py --demo` |
| `painel/historico_os.py` | atividades de uma OS | formata datas, valores e pendências | textos prontos | `pastas.py`, `emails.py` |

## Onde mudar o quê (sem mexer no código)

| Quero mudar | Arquivo |
|---|---|
| Quem age em cada pendência, facilidade, prazos de escalar | `regras.yaml` |
| Metas, indicadores principais, técnicos FTE, o que não conta como falha, prazos de restabelecimento | `indicadores.yaml` |
| Limites dos alertas de contratos e cadastro | `alertas.yaml` |
| Texto e regras dos e-mails / quem recebe | `emails.yaml` / `destinatarios.yaml` (fora do git; modelo em `destinatarios.example.yaml`) |
| Usuário do Effort, senha do painel, horários, ligar indicadores e e-mails | `.env` (fora do git; modelo em `.env.example`) |
| Desenho da arquitetura | `docs/arquitetura.dot` |

## Comandos do dia a dia

```bash
python -m painel.coletar --visivel          # coleta real mostrando o navegador
python -m painel.snapshot --agora           # registro mensal na hora
python -m painel.indicadores --teste        # recalcula indicadores (grava só no banco de teste)
INDICADORES_TESTE=true streamlit run app.py # mostra as páginas de indicadores e equipamentos
docker compose up -d --build                # painel + agendador no servidor
```
