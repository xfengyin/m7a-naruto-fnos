function updateLogView(el, text, mode) {
  if (!el) return;
  let lines = String(text || '').split('\n');
  if (mode === 'error') lines = lines.filter((line) => /ERROR|FAIL|失败|错误|blocked|timeout|unverified/i.test(line));
  else if (mode === 'important') lines = lines.filter((line) => /完成|ERROR|FAIL|失败|错误|blocked|timeout|unverified|登录|二维码|运行|安装/i.test(line));
  const atBottom = el.scrollTop + el.clientHeight >= el.scrollHeight - 36;
  const first = el.dataset.init !== '1';
  el.textContent = lines.join('\n') || (mode === 'all' ? '等待输出…' : '没有符合条件的日志');
  if (first || atBottom) el.scrollTop = el.scrollHeight;
  el.dataset.init = '1';
}
async function runTask(id) {
  const name = taskName(id);
  if (!confirm('运行「' + name + '」？')) return;
  try {
    const r = await postJSON('/api/task/start', {task:id});
    if (!r.ok) { toast((await readError(r)) + '（' + name + '）', true); return; }
    toast('已启动：' + name);
    runStartedAt = Date.now();
    switchPage('running');
  } catch (e) { toast('启动失败：' + (e.message || e), true); }
}
async function runDiagnostic(id) {
  const name = taskName(id);
  if (!confirm(DIAG_CONFIRM[id] || ('运行「' + name + '」？'))) return;
  const showMsg = (msg) => { const el = $('diag-msg-' + id); if (el) el.textContent = msg; };
  try {
    const r = await postJSON('/api/task/start', {task:id});
    if (!r.ok) {
      const msg = (await readError(r)) + '（' + name + '）';
      toast(msg, true); showMsg(msg); return;
    }
    const d = await r.json().catch(() => ({}));
    toast('已启动：' + (d.name || name));
    runStartedAt = Date.now();
    switchPage('running');
  } catch (e) {
    const msg = '启动失败：' + (e.message || e);
    toast(msg, true); showMsg(msg);
  }
}

if ($('run-next-manual')) $('run-next-manual').onclick = () => runDiagnostic(($('run-next-manual').dataset || {}).task || 'game_manual');
if ($('run-full')) $('run-full').onclick = () => runTask('main');
if ($('tasks-run-all')) $('tasks-run-all').onclick = () => runTask('main');
if ($('ov-primary')) $('ov-primary').onclick = () => { if (STATUS && STATUS.installed) runTask('main'); else if ($('install-btn')) $('install-btn').click(); };
if ($('ov-view-run')) $('ov-view-run').onclick = () => switchPage('running');
if ($('guide-open-account')) $('guide-open-account').onclick = () => {
  switchPage('account');
  setTimeout(() => { const card = $('account-platform-card'); if (card) card.scrollIntoView({behavior:'smooth', block:'center'}); }, 60);
};
if ($('cap-open-run')) $('cap-open-run').onclick = () => switchPage('running');
if ($('cap-open-tasks')) $('cap-open-tasks').onclick = () => switchPage('tasks');
if ($('run-stop')) $('run-stop').onclick = async () => { if (!confirm('停止当前任务？')) return; const r = await postJSON('/api/task/stop', {}); toast(r.ok ? '已发送停止' : await readError(r), !r.ok); loadRunning(); };
if ($('log-filter')) $('log-filter').onchange = async () => { logMode = $('log-filter').value; const r = await api('/api/logs?n=300', {cache:'no-store'}); if (r.ok) updateLogView($('run-log'), await r.text(), logMode); };
if ($('log-refresh')) $('log-refresh').onclick = async () => { const r = await api('/api/logs?n=300', {cache:'no-store'}); if (r.ok) { updateLogView($('run-log'), await r.text(), logMode); if ($('log-file')) $('log-file').textContent = r.headers.get('X-Log-File') || '—'; } };

async function loadLogPage() {
  try { const r = await api('/api/logs?n=500', {cache:'no-store'}); if (!r.ok) return; const text = await r.text(); updateLogView($('log-page-text'), text, pageLogMode); if ($('log-page-file')) $('log-page-file').textContent = r.headers.get('X-Log-File') || '—'; window.__pageLogRaw = text; } catch (e) {}
}
if ($('log-page-filter')) $('log-page-filter').onchange = () => { pageLogMode = $('log-page-filter').value; updateLogView($('log-page-text'), window.__pageLogRaw || '', pageLogMode); };
if ($('log-page-refresh')) $('log-page-refresh').onclick = loadLogPage;
if ($('log-copy')) $('log-copy').onclick = async () => { try { await navigator.clipboard.writeText(window.__pageLogRaw || $('log-page-text').textContent); toast('日志已复制'); } catch (e) { toast('复制失败，请手动选择文本', true); } };

async function loadSchedule() {
  try { const r = await api('/api/schedule', {cache:'no-store'}); if (!r.ok) return; SCHEDULE = await r.json(); renderSchedule(); renderNextSchedule(); renderOverview(); } catch (e) {}
}
function renderSchedule() {
  const box = $('schedule'); if (!box) return; box.innerHTML = '';
  if (!SCHEDULE.length) { box.innerHTML = '<div class="msg">还没有计划，点击「加一条」添加。</div>'; return; }
  SCHEDULE.forEach((job, idx) => {
    const row = document.createElement('div'); row.className = 'sched-row';
    const [hh, mm] = String(job.time || '04:00').split(':');
    const hour = document.createElement('select'); for (let i=0;i<24;i++) { const v=String(i).padStart(2,'0'); const o=document.createElement('option'); o.value=v; o.textContent=v+' 时'; hour.appendChild(o); } hour.value = hh || '04';
    const minute = document.createElement('select'); for (let i=0;i<60;i++) { const v=String(i).padStart(2,'0'); const o=document.createElement('option'); o.value=v; o.textContent=v+' 分'; minute.appendChild(o); } minute.value = mm || '00';
    hour.className = minute.className = 'wide';
    hour.onchange = minute.onchange = () => { job.time = hour.value + ':' + minute.value; renderNextSchedule(); };
    const task = document.createElement('select'); TASKS.forEach(([id,name]) => { const o=document.createElement('option'); o.value=id; o.textContent=name; task.appendChild(o); }); task.value = job.task || 'main'; task.onchange = () => { job.task = task.value; renderNextSchedule(); };
    const en = document.createElement('label'); en.className = 'switch'; const cb = document.createElement('input'); cb.type='checkbox'; cb.checked = job.enabled !== false; cb.onchange = () => { job.enabled = cb.checked; renderNextSchedule(); }; en.appendChild(cb); en.appendChild(document.createTextNode('启用'));
    const del = document.createElement('button'); del.className = 'btn ghost mini'; del.textContent = '删除'; del.onclick = () => { SCHEDULE.splice(idx,1); renderSchedule(); renderNextSchedule(); };
    row.append(hour, minute, task, en, del); box.appendChild(row);
  });
}
if ($('add-sched')) $('add-sched').onclick = () => { SCHEDULE.push({time:'04:00', task:'main', enabled:true}); renderSchedule(); };
if ($('save-sched')) $('save-sched').onclick = async () => { const r = await postJSON('/api/schedule', SCHEDULE); if (r.ok) { $('sched-msg').textContent = '已保存'; loadSchedule(); } else $('sched-msg').textContent = '保存失败：' + await readError(r); };

async function loadSettings() {
  try {
    const r = await api('/api/settings', {cache:'no-store'}); if (r.ok) { const d = await r.json(); if ($('mirror-select')) $('mirror-select').value = d.mirror || 'cn'; if ($('channel-select')) $('channel-select').value = d.channel || 'stable'; }
    if ($('ver-current')) $('ver-current').textContent = (STATUS && STATUS.panel_version) || '—';
    if ($('source-label')) $('source-label').textContent = (STATUS && STATUS.source_label) ? ('当前已安装：' + STATUS.source_label) : '当前已安装版本以运行环境为准。';
  } catch (e) {}
}
if ($('save-mirror')) $('save-mirror').onclick = async () => { const r = await postJSON('/api/settings', {mirror:$('mirror-select').value, channel:$('channel-select').value}); $('mirror-msg').textContent = r.ok ? '已保存' : ('保存失败：' + await readError(r)); };
if ($('save-pass')) $('save-pass').onclick = async () => { const r = await postJSON('/api/settings/password', {old:$('old-pass').value, new:$('new-pass').value}); if (r.ok) { $('pass-msg').textContent = '已保存'; $('old-pass').value = ''; $('new-pass').value = ''; } else $('pass-msg').textContent = '保存失败：' + await readError(r); };
if ($('update-engine')) $('update-engine').onclick = async () => { if (!confirm('同步火影引擎与依赖？配置和登录态会保留。')) return; const r = await postJSON('/api/update', {}); toast(r.ok ? '已开始更新引擎' : await readError(r), !r.ok); if (r.ok) refreshStatus(); };
if ($('check-client-update')) $('check-client-update').onclick = async () => {
  $('update-result').textContent = '检查中…'; $('download-update').hidden = true; $('update-msg').textContent = '';
  try { const r = await api('/api/client_update/check', {cache:'no-store'}); const d = await r.json(); if (!d.ok) { $('update-result').textContent = d.error || '检查失败'; return; } $('update-result').textContent = d.up_to_date ? ('已是最新（' + d.latest + '）') : ('发现新版本 ' + d.latest + '（当前 ' + d.current + '）'); if (!d.up_to_date) { $('download-update').hidden = false; $('download-update').dataset.url = d.url || ''; $('update-msg').textContent = '下载后请在飞牛应用中心手动安装 FPK。'; } } catch (e) { $('update-result').textContent = '检查失败：' + (e.message || e); }
};
if ($('download-update')) $('download-update').onclick = async () => { $('download-update').disabled = true; $('update-msg').textContent = '正在下载 FPK…'; try { const r = await postJSON('/api/client_update/download', {}); if (r.ok) { const d = await r.json(); $('update-msg').textContent = '已下载：' + (d.path || '更新目录'); } else $('update-msg').textContent = '下载失败：' + await readError(r); } finally { $('download-update').disabled = false; } };

(async function init() {
  applyTheme(localStorage.getItem('nd_shell_theme') || 'light');
  try {
    const r = await api('/api/status', {cache:'no-store'}); if (r.ok) { STATUS = await r.json(); }
    const ar = await api('/api/account', {cache:'no-store'}); if (ar.ok) ACCOUNT = await ar.json();
    const tr = await api('/api/tasks', {cache:'no-store'}); if (tr.ok) { const d = await tr.json(); if (Array.isArray(d)) TASKS = d; }
    const sr = await api('/api/schedule', {cache:'no-store'}); if (sr.ok) SCHEDULE = await sr.json();
    const rr = await api('/api/run', {cache:'no-store'}); if (rr.ok) { const d = await rr.json(); RUN = d.run || null; }
  } catch (e) {}
  renderShellStatus(); renderOverview(); renderTasks(); renderRunDetails(RUN); renderNextSchedule();
  loadDiagnostics();
  const hash = (location.hash || '').replace('#',''); switchPage(PAGE_TITLES[hash] ? hash : 'overview');
  statusTimer = setInterval(refreshStatus, 5000);
  if (!STATUS || !STATUS.installed) refreshInstallLog();
})();
