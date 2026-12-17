# Robot Report Generator

Aplicação Python para importar resultados do Robot Framework (`output.xml`),
manter histórico em SQLite e consultar relatórios HTML e PDF. Pode ser usada
pela interface web ou pela CLI; pipelines do Azure DevOps podem enviar os
resultados ao servidor por uma API autenticada.

## Requisitos e instalação

- Python 3.9 ou posterior.
- Dependências instaladas no ambiente em que a aplicação será executada.

```bash
python -m pip install -e .
```

Para instalar também as dependências de desenvolvimento:

```bash
python -m pip install -e '.[dev]'
```

## Usar a interface web

```bash
python gui.py
```

Abra o endereço mostrado no terminal. Ele contém o token da sessão; trate-o
como credencial e não o compartilhe. Na interface, envie um ZIP com
`output.xml` e evidências, selecione ou crie um sistema e importe a execução.
O catálogo de consulta fica em `/public`; ele não exige autenticação e mostra
os dados completos do relatório.

## Usar a CLI

Gerar um relatório HTML a partir de uma pasta:

```bash
python main.py --results-dir example --report /tmp/relatorio.html --no-history
```

Importar os resultados para o histórico e gerar o relatório:

```bash
python main.py --results-dir caminho/para/resultados \
  --system-id pagamentos --system-name "Pagamentos"
```

É possível usar `--zip` ou `--output-xml` como entrada. `python main.py --help`
lista as opções. O banco padrão fica em
`robot-results/report_history.sqlite3`; use `--database` ou
`ROBOT_REPORT_DATABASE` para alterar o caminho.
Por padrão, a CLI grava o HTML em `local-data/reports/relatorio.html`. Para
entrada sem argumentos, prefere `output.xml` recém-gerado na raiz e usa
`local-data/input/output.xml` como cópia local. O diretório
`local-data/` reúne dados locais e saídas geradas e não é versionado.

## Relatório de execução

O relatório de cada sistema (e o gerado pela CLI) tem quatro abas:

- **Visão Executiva**: resumo em frases da execução, indicadores, tendência,
  funcionalidades com situação (Saudável, Atenção, Crítica) e barra de
  aprovação, testes mais lentos comparados com a mediana histórica e a lista
  dos que ficaram bem mais lentos que o normal (pelo menos 50% e 2 s acima da
  própria mediana, com no mínimo 3 execuções anteriores).
- **Visão Técnica**: árvore com setup e teardown da suíte e do teste, estruturas
  FOR, IF, TRY e WHILE identificadas, mensagens de log por nível (avisos e erros
  destacados), linha do tempo dos testes e painel com todos os avisos e erros.
  Ao abrir um teste com falha, a árvore se expande até a keyword que causou a
  falha.
- **Versões**: comparação entre as execuções salvas.
- **Resumo de Falhas**: diferença entre valor obtido e esperado, filtros por
  causa, tag e mensagem de erro, comandos `robot --rerunfailed` prontos para
  copiar, botão "Ver na árvore", link para classificar a falha na interface
  administrativa e lista dos testes ignorados com o motivo.

Também é possível exportar os testes da execução selecionada em CSV (abre no
Excel com acentos e colunas corretas), imprimir só a visão executiva e as
falhas, baixar `output.xml`, `log.html`, `report.html` e o ZIP original da
última execução e copiar um link direto para uma aba ou teste
(`/public?system=<id>#aba=failures&teste=<id do teste>`).

No servidor, as evidências da última execução são servidas por URL
(`/public/reports/<sistema>/evidence/<execução>/...`, só imagens e vídeos) em
vez de embutidas no HTML, e o relatório renderizado fica em cache por até
10 minutos ou até chegar uma nova execução ou mudar a triagem. O Chart.js fica
em `frontend/assets/chart.umd.min.js`, então os gráficos funcionam sem
internet.

## Exportar PDF

A exportação PDF é suportada pela interface web, pela CLI e pela biblioteca
ReportLab. Pela interface, abra `/public` e escolha **Exportar PDF**. Pela CLI:

```bash
python main.py --pdf relatorio.pdf
python main.py --pdf relatorio.pdf \
  --pdf-systems pagamentos,portal \
  --pdf-sections executive,suites,failures \
  --pdf-title "Relatório de homologação"
```

As seções disponíveis são `executive`, `distribution`, `suites`, `failures`,
`history` e `slowest`.

## Azure DevOps

A pipeline usa um agente para compactar e enviar os resultados. Configure
`ROBOT_REPORT_INGEST_TOKEN` no servidor e como variável secreta na pipeline. O
PAT do agente e o token da interface têm finalidades diferentes.

- [Roteiro para recriar o teste](docs/GUIA_RECRIAR_TESTE_AZURE_DEVOPS.md)
- [Resultado e limites do teste local](docs/TESTE_AZURE_DEVOPS_LOCAL.md)
- [Etapas do fluxo e responsabilidades](docs/GUIA_AZURE_DEVOPS_E_ROBOT_REPORT.md)

O teste realizado usou agente self-hosted e servidor na mesma máquina. Para
agentes remotos, configure um endereço HTTPS alcançável pelo agente; o teste
local não demonstra uma implantação de produção.

## Indicadores de gestão e qualidade

O catálogo `/public` mostra, para a gerência, a saúde de cada sistema
(Saudável, Atenção, Crítico ou Sem execução recente) e os motivos do status:
aprovação efetiva, queda desde a execução anterior, regressões novas, testes
instáveis e dias desde a última execução. Também mostra a evolução do número
de cenários automatizados, a cobertura da meta, o agrupamento por dia, semana
ou mês e a comparação entre duas execuções (testes que passaram a falhar,
corrigidos, novos, removidos e com mudança de duração).

O relatório de cada sistema traz um painel de qualidade com o tempo médio de
correção, as falhas agrupadas por mensagem, o resultado por tag e a triagem de
cada falha.

Na interface local, o painel **Gestão da qualidade** permite:

- classificar a causa das falhas: defeito do produto, problema na automação,
  ambiente, massa de dados ou em análise. A triagem é removida automaticamente
  quando o teste volta a passar na execução mais recente;
- colocar testes em quarentena. Eles continuam visíveis, mas saem da taxa de
  aprovação efetiva;
- definir a meta de cenários automatizados de cada sistema.

### Rastreabilidade das execuções

A CLI aceita `--branch`, `--commit`, `--build-id`, `--build-url`,
`--environment` e `--triggered-by`. A API de automação recebe os mesmos
campos (`branch`, `commit`, `build_id`, `build_url`, `environment` e
`triggered_by`), e a pipeline `infra/azure-pipelines/robot-report-import.yml`
já os envia a partir das variáveis do Azure DevOps.

### Configuração

| Variável | Padrão | Uso |
|---|---|---|
| `ROBOT_REPORT_STALE_DAYS` | `7` | Dias sem execução para marcar o sistema como parado |
| `ROBOT_REPORT_HEALTH_WARNING` | `95` | Aprovação efetiva abaixo deste valor gera Atenção |
| `ROBOT_REPORT_HEALTH_CRITICAL` | `80` | Aprovação efetiva abaixo deste valor gera Crítico |
| `ROBOT_REPORT_CRITICAL_TAGS` | `critical,smoke` | Tags acompanhadas como críticas |
| `ROBOT_REPORT_FLAKY_WINDOW` | `20` | Execuções recentes analisadas para testes instáveis (`0` = todas) |
| `ROBOT_REPORT_TIMEZONE` | `America/Sao_Paulo` | Fuso usado para agrupar execuções por dia |
| `ROBOT_REPORT_ADMIN_TOKEN` | aleatório | Token fixo da interface administrativa (mínimo de 24 caracteres) |

### API de consulta

Rotas somente leitura, sem autenticação, sob `/public/api`:

| Rota | Conteúdo |
|---|---|
| `GET /systems` | Sistemas com execuções |
| `GET /overview?period=30\|90\|365\|all\|custom&granularity=day\|week\|month&version=&start_date=&end_date=` | Indicadores, saúde por sistema, tendências e inventário |
| `GET /systems/<id>/insights` | Saúde, tempo de correção, falhas agrupadas, tags, triagem e quarentena |
| `GET /systems/<id>/executions` | Execuções com metadados, da mais recente para a mais antiga |
| `GET /systems/<id>/compare?base=<execução>&target=<execução>` | Diferenças entre duas execuções. Aceita também `base_version` e `target_version` |
| `GET /systems/<id>/tests/history?test=` | Linha do tempo de cada teste |

As rotas de gestão (`/api/quality`, `/api/quality/triage`,
`/api/quality/quarantine` e `/api/quality/target`) exigem o token da interface
local.

### Backup

```bash
python scripts/backup_database.py --destination /caminho/backups --keep 14
```

O script usa a API de backup do SQLite, por isso pode rodar com o servidor
ativo. Ele verifica a integridade da cópia e mantém apenas as cópias mais
recentes. Agende-o com cron ou com o agendador do servidor.

## Docker

Para iniciar a interface com Docker Compose:

```bash
docker compose -f infra/docker-compose.yml up -d --build
```

Abra `http://localhost:5000`. Configure HTTPS e controles de rede antes de
permitir acesso remoto.

## Dados e documentação

O SQLite mantém o histórico e as métricas. Os artefatos completos ficam no
disco junto à área de dados, e o projeto conserva os artefatos da execução mais
recente de cada sistema. Históricos antigos em JSON não são mais importados;
novas execuções devem ser registradas no SQLite a partir dos resultados do Robot.

## Organização do código

- `core/`: regras de negócio, importação, armazenamento SQLite, geração de relatórios e rotas da API.
- `frontend/`: páginas, CSS, JavaScript e templates HTML dos relatórios.
- `infra/`: Docker Compose, Dockerfile e pipelines do Azure DevOps.
- `tests/`: testes unitários e de integração; os testes com navegador são opt-in.

- [Arquitetura e segurança](docs/SEGURANCA_ARQUITETURA.md)
- [Inventário dos arquivos](docs/DOCUMENTACAO_ARQUIVOS.md)
- [Planejamento de escalabilidade](docs/PLANEJAMENTO_ESCALABILIDADE.md)
- [Apresentação de segurança em formato Markdown](docs/APRESENTACAO_SEGURANCA.md)

## Desenvolvimento

```bash
python -m unittest discover -s tests -v
```

Os testes de navegador são opcionais e requerem Playwright e Chromium.
