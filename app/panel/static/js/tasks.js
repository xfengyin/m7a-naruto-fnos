function applyTheme(theme) {
  document.body.dataset.theme = theme === 'dark' ? 'dark' : 'light';
  try { localStorage.setItem('nd_shell_theme', document.body.dataset.theme); } catch (e) {}
}
$('theme-btn').onclick = () => applyTheme(document.body.dataset.theme === 'dark' ? 'light' : 'dark');
$('menu-btn').onclick = () => $('sidebar').classList.toggle('open');
document.querySelectorAll('.nav[data-page]').forEach((el) => el.addEventListener('click', () => switchPage(el.dataset.page)));
document.querySelectorAll('[data-goto]').forEach((el) => el.addEventListener('click', () => switchPage(el.dataset.goto)));

async function refreshStatus() {
  try {
    const r = await api('/api/status', {cache:'no-store'});
    if (!r.ok) return;
    const s = await r.json(); STATUS = s;
    renderShellStatus();
    renderOverview();
    renderTasks();
    renderCapture();
    syncNavHint();
    if (PAGE === 'account') loadAccount();
  } catch (e) {}
}
async function loadTasks() {
  try {
    const r = await api('/api/tasks', {cache:'no-store'});
    if (r.ok) { const d = await r.json(); if (Array.isArray(d)) TASKS = d; }
  } catch (e) {}
  renderTasks();
}
function renderShellStatus() {
  const s = STATUS || {};
  if ($('side-version')) $('side-version').textContent = '版本 ' + (s.panel_version || '—');
  const eng = $('top-engine');
  if (eng) { eng.textContent = s.installed ? '引擎就绪' : '引擎未安装'; eng.className = 'pill hide-sm ' + (s.installed ? 'ok' : 'warn'); }
  const acct = $('top-account');
  if (acct) {
    const start = accountStart();
    const logged = startSessionLogged();
    acct.textContent = logged ? (start.reused ? 'START 会话复用' : 'START 已登录') : ('START ' + startText(start.status));
    acct.className = 'pill hide-sm ' + (logged ? 'ok' : (start.status === 'blocked' ? 'err' : 'warn'));
  }
  const t = s.task || {};
  const topTask = $('top-task');
  if (topTask) {
    topTask.textContent = s.collecting ? '采集中' : (t.status === 'running' ? '运行中' : statusText(t.status));
    topTask.className = 'pill ' + (s.collecting ? 'warn' : (t.status === 'running' ? 'ok' : (t.status === 'failed' || t.status === 'blocked' ? 'err' : '')));
  }
  if ($('ov-collect-note')) {
    $('ov-collect-note').hidden = !s.collecting;
    if (s.collecting) $('ov-collect-note').textContent = '锚点采集进行中：保持当前会话与运行画面，不要开始新一轮运行。';
  }
  if ($('ov-engine')) $('ov-engine').textContent = s.installed ? '已就绪' : ((s.install && s.install.status === 'running') ? '安装中' : '未安装');
  if ($('ov-engine-note')) $('ov-engine-note').textContent = s.installed ? ((s.source_version || s.arch || '原生环境') + ' · 暂无可用构建工具') : ((s.install && s.install.error) || '可在此安装引擎、运行时与浏览器');
  if ($('install-btn')) $('install-btn').hidden = !!s.installed || (s.install && s.install.status === 'running');
  const inst = s.install || {};
  if ($('install-card')) $('install-card').hidden = !!s.installed || (!inst.status && !inst.current);
  if ($('install-state')) $('install-state').textContent = inst.status === 'running' ? ('正在：' + (inst.current || '处理中')) : (inst.error || (inst.status === 'done' ? '已完成' : ''));
  if (inst.status === 'running' && !installTimer) installTimer = setInterval(refreshInstallLog, 1500);
  if (inst.status !== 'running' && installTimer) { clearInterval(installTimer); installTimer = null; }
}
function renderCapture() {
  const s = STATUS || {};
  if ($('cap-state')) $('cap-state').textContent = s.collecting ? '进行中（已锁定采集互斥）' : '未采集';
  if ($('cap-refresh')) $('cap-refresh').textContent = s.collecting ? '每 2 秒刷新运行画面（采集期间持续）' : '任务运行时每 2 秒刷新；采集期间不掉线';
  if ($('cap-msg')) $('cap-msg').textContent = s.collecting ? '采集进行中：请只在运行画面上进行人工导航，不要停止任务或另开运行。' : '人工导航需要后端 manual_nav 配置开启；未开启时点击会返回明确失败原因。';
}
async function refreshInstallLog() {
  try { const r = await api('/api/install/log?n=80', {cache:'no-store'}); if (!r.ok) return; const t = await r.text(); const el = $('install-log'); if (el) { el.textContent = t || '等待开始…'; el.scrollTop = el.scrollHeight; } } catch (e) {}
}
if ($('install-btn')) $('install-btn').onclick = async () => {
  $('install-btn').disabled = true;
  try { const r = await postJSON('/api/install/start', {}); if (!r.ok) toast(await readError(r), true); else { toast('开始安装引擎'); refreshStatus(); } }
  finally { $('install-btn').disabled = false; }
};

function taskState(id) {
  const tasks = (RUN && (RUN.tasks || [])) || [];
  const hit = tasks.find((x) => x && (x.task === id || x.id === id));
  if (hit) return hit;
  const state = (RUN && (RUN.state || RUN.status || RUN.round)) || '';
  return state ? {task:id, status:state} : null;
}
function renderTaskRows(container, showRun) {
  if (!container) return;
  container.innerHTML = '';
  TASK_ORDER.forEach((id, idx) => {
    const meta = TASK_META[id];
    const st = taskState(id);
    const row = document.createElement('div'); row.className = 'task-row';
    row.innerHTML = '<span class="task-check lock" title="固定顺序启用">' + (idx + 1) + '</span>'
      + '<div class="task-main"><b>' + esc(meta[0]) + '</b><span>' + esc(meta[1]) + ' · 固定启用</span></div>'
      + '<div class="task-actions"><span class="badge ' + badgeClass(st && st.status) + '">' + esc(statusText(st && st.status)) + '</span></div>';
    if (showRun) {
      const btn = document.createElement('button'); btn.className = 'btn ghost mini'; btn.textContent = '立即运行';
      btn.disabled = !STATUS || !STATUS.installed || !!(STATUS && STATUS.task && STATUS.task.status === 'running') || !!(STATUS && STATUS.collecting);
      btn.onclick = () => runTask(id);
      row.querySelector('.task-actions').prepend(btn);
    }
    container.appendChild(row);
  });
}
function renderTasks() {
  renderTaskRows($('task-list'), true);
  renderTaskRows($('ov-tasks'), false);
  const busy = !STATUS || !STATUS.installed || !!(STATUS && STATUS.task && STATUS.task.status === 'running') || !!(STATUS && STATUS.collecting);
  if ($('tasks-run-all')) $('tasks-run-all').disabled = busy;
  if ($('run-full')) $('run-full').disabled = busy;
  document.querySelectorAll('[data-diag-id]').forEach((b) => { b.disabled = busy; });
  renderDiagnosticState();
  if ($('ov-primary')) { $('ov-primary').disabled = busy; $('ov-primary').textContent = !STATUS || !STATUS.installed ? '安装引擎' : (busy ? (STATUS && STATUS.collecting ? '采集中…' : '运行中…') : '开始完整运行'); }
}
/* 诊断任务 id 一律取自 GET /api/tasks/diagnostics，不在前端硬编码，避免与后端契约漂移。 */
let DIAGNOSTICS = null;
const DIAG_HINT = {
  game_probe: '进入游戏登录页后只截一帧存到私有目录（目录 0700、文件 0600），不点击、不写证据、不自动重试；命中安全验证关键词或二维码页则停手且不保存该帧。',
  game_manual: '平台、协议勾选、扫码全部由你本人在实时画面上完成，程序零点击，只判主界面是否连续稳定；达标只写登录确认，不会自动开始任务。'
};
function diagIds() { return (DIAGNOSTICS || []).map((d) => String(d && d.id || '')).filter(Boolean); }
function currentDiagnostic() {
  const t = (STATUS && STATUS.task) || {};
  if (t.status !== 'running') return null;
  return diagIds().indexOf(String(t.name || '')) >= 0 ? t.name : null;
}
