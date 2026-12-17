'use strict';

const $ = (id) => document.getElementById(id);
// Pedido vindo do botão "Classificar" do relatório: #qualidade=<sistema>&teste=<id>.
const pendingQuality = (() => {
  const fragment = new URLSearchParams(location.hash.slice(1));
  return {system: fragment.get('qualidade') || '', test: fragment.get('teste') || ''};
})();
const sessionToken = readSessionToken();

let connected = false;
let active = false;
let stopped = false;
let submitting = false;
let runId = null;
let uploadId = null;
let generation = 0;
let lastJobs = '';
let lastErrors = '';
let refreshedRun = null;
let systems = [];
let loadedHistory = [];

function readSessionToken() {
  const fragment = new URLSearchParams(location.hash.slice(1));
  const token = fragment.get('token') || sessionStorage.getItem('robot-session') || '';

  if (token) sessionStorage.setItem('robot-session', token);
  history.replaceState(null, '', location.pathname);
  return token;
}

function notice(message) {
  $('notice').textContent = message || '';
  $('notice').hidden = !message;
}

async function api(path, data) {
  const hasBody = data !== undefined;
  const response = await fetch(path, {
    method: hasBody ? 'POST' : 'GET',
    headers: {
      'X-Session-Token': sessionToken,
      ...(hasBody ? {'Content-Type': 'application/json'} : {}),
    },
    body: hasBody ? JSON.stringify(data) : undefined,
  });
  const result = await response.json();

  if (!response.ok) {
    throw new Error(result.error || 'Não foi possível completar a operação.');
  }
  return result;
}

function updateControls() {
  const disabled = !connected || active || submitting || stopped;

  $('configuration').disabled = disabled;
  $('preview').disabled = disabled || !$('zip-file').files.length;
  $('import').disabled = disabled || !uploadId;
  $('cancel').disabled = !active || stopped;
  $('shutdown').disabled = !connected || stopped;
}

function dateInput(value) {
  if (!value) return '';

  const match = String(value).match(
    /^(\d{4})[- ]?(\d{2})[- ]?(\d{2})[ T](\d{2}):(\d{2})(?::(\d{2}))?/
  );
  if (!match) return '';
  return `${match[1]}-${match[2]}-${match[3]}T${match[4]}:${match[5]}`;
}

function applySystemSuggestion(result) {
  const suggestedId = result.system_id || '';
  const suggestedName = result.system_name || '';
  const match = systems.find((system) => system.id === suggestedId) ||
    (!suggestedId && systems.find((system) => (
      suggestedName && system.name.trim().toLocaleLowerCase() === suggestedName.trim().toLocaleLowerCase()
    )));

  $('system-select').value = match?.id || '';
  $('system-id').value = match?.id || suggestedId;
  $('system-name').value = match?.name || suggestedName;
}

async function refreshSystems(preferredId = '') {
  const result = await api('/api/systems');
  systems = result.systems;

  // Keep both selectors in sync while preserving a valid selection after refresh.
  for (const id of ['system-select', 'history-system', 'quality-system']) {
    const select = $(id);
    const previous = select.value;
    const emptyLabel = id === 'system-select' ? 'Novo sistema' : 'Selecione um sistema';

    select.replaceChildren(new Option(emptyLabel, ''));
    systems.forEach((system) => {
      select.add(new Option(`${system.name} · ${system.id}`, system.id));
    });

    const preferred = id === 'system-select' ? preferredId : '';
    if (preferred && systems.some((system) => system.id === preferred)) {
      select.value = preferred;
    } else if (systems.some((system) => system.id === previous)) {
      select.value = previous;
    } else if (systems.length === 1) {
      select.value = systems[0].id;
    }

    if (id === 'system-select' && select.value) {
      const system = systems.find((item) => item.id === select.value);
      $('system-id').value = system.id;
      $('system-name').value = system.name;
    }
  }
}

async function previewUpload() {
  const file = $('zip-file').files[0];
  if (!file) return;

  submitting = true;
  uploadId = null;
  updateControls();
  notice('');
  $('preview-status').textContent = 'Enviando e analisando ZIP…';

  try {
    const form = new FormData();
    form.append('file', file);
    const response = await fetch('/api/imports/preview', {
      method: 'POST',
      headers: {'X-Session-Token': sessionToken},
      body: form,
    });
    const result = await response.json();

    if (!response.ok) throw new Error(result.error || 'Falha ao analisar ZIP.');

    uploadId = result.upload_id;
    $('preview-status').textContent = (
      `${result.total} cenários · ${result.passed} aprovados · ` +
      `${result.failed} falharam · ${result.skipped} ignorados`
    );
    $('preview-details').hidden = false;
    $('preview-details').textContent = (
      `ZIP válido · ${result.output_xml || 'output.xml'} encontrado · ` +
      `${result.archive_members} arquivos no total · ${result.evidence_files} evidência(s).` +
      (result.errors?.length ? ` Avisos: ${result.errors.join(' · ')}` : '')
    );
    applySystemSuggestion(result);

    if (result.execution_date) {
      $('execution-date').value = dateInput(result.execution_date);
    }
  } catch (error) {
    $('preview-status').textContent = '';
    notice(error.message);
  } finally {
    submitting = false;
    updateControls();
  }
}

async function importExecution() {
  const id = $('system-id').value.trim();
  const name = $('system-name').value.trim();
  const version = $('system-version').value.trim();

  if (!/^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(id)) {
    notice('Informe um identificador válido para o sistema.');
    return;
  }
  if (!name || !version) {
    notice('Informe o nome e a versão do produto.');
    return;
  }
  if (!$('execution-date').value) {
    notice('Informe a data e hora da execução.');
    return;
  }

  submitting = true;
  updateControls();
  notice('');

  try {
    const result = await api('/api/imports', {
      upload_id: uploadId,
      system_id: id,
      system_name: name,
      system_version: version,
      execution_date: $('execution-date').value,
    });
    runId = result.run_id;
    active = true;
    uploadId = null;
    $('summary').textContent = 'Importação iniciada…';
  } catch (error) {
    notice(error.message);
  } finally {
    submitting = false;
    updateControls();
  }
}

function renderErrors(errors) {
  const signature = JSON.stringify(errors);
  if (signature === lastErrors) return;

  lastErrors = signature;
  $('error-count').textContent = `(${errors.length})`;
  $('error-empty').hidden = errors.length > 0;
  $('error-entries').replaceChildren();

  errors.slice().reverse().forEach((error) => {
    const item = document.createElement('li');
    const details = document.createElement('details');
    const summary = document.createElement('summary');
    const message = document.createElement('p');
    const log = document.createElement('pre');

    summary.textContent = `${error.timestamp.replace('T', ' ')} · ${error.folder}`;
    message.textContent = error.message;
    log.textContent = error.log || 'Sem detalhes adicionais.';
    details.append(summary, message, log);
    item.append(details);
    $('error-entries').append(item);
  });
}

function renderJobs(items) {
  $('jobs').replaceChildren();

  items.forEach((item) => {
    const row = document.createElement('li');
    const info = document.createElement('div');
    const title = document.createElement('strong');
    const detail = document.createElement('small');
    const badge = document.createElement('span');
    const labels = {
      waiting: 'Aguardando',
      running: 'Importando',
      completed: 'Concluído',
      failed: 'Falhou',
      cancelled: 'Cancelado',
    };

    info.className = 'item-text';
    title.textContent = item.folder;
    detail.textContent = item.error || (
      item.status === 'completed'
        ? 'Os dados estão disponíveis no link público.'
        : 'Aguardando importação no SQLite.'
    );
    info.append(title, detail);
    badge.className = `badge ${item.status}`;
    badge.textContent = labels[item.status] || item.status;
    row.append(info, badge);

    if (item.status === 'completed') {
      const link = document.createElement('a');
      link.textContent = 'Abrir link fixo';
      link.href = item.report_url || '/public';
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      row.append(link);
    }

    $('jobs').append(row);
  });
}

function updateRunSummary(data, completedCount) {
  if (!data.run_id) {
    $('summary').textContent = 'Pronto para importar';
    $('detail').textContent = 'Selecione o ZIP e clique em “Enviar e analisar ZIP” para continuar.';
    return;
  }

  const failures = data.items.filter((item) => item.status === 'failed').length;
  $('summary').textContent = data.active
    ? `Importando · ${completedCount} de ${data.items.length} finalizados`
    : failures ? `Finalizado com ${failures} falha(s)` : 'Importação concluída';
}

function showState(data) {
  runId = data.run_id;
  active = data.active;
  $('results').hidden = !runId;

  if (active) {
    const current = data.items.find((item) => item.status === 'running');
    $('detail').textContent = current
      ? `Registrando métricas e salvando artefatos · ${current.system_name || current.system_id || current.folder}`
      : 'Importação na fila; aguardando processamento.';
  } else if (runId) {
    const failures = data.items.filter((item) => item.status === 'failed').length;
    $('detail').textContent = failures
      ? `${failures} item(ns) precisam de atenção. Consulte Erros e logs para ver o motivo.`
      : 'Dados gravados no SQLite; o relatório compartilhado já mostra os resultados atualizados.';
  }

  if (runId && !active && refreshedRun !== runId) {
    refreshedRun = runId;
    refreshSystems(data.items[0]?.system_id || '')
      .then(() => $('refresh-history').onclick())
      .catch((error) => notice(error.message));
  }

  const completedCount = data.items.filter((item) => !['waiting', 'running'].includes(item.status)).length;
  $('progress').max = data.items.length || 1;
  $('progress').value = completedCount;

  const jobsSignature = JSON.stringify(data.items);
  if (jobsSignature !== lastJobs) {
    lastJobs = jobsSignature;
    renderJobs(data.items);
  }

  $('logs').textContent = data.logs.join('\n') || 'Nenhuma execução iniciada.';
  renderErrors(data.errors || []);
  updateRunSummary(data, completedCount);
  updateControls();
}

async function pollState() {
  if (stopped) return;

  const requestGeneration = generation;
  try {
    const data = await api('/api/state');
    if (requestGeneration === generation && !submitting && !stopped) {
      connected = true;
      showState(data);
    }
  } catch (error) {
    connected = false;
    updateControls();
    $('summary').textContent = 'Conexão interrompida';
    $('detail').textContent = 'Abra o link atual exibido nos logs do Docker para renovar a sessão.';
    notice(error.message || 'Conexão interrompida. Verifique se o servidor continua aberto.');
  }

  if (!stopped) setTimeout(pollState, 700);
}

function renderHistory() {
  const systemId = $('history-system').value;
  const query = $('history-filter').value.trim().toLocaleLowerCase();
  const visible = loadedHistory.filter((entry) => {
    const resultLabel = entry.failed ? 'falha falhas fail' : 'aprovado pass';
    const skippedLabel = entry.skipped ? 'ignorado skip' : '';
    const searchable = [
      entry.timestamp,
      entry.system_version,
      entry.version,
      entry.total,
      entry.failed,
      entry.pass_rate,
      resultLabel,
      skippedLabel,
    ].join(' ').toLocaleLowerCase();
    return searchable.includes(query);
  });

  $('history-entries').replaceChildren();
  $('history-status').textContent = `${visible.length} de ${loadedHistory.length} execução(ões)`;

  visible.slice().reverse().forEach((entry) => {
    const item = document.createElement('li');
    const info = document.createElement('div');
    const title = document.createElement('strong');
    const detail = document.createElement('small');
    const removeButton = document.createElement('button');

    info.className = 'item-text';
    title.textContent = entry.system_version || entry.version || entry.timestamp;
    detail.textContent = (
      `${entry.timestamp} · ${entry.total} cenários · ${entry.passed} aprovados · ` +
      `${entry.failed} falhas · ${entry.pass_rate}%`
    );
    info.append(title, detail);
    removeButton.className = 'secondary danger';
    removeButton.textContent = 'Remover';
    removeButton.onclick = () => removeExecution(systemId, entry.execution_id);
    item.append(info, removeButton);
    $('history-entries').append(item);
  });
}

async function removeExecution(systemId, executionId) {
  const message = (
    'Remover esta execução do histórico? Esta ação também remove os artefatos ' +
    'dessa execução quando não forem mais necessários.'
  );
  if (!confirm(message)) return;

  try {
    await api('/api/history/remove', {system_id: systemId, execution_id: executionId});
    await $('refresh-history').onclick();
    await refreshSystems();
  } catch (error) {
    notice(error.message);
  }
}

async function cleanupArtifacts() {
  const status = $('maintenance-status');

  try {
    const scan = await api('/api/artifacts/orphans');
    if (!scan.count) {
      status.textContent = 'Nenhum diretório órfão encontrado.';
      return;
    }

    const paths = scan.paths.slice(0, 8).join('\n');
    const suffix = scan.count > 8 ? '\n…' : '';
    const prompt = `${scan.count} pasta(s) de artefatos sem registro serão removidas:\n\n${paths}${suffix}\n\nContinuar?`;
    if (!confirm(prompt)) {
      status.textContent = 'Limpeza cancelada.';
      return;
    }

    const result = await api('/api/artifacts/cleanup', {});
    status.textContent = `${result.removed} pasta(s) órfã(s) removida(s).`;
  } catch (error) {
    status.textContent = error.message;
  }
}

function showLogTab() {
  $('panel-log').hidden = false;
  $('panel-errors').hidden = true;
  $('tab-log').setAttribute('aria-selected', 'true');
  $('tab-errors').setAttribute('aria-selected', 'false');
}

function showErrorsTab() {
  $('panel-log').hidden = true;
  $('panel-errors').hidden = false;
  $('tab-log').setAttribute('aria-selected', 'false');
  $('tab-errors').setAttribute('aria-selected', 'true');
}

async function initialize() {
  if (!sessionToken && pendingQuality.system) {
    // Aba nova aberta pelo botão "Classificar" do relatório: o token de sessão
    // fica só na aba aberta pelo gui.py e não é repassado por segurança.
    notice(`Para classificar a falha de "${pendingQuality.system}", abra a interface administrativa ` +
      'pelo endereço exibido no terminal do gui.py (ele contém o token de acesso) e use o painel ' +
      '"Qualidade" daquela aba.');
    $('summary').textContent = 'Sessão administrativa não encontrada nesta aba';
    return;
  }
  try {
    const defaults = await api('/api/session', {});
    $('database-path').textContent = defaults.database;
    await refreshSystems();
    connected = true;
    updateControls();
    pollState();
    if (pendingQuality.system && systems.some((system) => system.id === pendingQuality.system)) {
      $('quality-system').value = pendingQuality.system;
      await loadQuality();
      focusQualityTest(pendingQuality.test);
    }
  } catch (error) {
    notice(error.message);
    $('summary').textContent = 'Não foi possível conectar';
  }
}

$('system-select').onchange = () => {
  const system = systems.find((item) => item.id === $('system-select').value);
  $('system-id').value = system?.id || '';
  $('system-name').value = system?.name || '';
};
$('preview').onclick = previewUpload;
$('zip-file').onchange = () => {
  uploadId = null;
  $('preview-status').textContent = '';
  $('preview-details').hidden = true;
  updateControls();
};
$('import').onclick = importExecution;
$('cancel').onclick = async () => {
  try {
    await api('/api/cancel', {run_id: runId});
  } catch (error) {
    notice(error.message);
  }
};
$('shutdown').onclick = async () => {
  if (active && !confirm('Encerrar o servidor e cancelar os itens em processamento?')) return;

  try {
    await api('/api/shutdown', {});
    stopped = true;
    generation += 1;
    updateControls();
    $('summary').textContent = 'Servidor encerrando';
  } catch (error) {
    notice(error.message);
  }
};
$('history-system').onchange = () => $('refresh-history').onclick();
$('history-filter').oninput = renderHistory;
$('refresh-history').onclick = async () => {
  const systemId = $('history-system').value;
  if (!systemId) return;

  $('history-status').textContent = 'Carregando histórico…';
  try {
    const data = await api(`/api/history?system_id=${encodeURIComponent(systemId)}`);
    loadedHistory = data.entries;
    renderHistory();
  } catch (error) {
    $('history-status').textContent = error.message;
  }
};
$('cleanup-artifacts').onclick = cleanupArtifacts;
$('tab-log').onclick = showLogTab;
$('tab-errors').onclick = showErrorsTab;

// ---- Gestão da qualidade ---------------------------------------------------
let qualityState = null;

function element(tag, options = {}, children = []) {
  const node = document.createElement(tag);
  Object.entries(options).forEach(([key, value]) => {
    if (key === 'text') node.textContent = value;
    else if (key === 'className') node.className = value;
    else node.setAttribute(key, value);
  });
  node.append(...children);
  return node;
}

function qualityQuarantined(stableId) {
  return (qualityState?.quarantine || []).some((item) => item.stable_id === stableId);
}

async function quarantinePrompt(systemId, test) {
  const reason = prompt(`Motivo para colocar em quarentena:\n${test.test_name}`, '');
  if (reason === null) return;
  try {
    await api('/api/quality/quarantine', {
      system_id: systemId, stable_id: test.stable_id, quarantined: true, reason,
    });
    await loadQuality();
  } catch (error) {
    notice(error.message);
  }
}

function renderFailing(systemId) {
  const list = $('quality-failing');
  list.replaceChildren();
  const failing = qualityState.failing;
  const untriaged = failing.filter((test) => !test.triage).length;
  $('quality-failing-status').textContent = failing.length
    ? `${failing.length} falha(s) · ${untriaged} sem triagem`
    : 'Nenhuma falha na execução mais recente.';

  failing.forEach((test) => {
    const info = element('div', {className: 'item-text'});
    const title = element('strong', {text: test.test_name});
    if (test.triage) title.append(element('span', {className: 'quality-badge', text: test.triage.category_label}));
    else title.append(element('span', {className: 'quality-badge warn', text: 'Sem triagem'}));
    if (qualityQuarantined(test.stable_id)) title.append(element('span', {className: 'quality-badge', text: 'Quarentena'}));
    info.append(title, element('small', {text: test.suite_name || ''}));
    if (test.message) info.append(element('span', {className: 'quality-message', text: test.message}));

    const category = element('select', {'aria-label': 'Causa da falha'});
    Object.entries(qualityState.categories).forEach(([value, label]) => category.add(new Option(label, value)));
    category.value = test.triage?.category || 'under_analysis';
    const owner = element('input', {placeholder: 'Responsável', 'aria-label': 'Responsável'});
    owner.value = test.triage?.owner || '';
    const ticket = element('input', {placeholder: 'Ticket (ex.: BUG-123 ou URL)', 'aria-label': 'Ticket'});
    ticket.value = test.triage?.ticket || '';
    const comment = element('textarea', {placeholder: 'Comentário', 'aria-label': 'Comentário'});
    comment.value = test.triage?.comment || '';
    const save = element('button', {className: 'secondary', type: 'button', text: 'Salvar triagem'});
    save.onclick = async () => {
      try {
        await api('/api/quality/triage', {
          system_id: systemId, stable_id: test.stable_id, execution_id: qualityState.execution_id,
          category: category.value, owner: owner.value, ticket: ticket.value, comment: comment.value,
        });
        await loadQuality();
      } catch (error) {
        notice(error.message);
      }
    };
    const actions = element('div', {className: 'quality-actions'}, [save]);
    if (test.triage) {
      const clear = element('button', {className: 'secondary', type: 'button', text: 'Limpar triagem'});
      clear.onclick = async () => {
        try {
          await api('/api/quality/triage', {system_id: systemId, stable_id: test.stable_id, remove: true});
          await loadQuality();
        } catch (error) {
          notice(error.message);
        }
      };
      actions.append(clear);
    }
    if (!qualityQuarantined(test.stable_id)) {
      const quarantine = element('button', {className: 'secondary', type: 'button', text: 'Quarentena'});
      quarantine.onclick = () => quarantinePrompt(systemId, test);
      actions.append(quarantine);
    }
    const form = element('div', {className: 'quality-form'}, [category, owner, ticket, element('span'), comment, actions]);
    info.append(form);
    const item = element('li', {}, [info]);
    item.dataset.stableId = test.stable_id;
    list.append(item);
  });
}

function renderFlaky(systemId) {
  const list = $('quality-flaky');
  list.replaceChildren();
  const flaky = qualityState.flaky.filter((test) => !qualityQuarantined(test.stable_id));
  $('quality-flaky-status').textContent = flaky.length
    ? `${flaky.length} teste(s) oscilaram nas execuções recentes.`
    : 'Nenhum teste instável fora da quarentena.';
  flaky.forEach((test) => {
    const info = element('div', {className: 'item-text'}, [
      element('strong', {text: test.test_name}),
      element('small', {text: `${test.suite_name} · ${test.flips} oscilações · estabilidade ${test.stability}%`}),
    ]);
    const button = element('button', {className: 'secondary', type: 'button', text: 'Quarentena'});
    button.onclick = () => quarantinePrompt(systemId, test);
    list.append(element('li', {}, [info, button]));
  });
}

function renderQuarantine(systemId) {
  const list = $('quality-quarantine');
  list.replaceChildren();
  const items = qualityState.quarantine;
  $('quality-quarantine-status').textContent = items.length
    ? `${items.length} teste(s) fora da taxa de aprovação efetiva.`
    : 'Nenhum teste em quarentena.';
  items.forEach((item) => {
    const days = Math.floor((Date.now() - Date.parse(item.created_at)) / 86400000);
    const info = element('div', {className: 'item-text'}, [
      element('strong', {text: item.stable_id}),
      element('small', {text: `${item.reason} · há ${Number.isFinite(days) ? days : '?'} dia(s)`}),
    ]);
    const button = element('button', {className: 'secondary', type: 'button', text: 'Retirar'});
    button.onclick = async () => {
      try {
        await api('/api/quality/quarantine', {system_id: systemId, stable_id: item.stable_id, quarantined: false});
        await loadQuality();
      } catch (error) {
        notice(error.message);
      }
    };
    list.append(element('li', {}, [info, button]));
  });
}

async function loadQuality() {
  const systemId = $('quality-system').value;
  $('quality-content').hidden = !systemId;
  if (!systemId) return;
  try {
    qualityState = await api(`/api/quality?system_id=${encodeURIComponent(systemId)}`);
  } catch (error) {
    notice(error.message);
    return;
  }
  const target = qualityState.system.automation_target;
  $('quality-target').value = target || '';
  $('quality-target-status').textContent = target
    ? `${qualityState.system.tests} de ${target} cenários automatizados (${Math.round(100 * qualityState.system.tests / target)}%).`
    : 'Sem meta definida.';
  renderFailing(systemId);
  renderFlaky(systemId);
  renderQuarantine(systemId);
}

function focusQualityTest(stableId) {
  if (!stableId) {
    $('quality-panel').scrollIntoView({block: 'start'});
    return;
  }
  const item = [...$('quality-failing').children].find((li) => li.dataset.stableId === stableId);
  const target = item || $('quality-panel');
  target.scrollIntoView({block: 'center'});
  if (item) {
    item.classList.add('quality-focus');
    item.querySelector('select')?.focus();
  }
}

$('quality-system').onchange = loadQuality;
$('quality-target-save').onclick = async () => {
  const systemId = $('quality-system').value;
  const raw = $('quality-target').value.trim();
  try {
    await api('/api/quality/target', {
      system_id: systemId, automation_target: raw ? Number.parseInt(raw, 10) : null,
    });
    await loadQuality();
  } catch (error) {
    $('quality-target-status').textContent = error.message;
  }
};

initialize();
