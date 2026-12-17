"""Gera um relatório HTML de demonstração com dados fictícios.

O relatório sai em um único arquivo (gráficos e imagens embutidos), que abre
direto no navegador, sem servidor e sem internet: serve para mostrar a
ferramenta a alguém sem expor dados reais.

Como funciona: para um sistema fictício ("Loja Virtual"), executa de verdade
oito rodadas de testes Robot que só simulam os passos (Sleep, Fail,
Should Be Equal...), em dois processos simultâneos para mostrar paralelismo.
Os horários do output.xml são ampliados para durações realistas e cada rodada
é importada em um banco SQLite temporário com data, versão e rastreabilidade
próprias. Por fim, registra triagem, quarentena e meta e renderiza o relatório
como o servidor faz.

Uso:
    python scripts/generate_demo_report.py
    python scripts/generate_demo_report.py --output /tmp/relatorio-demo.html
"""
from __future__ import annotations

import argparse
import random
import struct
import subprocess
import sys
import tempfile
import zlib
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Optional
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.import_service import ImportService  # noqa: E402
from core.report_renderer import ReportRenderer  # noqa: E402
from core.sqlite_store import SQLiteStore  # noqa: E402

SYSTEM_ID = "loja-virtual-demo"
SYSTEM_NAME = "Loja Virtual (demonstração)"
REPORT_TITLE = "Relatório de Execução — Testes BDD"
VERSIONS = ["2.3.0", "2.3.0", "2.3.1", "2.3.1", "2.4.0", "2.4.0", "2.4.1", "2.4.1"]
RUNS = len(VERSIONS)
# Os testes dormem 1/TIME_SCALE do tempo exibido; os horários são ampliados depois.
TIME_SCALE = 25
DEFAULT_OUTPUT = ROOT / "local-data" / "reports" / "relatorio-demo.html"
LAST = RUNS - 1

Outcome = Optional[tuple]


@dataclass
class Scenario:
    name: str
    steps: tuple[str, str, str]
    seconds: float
    tags: tuple[str, ...] = ()
    doc: str = ""
    outcome: Callable[[int], Outcome] = lambda run: None
    exists: Callable[[int], bool] = lambda run: True
    evidence: str = ""
    warn: Callable[[int], str] = lambda run: ""
    slow: Callable[[int], float] = lambda run: 1.0


@dataclass
class Suite:
    name: str
    doc: str
    scenarios: list[Scenario] = field(default_factory=list)


def fail_when(runs, outcome) -> Callable[[int], Outcome]:
    selected = set(runs)
    return lambda run: outcome if run in selected else None


SUITES_PROCESS_1 = [
    Suite("Autenticação", "Acesso à conta do cliente.", [
        Scenario("Login com credenciais válidas",
                 ("Given que o cliente está na tela de login",
                  "When ele informa e-mail e senha corretos",
                  "Then a página inicial exibe o nome do cliente"), 3.1, ("smoke", "critical")),
        Scenario("Login com senha inválida",
                 ("Given que o cliente possui cadastro ativo",
                  "When ele informa uma senha incorreta",
                  "Then o sistema exibe a mensagem de credenciais inválidas"), 2.4, ("regression",)),
        Scenario("Bloquear conta após 3 tentativas",
                 ("Given que o cliente errou a senha duas vezes",
                  "When ele erra a senha pela terceira vez",
                  "Then a conta fica bloqueada por 15 minutos"), 5.8, ("regression", "seguranca")),
        Scenario("Recuperar senha por e-mail",
                 ("Given que o cliente esqueceu a senha",
                  "When ele solicita a recuperação de senha",
                  "Then recebe o e-mail com o link de redefinição"), 4.5, ("regression",),
                 outcome=fail_when((2, 3, 4), ("fail", "E-mail de recuperação não chegou em 60 s"))),
        Scenario("Login via SSO corporativo",
                 ("Given que o cliente usa a conta corporativa",
                  "When ele escolhe entrar com SSO",
                  "Then é autenticado pelo provedor de identidade"), 6.3, ("sso",),
                 outcome=fail_when((3, 4, 5, 6), ("fail", "Falha ao redirecionar para o provedor SSO: HTTP 502 Bad Gateway"))),
        Scenario("Encerrar sessão",
                 ("Given que o cliente está autenticado",
                  "When ele clica em sair",
                  "Then volta para a tela de login"), 1.6, ("smoke",)),
    ]),
    Suite("Catálogo", "Busca e exibição de produtos.", [
        Scenario("Buscar produto por nome",
                 ("Given que o catálogo possui produtos cadastrados",
                  "When o cliente busca por notebook",
                  "Then a lista mostra apenas notebooks"), 3.2, ("smoke",),
                 outcome=fail_when((1, 3, 6), ("fail", "Tempo limite de 5 s excedido aguardando os resultados da busca"))),
        Scenario("Filtrar por categoria",
                 ("Given que o cliente está na vitrine",
                  "When ele filtra pela categoria Eletrônicos",
                  "Then só aparecem produtos dessa categoria"), 2.9, ("regression",)),
        Scenario("Ordenar por menor preço",
                 ("Given que a busca retornou vários produtos",
                  "When o cliente ordena por menor preço",
                  "Then o primeiro produto é o mais barato"), 3.5, ("regression",)),
        Scenario("Paginar resultados",
                 ("Given que a busca retornou mais de 20 produtos",
                  "When o cliente avança para a página 2",
                  "Then são exibidos os próximos 20 produtos"), 2.2, ("regression",)),
        Scenario("Exibir detalhes do produto",
                 ("Given que o cliente encontrou o produto desejado",
                  "When ele abre a página do produto",
                  "Then vê preço, fotos e prazo de entrega"), 2.7, ("smoke", "critical")),
        Scenario("Produto indisponível (fluxo antigo)",
                 ("Given que um produto está sem estoque",
                  "When o cliente abre a página desse produto",
                  "Then o botão de compra fica desabilitado"), 2.0, ("legado",),
                 exists=lambda run: run <= 5),
        Scenario("Avisar quando o produto chegar",
                 ("Given que um produto está sem estoque no momento",
                  "When o cliente pede para ser avisado",
                  "Then recebe a confirmação do alerta de estoque"), 2.6, ("regression",),
                 exists=lambda run: run >= 6),
    ]),
    Suite("Carrinho", "Itens, cupons e frete.", [
        Scenario("Adicionar item ao carrinho",
                 ("Given que o cliente está na página de um produto",
                  "When ele adiciona o produto ao carrinho",
                  "Then o carrinho mostra 1 item"), 2.5, ("smoke", "critical")),
        Scenario("Remover item do carrinho",
                 ("Given que o carrinho possui dois itens",
                  "When o cliente remove um deles",
                  "Then o carrinho mostra 1 item restante"), 1.9, ("regression",)),
        Scenario("Alterar quantidade",
                 ("Given que o carrinho possui um item",
                  "When o cliente altera a quantidade para 3",
                  "Then o subtotal é recalculado"), 2.3, ("regression",)),
        Scenario("Aplicar cupom válido",
                 ("Given que o carrinho totaliza R$ 199,90",
                  "When o cliente aplica o cupom DESCONTO10",
                  "Then o total passa a ser R$ 179,91"), 2.8, ("regression",),
                 doc="O cupom DESCONTO10 dá 10% de desconto sobre o subtotal.",
                 outcome=fail_when((LAST,), ("equal", "R$ 199,90", "R$ 179,91"))),
        Scenario("Rejeitar cupom expirado",
                 ("Given que o cupom NATAL2025 já expirou",
                  "When o cliente tenta aplicá-lo",
                  "Then o sistema informa que o cupom expirou"), 2.0, ("regression",)),
        Scenario("Calcular frete por CEP",
                 ("Given que o carrinho possui itens",
                  "When o cliente informa o CEP de entrega",
                  "Then são exibidas as opções de frete com prazo"), 4.0, ("regression",),
                 warn=lambda run: "Serviço de CEP respondeu em 2,8 s (limite recomendado: 2 s)" if run == LAST else ""),
    ]),
]

SUITES_PROCESS_2 = [
    Suite("Checkout", "Finalização da compra.", [
        Scenario("Finalizar compra com cartão de crédito",
                 ("Given que o carrinho está pronto para pagamento",
                  "When o cliente paga com cartão de crédito",
                  "Then o pedido é confirmado com número de protocolo"), 7.5, ("smoke", "critical")),
        Scenario("Finalizar compra com Pix",
                 ("Given que o cliente escolheu pagar com Pix",
                  "When ele confirma o pedido",
                  "Then o QR Code do Pix é exibido"), 6.2, ("smoke",),
                 outcome=lambda run: ("skip", "Pix ainda não disponível nesta versão") if run <= 2 else None),
        Scenario("Finalizar compra com boleto",
                 ("Given que o cliente escolheu pagar com boleto",
                  "When ele confirma o pedido com boleto",
                  "Then o boleto é gerado para download"), 6.8, ("regression",),
                 outcome=fail_when((5, 6, 7), ("fail", "Elemento 'btn-gerar-boleto' não encontrado após 10 s")),
                 evidence="checkout-boleto.png"),
        Scenario("Validar endereço inválido",
                 ("Given que o cliente está na etapa de entrega",
                  "When ele informa o CEP 00000-000",
                  "Then o formulário pede um CEP válido"), 3.9, ("regression",),
                 outcome=fail_when((6, 7), ("contain", "CEP não encontrado", "Informe um CEP válido")),
                 evidence="checkout-endereco.png"),
        Scenario("Respeitar valor mínimo do pedido",
                 ("Given que o carrinho totaliza R$ 15,00",
                  "When o cliente tenta finalizar a compra",
                  "Then o sistema informa o valor mínimo de R$ 20,00"), 2.9, ("regression",),
                 exists=lambda run: run >= 6),
        Scenario("Aplicar frete grátis acima de R$ 299",
                 ("Given que o carrinho totaliza R$ 350,00",
                  "When o cliente chega à etapa de entrega",
                  "Then o frete aparece como grátis"), 3.4, ("regression",)),
    ]),
    Suite("Pagamentos API", "Integração com o gateway de pagamento.", [
        Scenario("Autorizar pagamento",
                 ("Given um pedido aguardando pagamento",
                  "When a API envia a autorização ao gateway",
                  "Then o pagamento fica com status autorizado"), 1.2, ("api", "critical")),
        Scenario("Estornar pagamento",
                 ("Given um pagamento autorizado",
                  "When a API solicita o estorno",
                  "Then o pagamento fica com status estornado"), 1.5, ("api",),
                 outcome=fail_when((2, 4, 7), ("fail", "Gateway respondeu 504 após 30000 ms"))),
        Scenario("Recusar cartão sem saldo",
                 ("Given um cartão de teste sem saldo",
                  "When a API tenta autorizar o pagamento",
                  "Then o gateway recusa com o código 51"), 1.1, ("api",)),
        Scenario("Garantir idempotência da cobrança",
                 ("Given uma cobrança já enviada ao gateway",
                  "When a mesma requisição é reenviada",
                  "Then nenhuma cobrança duplicada é criada"), 1.8, ("api",)),
        Scenario("Consultar status do pedido",
                 ("Given um pedido pago",
                  "When a API consulta o status",
                  "Then retorna o status pago com data e valor"), 0.9, ("api",)),
    ]),
    Suite("Minha conta", "Área do cliente.", [
        Scenario("Editar dados do perfil",
                 ("Given que o cliente está na área Minha conta",
                  "When ele altera o telefone de contato",
                  "Then o novo telefone aparece no perfil"), 3.0, ("regression",)),
        Scenario("Alterar senha",
                 ("Given que o cliente está autenticado na área da conta",
                  "When ele define uma nova senha",
                  "Then consegue entrar com a nova senha"), 3.6, ("regression", "seguranca")),
        Scenario("Listar histórico de pedidos",
                 ("Given que o cliente já fez cinco pedidos",
                  "When ele abre o histórico de pedidos",
                  "Then vê os cinco pedidos do mais recente ao mais antigo"), 2.1, ("regression",),
                 slow=lambda run: 3.5 if run == LAST else 1.0),
        Scenario("Gerenciar favoritos",
                 ("Given que o cliente está vendo um produto",
                  "When ele marca o produto como favorito",
                  "Then o produto aparece na lista de favoritos"), 2.4, ("regression",),
                 exists=lambda run: run >= 4,
                 outcome=fail_when((LAST,), ("fail", "Elemento 'btn-favoritar' não encontrado após 5 s"))),
        Scenario("Configurar notificações push",
                 ("Given que o cliente usa o aplicativo",
                  "When ele ativa as notificações push",
                  "Then recebe uma notificação de teste"), 2.2, ("mobile",),
                 outcome=lambda run: ("skip", "Ambiente de homologação sem serviço de push")),
    ]),
]


# ---- Evidência: um "print" fictício de tela com o erro destacado ------------
def write_png(path: Path, width: int = 960, height: int = 540, accent=(196, 65, 58)) -> None:
    def rect_rows():
        background, header, card, line = (245, 246, 248), (49, 87, 201), (255, 255, 255), (214, 218, 225)
        for y in range(height):
            row = bytearray()
            for x in range(width):
                color = background
                if y < 56:
                    color = header
                elif 90 <= y <= 470 and 60 <= x <= 900:
                    color = card
                    if y in (140, 200, 260) and 100 <= x <= 860:
                        color = line
                    if 320 <= y <= 372 and 560 <= x <= 860:
                        border = y in (320, 321, 371, 372) or x in (560, 561, 859, 860)
                        color = accent if border else (252, 233, 231)
                    elif 330 <= y <= 362 and 100 <= x <= 480:
                        color = (228, 231, 236)
                row += bytes(color)
            yield b"\x00" + bytes(row)

    raw = b"".join(rect_rows())

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(raw, 9))
           + chunk(b"IEND", b""))
    path.write_bytes(png)


# ---- Geração das suítes Robot -----------------------------------------------
def robot_suite(suite: Suite, run: int, rng: random.Random) -> str:
    tests, keywords, names = [], [], set()
    for scenario in suite.scenarios:
        if not scenario.exists(run):
            continue
        outcome = scenario.outcome(run)
        seconds = scenario.seconds * rng.uniform(0.85, 1.15) * scenario.slow(run)
        tests.append(scenario.name)
        if scenario.doc:
            tests.append(f"    [Documentation]    {scenario.doc}")
        if scenario.tags:
            tests.append("    [Tags]    " + "    ".join(scenario.tags))
        for share, step in zip((0.2, 0.5, 0.3), scenario.steps):
            tests.append(f"    {step}")
            name = step.split(" ", 1)[1]
            if name in names:
                raise ValueError(f"Passo repetido: {step}")
            names.add(name)
            body = [f"    Sleep    {seconds * share / TIME_SCALE:.3f}"]
            if outcome and outcome[0] == "skip" and step.startswith("Given"):
                body.append(f"    Skip    {outcome[1]}")
            if step.startswith("Then"):
                warning = scenario.warn(run)
                if warning:
                    body.append(f"    Log    {warning}    WARN")
                if outcome and outcome[0] != "skip":
                    if scenario.evidence:
                        body.append(f'    Log    <img src="evidencias/{scenario.evidence}" width="640">    html=True')
                    kind = outcome[0]
                    if kind == "equal":
                        body.append(f"    Should Be Equal    {outcome[1]}    {outcome[2]}")
                    elif kind == "contain":
                        body.append(f"    Should Contain    {outcome[1]}    {outcome[2]}")
                    else:
                        body.append(f"    Fail    {outcome[1]}")
            keywords.append(name)
            keywords.extend(body)
        tests.append("")
    return "\n".join([
        "*** Settings ***",
        f"Name    {suite.name}",
        f"Documentation    {suite.doc}",
        "",
        "*** Test Cases ***",
        *tests,
        "*** Keywords ***",
        *keywords,
        "",
    ])


def scale_times(output_xml: Path, start: datetime) -> None:
    """Amplia os horários do output.xml para durações realistas."""
    tree = ET.parse(output_xml)
    stamps = [datetime.fromisoformat(node.get("start")) for node in tree.iter("status") if node.get("start")]
    origin = min(stamps)

    def shift(value: str) -> str:
        moment = datetime.fromisoformat(value)
        return (start + (moment - origin) * TIME_SCALE).isoformat(timespec="microseconds")

    for node in tree.iter():
        if node.tag == "status":
            if node.get("start"):
                node.set("start", shift(node.get("start")))
            if node.get("elapsed"):
                node.set("elapsed", f"{float(node.get('elapsed')) * TIME_SCALE:.6f}")
        elif node.tag == "msg" and node.get("time"):
            node.set("time", shift(node.get("time")))
    tree.write(output_xml, encoding="UTF-8", xml_declaration=True)


def run_robot(work: Path, run: int, start: datetime) -> Path:
    results = work / f"execucao-{run + 1}"
    evidence = results / "evidencias"
    evidence.mkdir(parents=True)
    write_png(evidence / "checkout-boleto.png")
    write_png(evidence / "checkout-endereco.png", accent=(176, 122, 28))
    rng = random.Random(1000 + run)
    processes, outputs = [], []
    # Dois processos simultâneos, como no Pabot: geram raias paralelas na linha do tempo.
    for index, (group, suites) in enumerate((("Vitrine", SUITES_PROCESS_1), ("Compra", SUITES_PROCESS_2)), start=1):
        folder = work / f"r{run}-p{index}"
        folder.mkdir()
        for suite in suites:
            (folder / f"{suite.name}.robot").write_text(robot_suite(suite, run, rng), encoding="utf-8")
        output = work / f"r{run}-p{index}.xml"
        outputs.append(output)
        processes.append(subprocess.Popen(
            [sys.executable, "-m", "robot", "--output", str(output), "--log", "NONE", "--report", "NONE",
             "--console", "none", "--name", group, str(folder)]))
    for process in processes:
        process.wait()
    combined = results / "output.xml"
    subprocess.run(
        [sys.executable, "-m", "robot.rebot", "--name", "Loja Virtual", "--output", str(combined),
         "--log", "NONE", "--report", "NONE", "--console", "none", *map(str, outputs)],
        check=False)
    scale_times(combined, start)
    return results


def build(output: Path) -> Path:
    first_day = datetime.now().replace(hour=9, minute=30, second=0, microsecond=0) - timedelta(days=4 * LAST)
    with tempfile.TemporaryDirectory(prefix="robot-report-demo-") as temporary:
        work = Path(temporary)
        database = work / "demo.sqlite3"
        service = ImportService(database)
        for run, version in enumerate(VERSIONS):
            start = first_day + timedelta(days=4 * run, minutes=7 * run)
            results = run_robot(work, run, start)
            service.import_source(
                results, SYSTEM_ID, SYSTEM_NAME, version, start.isoformat(timespec="seconds"),
                metadata={
                    "environment": "homologação",
                    "branch": "main" if run < LAST else "release/2.4",
                    "commit": f"{(0x3fa9c21 + run * 0x1d3b7):07x}e6b1d4c8a9",
                    "build_id": f"{start:%Y%m%d}.{run % 3 + 1}",
                    "build_url": f"https://ci.example.com/loja-virtual/builds/{1830 + run}",
                    "triggered_by": "Pipeline de CI",
                })
            print(f"Execução {run + 1}/{RUNS} importada (versão {version}).")

        store = SQLiteStore(database)
        latest = store.history(SYSTEM_ID)[-1].execution_id
        store.set_triage(SYSTEM_ID, "Checkout::Finalizar compra com boleto", latest, "product_bug",
                         owner="Equipe Pagamentos", ticket="LOJA-482",
                         comment="O botão de boleto some quando o pedido tem frete grátis.")
        store.set_triage(SYSTEM_ID, "Carrinho::Aplicar cupom válido", latest, "under_analysis",
                         owner="Time de QA", comment="Desconto não foi aplicado na versão 2.4.1.")
        store.set_triage(SYSTEM_ID, "Pagamentos API::Estornar pagamento", latest, "environment",
                         owner="Equipe Plataforma", ticket="INFRA-1290",
                         comment="Sandbox do gateway instável em homologação.")
        store.set_quarantine(SYSTEM_ID, "Catálogo::Buscar produto por nome", True,
                             reason="Oscila por lentidão do índice de busca em homologação.",
                             owner="Time de QA")
        store.set_automation_target(SYSTEM_ID, 45)

        metadata, history, directory = store.load(SYSTEM_ID)
        data = store.report_data(metadata, history, directory, REPORT_TITLE,
                                 issue_url="https://issues.example.com/browse/{id}")
        html = ReportRenderer(directory / "results").render_html(
            data, main_max_width=1320, links={"system_id": SYSTEM_ID, "downloads": []})
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(html, encoding="utf-8")
    return output


def main() -> int:
    parser = argparse.ArgumentParser(description="Gera um relatório HTML de demonstração com dados fictícios.")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT, help=f"Arquivo HTML (padrão: {DEFAULT_OUTPUT.relative_to(ROOT)})")
    args = parser.parse_args()
    path = build(args.output.expanduser().resolve())
    print(f"Relatório de demonstração gerado em: {path} ({path.stat().st_size / 1024:.0f} KB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
