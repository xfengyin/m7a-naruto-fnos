function renderRunDetails(run, s) {
  renderRunSteps(run);
  const reason = $('run-reason');
  if (reason) {
    const tasks = (run && Array.isArray(run.tasks)) ? run.tasks : [];
    const blocked = tasks.filter((x) => x && (x.status === 'blocked' || x.reason));
    const text = blocked.map((x) => (taskName(x.task || x.id) || '任务') + '：' + reasonText(x.reason || x.status)).join('\n');
    reason.hidden = !text; reason.textContent = text; reason.style.whiteSpace = 'pre-wrap';
  }
  const nextStep = $('run-next-step');
  if (nextStep) {
    /* 下一步引导只读后端 next_action（/api/account 的 run.next_action），不在此处写死门禁枚举。 */
    const accRun = (ACCOUNT && ACCOUNT.run) || {};
    const action = (accRun.next_action && typeof accRun.next_action === 'object') ? accRun.next_action : null;
    const blockedReason = accRun.blocked_reason || '';
    const btn = $('run-next-manual');
    if (action || blockedReason) {
      nextStep.hidden = false;
      const label = (action && action.label) || '下一步';
      const hint = (action && action.hint) || '';
      if ($('run-next-text')) {
        $('run-next-text').textContent = (blockedReason ? ('被门禁拦住（' + blockedReason + '）：') : '') + label + (hint ? ('。' + hint) : '');
      }
      const task = action && action.task ? String(action.task) : '';
      if (btn) {
        if (task) {
          btn.hidden = false;
          btn.dataset.task = task;
          btn.textContent = label;
          btn.disabled = !STATUS || !STATUS.installed || !!((STATUS.task || {}).status === 'running') || !!(STATUS && STATUS.collecting);
        } else {
          btn.hidden = true; btn.dataset.task = '';
        }
      }
    } else {
      nextStep.hidden = true;
      if (btn) { btn.hidden = true; btn.dataset.task = ''; }
    }
  }
  renderLoginGuide(run, s);
  renderOverview();
}
function renderStatusBadge(s, t) {
  const badge = $('run-badge'); if (!badge) return;
  if (s.collecting) { badge.textContent = '采集中'; badge.className = 'badge warn'; }
  else if (t.status === 'running') { badge.textContent = '运行中'; badge.className = 'badge ok'; }
  else { badge.textContent = statusText(t.status); badge.className = 'badge ' + badgeClass(t.status); }
  if ($('run-title')) $('run-title').textContent = t.name ? ('运行：' + taskName(t.name)) : '运行与画面';
  if ($('run-sub')) $('run-sub').textContent = s.collecting ? '锚点采集进行中（画面持续刷新）' : (t.status === 'running' ? '任务运行中，请保持页面打开或稍后查看结果' : '当前运行、扫码、实时画面和日志');
  if ($('run-collect-note')) $('run-collect-note').hidden = !s.collecting;
  if ($('run-full')) $('run-full').disabled = !s.installed || !!(t.status === 'running') || !!s.collecting;
  if ($('run-stop')) $('run-stop').disabled = !(t.status === 'running');
  if ($('run-time')) $('run-time').textContent = t.status === 'running' ? '已运行 ' + fmtDur((Date.now() - (runStartedAt || Date.now())) / 1000) : (t.finished_at || (s.collecting ? '采集进行中' : '—'));
}
function syncNavHint() {
  const overlay = $('nav-overlay'); if (!overlay) return;
  const collecting = !!(STATUS && STATUS.collecting);
  overlay.hidden = !collecting;
  if ($('nav-state')) $('nav-state').textContent = collecting ? '采集中：点击画面将按实际绘制区域换算坐标并转发；仅用于人工导航。' : '人工导航由后端配置控制；点击画面会按实际绘制区域换算坐标并转发。';
}
/* ===== nav-pure:begin ===== */
/* 人工导航纯函数（无 DOM 依赖；tests/test_manual_nav_frontend_019.py 经 node 直接验证） */
function navPollDecision(taskStatus, collecting) {
  if (collecting) return 'poll';                       /* 采集期画面必须持续刷新 */
  if (taskStatus === 'running' || taskStatus === 'idle' || !taskStatus) return 'poll';
  return 'stop';                                       /* 未采集且任务已终态 → 停轮询 */
}
function liveImgPointToPixel(clientX, clientY, rect, naturalWidth, naturalHeight) {
  const nw = naturalWidth, nh = naturalHeight;
  if (!nw || !nh || !rect || rect.width <= 0 || rect.height <= 0) return null;
  const scale = Math.min(rect.width / nw, rect.height / nh);
  const drawW = nw * scale, drawH = nh * scale;
  const offX = (rect.width - drawW) / 2, offY = (rect.height - drawH) / 2;
  const dx = clientX - rect.left - offX, dy = clientY - rect.top - offY;
  if (dx < 0 || dy < 0 || dx > drawW || dy > drawH) return null;
  return [Math.round(dx / scale), Math.round(dy / scale)];
}
/* ===== nav-pure:end ===== */
function setupManualNav() {
  const img = $('live-img'); if (!img) return;
  img.addEventListener('click', async (e) => {
    const rect = img.getBoundingClientRect();
    const pt = liveImgPointToPixel(e.clientX, e.clientY, rect, img.naturalWidth, img.naturalHeight);
    if (!pt) { toast('点在画面外（letterbox 黑边），未转发', true); return; }
    const px = pt[0], py = pt[1];
    try {
      const res = await api('/api/nav/click', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({x:px, y:py})});
      const d = await res.json().catch(() => ({}));
      if (res.ok && d.ok) toast('人工导航: 已转发 (' + px + ',' + py + ')');
      else toast('转发失败: ' + (d.error || d.message || res.status), true);
    } catch (err) { toast('转发失败: ' + (err.message || err), true); }
  });
  syncNavHint();
}
setupManualNav();

async function loadRunning() {
  try {
    const sr = await api('/api/status', {cache:'no-store'});
    if (!sr.ok) return;
    const s = await sr.json(); STATUS = s;
    const t = s.task || {};
    const collecting = !!s.collecting;
    renderStatusBadge(s, t);
    renderShellStatus();
    if (navPollDecision(t.status, collecting) === 'stop') stopRunningPoll();
    syncNavHint();
    const rr = await api('/api/run', {cache:'no-store'});
    let run = null;
    if (rr.ok) { const d = await rr.json(); run = d.run || null; RUN = run; }
    const ar = await api('/api/account', {cache:'no-store'});
    if (ar.ok) { ACCOUNT = await ar.json(); renderAccount(); renderShellStatus(); }
    renderRunDetails(run, s);
    const lr = await api('/api/logs?n=200', {cache:'no-store'});
    if (lr.ok) {
      const text = await lr.text();
      updateLogView($('run-log'), text, logMode);
      if ($('log-file')) $('log-file').textContent = lr.headers.get('X-Log-File') || '—';
    }
    const qr = await api('/api/qrcode', {cache:'no-store'});
    const info = qr.ok ? await qr.json() : {exists:false};
    const tasksNow = (run && Array.isArray(run.tasks)) ? run.tasks : [];
    const blocked = tasksNow.some((x) => x && (x.status === 'blocked' || x.reason));
    const snap = runStageInfo(run, s);
    const showQR = !!info.exists && (s.task || {}).status === 'running' && !blocked && allowStartQr(snap.stage, snap.substage);
    const qrBox = $('run-qr'), qrCard = $('qr-card'), qrImg = $('run-qr-img');
    if (qrCard) qrCard.hidden = !showQR;
    if (qrBox) qrBox.hidden = !showQR;
    if (showQR && qrImg) { const v = String(info.mtime || ''); if (qrImg.dataset.v !== v) { qrImg.dataset.v = v; qrImg.src = '/api/qrcode.png?v=' + encodeURIComponent(v); } }
    else if (qrImg) { qrImg.removeAttribute('src'); qrImg.dataset.v = ''; }
    try {
      const live = await api('/api/live?t=' + Date.now(), {cache:'no-store'});
      const panel = $('live-panel'), img = $('live-img');
      if (live.ok && panel && img) {
        panel.hidden = false;
        const blob = await live.blob();
        if (img.dataset.url) URL.revokeObjectURL(img.dataset.url);
        const url = URL.createObjectURL(blob);
        img.src = url; img.dataset.url = url;
        if ($('live-state')) $('live-state').textContent = '画面已更新';
      } else if (panel) { panel.hidden = true; }
    } catch (e) { if ($('live-panel')) $('live-panel').hidden = true; }
  } catch (e) {}
}
