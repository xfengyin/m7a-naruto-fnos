async function loadDiagnostics() {
  try {
    const r = await api('/api/tasks/diagnostics', {cache:'no-store'});
    if (!r.ok) throw new Error('HTTP ' + r.status);
    const list = await r.json();
    DIAGNOSTICS = Array.isArray(list) ? list.filter((d) => d && d.id) : [];
  } catch (e) {
    DIAGNOSTICS = null;
  }
  renderDiagnosticList();
}
function renderDiagnosticList() {
  const box = $('diag-list'); if (!box) return;
  if (!Array.isArray(DIAGNOSTICS)) {
    box.innerHTML = '<div class="msg">诊断接口不可用（GET /api/tasks/diagnostics 失败），请确认后端版本后再使用。</div>';
    return;
  }
  if (!DIAGNOSTICS.length) {
    box.innerHTML = '<div class="msg">后端未提供诊断任务。</div>';
    return;
  }
  box.innerHTML = '';
  DIAGNOSTICS.forEach((d) => {
    const id = String(d.id);
    const card = document.createElement('div');
    card.className = 'card';
    card.style.cssText = 'box-shadow:none;background:var(--surface-2);margin:0';
    const head = document.createElement('div'); head.className = 'row between'; head.style.marginBottom = '8px';
    const title = document.createElement('b'); title.style.fontSize = '13px'; title.textContent = String(d.name || id);
    const btn = document.createElement('button'); btn.className = 'btn ghost mini'; btn.textContent = '运行一次';
    btn.dataset.diagId = id;
    btn.onclick = () => runDiagnostic(id);
    head.append(title, btn); card.appendChild(head);
    const hint = document.createElement('div'); hint.className = 'msg'; hint.id = 'diag-msg-' + id;
    hint.textContent = String(d.desc || '') || DIAG_HINT[id] || '';
    card.appendChild(hint);
    box.appendChild(card);
  });
}
function renderDiagnosticState() {
  const badge = $('diag-badge');
  const running = currentDiagnostic();
  const t = (STATUS && STATUS.task) || {};
  if (badge) {
    if (running) { badge.textContent = '运行中：' + taskName(running); badge.className = 'badge warn'; }
    else if (t.status === 'failed' || t.status === 'blocked') { badge.textContent = '上次结束：' + statusText(t.status); badge.className = 'badge ' + badgeClass(t.status); }
    else if (t.status === 'success' || t.status === 'finished' || t.status === 'stopped') { badge.textContent = '上次结束：' + statusText(t.status); badge.className = 'badge ' + badgeClass(t.status); }
    else { badge.textContent = '未运行'; badge.className = 'badge'; }
  }
  const parts = [];
  if (t.name) parts.push('任务 ' + taskName(t.name) + ' · ' + statusText(t.status));
  if (t.phase) parts.push('phase=' + t.phase);
  if (t.reason) parts.push('reason=' + t.reason);
  if (t.login_mode) parts.push('login_mode=' + t.login_mode);
  else if (RUN && RUN.login_mode) parts.push('login_mode=' + RUN.login_mode);
  if (RUN && RUN.probe_path) parts.push('probe_path=' + RUN.probe_path);
  if (t.finished_at) parts.push('结束 ' + t.finished_at);
  parts.push('原始枚举不做美化，阻断原因以后端原文为准。');
  if ($('diag-state')) $('diag-state').textContent = parts.join(' · ');
}
function renderOverview() {
  const s = STATUS || {};
  const t = s.task || {};
  const start = accountStart();
  const logged = startSessionLogged();
  const busy = !!(t.status === 'running' || s.collecting);
  if ($('ov-title')) {
    if (!s.installed) $('ov-title').textContent = '环境还没准备好';
    else if (s.collecting) $('ov-title').textContent = '锚点采集进行中';
    else if (busy) $('ov-title').textContent = '正在运行日常任务';
    else if (!logged) $('ov-title').textContent = '登录 START 后开始';
    else $('ov-title').textContent = '环境就绪，开始今天的日常';
  }
  if ($('ov-sub')) $('ov-sub').textContent = !s.installed ? '先安装引擎、运行时与浏览器；安装完成后可按固定顺序运行三任务。' : (logged ? '固定顺序：邮箱 → 活跃宝箱 → 月签到 / 一乐拉面。' : '点击开始运行后，面板会在运行页展示 START 登录二维码，扫码由你人工完成。');
  if ($('ov-account')) $('ov-account').textContent = start.status_text || ((start.reused && logged) ? '已登录（会话复用）' : startText(start.status));
  if ($('ov-account-note')) $('ov-account-note').textContent = start.reason ? reasonText(start.reason) : (logged ? 'START 会话已核验有效' : (start.status === 'unknown' ? '等待后端核验实际会话' : '首次运行或预登录时展示 START 二维码'));
  if ($('ov-run')) $('ov-run').textContent = s.collecting ? '采集中' : statusText(t.status);
  if ($('ov-run-note')) $('ov-run-note').textContent = t.status === 'running' ? ('当前任务：' + (taskName(t.name) || t.name || '运行中')) : (t.finished_at || (t.error || '—'));
  const lr = RUN || {};
  const ovLast = $('ov-last-run');
  if (ovLast) {
    const tasks = Array.isArray(lr.tasks) ? lr.tasks : [];
    if (!lr.id && !tasks.length) ovLast.textContent = '还没有运行记录';
    else {
      const lines = [];
      lines.push('记录 ' + (lr.id || '当前') + ' · ' + statusText(lr.state || lr.status || lr.round));
      tasks.forEach((x) => { const r = x.reason || x.status; lines.push(taskName(x.task || x.id) + '：' + (r ? reasonText(r) : statusText(x.status))); });
      ovLast.textContent = lines.join('\n');
      ovLast.style.whiteSpace = 'pre-wrap';
    }
  }
  renderNextSchedule();
  const note = $('ov-collect-note'); if (note) note.hidden = !s.collecting;
}
function renderNextSchedule() {
  const el = $('ov-next'); if (!el) return;
  const jobs = (SCHEDULE || []).filter((j) => j.enabled !== false).slice().sort((a, b) => String(a.time).localeCompare(String(b.time)));
  if (!jobs.length) { el.textContent = '还没有启用的计划'; return; }
  const now = new Date(); const [hh, mm] = String(jobs[0].time || '04:00').split(':').map(Number);
  const target = new Date(now.getFullYear(), now.getMonth(), now.getDate(), hh || 0, mm || 0);
  if (target <= now) target.setDate(target.getDate() + 1);
  el.textContent = (target.getDate() === now.getDate() ? '今天 ' : '明天 ') + jobs[0].time + ' · ' + taskName(jobs[0].task || 'main');
}
async function loadRun() {
  try {
    const r = await api('/api/run', {cache:'no-store'}); if (!r.ok) return;
    const d = await r.json(); RUN = d.run || null;
    const ar = await api('/api/account', {cache:'no-store'});
    if (ar.ok) ACCOUNT = await ar.json();
    renderOverview(); renderTasks(); renderRunDetails(RUN, STATUS);
  }
  catch (e) {}
}
function selectedAccountPlatform() {
  const el = document.querySelector('input[name="acct-platform"]:checked');
  return el ? el.value : null;
}
function effectiveGameAuth() {
  const game = accountGame();
  const auth = game.authorization || {};
  const preferred = game.last_platform || game.platform || null;
  const authOk = !!auth.click_authorized && !!auth.authorized_platform && (!preferred || auth.authorized_platform === preferred);
  return {game, auth, preferred, authOk};
}
function updatePlatformButtons() {
  const {game, authOk} = effectiveGameAuth();
  const platform = selectedAccountPlatform();
  const agree = $('acct-auth-agree') && $('acct-auth-agree').checked;
  if ($('acct-save-platform')) $('acct-save-platform').disabled = !platform || game.can_reselect_platform === false;
  if ($('acct-authorize')) $('acct-authorize').disabled = !(platform && agree) || game.can_authorize === false;
  if ($('acct-revoke')) $('acct-revoke').disabled = !(authOk && game.can_revoke_authorization !== false);
}
