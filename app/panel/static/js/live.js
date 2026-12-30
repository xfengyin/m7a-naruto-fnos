function renderAccount() {
  const start = accountStart();
  const logged = startSessionLogged();
  const game = accountGame();
  const auth = game.authorization || {};
  const sbadge = $('acc-badge');
  if (sbadge) {
    sbadge.textContent = logged ? (start.reused ? '会话复用' : '已登录') : startText(start.status);
    sbadge.className = 'badge ' + (logged ? 'ok' : (start.status === 'blocked' ? 'err' : 'warn'));
  }
  if ($('acc-state')) $('acc-state').textContent = start.status_text || ((start.reused && logged) ? '已登录（会话复用）' : startText(start.status));
  if ($('acc-uid')) $('acc-uid').textContent = start.account_label || '—';
  if ($('acc-prelogin')) $('acc-prelogin').disabled = start.can_login === false;
  if ($('acc-relogin')) $('acc-relogin').disabled = start.can_relogin === false;
  if ($('acc-clear')) $('acc-clear').disabled = start.can_clear === false;

  const gbadge = $('game-acc-badge');
  if (gbadge) {
    const isAuthed = game.status === 'authenticated';
    gbadge.textContent = (isAuthed && game.reused) ? '会话复用' : gameText(game.status);
    gbadge.className = 'badge ' + (isAuthed ? 'ok' : (game.status === 'blocked' ? 'err' : 'warn'));
  }
  if ($('game-acc-state')) $('game-acc-state').textContent = game.status_text || ((game.reused && game.status === 'authenticated') ? '已登录（会话复用）' : gameText(game.status));
  if ($('game-acc-uid')) $('game-acc-uid').textContent = game.account_label || '—';
  if ($('game-acc-platform')) $('game-acc-platform').textContent = platformLabel(game.platform || game.last_platform || auth.authorized_platform);
  const {authOk, preferred} = effectiveGameAuth();
  if ($('game-acc-session')) $('game-acc-session').textContent = authOk ? ('已授权 · ' + platformLabel(auth.authorized_platform) + '（自动点击未启用）') : (auth.click_authorized ? '授权平台与偏好不一致，需重新授权' : '未授权');
  if ($('game-acc-next')) {
    const gs = String(game.status || '');
    const authed = gs === 'authenticated';
    let next = '—';
    if (authed) next = '游戏账号已确认登录，可直接在任务页点「开始完整运行」';
    else if (!startSessionLogged()) next = '先登录 START 云游戏账号';
    else if (gs === 'blocked') next = '上次被阻断：' + reasonText(game.reason || '') + '；处理后请重新跑「半自动游戏登录」';
    else next = '游戏账号未登录：到任务页「诊断 · 零点击」跑一次「半自动游戏登录」';
    $('game-acc-next').textContent = next;
  }
  if ($('game-acc-login')) $('game-acc-login').disabled = game.can_login === false;
  if ($('game-acc-reselect')) $('game-acc-reselect').disabled = game.can_reselect_platform === false;
  if ($('game-acc-relogin')) $('game-acc-relogin').disabled = game.can_relogin === false;
  if ($('game-acc-clear')) $('game-acc-clear').disabled = game.can_clear === false;

  const options = document.querySelectorAll('input[name="acct-platform"]');
  if (!acctPlatformDirty) {
    const chosen = preferred || auth.authorized_platform || game.platform || '';
    options.forEach((el) => { el.checked = !!(chosen && el.value === chosen); });
  }
  const pbadge = $('platform-auth-badge');
  if (pbadge) {
    pbadge.textContent = authOk ? '已授权' : (auth.click_authorized ? '需重新授权' : '未授权');
    pbadge.className = 'badge ' + (authOk ? 'ok' : 'warn');
  }
  if ($('acct-authorized-platform')) $('acct-authorized-platform').textContent = platformLabel(auth.authorized_platform);
  if ($('acct-authorized-at')) $('acct-authorized-at').textContent = auth.authorized_at || '—';
  updatePlatformButtons();
}
async function loadAccount() {
  try {
    const r = await api('/api/account', {cache:'no-store'}); if (!r.ok) return ACCOUNT;
    ACCOUNT = await r.json();
    renderAccount(); renderShellStatus(); renderOverview();
  } catch (e) {}
  return ACCOUNT;
}
if ($('acc-prelogin')) $('acc-prelogin').onclick = async () => {
  try {
    const r = await postAction('/api/account/start/login', {mode:'login'});
    if (r.ok) { toast('已发起 START 登录，请查看运行页'); switchPage('running'); }
    else toast(await readError(r), true);
  } catch (e) { toast('操作失败：' + (e.message || e), true); }
};
if ($('acc-relogin')) $('acc-relogin').onclick = async () => {
  if (!confirm('重新扫码会停止当前流程、清除实际 START 登录态并作废旧二维码，游戏本机确认也会重置；继续？')) return;
  try {
    const r = await postAction('/api/account/start/login', {mode:'relogin'});
    if (r.ok) { toast('已发起重新扫码请求，请查看运行页'); switchPage('running'); }
    else toast(await readError(r), true);
  } catch (e) { toast('操作失败：' + (e.message || e), true); }
};
if ($('acc-clear')) $('acc-clear').onclick = async () => {
  if (!confirm('确定清除 START 登录态？这会停止当前流程、清理实际生效的浏览器 profile 并作废旧 START 二维码；不会删除账号密码文件。')) return;
  try {
    const r = await postAction('/api/account/start/clear', {});
    if (r.ok) {
      const a = await loadAccount();
      const still = startSessionLogged();
      if ($('acc-msg')) $('acc-msg').textContent = still ? '已提交清理请求，但后端仍显示 START 已登录；请检查清理结果。' : 'START 登录态已清除，已重新核验。';
      toast(still ? '已提交清理请求，但登录态仍存在' : '已清除 START 登录态', still);
    } else toast(await readError(r), true);
  } catch (e) { toast('操作失败：' + (e.message || e), true); }
};
if ($('game-acc-login')) $('game-acc-login').onclick = async () => {
  if (!confirm('登录游戏账号将运行「半自动游戏登录」：程序会进入游戏并停到游戏登录界面，平台选择、协议勾选、手机扫码全部由你本人完成，程序零点击，只判主界面是否连续稳定。继续？')) return;
  try {
    const r = await postJSON('/api/task/start', {task:'game_manual'});
    if (r.ok) { toast('已启动半自动游戏登录，请查看运行页'); runStartedAt = Date.now(); switchPage('running'); }
    else toast(await readError(r), true);
  } catch (e) { toast('操作失败：' + (e.message || e), true); }
};
if ($('game-acc-reselect')) $('game-acc-reselect').onclick = () => {
  if (accountGame().status === 'authenticated') toast('更换平台后需要重新登录游戏账号');
  acctPlatformDirty = false;
  const card = $('account-platform-card'); if (card) card.scrollIntoView({behavior:'smooth', block:'center'});
  const first = document.querySelector('input[name="acct-platform"]:checked') || document.querySelector('input[name="acct-platform"]');
  if (first) first.focus();
};
if ($('game-acc-relogin')) $('game-acc-relogin').onclick = async () => {
  if (!confirm('重新登录游戏账号会停止当前运行、清除本机游戏登录确认（保留 START 会话），然后重新跑半自动游戏登录：平台选择、协议勾选、扫码仍由你本人完成，程序零点击。继续？')) return;
  try {
    const cr = await postAction('/api/account/game/clear', {});
    if (!cr.ok) { toast(await readError(cr), true); return; }
    const r = await postJSON('/api/task/start', {task:'game_manual'});
    if (r.ok) { toast('已清除本机确认并启动半自动游戏登录，请查看运行页'); runStartedAt = Date.now(); switchPage('running'); }
    else toast(await readError(r), true);
  } catch (e) { toast('操作失败：' + (e.message || e), true); }
};
if ($('game-acc-clear')) $('game-acc-clear').onclick = async () => {
  if (!confirm('清除游戏登录态只清除本机游戏登录确认与进度，不会删除 START profile，也不能退出腾讯云端的游戏会话；下次进入会按实时画面重新核验。继续？')) return;
  try {
    const r = await postAction('/api/account/game/clear', {});
    if (r.ok) { await loadAccount(); toast('已提交清除请求并重新核验游戏账号状态'); }
    else toast(await readError(r), true);
  } catch (e) { toast('操作失败：' + (e.message || e), true); }
};
document.querySelectorAll('input[name="acct-platform"]').forEach((el) => el.addEventListener('change', () => { acctPlatformDirty = true; if ($('acct-auth-agree')) $('acct-auth-agree').checked = false; updatePlatformButtons(); }));
if ($('acct-auth-agree')) $('acct-auth-agree').addEventListener('change', updatePlatformButtons);
if ($('acct-save-platform')) $('acct-save-platform').onclick = async () => {
  const platform = selectedAccountPlatform(); if (!platform) { toast('请先选择平台', true); return; }
  const {authOk, auth} = effectiveGameAuth();
  if (authOk && auth.authorized_platform !== platform && !confirm('保存新平台会使旧平台授权失效，需要重新确认授权；继续？')) return;
  try {
    const r = await postAction('/api/account/game/preferred-platform', {platform});
    if (r.ok) { acctPlatformDirty = false; if ($('acct-auth-agree')) $('acct-auth-agree').checked = false; $('acct-auth-msg').textContent = '平台已保存；更换平台后需重新确认一次性授权。'; await loadAccount(); }
    else toast(await readError(r), true);
  } catch (e) { toast('操作失败：' + (e.message || e), true); }
};
if ($('acct-authorize')) $('acct-authorize').onclick = async () => {
  const platform = selectedAccountPlatform();
  if (!platform || !$('acct-auth-agree').checked) { toast('请选择平台并勾选本次授权确认', true); return; }
  try {
    const r = await postAction('/api/account/game/authorization', {platform, agree_protocol:true});
    if (r.ok) { acctPlatformDirty = false; $('acct-auth-agree').checked = false; $('acct-auth-msg').textContent = '已保存一次性平台与协议点击授权；可随时撤销。'; await loadAccount(); }
    else toast(await readError(r), true);
  } catch (e) { toast('操作失败：' + (e.message || e), true); }
};
if ($('acct-revoke')) $('acct-revoke').onclick = async () => {
  if (!confirm('撤销后程序不会自动点击平台和协议，需要时须重新授权；确认撤销？')) return;
  try {
    const r = await postAction('/api/account/game/authorization/revoke', {});
    if (r.ok) { $('acct-auth-msg').textContent = '授权已撤销，立即生效。'; await loadAccount(); }
    else toast(await readError(r), true);
  } catch (e) { toast('操作失败：' + (e.message || e), true); }
};

