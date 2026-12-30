function fmtDur(sec) { sec = Math.max(0, Math.floor(sec)); const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60; const p = (n) => (n < 10 ? '0' + n : '' + n); return h ? (h + ':' + p(m) + ':' + p(s)) : (p(m) + ':' + p(s)); }
let runStartedAt = 0;
function startRunningPoll() { if (runTimer) clearInterval(runTimer); loadRunning(); runTimer = setInterval(loadRunning, 2000); }
function stopRunningPoll() { if (runTimer) { clearInterval(runTimer); runTimer = null; } }
function renderRunSteps(run) {
  const box = $('run-steps'); if (!box) return;
  box.innerHTML = '';
  if (!run) { box.innerHTML = '<div class="msg">还没有运行记录</div>'; return; }
  let steps = run.steps || run.step_list || [];
  if (!Array.isArray(steps)) steps = Object.entries(steps).map(([k, v]) => ({name:k, status:v}));
  if (!steps.length && Array.isArray(run.tasks)) steps = run.tasks.map((x) => ({name: taskName(x.task || x.id), status: x.reason || x.status, raw:x}));
  if (!steps.length) { box.innerHTML = '<div class="msg">本次运行还没有步骤记录</div>'; return; }
  steps.slice(0, 24).forEach((s) => {
    const name = s.name || s.label || s.title || s.id || s.task || '';
    const st = s.status || s.state || '';
    const cls = (st === 'done' || st === 'success') ? 'done' : (st === 'running' ? 'running' : ((st === 'failed' || st === 'error' || st === 'blocked') ? 'failed' : ''));
    const row = document.createElement('div'); row.className = 'step ' + cls;
    row.innerHTML = '<span class="dot"></span><span>' + esc(s.task ? taskName(s.task) : name) + '</span><span class="st">' + esc(s.reason ? reasonText(s.reason) : statusText(st)) + '</span>';
    box.appendChild(row);
  });
}
function runStageInfo(run, s) {
  const r = run || {};
  const status = s || STATUS || {};
  const sRun = status.run || {};
  const stage = r.stage || status.stage || sRun.stage || '';
  const substage = r.substage || status.substage || sRun.substage || '';
  const manualHint = r.manual_hint || status.manual_hint || sRun.manual_hint || '';
  let gameLogin = r.game_login || status.game_login || sRun.game_login || null;
  if (!gameLogin) {
    const g = accountGame();
    const auth = g.authorization || {};
    gameLogin = {
      selected_platform: g.platform || g.last_platform || null,
      agreement_authorized: !!auth.click_authorized,
      qr_visible: false
    };
  }
  return {stage, substage, manualHint, gameLogin};
}
function stageText(stage, substage) {
  const all = [stage, substage].filter(Boolean).join('.').toLowerCase();
  if (!all) return '—';
  if (all.includes('start_login') && (all.includes('reused') || all.includes('session_reused'))) return 'START 会话复用';
  if (all.includes('start_login') && all.includes('checking')) return '检查 START 会话';
  if (all.includes('start_login') && all.includes('qr_waiting')) return '等待扫描 START 二维码';
  if (all.includes('start_login') && all.includes('authorizing')) return '确认 START 登录';
  if (all.includes('start_launch')) return '准备启动游戏';
  if (all.includes('game_window')) return '等待游戏画面出流';
  if (all.includes('waiting_choice') || all.includes('choice_required')) return '等待平台与一次性授权';
  if (all.includes('applying_platform')) return '点击并验证所选平台';
  if (all.includes('applying_agreement')) return '勾选并验证协议框';
  if (all.includes('game_login') && all.includes('qr_waiting')) return '等待本人扫描游戏二维码';
  if (all.includes('game_main_screen') || all.includes('main_screen_detected')) return '主界面稳定识别中';
  if (all.includes('task_ready')) return '主界面已自动确认，准备进入任务';
  if (all.includes('blocked')) return '流程已阻断';
  return all;
}
function allowStartQr(stage, substage) {
  const all = [stage, substage].filter(Boolean).join('.').toLowerCase();
  if (!all) return true;
  if (all.includes('game_') || all.includes('start_launch') || all.includes('launch_')) return false;
  return all.includes('start_login');
}
function renderLoginGuide(run, s) {
  const badge = $('guide-badge'); if (!badge) return;
  const snap = runStageInfo(run, s);
  const game = accountGame();
  const gameLogin = snap.gameLogin || {};
  const auth = game.authorization || {};
  const raw = [snap.stage, snap.substage].filter(Boolean).join(' / ');
  const blocked = /blocked/.test(raw) || /blocked/.test(String(game.status || '')) || /blocked/.test(String(gameLogin.status || ''));
  const active = !!raw;
  badge.textContent = blocked ? '已阻断' : (active ? stageText(snap.stage, snap.substage) : '空闲');
  badge.className = 'badge ' + (blocked ? 'err' : (active ? 'warn' : ''));
  if ($('guide-stage')) $('guide-stage').textContent = raw ? (stageText(snap.stage, snap.substage) + '（' + raw + '）') : '—';
  let hint = snap.manualHint;
  if (!hint) {
    const all = raw.toLowerCase();
    if (all.includes('waiting_choice') || all.includes('choice_required')) hint = '请到账号页选择平台并确认一次性授权，程序随后按授权代点平台与协议。';
    else if (all.includes('applying_platform')) hint = '程序正在点击所选平台并验证选中状态（自动点击路径当前保持关闭）。';
    else if (all.includes('applying_agreement')) hint = '程序正在勾选协议框并验证已勾选（自动点击路径当前保持关闭）。';
    else if (all.includes('qr_waiting') && all.includes('game_login')) hint = '请查看实时画面中的游戏二维码，用本人手机扫码；程序等待并检测主界面。';
    else if (all.includes('qr_waiting') && all.includes('start_login')) hint = '请用本人手机扫描 START 二维码。';
    else if (all.includes('reused')) hint = '已复用有效会话，无需重复扫码。';
    else if (all.includes('game_main_screen') || all.includes('main_screen_detected')) hint = '程序正在用多特征 OCR + 连续稳定帧自动确认主界面，无需人工点击确认按钮。';
    else if (all.includes('task_ready')) hint = '主界面已稳定确认，进入任务阶段。';
    else if (blocked) hint = '流程已阻断，请查看运行页的原始原因。';
  }
  if ($('guide-hint')) $('guide-hint').textContent = hint || '—';
  const gstatus = gameLogin.status || game.status || 'unknown';
  if ($('guide-game-state')) $('guide-game-state').textContent = game.status_text || gameText(gstatus);
  const platform = gameLogin.selected_platform || gameLogin.platform || game.platform || game.last_platform || null;
  if ($('guide-platform')) $('guide-platform').textContent = platformLabel(platform);
  const authOk = gameLogin.agreement_authorized === true || (!!auth.click_authorized && !!auth.authorized_platform);
  if ($('guide-auth')) $('guide-auth').textContent = authOk ? ('已授权 · ' + platformLabel(auth.authorized_platform || platform) + '（自动点击未启用）') : '未授权';
  const qrVisible = !!(gameLogin.qr_visible || gameLogin.qr_detected);
  if ($('guide-qr')) $('guide-qr').textContent = qrVisible ? '游戏二维码在实时画面中，请用本人手机扫码' : (allowStartQr(snap.stage, snap.substage) && raw ? 'START 二维码显示在二维码区' : '游戏码只在实时画面中显示，不落盘、不走 /api/qrcode');
  if ($('guide-debug')) $('guide-debug').textContent = snap.manualHint ? ('后端提示：' + snap.manualHint) : '后端只输出固定状态枚举，不输出二维码内容、OCR 原文或凭据。';
}
