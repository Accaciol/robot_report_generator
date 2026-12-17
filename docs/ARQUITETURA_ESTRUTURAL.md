# Arquitetura Estrutural — Robot Report Generator

Este documento descreve a arquitetura estrutural do **Robot Report Generator**: suas camadas, componentes, dependências entre módulos, modelo de domínio, esquema de persistência, fluxos de execução, modelo de concorrência e fronteiras de segurança, com base na implementação atual do repositório.

---

## 1. Visão Arquitetural Geral

O sistema adota uma arquitetura de **monólito modular em camadas** escrito em Python, com três pontos de entrada principais (Interface Web/API HTTP, CLI e scripts operacionais) convergindo sobre um núcleo compartilhado (`core/`) e um conjunto de modelos de domínio tipados (`models.py`).

A persistência segue um **modelo híbrido**:
- **SQLite (modo WAL):** fonte de verdade para cadastro de sistemas, histórico de execuções, métricas agregadas e snapshots por teste.
- **Sistema de arquivos (`executions/`):** armazena o pacote ZIP original e os resultados completos (`output.xml` + evidências) apenas da **execução mais recente** de cada sistema, além de diretórios temporários de *staging* durante importações.

```mermaid
flowchart TD
    subgraph Entradas["Camada de Entrada e Integração"]
        CLI["CLI (main.py / robot-report)"]
        GUI["Servidor Web (gui.py / robot-report-gui)"]
        SCR["Script Operacional (scripts/update_robot_results.py)"]
        AZP["Azure Pipelines (infra/azure-pipelines/robot-report-import.yml)"]
    end

    subgraph WebLayer["Camada HTTP e Orquestração Web"]
        WAPP["core/web_app.py (Flask, Rotas, Middleware de Segurança)"]
        WSVC["core/web_services.py (Consultas desacopladas de HTTP)"]
        WJOB["core/web_jobs.py (JobManager: fila sequencial + subprocesso CLI)"]
        WEBFE["frontend/web/ (HTML, CSS, JS: Admin / e Público /public)"]
    end

    subgraph Domain["Camada de Domínio e Serviços (core/)"]
        IMP["core/import_service.py (Validação ZIP, Staging, SHA-256)"]
        PAR["core/xml_parser.py (RobotOutputParser + ResultVisitor)"]
        HIS["core/history_manager.py (Snapshots, Flaky Tests, Deltas)"]
        OVR["core/catalog_overview.py (Agregações e Tendências 30/90/365/all)"]
        CAT["core/catalog.py (Fachada de Catálogo)"]
        ADM["core/database_admin.py (Limpeza de Órfãos)"]
        AZPUB["core/azure_publish.py (Deploy opcional Azure SWA)"]
    end

    subgraph Presentation["Camada de Renderização e Saída"]
        REND["core/report_renderer.py (Jinja2 + Base64 + Chart.js)"]
        CREP["core/catalog_report.py (Catálogo HTML Único e Site Estático)"]
        PDF["core/pdf_summary.py (ReportLab PDF Customizado)"]
        TMPL["frontend/report_templates/ (Templates Jinja2)"]
    end

    subgraph Models["Modelo de Domínio"]
        MOD["models.py (Dataclasses tipadas)"]
    end

    subgraph Persistence["Camada de Persistência"]
        SQL["core/sqlite_store.py (SQLiteStore)"]
        DB[("SQLite WAL\nreport_history.sqlite3")]
        FS["Sistema de Arquivos\nexecutions/<system>/<exec>/ e .pending-*"]
    end

    AZP -->|HTTP Bearer Token| WAPP
    GUI --> WAPP
    WEBFE --> WAPP
    WAPP --> WSVC
    WAPP --> WJOB
    WAPP --> IMP
    WAPP --> ADM
    WAPP --> PDF
    WAPP --> REND
    WJOB -->|subprocess.Popen| CLI

    CLI --> IMP
    CLI --> PAR
    CLI --> HIS
    CLI --> REND
    CLI --> CREP
    CLI --> PDF
    SCR --> IMP
    SCR --> SQL
    SCR --> AZPUB

    WSVC --> OVR
    WSVC --> SQL
    CAT --> IMP
    CAT --> SQL
    ADM --> SQL
    AZPUB --> CREP

    IMP --> PAR
    IMP --> SQL
    CREP --> OVR
    CREP --> REND
    CREP --> SQL
    PDF --> SQL
    REND --> TMPL

    PAR --> MOD
    HIS --> MOD
    REND --> MOD
    SQL --> MOD

    SQL --> DB
    SQL --> FS
```

---

## 2. Organização Estrutural por Camadas e Módulos

### 2.1 Camada de Entrada (Entrypoints)

| Módulo | Papel estrutural |
|---|---|
| `main.py` | Ponto de entrada da CLI (`robot-report`). Orquestra importação (pasta, ZIP ou `output.xml`), geração de HTML individual, catálogo consolidado (`--catalog-report`), site estático (`--site-dir`) e PDF (`--pdf`). Também atua como executor isolado invocado pelo `JobManager`. |
| `gui.py` | Inicializa o app Flask (`create_app`), configura host/porta/origem (`LOCAL_ORIGIN`), gera e exibe a URL com token de sessão e gerencia o ciclo de vida do servidor (`werkzeug.serving.make_server`) e o encerramento limpo das extensões `jobs` e `imports`. |
| `scripts/update_robot_results.py` | Utilitário de manutenção em linha de comando para importar, listar e remover execuções no SQLite, disparando opcionalmente `publish_if_configured`. |
| `infra/azure-pipelines/robot-report-import.yml` | Template de integração contínua que compacta resultados com `ArchiveFiles@2`, envia via `curl` para `/api/automation/imports` e realiza *polling* de conclusão via `jq`. |

### 2.2 Camada Web, Serviços e Orquestração

| Módulo | Responsabilidade principal |
|---|---|
| `core/web_app.py` | Fábrica da aplicação Flask (`create_app`), definição de todas as rotas (administrativas, públicas e de automação), hooks de segurança (`before_request` / `after_request`), controle de taxa e concorrência do PDF público e tratamento padronizado de erros (`400`, `403`, `413`). |
| `core/web_services.py` | Serviços de leitura e mutação usados pela interface administrativa (`catalog_systems`, `catalog_overview`, `list_history`, `remove_history`), isolados de objetos Flask (`request`/`response`). |
| `core/web_jobs.py` | Implementa `JobManager`: fila sequencial em memória executada em thread *daemon* dedicada, lançando um subprocesso `python -u main.py ... --no-report` por item, drenando `stdout/stderr` continuamente, registrando logs/erros em `deque` limitado e suportando cancelamento (`SIGTERM` com fallback `SIGKILL`). |
| `frontend/web/` | Interface administrativa (`index.html`, `app.js`, `app.css`) e catálogo público (`public_catalog.html`, `public_catalog.js`, `public_catalog.css`), construídos em HTML/CSS/JavaScript sem frameworks externos. |

### 2.3 Camada de Domínio e Regras de Negócio

| Módulo | Responsabilidade principal |
|---|---|
| `core/import_service.py` | Implementa `extract_archive` e `ImportService`. Controla validação estrita de ZIPs (limites, *path traversal*, duplicatas, tipos não regulares), gerenciamento de staging em `.pending-*` com expiração de 30 minutos (`PENDING_TTL_SECONDS`), cálculo de fingerprint SHA-256 do `output.xml` e envio atômico ao `SQLiteStore`. |
| `core/xml_parser.py` | Implementa `RobotOutputParser` e `_CollectorVisitor` (estendendo `robot.result.visitor.ResultVisitor`). Converte `output.xml` nas dataclasses de `models.py`, extrai passos BDD/Gherkin (`Given`/`When`/`Then`/`And`/`But`), captura referências de screenshots e vídeos em mensagens HTML e infere metadados do sistema e ambiente. |
| `core/history_manager.py` | Funções analíticas puras (sem persistência): normalização de timestamps, extração de snapshots de testes (`_test_snapshots`), detecção de testes instáveis (`detect_flaky_tests`) e cálculo de variação entre execuções (`compute_delta_stats`). |
| `core/catalog_overview.py` | Agrega métricas mais recentes por sistema e constrói séries diárias de aprovação (consolidada e por sistema) para os recortes suportados (`30`, `90`, `365` e `all`). |
| `core/catalog.py` | Fachada de compatibilidade (`Catalog`) que expõe operações de catálogo delegando integralmente a persistência para `SQLiteStore` e `ImportService`. |
| `core/database_admin.py` | Encapsula descoberta e remoção de diretórios de artefatos órfãos (`orphaned_artifacts`, `cleanup_orphaned_artifacts`). |
| `core/azure_publish.py` | Publica opcionalmente o catálogo estático via CLI `swa` quando `ROBOT_REPORT_SWA_TOKEN` está configurado, com timeout de 180s e sanitização de erro. |

### 2.4 Camada de Renderização e Apresentação

| Módulo | Responsabilidade principal |
|---|---|
| `core/report_renderer.py` | Implementa `ReportRenderer` com Jinja2 (`autoescape` ativo). Embute screenshots e vídeos (até 8 MiB) em Data URIs Base64 com cache por arquivo, resolve Chart.js local (`frontend/assets/chart.umd.min.js`) ou fallback CDN, e grava arquivos HTML de forma atômica (`tempfile` + `os.replace`). |
| `core/catalog_report.py` | Gera o catálogo consolidado em arquivo único (`render_catalog`) ou site estático completo (`render_site`), produzindo `index.html`, `systems/<id>.html`, `version.json` e `staticwebapp.config.json`, além de remover HTMLs obsoletos de sistemas excluídos. |
| `core/pdf_summary.py` | Constrói resumos leves sem evidências (`build_summary`), coleta dados de múltiplos sistemas do SQLite (`collect_systems_data`) e gera PDFs paginados e customizáveis via ReportLab (`render_pdf`, `render_custom_pdf`). |
| `frontend/report_templates/` | Templates modulares Jinja2: `report_template.html` (que inclui `_report_styles.html`, `_report_body.html` e `_report_scripts.html`) e `catalog_template.html`. |

---

## 3. Modelo de Domínio (`models.py`)

Toda a informação extraída do `output.xml` atravessa as dataclasses de `models.py` antes de chegar ao armazenamento ou aos templates. Essa fronteira impede que a camada de apresentação ou persistência dependa de objetos internos da API do Robot Framework (`robot.result`).

```mermaid
classDiagram
    class Status {
        <<enumeration>>
        PASS
        FAIL
        SKIP
        NOT_RUN
    }

    class ReportData {
        +ExecutionStats stats
        +list~SuiteResult~ suites
        +list~HistoryEntry~ history
        +str generated_at
        +list~str~ errors
        +str version
        +str system_version
        +str title
        +dict environment
        +list flaky_tests
        +str issue_url_pattern
        +dict delta_stats
        +str detailed_execution_id
    }

    class ExecutionStats {
        +int total
        +int passed
        +int failed
        +int skipped
        +float elapsed_s
        +datetime start_time
        +pass_rate() float
    }

    class SuiteResult {
        +str name
        +str doc
        +str source
        +list~TestResult~ tests
        +list~SuiteResult~ suites
        +all_tests() list~TestResult~
        +status_summary() dict
    }

    class TestResult {
        +str name
        +Status status
        +str suite_name
        +str doc
        +list~str~ tags
        +str message
        +list~KeywordResult~ keywords
        +float elapsed_s
        +list~str~ gherkin_steps
        +str failed_step
        +is_failed() bool
        +stable_id() str
    }

    class KeywordResult {
        +str name
        +Status status
        +str doc
        +list~str~ args
        +list~str~ messages
        +list~Artifact~ artifacts
        +list~KeywordResult~ children
        +float elapsed_s
        +str gherkin_step
    }

    class Artifact {
        +str kind
        +str original_path
        +str embedded_data_uri
        +bool missing
        +str artifact_id
    }

    class HistoryEntry {
        +str timestamp
        +int total
        +int passed
        +int failed
        +int skipped
        +float elapsed_s
        +float pass_rate
        +str version
        +list tests
        +str execution_id
        +str system_version
    }

    ReportData *-- ExecutionStats
    ReportData *-- "0..*" SuiteResult
    ReportData *-- "0..*" HistoryEntry
    SuiteResult *-- "0..*" SuiteResult : sub-suítes
    SuiteResult *-- "0..*" TestResult
    TestResult *-- "0..*" KeywordResult
    TestResult --> Status
    KeywordResult *-- "0..*" KeywordResult : sub-keywords
    KeywordResult *-- "0..*" Artifact
    KeywordResult --> Status
```

---

## 4. Arquitetura de Persistência (SQLite + Sistema de Arquivos)

### 4.1 Esquema relacional (`core/sqlite_store.py`)

O banco opera em **SQLite** com `PRAGMA journal_mode = WAL`, `PRAGMA foreign_keys = ON`, `PRAGMA busy_timeout = 30000` e controle de versão via `PRAGMA user_version` (atualmente versão `2`).

```mermaid
erDiagram
    systems ||--o{ executions : "possui"
    executions ||--o{ test_snapshots : "contém"

    systems {
        TEXT id PK "Identificador validado (a-z, 0-9, hífen)"
        TEXT name "Nome exibido do sistema"
        TEXT created_at "Timestamp ISO UTC"
    }

    executions {
        INTEGER id PK "AUTOINCREMENT"
        TEXT system_id FK "REFERENCES systems(id) ON DELETE CASCADE"
        TEXT execution_id "SHA-256 do output.xml (UNIQUE com system_id)"
        TEXT timestamp "Data/hora da execução normalizada"
        TEXT system_version "Versão do produto testado"
        INTEGER total "Total de testes"
        INTEGER passed "Testes aprovados"
        INTEGER failed "Testes reprovados"
        INTEGER skipped "Testes ignorados"
        REAL elapsed_s "Duração total em segundos"
        REAL pass_rate "Taxa de aprovação (%)"
        TEXT archive_relpath "Caminho relativo do original.zip (somente mais recente)"
        TEXT results_relpath "Caminho relativo de results/ (somente mais recente)"
        TEXT imported_at "Timestamp da importação"
    }

    test_snapshots {
        INTEGER execution_pk PK,FK "REFERENCES executions(id) ON DELETE CASCADE"
        TEXT stable_id PK "suite_name::test_name"
        TEXT suite_name "Nome da suíte"
        TEXT test_name "Nome do teste"
        TEXT status "PASS / FAIL / SKIP / NOT RUN"
        REAL elapsed_s "Duração do teste"
        INTEGER artifacts "Quantidade de evidências no teste"
    }

    schema_migrations {
        INTEGER version PK "Versão aplicada do esquema"
        TEXT applied_at "Data/hora da migração"
    }
```

Índices estruturais criados no esquema:
- `UNIQUE(system_id, execution_id)` em `executions` (garantia de deduplicação no banco).
- `executions_by_system_date` em `executions(system_id, timestamp, execution_id)`.
- `test_snapshots_by_test` em `test_snapshots(stable_id, execution_pk)`.

### 4.2 Estrutura física em disco

O diretório pai do arquivo SQLite centraliza o banco e os artefatos no mesmo sistema de arquivos (permitindo movimentação atômica do *staging*):

```text
<diretorio-de-dados>/
├── report_history.sqlite3          # Banco SQLite principal (+ -wal / -shm em execução)
└── executions/
    ├── .pending-<random>/          # Diretórios temporários de staging (TTL 30 min)
    │   ├── original.zip
    │   └── results/
    │       ├── output.xml
    │       └── ... (evidências)
    └── <system_id>/
        └── <execution_id_sha256>/  # Mantido apenas para a execução mais recente do sistema
            ├── original.zip
            └── results/
                ├── output.xml
                └── ... (screenshots/vídeos)
```

**Política de retenção física:** quando uma nova execução se torna a mais recente de um sistema, os diretórios de artefatos das execuções anteriores daquele sistema são removidos do disco e seus ponteiros `archive_relpath` / `results_relpath` são limpos, preservando integralmente o histórico tabular e os `test_snapshots` no SQLite.

---

## 5. Fluxos Estruturais de Execução

### 5.1 Fluxo de ingestão assíncrona (Pipeline / Interface Web)

Tanto a interface administrativa quanto a API de automação reutilizam o mesmo núcleo de processamento (`main.py --no-report`) via subprocesso gerenciado pelo `JobManager`.

```mermaid
sequenceDiagram
    participant C as Cliente (Pipeline ou Admin UI)
    participant W as web_app.py (Flask)
    participant I as ImportService
    participant J as JobManager (Thread)
    participant M as Subprocesso (main.py --no-report)
    participant S as SQLiteStore + Disco

    C->>W: POST /api/automation/imports (ZIP + metadados)
    W->>W: Valida Bearer Token e metadados
    W->>I: prepare_upload(stream)
    I->>I: Salva em .pending-*, valida e extrai ZIP, parseia XML
    I-->>W: upload_id + preview/execution_date
    W->>I: consume_upload(upload_id)
    W->>J: start([source], database)
    W-->>C: 202 Accepted {import_id, status_url}

    J->>M: subprocess.Popen(python -u main.py --results-dir ... --no-report)
    M->>I: import_source(...)
    I->>S: add_execution() (transação SQLite + move staging para executions/)
    S->>S: Remove artefatos da execução anterior (mantém métricas/snapshots)
    M-->>J: exit code 0 + logs stdout/stderr
    J->>J: Remove staging restante e grava status em completed_runs

    loop Polling até active == false
        C->>W: GET /api/automation/imports/{import_id}
        W->>J: status(import_id)
        W-->>C: 200 OK {active, items, errors}
    end
```

### 5.2 Fluxo de consulta pública e renderização sob demanda

O catálogo público não pré-renderiza HTML em disco a cada importação: ele lê os metadados no SQLite e renderiza o relatório detalhado sob demanda a partir do `output.xml` e evidências da execução mais recente.

```mermaid
sequenceDiagram
    participant B as Navegador (/public)
    participant W as web_app.py
    participant S as SQLiteStore
    participant P as RobotOutputParser
    participant R as ReportRenderer / pdf_summary

    B->>W: GET /public/api/overview?period=30
    W->>S: systems()
    W-->>B: JSON (cards atuais + séries diárias por sistema)

    B->>W: GET /public/reports/<system_id> (via iframe sandbox)
    W->>S: load(system_id) + report_data()
    S->>P: parse(executions/<system>/<current>/results/output.xml)
    P-->>S: suites, stats, environment
    S-->>W: ReportData (com histórico, flaky_tests e delta_stats)
    W->>R: render_html(data) (embute evidências em Base64 + Jinja2)
    R-->>W: HTML standalone
    W-->>B: text/html (Cache-Control: no-store, CSP sandbox)

    B->>W: POST /public/api/pdf {systems, sections, title}
    W->>W: Valida limites, rate-limit (10s/IP) e adquire pdf_generation_lock
    W->>R: collect_systems_data() + render_custom_pdf()
    W-->>B: application/pdf (arquivo temporário limpo ao fechar resposta)
```

---

## 6. Modelo de Concorrência, Processos e Estado em Memória

A compreensão da divisão entre **estado em memória** e **estado persistido** é essencial para operar e escalar o sistema com segurança:

| Recurso / Estado | Onde reside | Mecanismo de sincronização | Implicação arquitetural |
|---|---|---|---|
| **Fila de importação e logs** (`JobManager.items`, `logs`, `errors`, `completed_runs`) | Memória do processo web | `threading.RLock` + `threading.Event` | Permite **1 trabalho ativo por vez**. Reiniciar o servidor limpa o histórico de status de jobs em memória (limite de 100 `completed_runs`, 3.000 linhas de log e 50 erros). |
| **Execução da importação** | Subprocesso filho (`main.py`) | `subprocess.Popen` em thread *daemon* | Isola memória do parsing de XMLs grandes e permite cancelamento real (`terminate` / `kill`) sem derrubar o servidor web. |
| **Uploads pendentes** (`ImportService.pending`) | Memória + pasta `.pending-*` em disco | `threading.RLock` + expiração de 30 min | Depende de afinidade com o mesmo processo entre `/api/imports/preview` e `/api/imports`. |
| **Token de sessão admin** (`SESSION_TOKEN`) | Memória (`app.config`) | Gerado via `secrets.token_urlsafe(32)` na inicialização | Exclusivo da instância em execução. |
| **Controle de PDF público** (`pdf_generation_lock`, `pdf_last_request`) | Memória do processo web | `threading.Lock` (não bloqueante para geração + lock de taxa por IP) | Apenas **1 PDF** é gerado por vez no processo; intervalo mínimo de 10s por `remote_addr`. |
| **Banco de dados e artefatos** | Disco (SQLite WAL + `executions/`) | Transações SQLite + `busy_timeout = 30s` + movimentação atômica | Sobrevive a reinicializações; requer disco local/bloco (evitar NFS/SMB para WAL). |

> **Restrição estrutural importante:** por concentrar `JobManager`, `ImportService.pending`, locks de PDF e `SESSION_TOKEN` em memória de processo, a aplicação web foi projetada para rodar em **processo único** (1 worker WSGI com múltiplas threads). Escalabilidade horizontal com múltiplas réplicas exige externalizar fila/estado (ex.: Redis/Celery) e migrar o banco para um SGBD cliente-servidor (ex.: PostgreSQL), conforme previsto em [PLANEJAMENTO_ESCALABILIDADE.md](PLANEJAMENTO_ESCALABILIDADE.md).

---

## 7. Fronteiras de Segurança e Pipeline HTTP

O módulo `core/web_app.py` impõe uma separação rígida de acesso no hook `@app.before_request` e reforça políticas de navegador no `@app.after_request`:

```mermaid
flowchart LR
    REQ["Requisição HTTP"] --> BR{"@app.before_request"}
    BR -->|"/api/automation/*"| AUT["Exige Authorization: Bearer\n(ROBOT_REPORT_INGEST_TOKEN)\ncomparação tempo constante"]
    BR -->|"/public, /public/*,\n/static/public_catalog.*"| PUB["Sem login\nApenas GET/HEAD\n(POST só em /public/api/pdf)"]
    BR -->|"Demais rotas\n(/, /api/*, /reports/*)"| ADM["Exige host == LOCAL_ORIGIN,\nOrigin válido, não cross-site,\nX-Session-Token ou cookie robot_session"]

    AUT --> VIEW["View Flask"]
    PUB --> VIEW
    ADM --> VIEW

    VIEW --> AR["@app.after_request\nCache-Control: no-store\nX-Content-Type-Options: nosniff\nReferrer-Policy: no-referrer\nX-Frame-Options (SAMEORIGIN / DENY)\nContent-Security-Policy (strict ou sandbox)"]
```

---

## 8. Decisões Arquiteturais e Trade-offs

1. **Desacoplamento via `models.py`:** isolar o parser do Robot Framework atrás de dataclasses evita acoplamento dos templates Jinja2, do ReportLab e do SQLite à API interna do Robot.
2. **Reutilização do caminho CLI via subprocesso (`JobManager`):** executar `main.py --no-report` como processo filho garante paridade comportamental entre CLI e Web, facilita cancelamento seguro e devolve a memória alocada no parsing de `output.xml` volumosos ao sistema operacional ao fim de cada importação.
3. **Armazenamento híbrido (SQLite + disco somente da execução corrente):** equilibra consultas rápidas de histórico longo com controle do crescimento de disco causado por screenshots e vídeos pesados.
4. **Renderização dinâmica no catálogo público vs. exportação estática:** o servidor `/public` renderiza relatórios HTML sob demanda sem duplicar arquivos HTML em disco, enquanto `core/catalog_report.py` mantém a capacidade de gerar um único HTML portátil ou um site estático completo para hospedagem sem backend.
5. **Frontend sem bundler/framework:** páginas em HTML/CSS/JS nativo reduzem dependências de build e simplificam empacotamento em Python/Docker; a única dependência externa opcional de frontend é o Chart.js v4 (que pode ser vendorizado em `frontend/assets/chart.umd.min.js` para operação 100% offline).

---

## 9. Referências Cruzadas

- [Documentação do Sistema e Requisitos de Infraestrutura](DOCUMENTACAO_SISTEMA.md)
- [Arquitetura e Controles de Segurança](SEGURANCA_ARQUITETURA.md)
- [Inventário de Arquivos do Projeto](DOCUMENTACAO_ARQUIVOS.md)
- [Planejamento de Escalabilidade](PLANEJAMENTO_ESCALABILIDADE.md)
