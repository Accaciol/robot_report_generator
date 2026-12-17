'use strict';

const select = document.querySelector('#system-select');
const statusText = document.querySelector('#status');
const summary = document.querySelector('#summary');
const systemsTrendPanel = document.querySelector('#systems-trend-panel');
const systemsTrendChart = document.querySelector('#systems-trend-chart');
const systemsTrendLabels = document.querySelector('#systems-trend-labels');
const systemsTrendLegend = document.querySelector('#systems-trend-legend');
const overviewPeriod = document.querySelector('#overview-period');
const overviewStartDate = document.querySelector('#overview-start-date');
const overviewEndDate = document.querySelector('#overview-end-date');
const overviewVersion = document.querySelector('#overview-version');
const overviewGranularity = document.querySelector('#overview-granularity');
const inventoryPanel = document.querySelector('#inventory-panel');
const inventoryChart = document.querySelector('#inventory-chart');
const inventoryLabels = document.querySelector('#inventory-labels');
const compareSystem = document.querySelector('#compare-system');
const compareBase = document.querySelector('#compare-base');
const compareTarget = document.querySelector('#compare-target');
const compareRun = document.querySelector('#compare-run');
const compareStatus = document.querySelector('#compare-status');
const compareResult = document.querySelector('#compare-result');
let applicationsById = new Map();
const overviewCustomDateLabels = document.querySelectorAll('.overview-custom-date');
const systemsList = document.querySelector('#systems');
const reportSection = document.querySelector('#report-section');
const reportStatus = document.querySelector('#report-status');
const report = document.querySelector('#report');
const overview = document.querySelector('#overview');
let loadedSystems = [];

const pdfModal = document.querySelector('#pdf-modal');
const openPdfModalBtn = document.querySelector('#open-pdf-modal');
const closePdfModalBtn = document.querySelector('#close-pdf-modal');
const cancelPdfModalBtn = document.querySelector('#cancel-pdf-modal');
const submitPdfModalBtn = document.querySelector('#submit-pdf-modal');
const pdfTitleInput = document.querySelector('#pdf-title');
const pdfSystemsContainer = document.querySelector('#pdf-systems-container');
const pdfStatus = document.querySelector('#pdf-status');
const pdfAllSystemsBtn = document.querySelector('#pdf-all-systems');
const pdfNoneSystemsBtn = document.querySelector('#pdf-none-systems');
const pdfAllSectionsBtn = document.querySelector('#pdf-all-sections');
const pdfNoneSectionsBtn = document.querySelector('#pdf-none-sections');

function getTheme() {
  try {
    const saved = localStorage.getItem('robot_report_theme');
    if (saved === 'dark' || saved === 'light') return saved;
  } catch (_) {
    // A disabled browser storage must not prevent the report from loading.
  }
  return window.matchMedia?.('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
}

function setTheme(theme) {
  if (theme !== 'dark' && theme !== 'light') return;

  document.documentElement.dataset.theme = theme;
  try {
    localStorage.setItem('robot_report_theme', theme);
  } catch (_) {
    // The theme remains active for this page even when persistence is unavailable.
  }
}

function makeCard(label, value, detail = '', alert = false) {
  const card = document.createElement('div');
  const strong = document.createElement('strong');
  const small = document.createElement('small');

  card.className = alert ? 'card card-alert' : 'card';
  strong.textContent = value;
  small.textContent = label;
  card.append(strong, small);
  if (detail) {
    const extra = document.createElement('span');
    extra.className = 'card-detail';
    extra.textContent = detail;
    card.append(extra);
  }
  return card;
}

function signed(value, digits = 0) {
  const number = Number(value) || 0;
  const text = formatNumber(Math.abs(number), digits);
  return number > 0 ? `+${text}` : number < 0 ? `−${text}` : '0';
}

function formatNumber(value, digits = 1) {
  return new Intl.NumberFormat('pt-BR', {maximumFractionDigits: digits}).format(Number(value) || 0);
}

function svgElement(name, attributes = {}) {
  const element = document.createElementNS('http://www.w3.org/2000/svg', name);
  Object.entries(attributes).forEach(([key, value]) => element.setAttribute(key, String(value)));
  return element;
}

function drawAxes() {
  [0, 50, 100].forEach((rate) => {
    const y = 24 + (100 - rate) * 1.55;
    const line = svgElement('line', {
      x1: 50,
      x2: 690,
      y1: y,
      y2: y,
      class: 'chart-grid',
    });
    const label = svgElement('text', {
      x: 0,
      y: y + 4,
      class: 'chart-axis-label',
    });
    label.textContent = `${rate}%`;
    systemsTrendChart.append(line, label);
  });
}

function formatDate(date) {
  return new Date(`${date}T00:00:00`).toLocaleDateString('pt-BR');
}

function drawDateLabels(series) {
  const dates = [...new Set(series.flatMap((item) => item.trend.map((point) => point.date)))].sort();
  if (!dates.length) return;

  const midpoint = dates[Math.floor((dates.length - 1) / 2)];
  const labels = [...new Set([dates[0], midpoint, dates[dates.length - 1]])].map(formatDate);
  const elements = [document.createElement('span'), document.createElement('span'), document.createElement('span')];

  elements[0].textContent = labels[0] || '';
  elements[1].textContent = labels.length > 2 ? labels[1] : '';
  elements[2].textContent = labels.length > 1 ? labels[labels.length - 1] : '';
  systemsTrendLabels.append(...elements);
}

function setSeriesHighlight(systemId, highlighted) {
  systemsTrendChart.querySelectorAll('.system-approval-series').forEach((element) => {
    if (element.dataset.systemId === systemId) {
      element.classList.toggle('is-highlighted', highlighted);
    }
  });
}

function appendLegendItem(item, color, duplicateNames) {
  const legendItem = document.createElement('button');
  const swatch = document.createElement('i');
  const label = document.createElement('span');

  legendItem.type = 'button';
  legendItem.className = 'systems-trend-legend-item';
  legendItem.setAttribute('aria-pressed', 'true');
  legendItem.setAttribute('aria-label', `Ocultar ${item.name}`);
  swatch.style.borderColor = color;
  // Include the ID only when equal display names would otherwise be ambiguous.
  label.textContent = duplicateNames.has(item.name) ? `${item.name} (${item.id})` : item.name;
  legendItem.append(swatch, label);
  legendItem.addEventListener('click', () => {
    const visible = legendItem.getAttribute('aria-pressed') !== 'true';
    legendItem.setAttribute('aria-pressed', String(visible));
    legendItem.setAttribute(
      'aria-label',
      `${visible ? 'Ocultar' : 'Mostrar'} ${item.name}`
    );
    systemsTrendChart.querySelectorAll('.system-approval-series').forEach((element) => {
      if (element.dataset.systemId === item.id) {
        element.classList.toggle('is-hidden', !visible);
      }
    });
  });
  legendItem.addEventListener('pointerenter', () => setSeriesHighlight(item.id, true));
  legendItem.addEventListener('pointerleave', () => setSeriesHighlight(item.id, false));
  legendItem.addEventListener('focus', () => setSeriesHighlight(item.id, true));
  legendItem.addEventListener('blur', () => setSeriesHighlight(item.id, false));
  systemsTrendLegend.append(legendItem);
}

function drawSystemsTrend(series) {
  systemsTrendChart.replaceChildren();
  systemsTrendLabels.replaceChildren();
  systemsTrendLegend.replaceChildren();

  const visible = series.filter((item) => item.trend?.length);
  systemsTrendPanel.hidden = !visible.length;
  if (!visible.length) return;

  const palette = [
    '#16835a', '#2878c8', '#d94b43', '#9057b2', '#d68b17',
    '#159eaa', '#dc4c91', '#626cbe', '#668c2d', '#a95d37',
  ];
  const timestamps = visible
    .flatMap((item) => item.trend.map((point) => Date.parse(`${point.date}T00:00:00Z`)))
    .filter(Number.isFinite);
  const minDate = Math.min(...timestamps);
  const maxDate = Math.max(...timestamps);
  const dateSpan = maxDate - minDate || 1;
  const xFor = (date) => (
    56 + ((Date.parse(`${date}T00:00:00Z`) - minDate) / dateSpan) * 620
  );
  const yFor = (rate) => 24 + (100 - Number(rate || 0)) * 1.55;
  const nameCounts = new Map();

  visible.forEach((item) => nameCounts.set(item.name, (nameCounts.get(item.name) || 0) + 1));
  const duplicateNames = new Set(
    [...nameCounts.entries()].filter(([, count]) => count > 1).map(([name]) => name)
  );
  drawAxes();

  visible.forEach((item, index) => {
    const color = palette[index % palette.length];
    const points = item.trend.map((point) => ({
      x: xFor(point.date),
      y: yFor(point.pass_rate),
      entry: point,
    }));

    if (points.length > 1) {
      const line = svgElement('polyline', {
        class: 'system-approval-line system-approval-series',
        'data-system-id': item.id,
        stroke: color,
        points: points.map((point) => `${point.x},${point.y}`).join(' '),
      });
      systemsTrendChart.append(line);
    }

    points.forEach((point) => {
      const circle = svgElement('circle', {
        cx: point.x,
        cy: point.y,
        r: 4,
        class: 'system-approval-point system-approval-series',
        'data-system-id': item.id,
        role: 'img',
        stroke: color,
        tabindex: 0,
      });
      const title = svgElement('title');
      title.textContent = (
        `${item.name} (${item.id}) · ${point.entry.date} · ` +
        `${formatNumber(point.entry.pass_rate)}% · ` +
        `${point.entry.passed}/${point.entry.total} casos aprovados`
      );
      circle.setAttribute('aria-label', title.textContent);
      circle.append(title);
      circle.addEventListener('pointerenter', () => setSeriesHighlight(item.id, true));
      circle.addEventListener('pointerleave', () => setSeriesHighlight(item.id, false));
      circle.addEventListener('focus', () => setSeriesHighlight(item.id, true));
      circle.addEventListener('blur', () => setSeriesHighlight(item.id, false));
      systemsTrendChart.append(circle);
    });

    appendLegendItem(item, color, duplicateNames);
  });

  drawDateLabels(visible);
}

let overviewRequest = 0;
function syncCustomDateVisibility() {
  const isCustom = overviewPeriod.value === 'custom';
  overviewCustomDateLabels.forEach((label) => { label.hidden = !isCustom; });
}

async function loadOverview(period = overviewPeriod.value) {
  const requestId = ++overviewRequest;
  syncCustomDateVisibility();
  const params = new URLSearchParams({period});
  if (period === 'custom') {
    if (overviewStartDate?.value) params.set('start_date', overviewStartDate.value);
    if (overviewEndDate?.value) params.set('end_date', overviewEndDate.value);
  }
  const versionValue = overviewVersion?.value.trim();
  if (versionValue) params.set('version', versionValue);
  if (overviewGranularity?.value) params.set('granularity', overviewGranularity.value);

  const response = await fetch(
    `/public/api/overview?${params.toString()}`,
    {cache: 'no-store'}
  );
  if (!response.ok) {
    let message = `HTTP ${response.status}`;
    try {
      const err = await response.json();
      if (err?.error) message = err.error;
    } catch (_) {}
    throw new Error(`A API do resumo respondeu com ${message}.`);
  }

  const data = await response.json();
  if (requestId !== overviewRequest) return;

  const indicators = data.indicators || {};
  const health = indicators.health || {};
  const effective = indicators.effective || data.latest;
  const coverage = indicators.coverage || {};
  const cards = [
    makeCard(
      'Sistemas',
      data.applications.length,
      `${health.healthy || 0} saudáveis · ${health.warning || 0} atenção · ${health.critical || 0} críticos`
    ),
    makeCard(
      'Cenários automatizados',
      formatNumber(data.latest.total, 0),
      `${signed(indicators.tests_growth)} no período`
    ),
    makeCard(
      'Aprovação efetiva',
      `${formatNumber(effective.pass_rate)}%`,
      indicators.quarantined_tests
        ? `${indicators.quarantined_tests} em quarentena · bruta ${formatNumber(data.latest.pass_rate)}%`
        : `${data.latest.passed} aprovados de ${data.latest.total}`
    ),
    makeCard('Falhas', data.latest.failed, `${indicators.regressions || 0} regressão(ões) nova(s)`, data.latest.failed > 0),
    makeCard('Testes instáveis', indicators.flaky_tests || 0, 'nas execuções recentes', (indicators.flaky_tests || 0) > 0),
    makeCard(
      'Sem execução recente',
      indicators.stale_systems || 0,
      'sistemas parados além do limite',
      (indicators.stale_systems || 0) > 0
    ),
  ];
  if (coverage.target) {
    cards.push(makeCard(
      'Cobertura da meta',
      `${formatNumber(coverage.pct)}%`,
      `${coverage.automated} de ${coverage.target} cenários (${coverage.systems} sistema(s) com meta)`
    ));
  }
  summary.replaceChildren(...cards);
  summary.hidden = data.applications.length === 0;
  drawSystemsTrend(data.history_trend || []);
  drawInventory(data.inventory || []);
  applicationsById = new Map(data.applications.map((application) => [application.id, application]));
  renderSystemsList();
}

function drawInventory(points) {
  inventoryChart.replaceChildren();
  inventoryLabels.replaceChildren();
  inventoryPanel.hidden = points.length < 2;
  if (points.length < 2) return;

  const values = points.map((point) => point.tests);
  const max = Math.max(...values);
  const min = Math.min(...values);
  const top = max + Math.max(1, Math.round((max - min) * 0.1));
  const bottom = Math.max(0, min - Math.max(1, Math.round((max - min) * 0.1)));
  const span = top - bottom || 1;
  const xFor = (index) => 56 + (index / (points.length - 1)) * 620;
  const yFor = (value) => 16 + (1 - (value - bottom) / span) * 150;

  [bottom, Math.round((bottom + top) / 2), top].forEach((value) => {
    const y = yFor(value);
    const line = svgElement('line', {x1: 50, x2: 690, y1: y, y2: y, class: 'chart-grid'});
    const label = svgElement('text', {x: 0, y: y + 4, class: 'chart-axis-label'});
    label.textContent = formatNumber(value, 0);
    inventoryChart.append(line, label);
  });
  const coords = points.map((point, index) => `${xFor(index)},${yFor(point.tests)}`);
  inventoryChart.append(svgElement('polygon', {
    class: 'inventory-area',
    points: `${xFor(0)},${yFor(bottom)} ${coords.join(' ')} ${xFor(points.length - 1)},${yFor(bottom)}`,
  }));
  inventoryChart.append(svgElement('polyline', {class: 'inventory-line', points: coords.join(' ')}));
  points.forEach((point, index) => {
    const circle = svgElement('circle', {
      cx: xFor(index), cy: yFor(point.tests), r: 3.5, class: 'inventory-point', tabindex: 0, role: 'img',
    });
    const title = svgElement('title');
    title.textContent = `${formatDate(point.date)} · ${point.tests} cenários em ${point.systems} sistema(s)`;
    circle.setAttribute('aria-label', title.textContent);
    circle.append(title);
    inventoryChart.append(circle);
  });
  const first = document.createElement('span');
  const last = document.createElement('span');
  first.textContent = formatDate(points[0].date);
  last.textContent = formatDate(points[points.length - 1].date);
  inventoryLabels.append(first, last);
}

function renderSystemsList() {
  systemsList.replaceChildren(...loadedSystems.map(renderSystemCard));
}

function updateUrl(systemId, hash = '') {
  const url = new URL(location.href);
  if (systemId) url.searchParams.set('system', systemId);
  else url.searchParams.delete('system');
  // O hash guarda a aba e o teste abertos dentro do relatório (#aba=…&teste=…).
  url.hash = systemId ? hash : '';
  history.replaceState(null, '', url);
}

function reportHash(hash) {
  // Aceita só os parâmetros que o relatório conhece.
  const params = new URLSearchParams(String(hash || '').replace(/^#/, ''));
  const clean = new URLSearchParams();
  ['aba', 'teste'].forEach((key) => { if (params.get(key)) clean.set(key, params.get(key)); });
  const text = clean.toString();
  return text ? `#${text}` : '';
}

async function copyToClipboard(text) {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch (_) {
    // Sem permissão de área de transferência: o link é mostrado para cópia manual.
  }
  window.prompt('Copie o link:', text);
  return false;
}

function showReport(systemId, systemName, keepHash = false) {
  document.body.classList.toggle('viewing-report', Boolean(systemId));
  if (!systemId) {
    reportSection.hidden = true;
    report.removeAttribute('src');
    reportStatus.hidden = true;
    overview.hidden = false;
    updateUrl('');
    return;
  }

  overview.hidden = true;
  reportSection.hidden = false;
  report.title = `Relatório de ${systemName}`;
  reportStatus.hidden = false;
  reportStatus.textContent = 'Carregando relatório detalhado…';

  // The query value prevents the browser from reusing an old rendered report after an import.
  const hash = keepHash ? reportHash(location.hash) : '';
  report.style.height = '';
  report.src = `/public/reports/${encodeURIComponent(systemId)}?v=${Date.now()}${hash}`;
  updateUrl(systemId, hash);
}

function syncThemeWithReport() {
  reportStatus.hidden = true;
  sendReportViewport();
  report.contentWindow?.postMessage(
    {type: 'robot-report-theme-sync', theme: getTheme()},
    '*'
  );
}

// ---- Relatório incorporado: altura automática e faixa visível ----
// O iframe não rola: a página inteira rola e o relatório recebe a parte que
// está na tela, para manter a barra de abas no topo e centralizar as janelas.
let viewportFrame = 0;
function sendReportViewport() {
  viewportFrame = 0;
  if (reportSection.hidden || !report.contentWindow) return;
  const rect = report.getBoundingClientRect();
  report.contentWindow.postMessage({
    type: 'robot-report-viewport',
    top: Math.max(0, -rect.top),
    height: window.innerHeight - Math.max(0, rect.top),
  }, '*');
}
function scheduleReportViewport() {
  if (!viewportFrame) viewportFrame = requestAnimationFrame(sendReportViewport);
}
window.addEventListener('scroll', scheduleReportViewport, {passive: true});
window.addEventListener('resize', scheduleReportViewport);

function scrollToReportPosition(data) {
  const frameTop = report.getBoundingClientRect().top + window.scrollY;
  const top = Number(data.top) || 0;
  const height = Number(data.height) || 0;
  const target = data.block === 'center'
    ? frameTop + top + height / 2 - window.innerHeight / 2
    : frameTop + top - (Number(data.offset) || 0) - 12;
  window.scrollTo({top: Math.max(0, target), behavior: data.smooth ? 'smooth' : 'auto'});
}

function handleThemeMessage(event) {
  if (event.source !== report.contentWindow || !event.data) return;
  const systemId = select.value;
  if (event.data.type === 'robot-report-size') {
    const height = Math.max(300, Math.ceil(Number(event.data.height) || 0));
    report.style.height = `${height}px`;
    scheduleReportViewport();
  } else if (event.data.type === 'robot-report-scroll') {
    scrollToReportPosition(event.data);
  } else if (event.data.type === 'robot-report-theme') {
    setTheme(event.data.theme);
  } else if (event.data.type === 'robot-report-location' && systemId) {
    updateUrl(systemId, reportHash(event.data.hash));
  } else if (event.data.type === 'robot-report-copy-link' && systemId) {
    const url = new URL(location.href);
    url.searchParams.set('system', systemId);
    url.hash = reportHash(event.data.hash);
    copyToClipboard(url.toString()).then((ok) => {
      report.contentWindow?.postMessage({type: 'robot-report-link-copied', ok}, '*');
    });
  }
}

function metric(label, value) {
  const span = document.createElement('span');
  const strong = document.createElement('b');
  strong.textContent = value;
  span.append(strong, label);
  return span;
}

function daysLabel(days) {
  if (days === null || days === undefined) return '—';
  if (days < 1) return 'hoje';
  return `${Math.floor(days)} dia(s)`;
}

function renderSystemCard(system) {
  const item = document.createElement('li');
  const button = document.createElement('button');
  const name = document.createElement('strong');
  const detail = document.createElement('small');
  const application = applicationsById.get(system.id);

  button.type = 'button';
  name.textContent = system.name;
  detail.textContent = (
    `ID: ${system.id} · ${system.executions} execução(ões) · ` +
    `versão ${system.system_version || 'não informada'} · Abrir relatório`
  );
  if (application?.health) {
    const badge = document.createElement('span');
    badge.className = `health-badge health-${application.health.status}`;
    badge.textContent = application.health.label;
    item.classList.add(`is-${application.health.status}`);
    button.append(badge);
  }
  button.append(name, detail);
  if (application) {
    const metrics = document.createElement('div');
    metrics.className = 'system-metrics';
    metrics.append(
      metric('aprovação efetiva', `${formatNumber(application.effective.pass_rate)}%`),
      metric('cenários', `${application.total} (${signed(application.tests_delta)})`),
      metric('última execução', daysLabel(application.days_since_last)),
      metric('instáveis', application.flaky_count),
    );
    if (application.coverage_pct !== null && application.coverage_pct !== undefined) {
      metrics.append(metric('da meta', `${formatNumber(application.coverage_pct)}%`));
    }
    if (application.critical) {
      metrics.append(metric(`críticos (${application.critical.tags.join(', ')})`, `${formatNumber(application.critical.pass_rate)}%`));
    }
    if (application.quarantined_count) {
      metrics.append(metric('quarentena', application.quarantined_count));
    }
    button.append(metrics);
    if (application.health?.reasons?.length) {
      const reasons = document.createElement('ul');
      reasons.className = 'system-reasons';
      application.health.reasons.forEach((reason) => {
        const li = document.createElement('li');
        li.textContent = reason;
        reasons.append(li);
      });
      button.append(reasons);
    }
    const trace = application.metadata || {};
    const traceParts = [
      trace.environment && `ambiente ${trace.environment}`,
      trace.branch && `branch ${trace.branch.replace(/^refs\/heads\//, '')}`,
      trace.commit && `commit ${trace.commit.slice(0, 8)}`,
      trace.build_id && `build ${trace.build_id}`,
    ].filter(Boolean);
    if (traceParts.length) {
      const traceLine = document.createElement('div');
      traceLine.className = 'system-trace';
      traceLine.textContent = traceParts.join(' · ');
      button.append(traceLine);
    }
  }
  button.addEventListener('click', () => {
    select.value = system.id;
    showReport(system.id, system.name);
  });
  item.append(button);
  return item;
}

async function loadSystems() {
  const response = await fetch('/public/api/systems', {cache: 'no-store'});
  if (!response.ok) throw new Error('Não foi possível carregar os sistemas.');

  const data = await response.json();
  loadedSystems = data.systems || [];
  select.replaceChildren(new Option('Visão geral', ''));
  loadedSystems.forEach((system) => {
    select.add(new Option(
      `${system.name} · ${system.id} (${system.executions} execuções)`,
      system.id
    ));
    if (system.executions > 1) compareSystem.add(new Option(system.name, system.id));
  });
  renderSystemsList();

  select.disabled = false;
  statusText.textContent = loadedSystems.length
    ? 'Selecione um sistema para abrir o relatório completo.'
    : 'Nenhum sistema foi importado ainda.';

  const requestedId = new URLSearchParams(location.search).get('system');
  const requestedSystem = loadedSystems.find((system) => system.id === requestedId);
  if (requestedSystem) {
    select.value = requestedId;
    showReport(requestedId, requestedSystem.name, true);
  }
}

function openPdfModal() {
  if (!pdfModal) return;
  pdfSystemsContainer.innerHTML = '';
  const currentSelectedSystem = select.value;

  if (loadedSystems.length === 0) {
    pdfSystemsContainer.innerHTML = '<p style="margin:4px 0; color:var(--muted)">Nenhum sistema disponível no catálogo.</p>';
  } else {
    loadedSystems.forEach((sys) => {
      const label = document.createElement('label');
      const checkbox = document.createElement('input');
      const text = document.createElement('span');
      const name = document.createElement('strong');
      const detail = document.createElement('small');

      label.className = 'checkbox-item';
      const isChecked = !currentSelectedSystem || currentSelectedSystem === sys.id;
      checkbox.type = 'checkbox';
      checkbox.name = 'pdf_sys';
      checkbox.value = sys.id;
      checkbox.checked = isChecked;
      name.textContent = sys.name;
      detail.style.color = 'var(--muted)';
      detail.textContent = `· ${sys.id} (${sys.system_version || 'sem versão'})`;
      text.append(name, ' ', detail);
      label.append(checkbox, ' ', text);
      pdfSystemsContainer.appendChild(label);
    });
  }

  if (currentSelectedSystem && select.selectedOptions[0]) {
    pdfTitleInput.value = `Relatório de Testes — ${select.selectedOptions[0].textContent.split('·')[0].trim()}`;
  } else {
    pdfTitleInput.value = 'Relatório Consolidado de Testes Automatizados';
  }

  pdfStatus.hidden = true;
  pdfStatus.textContent = '';
  pdfStatus.className = 'modal-status';
  submitPdfModalBtn.disabled = false;
  submitPdfModalBtn.textContent = 'Baixar PDF';
  pdfModal.hidden = false;
}

function closePdfModal() {
  if (pdfModal) pdfModal.hidden = true;
}

async function generateCustomPdf() {
  const selectedSystems = Array.from(document.querySelectorAll('input[name="pdf_sys"]:checked')).map((i) => i.value);
  const selectedSections = Array.from(document.querySelectorAll('input[name="pdf_sec"]:checked')).map((i) => i.value);
  const title = pdfTitleInput.value.trim() || 'Relatório de Testes Automatizados';

  if (selectedSystems.length === 0) {
    pdfStatus.hidden = false;
    pdfStatus.className = 'modal-status error';
    pdfStatus.textContent = 'Selecione pelo menos um sistema para o relatório.';
    return;
  }

  if (selectedSections.length === 0) {
    pdfStatus.hidden = false;
    pdfStatus.className = 'modal-status error';
    pdfStatus.textContent = 'Selecione pelo menos uma informação/seção para incluir.';
    return;
  }

  submitPdfModalBtn.disabled = true;
  submitPdfModalBtn.textContent = 'Gerando PDF...';
  pdfStatus.hidden = false;
  pdfStatus.className = 'modal-status loading';
  pdfStatus.textContent = 'Processando dados e compilando documento paginado...';

  try {
    const response = await fetch('/public/api/pdf', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        systems: selectedSystems,
        sections: selectedSections,
        title: title,
      }),
    });

    if (!response.ok) {
      const err = await response.json().catch(() => ({}));
      throw new Error(err.error || 'Falha ao gerar o relatório PDF.');
    }

    const blob = await response.blob();
    const downloadUrl = window.URL.createObjectURL(blob);
    const link = document.createElement('a');
    const safeName = selectedSystems.length === 1 ? selectedSystems[0] : 'consolidado';
    link.href = downloadUrl;
    link.download = `relatorio_${safeName}_${new Date().toISOString().slice(0, 10)}.pdf`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    window.URL.revokeObjectURL(downloadUrl);

    closePdfModal();
  } catch (error) {
    pdfStatus.hidden = false;
    pdfStatus.className = 'modal-status error';
    pdfStatus.textContent = error.message;
    submitPdfModalBtn.disabled = false;
    submitPdfModalBtn.textContent = 'Baixar PDF';
  }
}

async function initialize() {
  try {
    await loadSystems();
    if (location.hash === '#export-pdf') {
      openPdfModal();
    }
  } catch (error) {
    statusText.textContent = error.message;
    select.disabled = true;
    return;
  }

  try {
    await loadOverview();
  } catch (error) {
    console.error('Falha ao carregar o resumo público:', error);
    statusText.textContent = `${statusText.textContent} O resumo geral está indisponível: ${error.message}`;
  }
}

setTheme(getTheme());
report.addEventListener('load', syncThemeWithReport);
window.addEventListener('message', handleThemeMessage);
select.addEventListener('change', () => {
  const option = select.selectedOptions[0];
  showReport(select.value, option?.textContent || '');
});
function triggerOverviewReload() {
  loadOverview(overviewPeriod.value).catch((error) => {
    statusText.textContent = `Não foi possível carregar as tendências: ${error.message}`;
  });
}
overviewPeriod.addEventListener('change', triggerOverviewReload);
if (overviewStartDate) overviewStartDate.addEventListener('change', triggerOverviewReload);
if (overviewEndDate) overviewEndDate.addEventListener('change', triggerOverviewReload);
if (overviewGranularity) overviewGranularity.addEventListener('change', triggerOverviewReload);
if (overviewVersion) {
  let versionDebounce = null;
  overviewVersion.addEventListener('input', () => {
    clearTimeout(versionDebounce);
    versionDebounce = setTimeout(triggerOverviewReload, 250);
  });
}
document.querySelector('#refresh-page').addEventListener('click', () => location.reload());

if (openPdfModalBtn) openPdfModalBtn.addEventListener('click', openPdfModal);
if (closePdfModalBtn) closePdfModalBtn.addEventListener('click', closePdfModal);
if (cancelPdfModalBtn) cancelPdfModalBtn.addEventListener('click', closePdfModal);
if (submitPdfModalBtn) submitPdfModalBtn.addEventListener('click', generateCustomPdf);

if (pdfAllSystemsBtn) {
  pdfAllSystemsBtn.addEventListener('click', () => {
    document.querySelectorAll('input[name="pdf_sys"]').forEach((i) => { i.checked = true; });
  });
}
if (pdfNoneSystemsBtn) {
  pdfNoneSystemsBtn.addEventListener('click', () => {
    document.querySelectorAll('input[name="pdf_sys"]').forEach((i) => { i.checked = false; });
  });
}
if (pdfAllSectionsBtn) {
  pdfAllSectionsBtn.addEventListener('click', () => {
    document.querySelectorAll('input[name="pdf_sec"]').forEach((i) => { i.checked = true; });
  });
}
if (pdfNoneSectionsBtn) {
  pdfNoneSectionsBtn.addEventListener('click', () => {
    document.querySelectorAll('input[name="pdf_sec"]').forEach((i) => { i.checked = false; });
  });
}

if (pdfModal) {
  pdfModal.addEventListener('click', (event) => {
    if (event.target === pdfModal) closePdfModal();
  });
}

window.addEventListener('keydown', (event) => {
  if (event.key === 'Escape' && pdfModal && !pdfModal.hidden) {
    closePdfModal();
  }
});

// ---- Comparação de execuções ---------------------------------------------
function executionLabel(execution) {
  const date = new Date(execution.timestamp).toLocaleString('pt-BR');
  return `${date} · v${execution.system_version} · ${formatNumber(execution.pass_rate)}%`;
}

async function loadCompareExecutions() {
  compareResult.hidden = true;
  compareStatus.hidden = true;
  compareBase.replaceChildren();
  compareTarget.replaceChildren();
  compareBase.disabled = compareTarget.disabled = compareRun.disabled = true;
  const systemId = compareSystem.value;
  if (!systemId) return;

  const response = await fetch(`/public/api/systems/${encodeURIComponent(systemId)}/executions`, {cache: 'no-store'});
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    compareStatus.hidden = false;
    compareStatus.textContent = data.error || 'Não foi possível carregar as execuções.';
    return;
  }
  data.executions.forEach((execution) => {
    compareBase.add(new Option(executionLabel(execution), execution.execution_id));
    compareTarget.add(new Option(executionLabel(execution), execution.execution_id));
  });
  if (data.executions.length > 1) compareBase.selectedIndex = 1;
  compareBase.disabled = compareTarget.disabled = compareRun.disabled = data.executions.length < 2;
}

function compareGroup(title, items, describe) {
  const group = document.createElement('div');
  const heading = document.createElement('h3');
  const list = document.createElement('ul');
  group.className = 'compare-group';
  heading.textContent = `${title} (${items.length})`;
  items.slice(0, 50).forEach((item) => {
    const li = document.createElement('li');
    const name = document.createElement('span');
    const extra = document.createElement('small');
    name.textContent = item.test_name;
    extra.textContent = ` · ${item.suite_name}${describe ? ` · ${describe(item)}` : ''}`;
    li.append(name, extra);
    list.append(li);
  });
  if (items.length > 50) {
    const li = document.createElement('li');
    li.textContent = `… e mais ${items.length - 50}`;
    list.append(li);
  }
  group.append(heading, list);
  return group;
}

function compareTile(label, value, positiveIsGood = true) {
  const tile = document.createElement('div');
  const strong = document.createElement('b');
  const small = document.createElement('small');
  const number = Number(value) || 0;
  strong.textContent = signed(number, 1);
  if (number) strong.className = (number > 0) === positiveIsGood ? 'positive' : 'negative';
  small.textContent = label;
  tile.append(strong, small);
  return tile;
}

async function runCompare() {
  const systemId = compareSystem.value;
  const params = new URLSearchParams({base: compareBase.value, target: compareTarget.value});
  compareStatus.hidden = false;
  compareStatus.textContent = 'Comparando…';
  compareResult.hidden = true;
  const response = await fetch(
    `/public/api/systems/${encodeURIComponent(systemId)}/compare?${params}`,
    {cache: 'no-store'}
  );
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    compareStatus.textContent = data.error || 'Não foi possível comparar.';
    return;
  }
  compareStatus.hidden = true;
  const summaryGrid = document.createElement('div');
  summaryGrid.className = 'compare-summary';
  summaryGrid.append(
    compareTile('p.p. de aprovação', data.delta.pass_rate),
    compareTile('falhas', data.delta.failed, false),
    compareTile('cenários', data.delta.total),
    compareTile('segundos de duração', data.delta.elapsed_s, false),
  );
  const seconds = (item) => `${formatNumber(item.before_s)}s → ${formatNumber(item.after_s)}s`;
  compareResult.replaceChildren(
    summaryGrid,
    compareGroup('Passaram a falhar', data.new_failures, (item) => (item.message || '').slice(0, 140)),
    compareGroup('Corrigidos', data.fixed),
    compareGroup('Continuam falhando', data.still_failing),
    compareGroup('Testes novos', data.added, (item) => item.status),
    compareGroup('Testes removidos', data.removed),
    compareGroup('Ficaram mais lentos', data.slower, seconds),
    compareGroup('Ficaram mais rápidos', data.faster, seconds),
  );
  compareResult.hidden = false;
}

compareSystem.addEventListener('change', () => {
  loadCompareExecutions().catch((error) => {
    compareStatus.hidden = false;
    compareStatus.textContent = error.message;
  });
});
compareRun.addEventListener('click', () => {
  runCompare().catch((error) => {
    compareStatus.hidden = false;
    compareStatus.textContent = error.message;
  });
});

initialize();
