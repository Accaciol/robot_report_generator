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
como credencial e não o compartilhe. Na interface, arraste o ZIP com
`output.xml` e evidências: ele é analisado na hora e aparece um cartão com o
sistema, a versão, a data e o resultado. Confira e clique em **Importar
execução**. Os campos só se abrem quando falta alguma informação (por exemplo,
a versão) ou quando o sistema é novo.
O catálogo de consulta fica em `/public`; ele não exige autenticação e mostra
os dados completos do relatório.

### Identificar a execução pelo Robot (Metadata)

Para importar sem digitar nada, declare o Metadata na suíte raiz. O gerador o
lê do `output.xml` na interface, na CLI e na API de automação:

```bash
robot --metadata System:"Portal do Cliente" --metadata Version:2.4.1 \
      --metadata Environment:homologacao Tests/
```

Ou, fixo no `__init__.robot` da pasta raiz dos testes (o Metadata não é aceito
em arquivos de resource):

```robotframework
*** Settings ***
Metadata    System       Portal do Cliente
Metadata    System Id    portal-cliente
Metadata    Version      ${VERSION}

*** Variables ***
${VERSION}    não informada
```

e execute `robot --variable VERSION:2.4.1 Tests/`. O `__init__.robot` só vale
quando a raiz da execução é a pasta que o contém.

| Metadata | Uso | Também aceito |
|---|---|---|
| `System` | nome do sistema | `System Name`, `Sistema`, `Application` |
| `System Id` | identificador (minúsculas, números e hífens) | `Application Id`; sem ele, é gerado a partir de `System` |
| `Version` | versão do produto | `Product Version`, `Versão`, `Versão do produto` |
| `Environment` | ambiente | `Ambiente`, `Env` |
| `Branch`, `Commit` | rastreabilidade | `Git Branch`, `Git Commit`, `Revision` |
| `Build`, `Build URL` | build/pipeline (`http`/`https`) | `Build Id`, `Build Number`, `Pipeline URL` |
| `Triggered By` | quem disparou | `Executed By`, `Executado por` |

Os nomes não diferenciam maiúsculas, acentos ou pontuação. Valores como
`não informada`, `N/A`, `-` ou variáveis não resolvidas (`${VERSION}`) são
ignorados. O que for informado na tela, nas opções da CLI ou nos campos da API
tem prioridade sobre o Metadata. Um valor inválido no Metadata (por exemplo,
um `Build URL` que não começa com `http`) é descartado com um aviso, sem
bloquear a importação.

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

Sem `--system-id`, `--system-name` e `--system-version`, a CLI usa o Metadata
do `output.xml` (veja acima). Na falta dele, usa `robot-tests`, `Robot Tests` e
`não informada`.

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

## Dicionário do relatório

Esta seção explica cada item do relatório de execução: o que ele mostra, de
onde vem a informação e, quando é calculado, qual é a conta. Use-a como
referência ao interpretar ou questionar um número.

### Conceitos usados em todo o relatório

| Termo | Significado |
| --- | --- |
| `output.xml` | Arquivo gerado pelo Robot Framework e lido por `core/xml_parser.py` com a API `robot.api.ExecutionResult`. É a fonte dos dados da execução atual. |
| Histórico | Execuções anteriores do mesmo sistema gravadas no SQLite (`robot-results/report_history.sqlite3`). Cada execução guarda os totais e um *snapshot* de cada teste: status, duração, tags e mensagem de falha (até 2.000 caracteres, só para testes com falha). Com `--no-history`, os itens que dependem dele não aparecem. |
| Cenário | Um teste do Robot (`*** Test Cases ***`). |
| Identificador do teste | `Suíte::Teste` (nome da suíte imediata + nome do teste). É o que liga o mesmo teste entre execuções. Renomear a suíte ou o teste faz o relatório considerá-lo um teste novo, e o antigo aparece como removido. |
| Status | `PASS`, `FAIL`, `SKIP` ou `NOT RUN`, lidos do `output.xml`. |
| Execução anterior | A execução imediatamente antes da atual no histórico, ordenado pela data da execução. |
| p.p. | Pontos percentuais: diferença simples entre duas porcentagens (ex.: 92% → 95% = +3 p.p.). |

As regras de situação usam limites configuráveis por variável de ambiente:

| Variável | Padrão | Uso |
| --- | --- | --- |
| `ROBOT_REPORT_HEALTH_WARNING` | `95` | Aprovação abaixo disso gera "Atenção". |
| `ROBOT_REPORT_HEALTH_CRITICAL` | `80` | Aprovação abaixo disso gera "Crítico". |
| `ROBOT_REPORT_STALE_DAYS` | `7` | Dias sem execução para "Sem execução recente". |
| `ROBOT_REPORT_FLAKY_WINDOW` | `20` | Quantas execuções recentes entram na detecção de testes instáveis (`0` = todo o histórico). |
| `ROBOT_REPORT_CRITICAL_TAGS` | `critical,smoke` | Tags que marcam um cenário como crítico (sem diferenciar maiúsculas). |

### Cabeçalho

| Item | Origem / cálculo |
| --- | --- |
| Título | Na CLI, `--title`. No servidor, título padrão seguido do nome do sistema (formulário, `--system-name` ou `Metadata System`). |
| Versão | Versão do produto testado: formulário/`--system-version` → `Metadata Version` do `output.xml` → "não informada". Ver [Identificar a execução pelo Robot](#identificar-a-execução-pelo-robot-metadata). |
| Gerado em | Data e hora em que o HTML foi gerado (relógio do servidor ou da máquina da CLI). Não é a data da execução. |
| Ambiente, Branch, Commit, Build, executor | Campos de rastreabilidade (`--environment`, `--branch`, `--commit`, `--build-id`, `--build-url`, `--triggered-by`, API ou Metadata). O commit é cortado nos 10 primeiros caracteres e `refs/heads/` é removido da branch. O Build vira link quando há `build_url` http/https. |
| Gerador | Atributo `generator` do `output.xml` (versão do Robot que executou). |
| RPA | Aparece quando o `output.xml` indica execução em modo RPA (`rpa="true"`). |
| Avisos de leitura | Erros não fatais encontrados ao ler o `output.xml` e metadata ignorada (ex.: `build_url` inválida). |

### Seletor de execução e "Execuções"

- **Execução detalhada**: a lista mostra todas as execuções do histórico. Ao
  escolher uma execução antiga, os números, gráficos, funcionalidades,
  instáveis e falhas são recalculados no navegador a partir do *snapshot*
  daquela execução. A árvore técnica, os passos e as evidências existem só
  para a execução detalhada (a última importada).
- **Execuções**: desmarcar uma execução a esconde de todas as abas, gráficos e
  comparações. A escolha fica salva no navegador; o histórico não muda.

### Aba Visão Executiva

#### Situação geral (selo no topo)

Com histórico no banco, é a mesma situação do painel **Qualidade da
automação** (ver abaixo). Sem histórico, usa só a execução atual:

1. Nenhum cenário executado → **Sem execução recente**.
2. Aprovação < `ROBOT_REPORT_HEALTH_CRITICAL` (80%) → **Crítico**.
3. Aprovação < `ROBOT_REPORT_HEALTH_WARNING` (95%) **ou** pelo menos uma
   falha → **Atenção**.
4. Caso contrário → **Saudável**.

#### Indicadores principais

| Item | Origem / cálculo |
| --- | --- |
| % de aprovação | `passaram ÷ cenários × 100`, arredondado em 2 casas. Os ignorados (SKIP) contam no total, então reduzem a aprovação. |
| "vs anterior" (aprovação) | `aprovação atual − aprovação da execução anterior`, em p.p. Só aparece quando há execução anterior e a diferença não é zero. |
| Barra colorida | Largura de cada cor = `quantidade do status ÷ cenários × 100%`. |
| Cenários, Passaram, Falharam, Ignorados | Totais de `result.statistics.total` do `output.xml` (o mesmo número do `report.html` do Robot). Se o Robot não fornecer as estatísticas, os testes são contados um a um. |
| Delta de falhas | `falhas atuais − falhas da execução anterior`. Vermelho quando aumentou. |
| Duração | Tempo total da suíte raiz no `output.xml` (`elapsed_time`), em segundos. Inclui setup/teardown e espera, não é a soma dos testes. |
| Delta de duração | `duração atual − duração da execução anterior`, em segundos. Vermelho quando ficou mais lento. |

#### Resumo da execução (frases)

Gerado por `executive_summary` em `core/report_insights.py`. As quatro
primeiras frases ficam visíveis e o resto em "Mais observações". Cada frase só
aparece quando se aplica:

| Frase | Regra |
| --- | --- |
| "N cenários executados na versão X: Y% de aprovação (±Z p.p.…)" | Totais e delta descritos acima. |
| "Nenhuma falha" / "N falhas: …" | Separa as falhas por classificação (regressão nova, recorrente, teste novo ou sem histórico). Ver [Classificação das falhas](#classificação-das-falhas). |
| "Funcionalidades afetadas" | Suítes com pelo menos uma falha (até 5 nomes). |
| "Causas: …" | Contagem das falhas atuais por categoria de triagem; sem triagem conta como "sem triagem". |
| Cenários críticos | Testes com alguma tag de `ROBOT_REPORT_CRITICAL_TAGS`. Lista os que falharam ou informa que todos passaram. |
| Ignorados, instáveis, quarentena, lentos | Quantidade de SKIP, de testes instáveis, em quarentena e "mais lentos que o normal". |

#### Tendência

Gráfico com uma barra por execução visível do histórico: barras empilhadas de
**Passaram**, **Falharam** e **Ignorados** e a linha **Aprovação (%)**
(`passaram ÷ cenários × 100` de cada execução). Os valores vêm dos totais
gravados no banco em cada importação.

#### Qualidade da automação

Aparece quando há histórico no banco (interface web e catálogo). Calculado em
`core/quality_insights.py` a partir do histórico, da triagem e da quarentena.

| Item | Origem / cálculo |
| --- | --- |
| Situação do sistema | Começa em **Saudável** e aplica, nesta ordem: aprovação efetiva < 80% → **Crítico**; última execução há mais de 7 dias → **Sem execução recente** (se ainda estiver saudável); aprovação efetiva < 95% → **Atenção**; queda ≥ 5 p.p. em relação à execução anterior → **Atenção**; alguma regressão nova → **Atenção**; algum teste instável → **Atenção**. Cada regra que dispara vira um motivo na lista. Testes em quarentena não entram nas regressões nem nos instáveis. |
| Aprovação efetiva | Igual à aprovação, mas sem os testes em quarentena: `passaram (sem quarentena) ÷ cenários (sem quarentena) × 100`, arredondado em 1 casa. Sem quarentena, é igual à aprovação normal. |
| Tempo médio de correção (MTTR) | Para cada teste, um episódio de falha começa no primeiro FAIL e termina no próximo PASS do mesmo teste (SKIP ou ausência não encerram). `média = soma das durações dos episódios encerrados ÷ número de episódios`, em horas, usando a data das execuções. A mediana das mesmas durações aparece entre parênteses. "—" quando nenhum episódio foi encerrado. |
| Testes vermelhos agora | Episódios ainda abertos (testes cuja última execução válida foi FAIL). "O mais antigo há N dias" = `agora − início do episódio aberto mais antigo`. |
| Falhas sem triagem | `falhas da última execução sem classificação ÷ total de falhas da última execução`. |
| Da meta de N cenários | `cenários da última execução ÷ meta × 100`, arredondado em 1 casa. Só aparece quando a meta do sistema foi definida em **Gestão da qualidade**. |
| Testes adicionados / removidos | Compara os identificadores da última execução com os da anterior: adicionados = existem só na última; removidos = existem só na anterior. |
| Causa das falhas atuais | Contagem das falhas da última execução por categoria de triagem (defeito do produto, automação, ambiente, massa de dados, em análise ou sem triagem). |
| Falhas agrupadas por mensagem | Agrupa falhas da última execução pela "assinatura" da mensagem: primeira linha não vazia, com textos entre aspas trocados por `'…'`, sequências hexadecimais (8+ caracteres) por `#`, números por `N` e espaços repetidos por um só (máx. 160 caracteres). Assim, `Element 'btn-123' not found after 10s` e `Element 'btn-456' not found after 5s` caem no mesmo grupo. Mostra os 10 grupos com mais testes. |
| Resultado por tag | Para cada tag dos testes da última execução: cenários, aprovados, falhas e `aprovados ÷ cenários × 100`. Tags críticas aparecem primeiro, depois as com mais falhas. Até 30 tags. |
| Testes em quarentena | Testes marcados em **Gestão da qualidade**, com o motivo e a data. |

#### Testes instáveis

Testes que alternaram entre PASS e FAIL nas execuções recentes. No servidor,
considera as últimas `ROBOT_REPORT_FLAKY_WINDOW` (20) execuções; no navegador,
a tabela é recalculada sobre as execuções visíveis.

| Coluna | Cálculo |
| --- | --- |
| Oscilações | Quantas vezes o status mudou de PASS para FAIL ou de FAIL para PASS entre execuções consecutivas do teste (SKIP é ignorado e não quebra a sequência). |
| Aprovações / Reprovações | Quantas execuções do teste terminaram em PASS / FAIL. |
| Estabilidade | `(1 − oscilações ÷ (aprovações + reprovações − 1)) × 100`. 100% = nunca trocou de status; 0% = trocou em toda execução. |

Um teste só entra na lista com pelo menos uma oscilação, um PASS e um FAIL.

#### Mais lentos que o normal

Compara a duração do teste na execução atual com a **mediana** das durações
dele nas execuções anteriores (só PASS e FAIL, sem a execução atual).

- Exige pelo menos **3** execuções anteriores do teste.
- `razão = duração atual ÷ mediana`; `variação = (razão − 1) × 100%`.
- Entra na lista quando `razão ≥ 1,5` (50% mais lento) **e**
  `duração atual − mediana ≥ 2 s`. Mostra até 20, do maior para o menor.

#### Testes mais lentos

Os 10 testes com maior duração na execução (`elapsed_time` de cada teste no
`output.xml`). A coluna "vs mediana histórica" usa a mesma variação do item
anterior; fica destacada quando o teste também está em "Mais lentos que o
normal" e mostra "sem histórico" quando há menos de 3 execuções anteriores.

#### Funcionalidades

Uma linha por suíte que contém testes diretamente (em BDD, uma *Feature*).

| Coluna | Cálculo |
| --- | --- |
| Aprovação | `PASS ÷ cenários da suíte × 100`, arredondado em 1 casa. |
| Situação | **Crítica**: há falha e aprovação < 80%. **Atenção**: há falha ou aprovação < 95% (por exemplo, por SKIP). **Saudável**: sem falha e aprovação ≥ 95%. Os limites de 95% e 80% são fixos aqui. |
| Cenários com falha | Até 5 nomes de testes com FAIL. |

A tabela é ordenada de Crítica para Saudável e, dentro de cada situação, por
nome.

### Aba Visão Técnica

| Item | Origem / cálculo |
| --- | --- |
| Busca e filtros | Filtram a árvore por texto (teste, keyword, tag), status e tag. Não alteram nenhum número. |
| Tags | Todas as tags dos testes da execução detalhada. |
| Linha do tempo | Cada barra é um teste: posição = `início do teste − início do primeiro teste`; largura = duração do teste (horários de `start_time` do `output.xml`). Testes sem sobreposição dividem a mesma raia; uma raia nova só aparece quando há testes ao mesmo tempo (execução paralela, ex.: Pabot), com tolerância de 10 ms para o arredondamento dos horários. **Por suíte** faz o mesmo dentro de cada suíte. Resumo: duração total = `fim do último teste − início do primeiro`; paralelismo máximo = número de raias; tempo fora dos testes = `(duração total − tempo coberto por pelo menos um teste) ÷ duração total × 100`; maior teste = maior duração. Mostra até 2.000 testes. |
| Avisos e erros do log | Mensagens de nível `WARN` e `ERROR` registradas nas keywords (setup, testes e teardown), com o caminho da keyword. Até 100 mensagens. |
| Árvore de execução | Suítes → testes → keywords, com setup/teardown, estruturas `FOR`, `IF`, `TRY`, `WHILE` e outras, argumentos, documentação, duração e mensagens de log por nível, tudo lido do `output.xml`. Ao abrir um teste com falha, a árvore se expande até a keyword que falhou. |
| Passos Gherkin | Keywords cujo nome começa com `Given`, `When`, `Then`, `And` ou `But`. |
| Evidências | Imagens (`<img src>`) e vídeos (links `.webm`/`.mp4`) encontrados nas mensagens das keywords, como os gerados pela Browser Library. Na CLI são embutidos em Base64 (vídeos até 8 MB); no servidor, são servidos por URL. Arquivos fora da pasta de resultados ou ausentes aparecem como indisponíveis. |

### Aba Versões

| Item | Origem / cálculo |
| --- | --- |
| Resumo da execução | `cenários · aprovação · versão` da execução escolhida, do histórico. |
| Filtros | Data inicial/final (data da execução), versão do produto (busca por trecho) e nome do teste ou suíte. |
| Status | Status do teste na execução escolhida (*snapshot* do histórico). |
| Comparação | Compara com a execução visível imediatamente anterior: **Adicionado** (não existia antes), **Mantido** (mesmo status), **Status alterado** (destacado quando passou a falhar) e **Removido** (existia antes e não existe mais). |
| Duração | Duração do teste naquela execução. |

#### Histórico do teste (janela)

Aberto pelo nome do teste ou pelo ícone de histórico. Usa todas as execuções
do histórico em que o teste aparece, respeitando os filtros da janela.

| Item | Cálculo |
| --- | --- |
| Execuções | Quantidade de execuções em que o teste aparece. |
| Passou / Falhou | Contagem de PASS / FAIL. |
| Oscilações | Trocas entre PASS e FAIL, como em [Testes instáveis](#testes-instáveis). |
| Estabilidade | `(1 − oscilações ÷ (PASS + FAIL − 1)) × 100`; 100% com uma única execução válida e 0% sem nenhuma. |
| Duração média | `soma das durações ÷ número de execuções`. |
| Linha do tempo | Um ponto por execução: P (PASS), F (FAIL), S (SKIP). |

### Aba Falhas

O número na aba é a quantidade de testes com FAIL na execução selecionada.

#### Classificação das falhas

Calculada para cada teste com FAIL, olhando as execuções anteriores do
histórico (as visíveis, quando a seleção é feita no navegador):

| Classificação | Regra |
| --- | --- |
| **Falha recorrente (Nx seguidas)** | O teste falhou também na(s) execução(ões) imediatamente anterior(es). N = quantidade de FAIL seguidos contando a atual. A sequência para no primeiro status diferente de FAIL ou na primeira execução em que o teste não existia. |
| **Regressão nova** | Não é recorrente e o status do teste na execução anterior em que ele existia era PASS. |
| **Nova falha** | Não é recorrente nem regressão: o teste é novo, não tem histórico ou estava SKIP antes. |

#### Itens de cada falha

| Item | Origem / cálculo |
| --- | --- |
| Comandos de reexecução | Montados com os testes com FAIL: `robot --rerunfailed output.xml …`, `robot --test "Suíte.Teste" …` (até 50 testes, com o nome completo do Robot) e `rebot --merge` para juntar os resultados. A pasta usada é o nome da pasta da suíte raiz no `output.xml`. |
| Filtros Causa, Tag e Erro | Causa = categoria de triagem; Tag = tags do teste; Erro = assinatura da mensagem (mesma regra de "Falhas agrupadas por mensagem"). |
| Classificação e triagem | Selos com a classificação acima, a categoria de triagem (ou "Sem triagem") e "Quarentena" quando o teste está em quarentena. |
| Suíte · duração · passo com falha | O passo com falha é o primeiro passo Gherkin com FAIL; sem ele, o último passo Gherkin; sem passos Gherkin, a última keyword do teste com FAIL. |
| Mensagem | Mensagem de falha do teste no `output.xml`. |
| Obtido × Esperado | Reconhece mensagens de comparação do Robot. `Should Be Equal` (`obtido != esperado`): destaca o trecho diferente entre os dois valores, mantendo o início e o fim em comum. `Should Contain` (`'x' does not contain 'y'`): mostra o valor obtido e o que deveria conter. Textos de várias linhas: mostra o diff linha a linha (até 200 linhas). |
| Responsável, chamado, comentário | Cadastrados na triagem. O chamado vira link quando é uma URL ou quando há padrão de URL de issue configurado (`{id}` é substituído). |
| Evidências | As mesmas da árvore técnica para aquele teste. |

#### Testes ignorados

Testes com status SKIP na execução detalhada e o motivo, que é a mensagem do
teste no `output.xml` (ex.: `Skip    Ambiente indisponível`), ou "não informado".

### Exportação CSV

Uma linha por teste da execução selecionada, com as colunas: suíte, teste,
status, duração (s, 2 casas), tags, classificação da falha, causa da triagem,
responsável, chamado, quarentena ("sim") e mensagem (até 1.000 caracteres).
O arquivo usa `;` como separador e BOM UTF-8 para abrir no Excel em português com acentos corretos.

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
Na API, `system_id`, `system_name` e `system_version` passam a ser opcionais
quando a suíte declara o Metadata `System` e `Version`: basta enviar o ZIP no
campo `file`.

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
