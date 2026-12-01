// 界面只管理状态和绘图，文件解析与 OPM 求解都在 Python 后端。
const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => [...document.querySelectorAll(selector)];
const state = {
  files: [], jobs: [], fileIds: [], messages: [], conversations: [], historyAPI: false, sending: false, restoring: false,
  selectedFile: null, observed: null, simulated: null, fit: null, beforeFit: null, fitBoundary: null, pendingFit: null,
  selectedSeries: 'oil', well: '', job: null, stream: null, range: 'all', busy: false,
  model: 'spe1', deck: '', configured: false, session: crypto.randomUUID().replaceAll('-', ''),
  parameters: {days: 90, permeability_multiplier: 1, porosity: .3, producer_bhp_psi: 1000},
};
const number = (value, digits = 1) => value != null && value !== '' && Number.isFinite(Number(value)) ? Number(value).toLocaleString('zh-CN', {maximumFractionDigits: digits}) : '—';
const errorNumber = value => value != null && value > 0 && value < .01 ? Number(value).toExponential(2) : number(value, 2);
const icon = (name) => `<svg aria-hidden="true"><use href="#i-${name}"/></svg>`;
const escape = (text) => String(text ?? '').replace(/[&<>"']/g, character => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[character]));
let toastTimer;

function toast(text) {
  $('#toast').textContent = text;
  $('#toast').classList.remove('hidden');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => $('#toast').classList.add('hidden'), 4500);
}

async function api(path, options = {}) {
  const response = await fetch(path, options);
  const data = await response.json();
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : '请求未完成，请检查输入。');
  return data;
}
const post = (path, body) => api(path, {method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(body)});

const HISTORY_KEY = 'well-assistant.conversations';
const ACTIVE_KEY = 'well-assistant.active-conversation';
let localConversations = {};
try { localConversations = JSON.parse(localStorage.getItem(HISTORY_KEY) || '{}'); } catch { /* 保留现有浏览器记录，后续仍可从服务恢复。 */ }
const saveQueues = new Map();

function conversationTitle() {
  const question = state.messages.find(message => message.role === 'user');
  return question?.text.slice(0, 36) || selectedInfo()?.name.split('/').pop() || '新对话';
}

function messageElement(message) {
  const article = document.createElement('article');
  article.className = `message ${message.role}`;
  if (message.role !== 'user') {
    const heading = document.createElement('div');
    heading.className = 'message-role';
    heading.textContent = (message.label || (state.configured ? 'DeepSeek' : '功能提示')).replace(/Strata[ ·]*/gi, '');
    article.append(heading);
  }
  const content = document.createElement('div');
  content.textContent = message.text;
  article.append(content);
  return article;
}

function renderMessages() {
  $('#messages').replaceChildren(...state.messages.map(messageElement));
  $('#welcome').classList.toggle('hidden', !!state.messages.length);
  document.body.classList.toggle('has-messages', !!state.messages.length);
}

function addMessage(text, role = 'assistant', label = '') {
  const message = {text, role, label: label.replace(/Strata[ ·]*/gi, '')};
  state.messages.push(message);
  $('#messages').append(messageElement(message));
  $('#welcome').classList.add('hidden');
  document.body.classList.add('has-messages');
  $('#conversation-scroll').scrollTop = $('#conversation-scroll').scrollHeight;
  persistConversation();
}

function snapshot() {
  return {title:conversationTitle(), messages:state.messages.map(message => ({...message})), file_ids:[...state.fileIds],
    selected_file:state.selectedFile || '', model:state.model, deck:state.deck, parameters:{...state.parameters},
    well:state.well, job_id:state.fit ? '' : state.job?.id || '', fit_id:state.fit?.id || '', selected_series:state.selectedSeries, range:state.range};
}

function payloadOf(conversation) {
  const {id, created, updated, preview, message_count, ...payload} = conversation;
  return payload;
}

function upsertHistory(record) {
  state.conversations = [record, ...state.conversations.filter(item => item.id !== record.id)]
    .sort((a, b) => b.updated - a.updated);
  renderHistory();
}

function renderHistory() {
  const list = $('#history-list');
  list.innerHTML = '';
  if (!state.conversations.length) { list.innerHTML = '<p class="sidebar-empty">暂无对话<br>发送消息后会自动保存在这里</p>'; return; }
  let lastGroup = '';
  for (const chat of state.conversations) {
    const day = new Date(chat.updated * 1000);
    const group = day.toDateString() === new Date().toDateString() ? '今天' : day.toLocaleDateString('zh-CN', {month:'long', day:'numeric'});
    if (group !== lastGroup) {
      const heading = document.createElement('div'); heading.className = 'history-group'; heading.textContent = group; list.append(heading); lastGroup = group;
    }
    const button = document.createElement('button');
    button.className = `history-item${state.session === chat.id ? ' selected' : ''}`;
    button.title = chat.title;
    button.textContent = chat.title;
    button.setAttribute('aria-current', state.session === chat.id ? 'true' : 'false');
    button.addEventListener('click', () => loadConversation(chat.id));
    list.append(button);
  }
}

function persistConversation() {
  if (state.restoring || (!state.messages.length && !state.fileIds.length && !state.job)) return Promise.resolve();
  const id = state.session, payload = snapshot(), previous = localConversations[id];
  if (previous && JSON.stringify(payloadOf(previous)) === JSON.stringify(payload)) return saveQueues.get(id) || Promise.resolve();
  const record = {...payload, id, created:previous?.created || Date.now()/1000, updated:Date.now()/1000};
  localConversations[id] = record;
  try { localStorage.setItem(HISTORY_KEY, JSON.stringify(localConversations)); }
  catch { if (!state.historyAPI) toast('浏览器的对话存储空间不足，请先保留重要内容。'); }
  localStorage.setItem(ACTIVE_KEY, id);
  upsertHistory(record);
  if (state.session === id) $('#task-title').textContent = record.title;
  if (!state.historyAPI) return Promise.resolve();
  const pending = (saveQueues.get(id) || Promise.resolve()).catch(() => {}).then(async () => {
    await api(`/api/conversations/${id}`, {method:'PUT', headers:{'Content-Type':'application/json'},
      body:JSON.stringify(payload), signal:AbortSignal.timeout(8000)});
  }).catch(error => toast(`对话已保存在浏览器，本机同步暂未完成：${error.message}`));
  saveQueues.set(id, pending);
  return pending;
}

async function refreshHistory() {
  if (!state.historyAPI) { renderHistory(); return; }
  const data = await api('/api/conversations');
  const merged = new Map(data.conversations.map(chat => [chat.id, chat]));
  for (const chat of Object.values(localConversations)) if (!merged.has(chat.id) || merged.get(chat.id).updated < chat.updated) merged.set(chat.id, chat);
  state.conversations = [...merged.values()].sort((a,b) => b.updated-a.updated);
  renderHistory();
}

async function loadConversation(id) {
  if (state.busy || state.sending) { toast('当前任务仍在处理，完成后可切换对话。'); return; }
  await persistConversation();
  try {
    let chat = localConversations[id];
    if (state.historyAPI) {
      const remote = await api(`/api/conversations/${id}`).catch(() => null);
      if (remote && (!chat || remote.updated > chat.updated)) chat = remote;
    }
    if (!chat) throw new Error('这段对话暂时无法读取。');
    state.restoring = true;
    state.stream?.close(); state.session = id; state.messages = chat.messages.map(message => ({...message}));
    state.fileIds = [...chat.file_ids]; state.selectedFile = null; state.observed = null; state.simulated = null; state.job = null;
    state.fit = null; state.beforeFit = null; state.fitBoundary = null;
    state.model = chat.model; state.deck = chat.deck; state.well = chat.well; state.selectedSeries = chat.selected_series || 'oil'; state.range = chat.range || 'all';
    $('#well-select').innerHTML = '<option value="">未选择井</option>';
    Object.assign(state.parameters, chat.parameters);
    renderMessages(); renderFiles(); updateModel();
    if (chat.selected_file && state.files.some(file => file.id === chat.selected_file)) await selectFile(chat.selected_file);
    Object.assign(state.parameters, chat.parameters);
    state.well = chat.well;
    if (state.observed && chat.selected_file) state.observed = await api(`/api/files/${chat.selected_file}/curves?well=${encodeURIComponent(chat.well)}`);
    if (chat.fit_id) await loadFit(chat.fit_id);
    else if (chat.job_id) await loadJob(chat.job_id);
    $('#task-title').textContent = chat.title;
    $('#well-select').value = state.simulated?.well && state.job?.request.mode === 'uploaded' ? state.simulated.well : state.well;
    localStorage.setItem(ACTIVE_KEY, id); renderHistory();
    $$('#range-control button').forEach(button => button.classList.toggle('active', button.dataset.range === state.range));
    $('#conversation-scroll').scrollTop = $('#conversation-scroll').scrollHeight;
    if (innerWidth < 930) document.body.classList.remove('history-open');
  } catch (error) { toast(error.message); }
  finally { state.restoring = false; renderPreview(); updateMetrics(); renderChart(); updateRunUI(state.job); }
}

function selectedInfo() { return state.files.find(file => file.id === state.selectedFile); }

function renderFiles() {
  $('#file-list').innerHTML = '';
  for (const file of state.files.filter(file => state.fileIds.includes(file.id))) {
    const chip = document.createElement('button');
    chip.type = 'button'; chip.className = `attachment-chip${file.id === state.selectedFile ? ' selected' : ''}`;
    chip.title = `${file.name} · ${file.note}`;
    chip.innerHTML = `${icon('file')}<span>${escape(file.name.split('/').pop())}</span>`;
    chip.addEventListener('click', () => selectFile(file.id));
    $('#file-list').append(chip);
  }
  const decks = state.files.filter(file => state.fileIds.includes(file.id) && file.extension === '.data' && file.status !== 'error');
  $('#deck-select').innerHTML = decks.map(file => `<option value="${file.id}">${escape(file.name)}</option>`).join('');
  if (decks.some(file => file.id === state.deck)) $('#deck-select').value = state.deck;
  else state.deck = decks[0]?.id || '';
}

function openFileLibrary() {
  const list = $('#library-list'); list.innerHTML = '';
  if (!state.files.length) list.innerHTML = '<p class="quiet-empty">还没有文件，可以先添加文件或使用示例井数据。</p>';
  for (const file of [...state.files].reverse()) {
    const button = document.createElement('button'); button.className = 'library-file';
    button.innerHTML = `${icon('file')}<span><strong>${escape(file.name)}</strong><small>${escape(file.label)} · ${number(file.size/1024)} KB</small></span>`;
    button.addEventListener('click', async () => {
      if (state.busy) { toast('请等待当前模拟完成。'); return; }
      const existingBase = state.fit?.merged_file_id || (selectedInfo()?.kind === 'production' ? state.selectedFile : null);
      if (!state.fileIds.includes(file.id)) state.fileIds.push(file.id);
      $('#files-dialog').close();
      if (existingBase && existingBase !== file.id && file.kind === 'production' && state.model === 'spe1') {
        await offerIncrement(existingBase, file);
        return;
      }
      await selectFile(file.id);
      addMessage(`已添加附件：${file.name}。可在右侧查看数据。`, 'tool', '附件');
    });
    list.append(button);
  }
  $('#files-dialog').showModal();
}

async function selectFile(id, {keepFit = false} = {}) {
  if (state.busy) { toast('当前模拟仍在运行，完成后可切换文件。'); return; }
  const info = state.files.find(file => file.id === id);
  if (!info) return;
  if (!keepFit) { state.fit = null; state.beforeFit = null; state.fitBoundary = null; renderFitPanel(); }
  state.selectedFile = id;
  state.observed = null;
  state.simulated = null;
  state.job = null;
  state.well = info.wells?.includes('PROD') ? 'PROD' : (info.wells || [])[0] || '';
  $('#well-select').innerHTML = (info.wells?.length ? info.wells : [info.kind === 'log' ? '测井曲线' : info.kind === 'model' ? '模型文件' : '当前数据']).map(well => `<option value="${escape(well)}">${escape(well)}</option>`).join('');
  if (state.well) $('#well-select').value = state.well;
  $('#analysis-title').textContent = info.kind === 'log' ? '测井曲线分析' : '井动态分析';
  $('#workspace-note').textContent = info.kind === 'production' ? '使用 SPE1 时，生产数据映射为示例井的井控，储层参数仍来自 SPE1。实际油藏研究请导入相应 DATA 模型。' : info.note;
  if (info.extension === '.data') {
    state.model = 'uploaded'; state.deck = id; updateModel();
  }
  renderFiles(); renderPreview();
  if (info.status === 'parsed') {
    try {
      state.observed = await api(`/api/files/${id}/curves?well=${encodeURIComponent(state.well)}`);
      const duration = Math.max(...(state.observed.x || [0])) - Math.min(...(state.observed.x || [0]));
      if (duration > 0 && duration <= 3650 && info.kind === 'production') state.parameters.days = Math.round(duration * 100) / 100;
    } catch (error) { toast(error.message); }
  }
  updateMetrics(); renderChart(); updateRunUI(null);
  $('#download-results').disabled = true;
  persistConversation();
}

function renderPreview() {
  const info = selectedInfo();
  if (!info) { $('#data-preview').innerHTML = '<div class="quiet-empty">导入表格或测井文件后，这里会显示原始记录。</div>'; return; }
  $('#mapping-button').disabled = info.kind !== 'production';
  if (info.preview?.length) {
    const columns = info.columns;
    $('#data-preview').innerHTML = `<table><thead><tr>${columns.map(column => `<th>${escape(column)}</th>`).join('')}</tr></thead><tbody>${info.preview.map(row => `<tr>${columns.map(column => `<td>${escape(row[column] ?? '—')}</td>`).join('')}</tr>`).join('')}</tbody></table><div class="preview-footnote">预览前 ${info.preview.length} 行 · 共 ${number(info.rows, 0)} 行</div>`;
  } else if (info.text_preview) {
    const pre = document.createElement('pre'); pre.textContent = info.text_preview; $('#data-preview').replaceChildren(pre);
  } else {
    $('#data-preview').innerHTML = `<div class="quiet-empty">${escape(info.note)}<br><br><a class="text-link" href="/api/files/${info.id}/download">下载原文件</a></div>`;
  }
}

async function importFiles(items) {
  if (!items.length) return;
  if (state.busy) { toast('请等待当前模拟完成后再导入下一批文件。'); return; }
  const form = new FormData();
  for (const item of items) form.append('files', item.file, item.file.name);
  form.append('paths', JSON.stringify(items.map(item => item.path || item.file.name)));
  toast(`正在导入 ${items.length} 个文件…`);
  try {
    const existingBase = state.fit?.merged_file_id || (selectedInfo()?.kind === 'production' ? state.selectedFile : null);
    const response = await api('/api/upload', {method: 'POST', body: form});
    state.files.push(...response.files);
    state.fileIds.push(...response.files.map(file => file.id));
    const preferred = response.files.find(file => file.extension === '.data' && file.status === 'ready') || response.files.find(file => file.kind === 'production' && file.status === 'parsed') || response.files.find(file => file.status === 'parsed') || response.files[0];
    if (existingBase && preferred.kind === 'production' && state.model === 'spe1') {
      await offerIncrement(existingBase, preferred);
      return;
    }
    await selectFile(preferred.id);
    const parsed = response.files.filter(file => ['parsed', 'ready'].includes(file.status)).length;
    addMessage(`已导入 ${response.files.length} 个文件，${parsed} 个已完成识别。${preferred.kind === 'production' ? `\n${preferred.rows} 条记录${preferred.wells?.length ? `，包含 ${preferred.wells.length} 口井` : ''}，曲线已显示在右侧。` : `\n${preferred.note}`}`, 'tool', '文件导入');
    const needsMapping = preferred.kind === 'production' && (!preferred.mapping.time || (preferred.mapping.oil && !preferred.mapping.oil_unit) || (!preferred.mapping.oil && preferred.mapping.pressure && !preferred.mapping.pressure_unit));
    if (needsMapping) openMapping();
    else if ($('#auto-run').checked && (preferred.extension === '.data' || preferred.kind === 'production')) await startSimulation();
    toast('导入完成');
  } catch (error) { toast(error.message); addMessage(error.message, 'error', '导入未完成'); }
}

// 保留拖入文件夹的相对路径，模型的 INCLUDE 引用才能继续找到文件。
async function filesFromDrop(dataTransfer) {
  async function visit(entry, prefix = '') {
    if (entry.isFile) return [await new Promise((resolve, reject) => entry.file(file => resolve({file, path: prefix + file.name}), reject))];
    const reader = entry.createReader(); let all = [], batch;
    do { batch = await new Promise((resolve, reject) => reader.readEntries(resolve, reject)); all.push(...batch); } while (batch.length);
    const nested = await Promise.all(all.map(child => visit(child, prefix + entry.name + '/')));
    return nested.flat();
  }
  const entries = [...(dataTransfer.items || [])].map(item => item.webkitGetAsEntry?.()).filter(Boolean);
  if (entries.length) return (await Promise.all(entries.map(entry => visit(entry)))).flat();
  return [...dataTransfer.files].map(file => ({file, path: file.name}));
}

function openMapping() {
  const info = selectedInfo();
  if (!info || info.kind !== 'production') { toast('请先选择一份生产数据表格。'); return; }
  const sheets = info.sheets || [];
  $('#map-sheet-label').classList.toggle('hidden', !sheets.length);
  $('#map-sheet').innerHTML = sheets.map(name => `<option value="${escape(name)}">${escape(name)}</option>`).join('');
  $('#map-sheet').value = info.mapping?.sheet || sheets[0] || '';
  paintMapping(info.columns, info.mapping || {});
  $('#mapping-dialog').showModal();
}

function paintMapping(columns, mapping) {
  for (const [name, key] of [['time','time'],['well','well'],['oil','oil'],['pressure','pressure'],['water-cut','water_cut']]) {
    const select = $(`#map-${name}`);
    select.innerHTML = '<option value="">不使用</option>' + columns.map(column => `<option value="${escape(column)}">${escape(column)}</option>`).join('');
    select.value = mapping[key] || '';
  }
  $('#map-time-unit').value = mapping.time_unit || 'days';
  $('#map-oil-unit').value = mapping.oil_unit || '';
  $('#map-pressure-unit').value = mapping.pressure_unit || '';
}

function updateResultWells() {
  if (state.job?.request.mode !== 'uploaded' || !state.simulated) return;
  const curves = state.simulated;
  $('#well-select').innerHTML = (curves.has_field ? '<option value="__field__">全场</option>' : '') + curves.wells.map(well => `<option value="${escape(well)}">${escape(well)}</option>`).join('');
  $('#well-select').value = curves.well;
}

function updateModel() {
  $('#model-select').value = state.model;
  $('#deck-select-label').classList.toggle('hidden', state.model !== 'uploaded');
  $('#spe1-parameters').classList.toggle('hidden', state.model !== 'spe1');
  $('#simulation-model').textContent = state.model === 'spe1' ? 'SPE1 示例储层' : state.files.find(file => file.id === state.deck)?.name.split('/').pop() || '请选择 DATA 模型';
}

function openParameters() {
  updateModel();
  for (const [input, field] of [['days','days'],['perm','permeability_multiplier'],['poro','porosity'],['bhp','producer_bhp_psi']]) $(`#param-${input}`).value = state.parameters[field];
  $('#parameters-dialog').showModal();
}

function runPayload() {
  const file = selectedInfo();
  return {...state.parameters, mode: state.model,
    file_id: state.model === 'uploaded' ? state.deck : file?.kind === 'production' ? state.selectedFile : '',
    well: state.well};
}

async function startSimulation() {
  if (state.busy) return;
  if (state.model === 'uploaded' && !state.deck) { toast('请先导入并选择主 DATA 文件。'); openParameters(); return; }
  const info = selectedInfo();
  if (state.model === 'spe1' && info && info.kind !== 'production') {
    toast('该文件可先预览或保留。请导入生产表格作为井控，或选择完整 DATA 模型运行。');
    return;
  }
  if (state.model === 'spe1' && info?.kind === 'production') {
    if (!info.mapping.oil && !info.mapping.pressure) { toast('当前表格未指定产油率或井底压力，可先在数据预览中确认字段。'); return; }
    if (!info.mapping.time || (info.mapping.oil && !info.mapping.oil_unit) || (!info.mapping.oil && !info.mapping.pressure_unit)) { openMapping(); return; }
  }
  try {
    const job = await post('/api/run', runPayload());
    state.simulated = null;
    addMessage(`开始模拟：${state.model === 'spe1' ? 'SPE1 示例储层' : '上传的 DATA 模型'}${state.model === 'spe1' ? `，${state.parameters.days} 天` : ''}。\n输入副本、OPM 日志和计算结果会保存在本机。`, 'tool', '模拟任务');
    watchJob(job);
  } catch (error) { toast(error.message); addMessage(error.message, 'error', '模拟未启动'); }
}

function watchJob(job) {
  state.stream?.close();
  state.fit = null; state.beforeFit = null; state.fitBoundary = null; renderFitPanel();
  state.job = job; state.busy = true; persistConversation();
  document.body.classList.add('busy');
  $('#run-button').disabled = true;
  updateRunUI(job);
  const source = new EventSource(`/api/jobs/${job.id}/events`);
  state.stream = source;
  source.onmessage = async event => {
    const update = JSON.parse(event.data); state.job = update; updateRunUI(update);
    if (['completed','failed','unknown'].includes(update.status)) {
      source.close(); state.busy = false; document.body.classList.remove('busy'); $('#run-button').disabled = false;
      if (update.status === 'completed') {
        state.simulated = await api(`/api/jobs/${update.id}/curves`);
        updateResultWells();
        updateMetrics(); renderChart();
        $('#download-results').disabled = false;
        addMessage(`模拟完成。\n实际结束时间：${number(update.result.final_time_days)} 天；OPM 耗时：${number(update.result.elapsed_seconds, 2)} 秒。\n真实计算曲线已显示在右侧，可以切换井底压力或导出 CSV。`, 'assistant', 'OPM 运行结果');
      } else {
        addMessage(update.message, 'error', '模拟未完成'); toast(update.message);
      }
      await persistConversation();
    }
  };
  source.onerror = () => { $('#run-description').textContent = '连接暂时中断，正在重新获取任务状态…'; };
}

function updateRunUI(job) {
  const labels = {queued:'已排队',running:'运行中',completed:'已完成',failed:'未完成',unknown:'状态待核实'};
  $('#run-state-label').textContent = job ? labels[job.status] || '待运行' : '待运行';
  $('#run-description').textContent = job?.message || '准备好数据与模型后，即可开始第一次模拟。';
  const stages = ['upload','prepare','solve','complete'];
  const index = job ? stages.indexOf(job.stage) : state.selectedFile ? 0 : -1;
  $$('.run-step').forEach((element, step) => {
    element.classList.toggle('done', step < index || (job?.status === 'completed') || (!job && state.selectedFile && step === 0));
    element.classList.toggle('current', job?.status === 'running' && step === index);
  });
  $('#run-details').classList.toggle('hidden', !job?.result);
  if (job?.result) $('#run-details').innerHTML = `<span>${escape(job.result.run_id)}</span><span>${number(job.result.elapsed_seconds, 2)} s · ${number(job.result.final_time_days)} 天</span>`;
  $('#footer-status').textContent = job?.status === 'running' ? 'OPM Flow 正在运行' : '数据仅保存在本机';
}

async function loadJob(id) {
  if (state.busy && state.job?.id !== id) { toast('请等待当前模拟完成后再查看其他运行。'); return; }
  try {
    const job = await api(`/api/jobs/${id}`); state.job = job;
    if (job.request.file_id && state.files.some(file => file.id === job.request.file_id)) await selectFile(job.request.file_id);
    state.job = job;
    state.model = job.request.mode;
    if (state.model === 'uploaded') state.deck = job.request.file_id;
    for (const key of Object.keys(state.parameters)) if (key in job.request) state.parameters[key] = job.request[key];
    if (job.request.well && selectedInfo()?.wells?.includes(job.request.well)) {
      state.well = job.request.well;
      $('#well-select').value = state.well;
      state.observed = await api(`/api/files/${state.selectedFile}/curves?well=${encodeURIComponent(state.well)}`);
    }
    updateModel();

    updateRunUI(job);
    if (job.status === 'completed') {
      state.simulated = await api(`/api/jobs/${id}/curves`); updateResultWells(); updateMetrics(); renderChart(); $('#download-results').disabled = false;
    } else if (['queued','running'].includes(job.status)) watchJob(job);
  } catch (error) { toast(error.message); }
}

function normalized(curves, key) {
  const series = curves?.series?.[key];
  if (!series) return null;
  let factor = 1, unit = series.unit || '';
  const canonical = unit.toLowerCase().replaceAll(' ', '');
  if (key === 'oil' && ['stb/day','stb/d'].includes(canonical)) {factor = 1 / 6.2898107704; unit = 'm³ / 天';}
  else if (key === 'oil' && ['m3/day','sm3/day','sm3/d'].includes(canonical)) unit = 'm³ / 天';
  if (key === 'pressure') {
    if (['psia','psi'].includes(canonical)) factor = 1 / 14.503773773;
    else if (canonical === 'mpa') factor = 10;
    if (['psia','psi','mpa','bar'].includes(canonical)) unit = 'bar';
  }
  if (key === 'cumulative' && canonical === 'stb') {factor = 1 / 6.2898107704; unit = 'm³';}
  return {...series, unit, x: curves.x, values: series.values.map(value => value == null ? null : value * factor)};
}

function updateMetrics() {
  const source = state.observed?.x?.length ? state.observed : state.simulated;
  $('#metric-points').textContent = source ? number(source.x.length, 0) : '—';
  $('#metric-points-note').textContent = source ? state.observed?.x?.length ? '已导入记录' : 'OPM 输出记录' : '等待导入';
  const span = source?.x?.length ? Math.max(...source.x) - Math.min(...source.x) : null;
  $('#metric-days').textContent = source ? number(state.job?.result?.final_time_days ?? span) : '—';
  $('#metric-days-note').textContent = selectedInfo()?.kind === 'log' ? state.observed?.x_label || '深度范围' : '天';
  const cumulative = normalized(state.simulated, 'cumulative');
  $('#metric-cumulative').textContent = cumulative ? number(cumulative.values.at(-1), 0) : '—';
  $('#metric-cumulative-note').textContent = cumulative ? `${cumulative.unit} · OPM 结果` : '模拟完成后显示';
}

let chartGeometry = null;
function renderChart() {
  const available = {...state.observed?.series, ...state.simulated?.series};
  const keys = Object.keys(available);
  $('#range-control').classList.toggle('hidden', selectedInfo()?.kind === 'log');
  if (keys.length && !available[state.selectedSeries]) state.selectedSeries = keys[0];
  const keysToShow = keys.length ? keys : ['oil', 'pressure'];
  const labels = {oil:'产油率',pressure:'井底压力',water_cut:'含水率',cumulative:'累计产油',gas:'产气率',water:'产水率'};
  for (const key of keys) if (available[key]?.label) labels[key] = available[key].label;
  $('#series-tabs').innerHTML = keysToShow.map(key => `<button class="series-tab${key === state.selectedSeries ? ' active' : ''}" data-series="${escape(key)}">${escape(labels[key] || available[key]?.label || key)}</button>`).join('');
  const before = normalized(state.beforeFit, state.selectedSeries);
  const observed = normalized(state.observed, state.selectedSeries);
  const simulated = normalized(state.simulated, state.selectedSeries);
  const compatible = !observed || !simulated || observed.unit === simulated.unit;
  const layers = [];
  if (observed && compatible) layers.push({...observed, name:state.fit ? '观测' : '输入数据', color:'#aaa', dash:true});
  if (before && (!simulated || before.unit === simulated.unit)) layers.push({...before,name:'更新前',color:'#777',dash:true});
  if (simulated) layers.push({...simulated, name:state.fit ? '拟合后' : 'OPM 模拟', color:'#222222', dash:false});
  if (observed && !simulated && !layers.length) layers.push({...observed,name:'输入数据',color:'#777',dash:true});
  const hasData = layers.some(layer => layer.x?.length);
  $('#chart-empty').classList.toggle('hidden', hasData);
  $('#chart-unit').textContent = `${labels[state.selectedSeries] || available[state.selectedSeries]?.label || '产油量'}${layers[0]?.unit ? ` · ${layers[0].unit}` : ''}`;
  $('#chart-legend').innerHTML = hasData ? layers.map(layer => `<span><i class="${layer.dash ? 'legend-observed' : 'legend-simulated'}"></i>${layer.name}</span>`).join('') : '<span><i class="legend-observed"></i>输入数据</span><span><i class="legend-simulated"></i>OPM 模拟</span>';
  $('#chart-source').textContent = state.simulated ? `OPM Flow · ${state.job?.result?.run_id || ''}` : selectedInfo()?.name || '暂无数据源';
  $('#chart-x-label').textContent = state.observed?.x_label || state.simulated?.x_label || '时间 / 天';
  const wrap = $('#chart-wrap'); const width = Math.max(280, wrap.clientWidth), height = wrap.clientHeight;
  const pad = {left:49,right:14,top:20,bottom:37};
  const plotW = width - pad.left - pad.right, plotH = height - pad.top - pad.bottom;
  let allX = layers.flatMap(layer => layer.x || []).filter(Number.isFinite);
  let xMin = allX.length ? Math.min(...allX) : 0, xMax = allX.length ? Math.max(...allX) : 90;
  if (state.range !== 'all') xMin = Math.max(xMin, xMax - Number(state.range));
  if (xMax <= xMin) xMax = xMin + 1;
  const allY = layers.flatMap(layer => layer.values.filter((value, i) => value != null && Number.isFinite(value) && layer.x[i] >= xMin && layer.x[i] <= xMax));
  let yMin = allY.length ? Math.min(0, ...allY) : 0, yMax = allY.length ? Math.max(...allY) : 100;
  if (yMax <= yMin) yMax = yMin + 1;
  const rawStep = (yMax-yMin) / 4;
  const magnitude = 10 ** Math.floor(Math.log10(rawStep));
  const step = [1,2,2.5,5,10].map(factor => factor*magnitude).find(value => value >= rawStep) || 10*magnitude;
  yMin = Math.floor(yMin/step)*step; yMax = Math.ceil(yMax/step)*step;
  const px = value => pad.left + (value-xMin)/(xMax-xMin)*plotW;
  const py = value => pad.top + (yMax-value)/(yMax-yMin)*plotH;
  let markup = `<defs><clipPath id="plot-clip"><rect x="${pad.left}" y="${pad.top}" width="${plotW}" height="${plotH}"/></clipPath></defs>`;
  const tickLabel = value => Math.abs(value) >= 10000 ? `${number(value/1000,1)}k` : number(value, Math.abs(step)<1 ? 2 : 0);
  for (let value = yMin; value <= yMax + step*.01; value += step) markup += `<line x1="${pad.left}" y1="${py(value)}" x2="${width-pad.right}" y2="${py(value)}" stroke="#eeeeee"/><text x="${pad.left-11}" y="${py(value)+4}" text-anchor="end" fill="#a0a0a0" font-size="11">${tickLabel(value)}</text>`;
  for (let i=0;i<5;i++) {const value = xMin+(xMax-xMin)*i/4; markup += `<text x="${px(value)}" y="${height-11}" text-anchor="${i===0?'start':i===4?'end':'middle'}" fill="#aaa" font-size="11">${number(value,1)}</text>`;}
  markup += '<g clip-path="url(#plot-clip)">';
  for (const layer of layers) {
    let d = '', connected = false;
    const stride = Math.max(1, Math.ceil(layer.values.length/1500));
    for (let i=0;i<layer.values.length;i+=stride) {
      const value = layer.values[i], x=layer.x[i];
      if (value == null || !Number.isFinite(value) || !Number.isFinite(x)) {connected=false;continue;}
      d += `${connected?'L':'M'}${px(x).toFixed(2)},${py(value).toFixed(2)} `; connected=true;
    }
    if (!layer.dash) {
      const valid = layer.x.map((x,i)=>[x,layer.values[i]]).filter(([,y])=>y!=null && Number.isFinite(y));
      if (valid.length) markup += `<path d="${d} L ${px(valid.at(-1)[0])},${py(yMin)} L ${px(valid[0][0])},${py(yMin)} Z" fill="#171717" opacity=".025"/>`;
    }
    markup += `<path d="${d}" fill="none" stroke="${layer.color}" stroke-width="${layer.dash?1.6:2.1}" ${layer.dash?'stroke-dasharray="5 5"':''} vector-effect="non-scaling-stroke"/>`;
  }
  if (state.fitBoundary != null && state.fitBoundary >= xMin && state.fitBoundary <= xMax) markup += `<line x1="${px(state.fitBoundary)}" x2="${px(state.fitBoundary)}" y1="${pad.top}" y2="${height-pad.bottom}" stroke="#999" stroke-dasharray="3 5"/><text x="${px(state.fitBoundary)+5}" y="${pad.top+13}">新增片段</text>`;
  markup += '</g><g id="chart-crosshair" style="display:none"><line id="crosshair-line" stroke="#bbb" stroke-dasharray="3 4"/><circle id="crosshair-point" r="4" fill="white" stroke="#222" stroke-width="1.5"/></g>';
  $('#main-chart').setAttribute('viewBox', `0 0 ${width} ${height}`);
  $('#main-chart').innerHTML = markup;
  chartGeometry = hasData ? {layers,px,py,pad,width,height,xMin,xMax} : null;
}

function showTooltip(event) {
  if (!chartGeometry) return;
  const g=chartGeometry, box=$('#main-chart').getBoundingClientRect();
  const mouseX=(event.clientX-box.left)/box.width*g.width;
  const x=g.xMin+(mouseX-g.pad.left)/(g.width-g.pad.left-g.pad.right)*(g.xMax-g.xMin);
  const layer=g.layers.at(-1);
  let closest=0; for(let i=1;i<layer.x.length;i++) if(Math.abs(layer.x[i]-x)<Math.abs(layer.x[closest]-x)) closest=i;
  const value=layer.values[closest]; if(value==null)return;
  const xx=g.px(layer.x[closest]), yy=g.py(value);
  $('#chart-crosshair').style.display='';
  const line=$('#crosshair-line'); for(const [name,val]of Object.entries({x1:xx,x2:xx,y1:g.pad.top,y2:g.height-g.pad.bottom}))line.setAttribute(name,val);
  $('#crosshair-point').setAttribute('cx',xx);$('#crosshair-point').setAttribute('cy',yy);
  const tooltip=$('#chart-tooltip'); tooltip.classList.remove('hidden');
  tooltip.innerHTML=`<strong>${number(layer.x[closest],2)} ${state.observed?.x_label?.includes('深度')?'':'天'}</strong>${g.layers.map(item=>{let i=0;for(let j=1;j<item.x.length;j++)if(Math.abs(item.x[j]-layer.x[closest])<Math.abs(item.x[i]-layer.x[closest]))i=j;return `${item.name}　${number(item.values[i],2)} ${escape(item.unit)}`;}).join('<br>')}`;
  tooltip.style.left=`${Math.max(5,Math.min(xx+12,g.width-190))}px`;tooltip.style.top=`${Math.max(5,Math.min(yy-65,g.height-95))}px`;
}

async function showLog() {
  if (state.fit) { $('#log-content').textContent = fitLog(state.fit); return; }
  if (!state.job?.run_id) return;
  try {
    const response=await api(`/api/jobs/${state.job.id}/log`);
    $('#log-content').textContent=response.text;
  }catch(error){toast(error.message);}
}

function updateConnection() {
  $('#assistant-mode').textContent = state.configured ? 'DeepSeek' : 'DeepSeek · 未连接';
  $('#composer-model').innerHTML = `${state.configured ? 'DeepSeek' : '连接 DeepSeek'}${icon('chevron')}`;
  $('#provider-status').textContent = state.configured ? '已配置' : '未连接';
  $('#connection-hint').textContent = state.configured ? 'DeepSeek · 对话已保存' : '连接模型后开始对话';
  $('#connect-model').textContent = state.configured ? '模型设置' : '连接模型';
}

async function sendChat() {
  const text = $('#chat-input').value.trim();
  if (!text || state.sending) return;
  state.sending = true; $('#chat-input').value = '';
  addMessage(text, 'user'); $('#send-button').disabled = true;
  $('#reply-pending').classList.toggle('hidden', !state.configured);
  try {
    await persistConversation();
    const response = await fetch('/api/chat', {method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({text, session_id:state.session, context:runPayload(), selected_file:state.selectedFile, job_id:state.fit ? null : state.job?.id, fit_id:state.fit?.id, file_ids:state.fileIds})});
    if (!response.ok) throw new Error('对话请求未完成。');
    const reader = response.body.getReader(), decoder = new TextDecoder(); let buffer = '';
    while (true) {
      const {done, value} = await reader.read(); if (done) break;
      buffer += decoder.decode(value, {stream:true}); let boundary;
      while ((boundary = buffer.indexOf('\n\n')) >= 0) {
        const chunk = buffer.slice(0, boundary); buffer = buffer.slice(boundary + 2);
        const line = chunk.split('\n').find(line => line.startsWith('data: ')); if (!line) continue;
        const event = JSON.parse(line.slice(6));
        if (event.kind === 'message') addMessage(event.text, 'assistant', event.label);
        if (event.kind === 'tool') addMessage(event.text, 'tool', '工具调用');
        if (event.kind === 'job') watchJob(event.job);
        if (event.kind === 'fit') watchFit(event.fit);
        if (event.kind === 'open_fit') openFitDialog();
        if (event.kind === 'parameters') { Object.assign(state.parameters, event.parameters); persistConversation(); }
        if (event.kind === 'error') addMessage(event.text, 'error', '请求未完成');
      }
    }
  } catch (error) { addMessage(error.message, 'error'); }
  finally { state.sending = false; $('#send-button').disabled = false; $('#reply-pending').classList.add('hidden'); await persistConversation(); }
}

async function newTask() {
  if (state.busy || state.sending) { toast('当前任务仍在处理，完成后可新建对话。'); return; }
  await persistConversation();
  state.session = crypto.randomUUID().replaceAll('-', ''); state.messages = []; state.fileIds = [];
  state.selectedFile = null; state.observed = null; state.simulated = null; state.job = null;
  state.fit = null; state.beforeFit = null; state.fitBoundary = null; state.pendingFit = null; renderFitPanel();
  state.model = 'spe1'; state.deck = ''; state.well = ''; state.range = 'all'; state.selectedSeries = 'oil';
  localStorage.setItem(ACTIVE_KEY, state.session);
  $('#task-title').textContent = '新对话'; $('#chat-input').value = ''; $('#download-results').disabled = true;
  $('#well-select').innerHTML = '<option value="">未选择井</option>';
  $$('#range-control button').forEach(button => button.classList.toggle('active', button.dataset.range === 'all'));
  renderMessages(); renderFiles(); renderHistory(); updateModel(); renderPreview(); updateMetrics(); renderChart(); updateRunUI(null);
  $('#chat-input').focus();
}

// 历史拟合以数据版本为单位更新，不能把新增片段单独重置成第 0 天。
async function offerIncrement(baseId, file) {
  state.pendingFit = {base:baseId, append:file.id};
  renderFiles();
  const needsMapping = !file.mapping.time || !file.mapping.oil_unit || !file.mapping.pressure_unit;
  addMessage(`已添加新增片段：${file.name}。请选择追加拟合，或取消后单独查看附件。`, 'tool', '增量数据');
  if (needsMapping) { await selectFile(file.id, {keepFit:true}); openMapping(); }
  else openFitDialog(baseId, file.id);
}

function fitPayload() {
  const base = $('#fit-base').value, append = $('#fit-append').value;
  return {base_file_id:base, append_file_id:append,
    parent_fit_id:append && state.fit?.status === 'completed' && state.fit.merged_file_id === base ? state.fit.id : '',
    well:$('#fit-well').value, k_min:Number($('#fit-min').value), k_max:Number($('#fit-max').value),
    max_evaluations:Number($('#fit-budget').value),
    ...Object.fromEntries(['permeability_multiplier','porosity','producer_bhp_psi','gas_rate_mscf_day']
      .filter(key => key in state.parameters).map(key => [key,state.parameters[key]]))};
}

function updateFitSelections() {
  const base = $('#fit-base').value, previousAppend = $('#fit-append').value;
  const info = state.files.find(file => file.id === base);
  const wells = info?.wells?.length ? info.wells : ['PROD'];
  $('#fit-well').innerHTML = wells.map(well => `<option value="${escape(well)}">${escape(well)}</option>`).join('');
  if (wells.includes(state.well)) $('#fit-well').value = state.well;
  $('#fit-append').innerHTML = '<option value="">不追加，先拟合历史</option>' + state.files
    .filter(file => state.fileIds.includes(file.id) && file.kind === 'production' && file.id !== base)
    .map(file => `<option value="${file.id}">${escape(file.name)}</option>`).join('');
  if ([...$('#fit-append').options].some(option => option.value === previousAppend)) $('#fit-append').value = previousAppend;
}

function openFitDialog(baseId = '', appendId = '') {
  if (state.busy) { toast('当前模拟或拟合仍在运行，请等待完成。'); return; }
  if (state.model !== 'spe1') { toast('首版历史拟合仅支持 SPE1。请先在模拟参数中切换示例储层。'); return; }
  const tables = state.files.filter(file => state.fileIds.includes(file.id) && file.kind === 'production');
  if (!tables.length) { toast('请先添加包含产油率和井底压力的生产表格。'); return; }
  $('#fit-base').innerHTML = tables.map(file => `<option value="${file.id}">${escape(file.name)}</option>`).join('');
  $('#fit-base').value = baseId || state.fit?.merged_file_id || state.selectedFile || tables[0].id;
  if (!$('#fit-base').value) $('#fit-base').value = tables[0].id;
  updateFitSelections();
  if (appendId) $('#fit-append').value = appendId;
  const k = state.fit?.best_parameters?.permeability_multiplier || state.parameters.permeability_multiplier;
  $('#fit-min').value = Math.max(.01, Math.min(.1,k/2));
  $('#fit-max').value = Math.min(100, Math.max(5,k*2));
  $('#fit-preview').textContent = appendId ? '将把新增片段追加到历史时间轴，旧记录会保留。' : '可先拟合历史数据，后续追加新片段时继承本轮最佳参数。';
  $('#fit-dialog').showModal();
}

function renderFitPanel() {
  const fit = state.fit;
  $('#fit-panel').classList.toggle('hidden', !fit);
  if (!fit) return;
  $('#fit-title').textContent = fit.dataset?.is_incremental ? '增量历史拟合' : '历史拟合';
  $('#fit-report').disabled = fit.status !== 'completed';
  const data = fit.dataset;
  const version = data ? `历史 ${data.old_rows} 条${data.new_rows ? ` + 新增 ${data.new_rows} 条` : ''} · 覆盖 ${number(data.duration_days)} 天` : '';
  $('#fit-description').textContent = version + (fit.parent_fit_id ? ' · 继承上一轮参数' : '') + '\n' + fit.message;
  if (fit.status === 'completed') {
    const groups = [['全部历史','all'],['旧时段','old'],['新增时段','new']];
    $('#fit-metrics').innerHTML = `<div class="fit-parameter">渗透率倍率 <strong>${number(fit.initial_parameters.permeability_multiplier,4)} → ${number(fit.best_parameters.permeability_multiplier,4)}</strong></div>` +
      groups.filter(([,key]) => fit.after_metrics[key].points).map(([label,key]) => `<div><span>${label} BHP RMSE / psi</span><strong>${errorNumber(fit.before_metrics[key].rmse_psi)} → ${errorNumber(fit.after_metrics[key].rmse_psi)}</strong></div>`).join('') +
      `<small>${fit.evaluation_count} 次 OPM 试算 · 全历史误差${fit.improved ? `降低 ${number(fit.improvement_percent,1)}%` : '未进一步降低'}${fit.sensitivity_warning ? ' · '+escape(fit.sensitivity_warning) : ''}<br>0 天压力不参与误差；每个候选从初始状态重算。</small>`;
  } else $('#fit-metrics').textContent = `${fit.trials?.length || 0} / ${fit.request.max_evaluations} 次 OPM 试算`;
}

function fitLog(fit) {
  return [fit.message, `参数：全场渗透率倍率；目标：独立井底压力 RMSE（psi）`,
    ...fit.trials.map(trial => `${trial.index}. k×${number(trial.permeability_multiplier,5)} | ${trial.status === 'completed' ? `RMSE ${number(trial.rmse_psi,4)} psi` : trial.error} | ${trial.run_id || ''}`),
    fit.scope || ''].join('\n');
}

async function finishFit(fit, announce = true) {
  const curves = await api(`/api/history-fit/${fit.id}/curves`);
  if (!state.files.some(file => file.id === fit.merged_file_id)) state.files.push(fit.merged_file);
  if (!state.fileIds.includes(fit.merged_file_id)) state.fileIds.push(fit.merged_file_id);
  await selectFile(fit.merged_file_id, {keepFit:true});
  state.fit = fit; state.observed = curves.observed; state.beforeFit = curves.before; state.simulated = curves.after;
  state.fitBoundary = curves.boundary_day; state.selectedSeries = 'pressure';
  Object.assign(state.parameters, Object.fromEntries(Object.keys(state.parameters).map(key => [key,fit.best_parameters[key] ?? state.parameters[key]])));
  state.job = {id:fit.id,status:'completed',stage:'complete',message:fit.message,result:fit.best_result,request:{mode:'spe1',file_id:fit.merged_file_id,well:fit.dataset.well}};
  $('#download-results').disabled = false;
  renderFiles(); renderFitPanel(); updateRunUI(state.job); updateMetrics(); renderChart();
  if (announce) addMessage(`历史拟合已完成。\n渗透率倍率 ${number(fit.initial_parameters.permeability_multiplier,4)} → ${number(fit.best_parameters.permeability_multiplier,4)}。\n全部历史 BHP RMSE ${errorNumber(fit.before_metrics.all.rmse_psi)} → ${errorNumber(fit.after_metrics.all.rmse_psi)} psi。\n${fit.dataset.new_rows ? `已新增 ${fit.dataset.new_rows} 条记录；旧历史全部保留。` : '后续可在本对话追加新数据。'}${fit.sensitivity_warning ? '\n'+fit.sensitivity_warning : ''}`, 'tool', '拟合结果');
  await persistConversation();
}

function watchFit(fit) {
  state.stream?.close(); state.fit = fit; state.job = null; state.beforeFit = null; state.simulated = null;
  state.fitBoundary = fit.dataset.is_incremental ? fit.dataset.cutoff_day : null;
  state.busy = true; document.body.classList.add('busy'); $('#run-button').disabled = true;
  $('#download-results').disabled = true;
  if (!state.files.some(file => file.id === fit.merged_file_id)) state.files.push(fit.merged_file);
  if (!state.fileIds.includes(fit.merged_file_id)) state.fileIds.push(fit.merged_file_id);
  renderFiles(); renderFitPanel(); updateRunUI(fit); updateMetrics(); renderChart(); persistConversation();
  const stream = new EventSource(`/api/history-fit/${fit.id}/events`); state.stream = stream;
  stream.onmessage = async event => {
    const update = JSON.parse(event.data); state.fit = update;
    renderFitPanel(); updateRunUI(update);
    if (!$('#view-logs').classList.contains('hidden')) $('#log-content').textContent = fitLog(update);
    if (['completed','failed','unknown'].includes(update.status)) {
      stream.close(); state.busy = false; document.body.classList.remove('busy'); $('#run-button').disabled = false;
      if (update.status === 'completed') {
        try { await finishFit(update); } catch (error) { toast(error.message); }
      } else { addMessage(update.message,'error','拟合未完成'); persistConversation(); }
    }
  };
  stream.onerror = () => { $('#fit-description').textContent = '任务连接暂时中断，正在恢复进度…'; };
}

async function loadFit(id) {
  const fit = await api(`/api/history-fit/${id}`); state.fit = fit;
  if (fit.status === 'completed') await finishFit(fit, false);
  else if (['queued','running'].includes(fit.status)) watchFit(fit);
  else renderFitPanel();
}

$('#fit-button').addEventListener('click', () => openFitDialog());
$('#append-button').addEventListener('click', () => {
  if (state.busy) { toast('请等待当前任务完成。'); return; }
  if (selectedInfo()?.kind !== 'production') { toast('请先选择需要追加的历史生产数据。'); return; }
  $('#file-input').click();
});
$('#fit-base').addEventListener('change', updateFitSelections);
$('#fit-dialog').addEventListener('close', () => { state.pendingFit = null; });
$('#fit-form').addEventListener('submit', async event => {
  event.preventDefault(); $('#fit-submit').disabled = true;
  try {
    const request = fitPayload();
    const preview = await post('/api/history-fit/preview', request);
    $('#fit-preview').textContent = `保留 ${preview.old_rows} 条历史，追加 ${preview.new_rows} 条，覆盖 ${number(preview.duration_days)} 天。`;
    const fit = await post('/api/history-fit', request);
    $('#fit-dialog').close(); state.pendingFit = null;
    addMessage(`开始${preview.is_incremental ? '增量' : ''}历史拟合：保留 ${preview.old_rows} 条历史，新增 ${preview.new_rows} 条。将执行最多 ${request.max_evaluations} 次真实 OPM 试算。`, 'tool', '历史拟合');
    watchFit(fit);
  } catch (error) { $('#fit-preview').textContent = error.message; toast(error.message); }
  finally { $('#fit-submit').disabled = false; }
});
$('#fit-report').addEventListener('click', () => {if (state.fit?.status === 'completed') window.location.assign(`/api/history-fit/${state.fit.id}/artifact/report.json`);});

// 交互入口集中注册，后续加功能时容易找到对应位置。
$('#file-input').addEventListener('change',event=>{importFiles([...event.target.files].map(file=>({file,path:file.webkitRelativePath||file.name})));event.target.value='';});
$('#attach-button').addEventListener('click', () => $('#file-input').click());
$('#file-library').addEventListener('click', openFileLibrary);
let dragDepth=0;
document.addEventListener('dragenter',event=>{if(event.dataTransfer?.types.includes('Files')){event.preventDefault();dragDepth++;$('#global-drop-overlay').classList.remove('hidden');}});
document.addEventListener('dragover',event=>{if(event.dataTransfer?.types.includes('Files'))event.preventDefault();});
document.addEventListener('dragleave',()=>{dragDepth--;if(dragDepth<=0)$('#global-drop-overlay').classList.add('hidden');});
document.addEventListener('drop',async event=>{event.preventDefault();dragDepth=0;$('#global-drop-overlay').classList.add('hidden');if(event.dataTransfer?.files.length||event.dataTransfer?.items.length)try{await importFiles(await filesFromDrop(event.dataTransfer));}catch(error){toast(error.message);}});
$('#load-example').addEventListener('click',async()=>{$('#files-dialog').close();try{const response=await fetch('/api/example');const file=new File([await response.blob()],'SPE1-示例井.csv',{type:'text/csv'});await importFiles([{file,path:file.name}]);toast('已载入示例数据：公开 SPE1 模型生成，非真实井记录。');}catch(error){toast(error.message);}});
$('#download-template').addEventListener('click',()=>window.location.assign('/api/example'));
for(const selector of ['#parameters-button'])$(selector).addEventListener('click',openParameters);
for(const selector of ['#settings-button','#composer-model','#connect-model'])$(selector).addEventListener('click',()=>$('#settings-dialog').showModal());
$$('.close-dialog').forEach(button=>button.addEventListener('click',()=>button.closest('dialog').close()));
$$('dialog').forEach(dialog=>dialog.addEventListener('click',event=>{if(event.target===dialog){const box=dialog.getBoundingClientRect();if(event.clientX<box.left||event.clientX>box.right||event.clientY<box.top||event.clientY>box.bottom)dialog.close();}}));
$('#model-select').addEventListener('change',()=>{$('#deck-select-label').classList.toggle('hidden',$('#model-select').value!=='uploaded');$('#spe1-parameters').classList.toggle('hidden',$('#model-select').value!=='spe1');});
$('#parameters-form').addEventListener('submit',event=>{event.preventDefault();state.model=$('#model-select').value;state.deck=$('#deck-select').value;Object.assign(state.parameters,{days:Number($('#param-days').value),permeability_multiplier:Number($('#param-perm').value),porosity:Number($('#param-poro').value),producer_bhp_psi:Number($('#param-bhp').value)});updateModel();persistConversation();$('#parameters-dialog').close();toast('模拟参数已保存');});
$('#mapping-button').addEventListener('click',openMapping);
$('#map-sheet').addEventListener('change', async () => {
  try {
    const sheet = await api(`/api/files/${state.selectedFile}/sheet?name=${encodeURIComponent($('#map-sheet').value)}`);
    paintMapping(sheet.columns, sheet.mapping);
  } catch (error) { toast(error.message); }
});
$('#mapping-form').addEventListener('submit', async event => {
  event.preventDefault();
  const mapping = {sheet:$('#map-sheet').value, time:$('#map-time').value, time_unit:$('#map-time-unit').value,
    well:$('#map-well').value, oil:$('#map-oil').value, oil_unit:$('#map-oil-unit').value,
    pressure:$('#map-pressure').value, pressure_unit:$('#map-pressure-unit').value, water_cut:$('#map-water-cut').value};
  try {
    const info = await post(`/api/files/${state.selectedFile}/mapping`, mapping);
    state.files = state.files.map(file => file.id === info.id ? info : file);
    $('#mapping-dialog').close();
    await selectFile(info.id, {keepFit:!!state.pendingFit});
    toast('字段和单位已确认');
    if (state.pendingFit) openFitDialog(state.pendingFit.base, state.pendingFit.append);
    else if ($('#auto-run').checked) await startSimulation();
  } catch (error) { toast(error.message); }
});
$('#settings-form').addEventListener('submit', async event => {
  event.preventDefault();
  try {
    const enteredKey = $('#api-key').value.trim();
    if (state.configured && !enteredKey && !state.historyAPI) {
      $('#settings-dialog').close(); toast('已保留当前模型连接。更换连接时请重新填写密钥。'); return;
    }
    const payload = {model:$('#model-name-input').value};
    if (enteredKey || !state.configured) payload.api_key = enteredKey;
    const settings = await post('/api/settings', payload);
    state.configured = settings.configured; updateConnection(); $('#settings-dialog').close();
    toast(state.configured ? '已更新模型连接。' : '模型尚未连接。');
  } catch (error) { toast(error.message); }
});
$('#run-button').addEventListener('click',startSimulation);$('#send-button').addEventListener('click',sendChat);
$('#chat-input').addEventListener('keydown',event=>{if(event.key==='Enter'&&!event.shiftKey&&!event.isComposing){event.preventDefault();sendChat();}});
$('#new-task').addEventListener('click', newTask);
document.addEventListener('keydown', event => {
  if (event.ctrlKey && event.key.toLowerCase() === 'n') { event.preventDefault(); newTask(); }
});
$$('.visual-tab').forEach(button=>button.addEventListener('click',()=>{$$('.visual-tab').forEach(item=>item.classList.toggle('active',item===button));for(const name of ['charts','data','logs'])$(`#view-${name}`).classList.toggle('hidden',name!==button.dataset.tab);if(button.dataset.tab==='charts')renderChart();if(button.dataset.tab==='logs')showLog();}));
$('#series-tabs').addEventListener('click',event=>{const button=event.target.closest('[data-series]');if(button){state.selectedSeries=button.dataset.series;renderChart();}});
$('#range-control').addEventListener('click',event=>{const button=event.target.closest('[data-range]');if(button){state.range=button.dataset.range;$$('#range-control button').forEach(item=>item.classList.toggle('active',item===button));renderChart();}});
$('#well-select').addEventListener('change', async () => {
  state.well = $('#well-select').value;
  try {
    if (state.job?.status === 'completed' && state.job.request.mode === 'uploaded') {
      state.simulated = await api(`/api/jobs/${state.job.id}/curves?well=${encodeURIComponent(state.well)}`);
    } else if (state.selectedFile) {
      state.observed = await api(`/api/files/${state.selectedFile}/curves?well=${encodeURIComponent(state.well)}`);
      // SPE1 将当前选择的源井映射到 PROD；换井后需重新求解再对比。
      state.simulated = null; state.job = null; $('#download-results').disabled = true; updateRunUI(null);
    }
    updateMetrics(); renderChart();
  } catch (error) { toast(error.message); }
});
$('#main-chart').addEventListener('pointermove',showTooltip);$('#main-chart').addEventListener('pointerleave',()=>{$('#chart-tooltip').classList.add('hidden');if($('#chart-crosshair'))$('#chart-crosshair').style.display='none';});
$('#download-results').addEventListener('click',()=>{if(state.fit?.status==='completed')window.location.assign(`/api/history-fit/${state.fit.id}/artifact/summary.csv`);else if(state.job?.status==='completed')window.location.assign(`/api/jobs/${state.job.id}/artifact/summary.csv`);});
$('#refresh-log').addEventListener('click',showLog);
$('#expand-visualization').addEventListener('click',()=>{document.body.classList.toggle('focus-visualization');requestAnimationFrame(renderChart);});
$('.history-toggle').addEventListener('click', () => {document.body.classList.toggle(innerWidth < 930 ? 'history-open' : 'sidebar-collapsed');requestAnimationFrame(renderChart);});
new ResizeObserver(()=>requestAnimationFrame(renderChart)).observe($('#chart-wrap'));

async function boot() {
  renderChart();
  try {
    const workspace = await api('/api/workspace');
    state.files = workspace.files; state.jobs = workspace.jobs; state.configured = workspace.connection.configured;
    $('#model-name-input').value = workspace.connection.model;
    updateConnection(); renderFiles(); updateModel();
    state.conversations = Object.values(localConversations).sort((a,b) => b.updated-a.updated);
    // 旧服务也能直接使用新版页面；保留已连接的模型，不为界面更新清空密钥。
    const health = await api('/api/health');
    state.historyAPI = health.features?.includes('conversations') || false;
    if (state.historyAPI) {
      const remote = (await api('/api/conversations')).conversations;
      for (const chat of Object.values(localConversations)) {
        if (!remote.some(item => item.id === chat.id && item.updated >= chat.updated)) {
          await api(`/api/conversations/${chat.id}`, {method:'PUT', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payloadOf(chat))});
        }
      }
      await refreshHistory();
    } else renderHistory();
    const active = localStorage.getItem(ACTIVE_KEY);
    if (active && state.conversations.some(chat => chat.id === active)) await loadConversation(active);
    else if (!active && state.conversations.length) await loadConversation(state.conversations[0].id);
    const environment = await api('/api/environment');
    $('#engine-state').classList.toggle('connected', environment.available);
    $('#engine-state').innerHTML = `<span class="state-dot"></span>${environment.available ? 'OPM 已连接' : 'OPM 待连接'}`;
    $('#engine-state').title = environment.version || environment.message || '';
  } catch (error) { toast(`本地服务连接未完成：${error.message}`); }
}
boot();
