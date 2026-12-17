# Documentação do Sistema — Robot Report Generator

Este documento apresenta a finalidade de uso, as funcionalidades implementadas e os requisitos técnicos, de rede, segurança e operação necessários para disponibilizar e acessar o **Robot Report Generator** dentro da infraestrutura corporativa.

---

## 1. Finalidade de Uso

O **Robot Report Generator** é uma aplicação Python destinada a centralizar, armazenar historicamente e disponibilizar relatórios de execuções de testes automatizados escritos em **Robot Framework** (incluindo cenários em estilo BDD/Gherkin e evidências geradas por bibliotecas como BrowserLibrary e SeleniumLibrary).

### 1.1 Problemas que o sistema resolve

- **Consolidação multi-sistema:** reúne em um único endereço resultados de diferentes aplicações/sistemas testados pela empresa, mantendo histórico de versões e execuções em banco SQLite.
- **Leitura adaptada por perfil:** transforma o arquivo técnico `output.xml` do Robot Framework em visualizações executivas (métricas, tendências e saúde das entregas) e técnicas (árvore de keywords, erros, tags e evidências visuais).
- **Acompanhamento de regressões e estabilidade:** compara execuções ao longo do tempo, destaca variações (deltas) em relação à execução anterior e identifica automaticamente testes instáveis (*flaky tests*).
- **Compartilhamento simplificado:** oferece catálogo web de consulta com link fixo, geração de relatórios HTML autocontidos (*standalone*) e exportação de resumos customizados em PDF para reuniões, auditorias e aprovações de release.
- **Integração com CI/CD:** permite que pipelines do Azure DevOps enviem automaticamente os resultados ao final das execuções de teste sem intervenção manual.

### 1.2 Públicos-alvo e cenários de uso

| Perfil | Como utiliza o sistema |
|---|---|
| **QA / Automação de Testes** | Importa execuções (via CI/CD, interface administrativa ou CLI), investiga falhas com screenshots/vídeos, acompanha testes instáveis e gerencia o histórico. |
| **Desenvolvimento** | Consulta a visão técnica detalhada, passo Gherkin onde ocorreu o erro, mensagens de falha, tags (com link opcional para tickets) e evidências da execução. |
| **PO / Gestão / Stakeholders** | Acessa o catálogo `/public` para visualizar a taxa de aprovação consolidada, evolução histórica por período e exportar relatórios executivos em PDF. |
| **Pipelines de CI/CD (Azure DevOps)** | Compacta a pasta de resultados (`output.xml` + evidências) e envia ao servidor via API autenticada ao término dos testes automatizados. |

### 1.3 Limites de escopo

- O sistema **não executa** os testes do Robot Framework; ele apenas recebe, valida, interpreta e apresenta os resultados (`output.xml` e evidências) produzidos por execuções externas.
- Os arquivos completos (ZIP original e evidências) são mantidos em disco apenas para a **execução mais recente** de cada sistema; para execuções anteriores, permanecem armazenados no SQLite as métricas agregadas e os snapshots por teste.
- A aplicação **não implementa** cadastro corporativo de usuários, perfis RBAC ou SSO nativo; o controle de acesso de usuários finais ao catálogo na rede da empresa deve ser provido pela camada de infraestrutura/rede (intranet, VPN e/ou proxy reverso com autenticação corporativa).

---

## 2. Funcionalidades do Sistema

### 2.1 Ingestão, validação e armazenamento de resultados

- **Múltiplas formas de entrada:** aceita arquivos ZIP (contendo `output.xml` na raiz ou em uma única subpasta, acompanhado de evidências), pastas de resultados ou caminho explícito para `output.xml`.
- **Validação segura de pacotes ZIP:** antes da extração em área temporária (*staging*), o servidor valida limites de tamanho (padrão `500 MiB` compactado e `1 GiB` descompactado), quantidade máxima de arquivos (`10.000` membros) e bloqueia caminhos absolutos, *path traversal* (`..`), entradas duplicadas, links simbólicos e tipos de arquivo não regulares.
- **Deduplicação automática:** cada execução é identificada pelo hash **SHA-256** do conteúdo de `output.xml`, evitando duplicidade ao reenviar o mesmo resultado para o mesmo sistema.
- **Processamento em fila sequencial:** importações via web ou API de automação passam por uma fila sequencial em memória (`JobManager`), garantindo isolamento de escrita no SQLite e limpeza automática de diretórios temporários após o processamento.
- **Persistência em SQLite (modo WAL):** armazena sistemas, execuções, métricas, snapshots de testes e metadados em banco versionado (`robot-results/report_history.sqlite3` por padrão), com artefatos da execução corrente em diretório irmão (`executions/`).

### 2.2 Catálogo público de consulta (`/public`)

Interface web somente leitura (exceto geração de PDF sob demanda) voltada à consulta contínua pela equipe:

- **Visão geral consolidada:** exibe os sistemas cadastrados, última versão testada, quantidade de execuções e totais mais recentes (passou, falhou, ignorado e taxa de aprovação).
- **Tendência histórica multi-sistema:** gráfico comparativo da taxa de aprovação ao longo do tempo com filtros de período de **30 dias**, **90 dias**, **365 dias**, **todo o histórico** ou **intervalo personalizado de datas** (`start_date` / `end_date`), além de filtro por **versão do produto** (`version`).
- **Histórico detalhado por teste via API:** consulta sob demanda em `/public/api/systems/<system_id>/tests/history` com filtros de busca, datas e versão.
- **Acesso ao relatório detalhado:** seleção direta de qualquer sistema com renderização dinâmica do relatório HTML mais recente em `iframe` isolado (`sandbox`), mantendo uma URL fixa (`/public` ou `/public?system=<id>`).

### 2.3 Relatório HTML detalhado (*standalone*)

Gerado tanto dinamicamente pelo servidor quanto em arquivo HTML único pela CLI, estruturado em quatro abas:

1. **Visão Executiva (PO):**
   - Cards com total de cenários, aprovados, reprovados, ignorados, taxa de sucesso e duração total, com **indicadores de variação (delta)** em comparação à execução anterior.
   - Gráficos de **Tendência Histórica** e **Distribuição de Status**.
   - Painel de **Testes Instáveis (*Flaky Tests*)** detectados automaticamente quando um teste alterna entre `PASS` e `FAIL` no histórico, exibindo número de oscilações e percentual de estabilidade.
   - Ranking dos **Top 10 testes mais lentos** e tabela resumida de **Features/Suítes executadas**.
2. **Visão Técnica (DEV):**
   - Árvore expansível de suítes, cenários e *keywords*, destacando passos **Gherkin/BDD** (`Given`, `When`, `Then`, `And`, `But`).
   - Busca textual, filtros por status (`ALL`, `FAIL`, `PASS`, `SKIP`), filtros por **tags** e botões de expandir/recolher tudo.
   - Conversão opcional de tags em links clicáveis para rastreadores de demandas/bugs (ex.: Jira/Azure Boards via `--issue-url`).
   - Exibição de evidências (screenshots com ampliação em *lightbox* e vídeos até 8 MB embutidos em Base64 ou referenciados).
3. **Versões:**
   - Consulta aos snapshots de testes de cada execução registrada no histórico com filtros avançados por **data inicial/final**, **versão do produto** e **busca por teste/suíte**.
   - **Linha do tempo detalhada por teste:** clicar em qualquer teste (em qualquer aba) abre um modal com métricas individuais (estabilidade refinada, oscilações, duração média), barra visual cronológica e tabela de execuções filtrável.
4. **Resumo de Falhas:**
   - Visão focada nos testes reprovados, com **classificação automática de falhas** (**Regressão nova**, **Falha recorrente (Nx seguidas)** ou **Nova falha**), filtro por classificação, passo da falha, mensagem de erro, botão **Copiar Erro**, link para o histórico do teste e galeria de evidências.

Recursos transversais do relatório HTML: alternância de **modo claro/escuro**, exibição de metadados do ambiente do executor e controle para ocultar/restaurar execuções específicas na visualização sem alterar o histórico salvo.

### 2.4 Exportação de relatórios customizados em PDF

Disponível pelo botão **Exportar PDF** em `/public`, pela API (`/public/api/pdf` e `/api/reports/pdf/custom`) e pela CLI (`--pdf`), utilizando ReportLab:

- **Personalização de conteúdo:** permite definir título customizado, selecionar um ou mais sistemas e escolher exatamente quais seções incluir:
  - `executive` — Visão executiva (cards de cenários, aprovação e duração);
  - `distribution` — Distribuição visual de status;
  - `suites` — Resumo detalhado por suíte/módulo;
  - `failures` — Detalhamento de falhas e mensagens de erro;
  - `history` — Tabela de histórico recente;
  - `slowest` — Top 10 cenários mais lentos.
- **Proteções na rota pública de PDF:** limite de até **10 sistemas** por geração, corpo máximo de **64 KiB**, título de até **200 caracteres**, geração serializada (lock de concorrência) e intervalo mínimo de **10 segundos por endereço IP** (HTTP `429` em caso de excesso).

### 2.5 Interface web administrativa (`/`)

Painel voltado à operação e manutenção do catálogo:

- **Upload em duas etapas:** envio e pré-visualização do ZIP (extrai e sugere automaticamente sistema, metadados e data de execução a partir do `output.xml`, mostrando contagem de testes e evidências) seguido de confirmação da importação. Uploads não confirmados expiram automaticamente em **30 minutos**.
- **Acompanhamento e diagnóstico:** barra de progresso em tempo real, cancelamento de importação ativa (`/api/cancel`), visualização de logs completos e aba dedicada de erros da sessão.
- **Gestão de histórico:** listagem das execuções por sistema, filtro por data, versão ou resultado, e remoção de execuções específicas (`/api/history/remove`).
- **Manutenção de disco:** detecção e remoção segura de artefatos órfãos sem referência no banco SQLite (`/api/artifacts/orphans` e `/api/artifacts/cleanup`).
- **Encerramento controlado:** botão para finalização limpa do processo local (`/api/shutdown`).

### 2.6 Integração com Azure DevOps (API de Automação)

- **Ingestão automatizada via HTTP:**
  - `POST /api/automation/imports`: recebe o ZIP (`file`) e metadados (`system_id`, `system_name`, `system_version`), valida os dados, enfileira o processamento e retorna `202 Accepted` com `import_id` e `status_url`.
  - `GET /api/automation/imports/{import_id}`: permite acompanhar o status até a conclusão (`completed`) ou falha.
- **Template pronto para Azure Pipelines:** o arquivo `infra/azure-pipelines/robot-report-import.yml` encapsula a compactação dos resultados, o envio autenticado com Bearer Token e o *polling* até o término da importação.

### 2.7 Linha de comando (CLI) e scripts de manutenção

- **`main.py` / `robot-report`:**
  - Importação e geração de relatório HTML individual (`--results-dir`, `--zip`, `--output-xml`, `--report`, `--no-history`, `--no-report`, `--no-embed-artifacts`).
  - Geração de relatório consolidado do catálogo (`--catalog-report`) e exportação como site estático (`--site-dir`).
  - Geração de PDF customizado (`--pdf`, `--pdf-systems`, `--pdf-sections`, `--pdf-title`).
  - Suporte a `--fail-on-error` (retorna código de saída `1` caso existam testes com falha, útil em pipelines).
- **`scripts/update_robot_results.py`:** utilitário para importar, listar (`--list`) e remover (`--remove`) execuções diretamente no catálogo SQLite.
- **Notificações pós-importação via Webhook (`core/webhook_notifier.py`):** dispara alertas HTTP POST (em formato `json`, `slack` ou `teams`) automaticamente após novas importações na CLI, interface web ou Azure DevOps quando `ROBOT_REPORT_WEBHOOK_URL` está configurada, com gatilhos selecionáveis (`failures`, `regressions`, `always`).
- **Publicação estática opcional (`core/azure_publish.py`):** quando `ROBOT_REPORT_SWA_TOKEN` está definido e a CLI `swa` está instalada, permite publicar automaticamente o site estático do catálogo no Azure Static Web Apps.

---

## 3. Arquitetura de Acesso na Infraestrutura da Empresa

Para disponibilização interna na empresa, a aplicação **não deve ser exposta diretamente pela porta do servidor Python em HTTP puro**. A topologia recomendada utiliza um proxy reverso corporativo com TLS/HTTPS, armazenamento local persistente e segmentação entre consulta, automação e administração:

```mermaid
flowchart LR
    U[Usuários Internos<br/>Intranet / VPN] -->|HTTPS 443<br/>/public| RP[Proxy Reverso Corporativo<br/>TLS + Controle de Acesso]
    AG[Agente Azure DevOps<br/>Self-hosted / Rede Interna] -->|HTTPS 443<br/>Bearer Token<br/>/api/automation/*| RP
    RP -->|HTTP interno<br/>Porta 5000| APP[Robot Report Generator<br/>Flask / WSGI - 1 processo]
    APP --> DB[(SQLite WAL<br/>report_history.sqlite3)]
    APP --> ART[Volume Persistente<br/>executions/ e staging]
```

---

## 4. Requisitos para Acesso e Operação na Infraestrutura Corporativa

### 4.1 Requisitos de software e ambiente de execução

#### Execução via container (recomendado)
- **Docker** e **Docker Compose** (ou orquestrador corporativo compatível com OCI, como Kubernetes/OpenShift, desde que respeitada a restrição de **réplica única** enquanto o banco for SQLite).
- O projeto disponibiliza `infra/Dockerfile` (baseado em `python:3.11-slim`) e `infra/docker-compose.yml`.

#### Execução direta em servidor Linux/Windows (sem container)
- **Python 3.9 ou superior** (recomendado 3.11+).
- Dependências Python (definidas em `pyproject.toml` e `requirements.txt`):
  - `robotframework >= 6.0`
  - `Jinja2 >= 3.1`
  - `Flask >= 3.0, < 4`
  - `reportlab >= 4.0, < 5`
- Acesso ao gerenciador de pacotes (`pip`) ou espelho interno (PyPI corporativo/Artifactory/Nexus) durante o build/instalação.

#### Requisitos nos agentes de CI/CD (quando integrado ao Azure DevOps)
- Agente Linux com `bash`, `curl`, `jq` e a tarefa `ArchiveFiles@2` habilitada.
- Para uso da publicação estática opcional (`core/azure_publish.py`), é necessário ter a CLI `swa` (Azure Static Web Apps) instalada no ambiente.

### 4.2 Requisitos de servidor web (WSGI) e concorrência

- **Não usar o servidor padrão de desenvolvimento em produção:** o entrypoint `gui.py` utiliza `werkzeug.serving.make_server`, adequado para uso local/testes. Para ambiente corporativo, recomenda-se executar a aplicação Flask (`core.web_app:create_app()`) sob um servidor WSGI de produção (como **Gunicorn** ou **Waitress**).
- **Restrição arquitetural — 1 único processo worker (com múltiplas threads):**
  - A fila de importação (`JobManager`), o estado dos jobs em andamento/concluídos, os uploads temporários pendentes (`ImportService.pending`) e o controle de taxa/concorrência de PDF ficam armazenados **em memória do processo**.
  - Portanto, a implantação deve manter **apenas 1 processo worker** (ex.: `--workers 1 --threads 4` no Gunicorn) e **1 réplica** do container. Executar múltiplos workers/réplicas com o desenho atual causará erros `404` ao consultar o status de importações, perda de uploads pendentes e contenção de escrita no SQLite.

### 4.3 Requisitos de rede, DNS, proxy reverso e conectividade

1. **DNS interno e HTTPS (TLS):**
   - Registrar um FQDN interno (ex.: `robot-reports.empresa.local`) apontando para o proxy reverso (Nginx, Apache, IIS, Traefik ou Load Balancer/Application Gateway interno).
   - Terminar **TLS/HTTPS na porta `443/TCP`** com certificado válido pela CA corporativa. O tráfego entre o proxy reverso e o container/serviço da aplicação ocorre na rede interna/loopback (porta configurável via `ROBOT_REPORT_PORT`, padrão `5000/TCP` no Docker).
2. **Firewall e alcance de rede:**
   - **Usuários finais → Proxy Reverso:** liberar `443/TCP` apenas para as faixas de rede corporativa/VPN autorizadas.
   - **Agentes de CI/CD → Proxy Reverso:** garantir rota de rede e liberação `443/TCP` a partir da sub-rede dos agentes Azure DevOps até a URL do servidor.
     - *Atenção:* endereços `127.0.0.1` / `localhost` só funcionam se o agente e o servidor estiverem na mesma máquina; em infraestrutura distribuída ou com agentes hospedados pela Microsoft, é obrigatório usar URL HTTPS alcançável pelo agente (ou manter agente *self-hosted* dentro da rede interna).
   - **Porta interna da aplicação (`5000/TCP`):** bloquear acesso externo direto no firewall do host; aceitar conexões somente do proxy reverso.
3. **Configurações obrigatórias no proxy reverso:**
   - **Tamanho máximo de upload:** configurar limite compatível com o volume de evidências (ex.: `client_max_body_size 512M;` no Nginx), alinhado à variável `ROBOT_REPORT_MAX_UPLOAD_BYTES` (padrão `500 MiB`).
   - **Timeouts:** aumentar timeouts de leitura/envio (ex.: `180s` a `300s`) para suportar uploads grandes de ZIP e geração de relatórios PDF multi-sistema.
   - **Cabeçalhos encaminhados:** configurar encaminhamento de `Host` e `X-Forwarded-For` / `X-Forwarded-Proto`. Caso o controle de rate limit da rota `/public/api/pdf` precise distinguir clientes atrás de proxy reverso, avaliar o uso de `ProxyFix` (Werkzeug) ou aplicar *rate limiting* diretamente no proxy reverso.
4. **Funcionamento em redes restritas ou sem acesso à internet (Chart.js):**
   - Por padrão, caso o arquivo `frontend/assets/chart.umd.min.js` não exista no repositório/imagem, o relatório HTML detalhado faz fallback para o CDN público `https://cdn.jsdelivr.net/npm/chart.js@4/dist/chart.umd.min.js`.
   - Em estações corporativas **sem acesso à internet** (ou sob proxy restritivo), é obrigatório **vendorizar** a biblioteca Chart.js v4 UMD minificada em `frontend/assets/chart.umd.min.js` antes de gerar a imagem/instalação, garantindo que os gráficos funcionem 100% offline.

### 4.4 Requisitos de segurança e controle de acesso

A aplicação possui **três superfícies de acesso distintas**, que devem receber tratamento diferenciado na infraestrutura corporativa:

| Superfície | Rotas | Autenticação na aplicação | Diretriz para infraestrutura corporativa |
|---|---|---|---|
| **Catálogo público** | `/public`, `/public/api/*`, `/public/reports/*`, `/static/public_catalog.*` | **Nenhuma** (somente leitura + geração de PDF) | Expor apenas na intranet/VPN e, quando necessário, proteger com autenticação no proxy reverso (SSO / Entra ID / OIDC). Revisar se `output.xml` e screenshots não contêm credenciais, tokens ou dados pessoais (LGPD). |
| **API de automação** | `POST /api/automation/imports`, `GET /api/automation/imports/{id}` | **Bearer Token** (`ROBOT_REPORT_INGEST_TOKEN`) validado em tempo constante | Tráfego obrigatório em **HTTPS**. Armazenar o token em cofre de segredos / variável secreta do Azure DevOps (nunca versionar em YAML ou código) e realizar rotação periódica. Restringir origem no firewall aos IPs dos agentes de CI/CD, se possível. |
| **Interface administrativa** | `/`, `/api/*` (exceto `/api/automation/*`), `/reports/*` | Token aleatório gerado a cada inicialização + checagem estrita de `LOCAL_ORIGIN`, `Origin` e `Sec-Fetch-Site` | **Não expor à rede geral.** Em servidor compartilhado, bloquear acesso externo às rotas administrativas (especialmente `/api/shutdown` e `/api/history/remove`) no proxy reverso ou restringi-las exclusivamente a loopback/administradores. Priorizar ingestão via API de automação ou CLI. |

#### Controles HTTP e proteção de arquivos já implementados
- Cabeçalhos de segurança emitidos pela aplicação: `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `X-Frame-Options` (`SAMEORIGIN` para relatórios embutidos e `DENY` para demais páginas) e `Content-Security-Policy` (com `sandbox allow-scripts allow-downloads allow-popups` nos relatórios renderizados).
- Proteção contra ZIP bombs e *path traversal* na camada de ingestão (`core/import_service.py`).
- Os nomes de arquivo enviados pelos clientes nunca determinam o caminho de gravação no disco.

### 4.5 Requisitos de armazenamento, dimensionamento e backup

- **Armazenamento persistente em disco de bloco/local:**
  - Montar volume persistente para o arquivo SQLite (`ROBOT_REPORT_DATABASE`) e para o diretório irmão `executions/` (onde ficam os artefatos da execução mais recente e as pastas temporárias `.pending-*`).
  - **Evitar sistemas de arquivos de rede (NFS/SMB)** para o banco SQLite em modo WAL, pois travas de arquivo em rede podem causar corrupção ou erros de *lock*; utilizar disco local de VM ou disco gerenciado de bloco (ex.: EBS, Azure Managed Disk).
  - O diretório de staging temporário é criado sob `executions/` para permitir movimentação atômica no mesmo sistema de arquivos; portanto, o volume precisa ter folga operacional além do tamanho nominal dos artefatos.
- **Dimensionamento inicial sugerido (ponto de partida):**
  - **CPU:** 2 vCPUs (processamento XML, geração de HTML com Base64 e renderização PDF).
  - **Memória RAM:** 2 GiB a 4 GiB (arquivos `output.xml` grandes e incorporação de evidências em Base64 elevam o consumo de memória durante importação e renderização).
  - **Disco:** mínimo de 20 GiB a 50 GiB inicialmente, ajustável conforme o número de sistemas e o volume de screenshots/vídeos (lembrando que cada importação pode extrair temporariamente até `1 GiB` por padrão).
- **Backup e recuperação:**
  - Realizar backup periódico do banco SQLite utilizando método consistente com modo WAL (ex.: comando `sqlite3 <banco> ".backup '<destino>'"` ou snapshot consistente) em conjunto com o diretório `executions/`.
  - Definir política de retenção de backups e testar restauração periodicamente.
- **Manutenção operacional:**
  - Monitorar espaço em disco, saúde do processo HTTP (ex.: health check em `GET /public/api/systems`) e logs da aplicação/proxy reverso.
  - Executar periodicamente a verificação/limpeza de artefatos órfãos (`core/database_admin.py` ou interface administrativa) caso ocorram interrupções abruptas do servidor.

### 4.6 Variáveis de ambiente suportadas

| Variável | Padrão | Finalidade |
|---|---|---|
| `ROBOT_REPORT_HOST` | `127.0.0.1` (`0.0.0.0` no Docker) | Interface de rede em que o `gui.py` escuta. |
| `ROBOT_REPORT_PORT` | `0` (porta aleatória) / `5000` no Docker | Porta TCP de escuta do servidor web. |
| `ROBOT_REPORT_ORIGIN` | Derivada de host/porta | Origem HTTP/HTTPS esperada para validação das rotas administrativas. |
| `ROBOT_REPORT_NO_BROWSER` | Não definida (`1` no Docker) | Quando `1`, impede abertura automática do navegador ao iniciar `gui.py`. |
| `ROBOT_REPORT_DATABASE` | `robot-results/report_history.sqlite3` | Caminho completo do arquivo SQLite (a pasta `executions/` será criada ao lado dele). |
| `ROBOT_REPORT_INGEST_TOKEN` | Vazia (desabilitada) | Segredo Bearer obrigatório para autenticar `POST /api/automation/imports` e `GET /api/automation/imports/{id}`. |
| `ROBOT_REPORT_MAX_UPLOAD_BYTES` | `524288000` (`500 MiB`) | Limite máximo de tamanho do arquivo ZIP recebido. |
| `ROBOT_REPORT_MAX_UNPACKED_BYTES` | `1073741824` (`1 GiB`) | Limite máximo de tamanho total descompactado do ZIP. |
| `ROBOT_REPORT_SWA_TOKEN` | Não definida | Token opcional para publicação do catálogo estático via Azure Static Web Apps CLI (`swa`). |
| `ROBOT_REPORT_WEBHOOK_URL` | Não definida | URL HTTP/HTTPS de destino para notificações pós-importação (desabilitado se vazia). |
| `ROBOT_REPORT_WEBHOOK_FORMAT` | `json` | Formato do payload do webhook: `json`, `slack` ou `teams`. |
| `ROBOT_REPORT_WEBHOOK_ON` | `failures` | Gatilho do webhook: `failures` (falhas/queda/regressão), `regressions` (apenas regressão nova ou queda de aprovação) ou `always`. |
| `ROBOT_REPORT_WEBHOOK_TOKEN` | Não definida | Token opcional enviado em `Authorization: Bearer <token>` na chamada do webhook. |
| `ROBOT_REPORT_WEBHOOK_TIMEOUT` | `10` | Timeout em segundos para chamada do webhook (máximo `60`). |
| `ROBOT_REPORT_PUBLIC_URL` | Não definida | URL base do catálogo (ex.: `https://robot-reports.empresa.local`) para incluir link direto do relatório nas notificações. |

---

## 5. Checklist de Implantação na Empresa

Antes de liberar o acesso corporativo ao sistema, recomenda-se validar os seguintes itens junto às equipes de Infraestrutura, Segurança e QA:

- [ ] **Hospedagem e WSGI:** aplicação empacotada (Docker ou serviço systemd) rodando atrás de servidor WSGI em **processo único** (1 worker, múltiplas threads).
- [ ] **HTTPS e DNS:** endereço corporativo configurado com certificado TLS válido no proxy reverso e porta interna da aplicação isolada por firewall.
- [ ] **Limites de proxy:** tamanho máximo de corpo HTTP (`>= 500 MiB` ou conforme política interna) e timeouts ajustados no proxy reverso.
- [ ] **Controle de acesso:** rotas `/public*` restritas à intranet/VPN (ou protegidas por SSO no proxy) e rotas administrativas (`/`, `/api/*`, `/api/shutdown`) bloqueadas para acesso externo.
- [ ] **Gestão de segredos:** `ROBOT_REPORT_INGEST_TOKEN` gerado com alta entropia, armazenado em cofre/variável secreta do Azure DevOps e ausente de repositórios Git.
- [ ] **Conectividade CI/CD:** agentes de pipeline alcançam a URL HTTPS do servidor e conseguem autenticar em `/api/automation/imports`.
- [ ] **Operação offline (se aplicável):** `frontend/assets/chart.umd.min.js` vendorizado na imagem caso os usuários não possuam acesso ao CDN `cdn.jsdelivr.net`.
- [ ] **Classificação de dados:** revisão dos testes Robot Framework para garantir que `output.xml`, logs e screenshots não exponham senhas, tokens ou dados sensíveis indevidamente.
- [ ] **Persistência e backup:** volume em disco local/bloco provisionado para o SQLite e `executions/`, com rotina automatizada de backup e monitoramento de espaço em disco.

---

## 6. Documentação Relacionada no Repositório

- [README.md](../README.md) — visão geral rápida, instalação e comandos básicos.
- [Arquitetura e controles de segurança](SEGURANCA_ARQUITETURA.md) — detalhamento técnico dos controles de segurança e limites de ingestão.
- [Guia do Azure DevOps e Robot Report Generator](GUIA_AZURE_DEVOPS_E_ROBOT_REPORT.md) — fluxo ponta a ponta de integração com Azure Pipelines e matriz de responsabilidades.
- [Planejamento de escalabilidade](PLANEJAMENTO_ESCALABILIDADE.md) — diretrizes de evolução futura (retenção, desempenho e eventual migração para PostgreSQL em cenários de alta concorrência).
- [Inventário de arquivos](DOCUMENTACAO_ARQUIVOS.md) — mapa completo de módulos, templates e scripts do projeto.
