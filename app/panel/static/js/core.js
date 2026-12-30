
const $ = (id) => document.getElementById(id);
const TOKEN_KEY = 'm7a_token';
const urlToken = new URLSearchParams(location.search).get('t');
if (urlToken) { localStorage.setItem(TOKEN_KEY, urlToken); history.replaceState(null, '', location.pathname); }
const TOKEN = localStorage.getItem(TOKEN_KEY) || '';
function api(path, opts) {
  opts = opts || {};
  opts.headers = Object.assign({}, opts.headers, TOKEN ? {'Authorization': 'Bearer ' + TOKEN} : {});
  return fetch(path, opts).then((r) => { if (r.status === 401) location.href = '/login'; return r; });
}
const TASK_META = {
  main: ['完整运行', '按固定顺序执行邮箱 → 活跃宝箱 → 月签到 / 一乐拉面'],
  mail: ['邮箱', '领取邮件奖励'],
  chest: ['活跃宝箱', '领取活跃宝箱'],
  sign: ['月签到 / 一乐拉面', '签到与拉面领取'],
  game_probe: ['采集游戏登录页画面', '零点击：只截一帧存 private/'],
  game_manual: ['半自动游戏登录', '平台/协议/扫码由本人完成，程序零点击'],
  login: ['仅登录', '只完成 START 登录，不启动游戏或任务']
};
const TASK_ORDER = ['mail','chest','sign'];
const DIAG_CONFIRM = {
  game_probe: '将运行「采集游戏登录页画面」：程序会停掉当前浏览器、重新进入一次游戏，到登录页只截一帧存到私有目录，全程零点击。继续？',
  game_manual: '将运行「半自动游戏登录」：程序会重新进入一次游戏，之后平台、协议勾选、扫码全部由你本人在画面上完成，程序零点击，只判主界面是否连续稳定。登录成功也不会自动开始任务。继续？',
  login: '将运行「仅登录」：只完成 START 登录，不启动游戏、不跑任务。继续？'
};
const PLATFORM_LABELS = {
  ios_wechat: 'iOS 微信',
  android_wechat: '安卓微信',
  ios_qq: 'iOS QQ',
  android_qq: '安卓 QQ'
};
const PLATFORM_ORDER = ['ios_wechat','android_wechat','ios_qq','android_qq'];
const START_STATUS_TEXT = {
  unknown:'待核验', signed_out:'未登录', checking:'校验中', qr_waiting:'待扫码',
  authorizing:'扫码确认中', logged_in:'已登录', blocked:'阻断'
};
const GAME_STATUS_TEXT = {
  unknown:'待核验', signed_out:'未登录', login_required:'需登录', awaiting_choice:'待选平台/授权',
  applying:'正在执行', qr_waiting:'待扫码', main_screen_detected:'主界面待稳定确认',
  authenticated:'已登录', blocked:'阻断'
};
let STATUS = null, ACCOUNT = {}, RUN = null, SCHEDULE = [], PAGE = 'overview', TASKS = [];
let runTimer = null, statusTimer = null, logMode = 'all', pageLogMode = 'all', TOAST_TIMER = null;
let installTimer = null;
let acctPlatformDirty = false;

function esc(s) { return String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }
function toast(text, err) {
  const el = $('toast'); if (!el) return;
  el.textContent = text || '';
  el.className = 'toast show' + (err ? ' err' : '');
  clearTimeout(TOAST_TIMER);
  TOAST_TIMER = setTimeout(() => { el.className = 'toast'; }, 3800);
}
async function readError(r) {
  const t = await r.text().catch(() => '');
  try { const j = JSON.parse(t); return j.error || j.message || t || ('HTTP ' + r.status); }
  catch (e) { return t || ('HTTP ' + r.status); }
}
function postJSON(path, payload) {
  return api(path, {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload || {})});
}
function newRequestId() {
  try { if (window.crypto && crypto.randomUUID) return crypto.randomUUID(); } catch (e) {}
  return 'req-' + Date.now() + '-' + Math.random().toString(36).slice(2, 10);
}
function postAction(path, payload) {
  return postJSON(path, Object.assign({request_id:newRequestId()}, payload || {}));
}
function platformLabel(platform) { return platform ? (PLATFORM_LABELS[platform] || platform) : '—'; }
function startText(status) { return START_STATUS_TEXT[status] || status || '待核验'; }
function gameText(status) { return GAME_STATUS_TEXT[status] || status || '待核验'; }
function accountStart() {
  const a = ACCOUNT || {};
  if (a.start && typeof a.start === 'object') return a.start;
  return {status: a.logged_in ? 'logged_in' : 'unknown', account_label: a.uid || null, method:'qr'};
}
function accountGame() {
  const a = ACCOUNT || {};
  return (a.game && typeof a.game === 'object') ? a.game : {status:'unknown', authorization:{}};
}
function startSessionLogged() { const s = accountStart(); return s.status === 'logged_in'; }
function taskName(id) { return (TASK_META[id] && TASK_META[id][0]) || id; }
function statusText(st) {
  return ({running:'运行中', success:'成功', failed:'失败', stopped:'已停止', finished:'已结束', blocked:'已阻塞', idle:'空闲'}[st] || st || '空闲');
}
function badgeClass(st) {
  if (st === 'success') return 'ok';
  if (st === 'failed' || st === 'blocked') return 'err';
  if (st === 'running' || st === 'stopped') return 'warn';
  return '';
}
function reasonText(r) {
  if (!r) return '';
  const map = {
    blocked_by_overlay: '启动按钮被遮挡，未点击',
    enter_game_timeout: '进入游戏超时或启动前被拦截',
    login_timeout: '扫码超时，START 会话未建立',
    security_check: '检测到安全验证，已停止',
    start_login_required: '需要先登录有效的 START 云游戏账号',
    game_login_evidence_unavailable: '游戏内登录控件尚未完成真机取证，已停手',
    game_screen_unknown: '无法识别当前游戏画面，已停手',
    waiting_loading: '画面仍在加载，继续等待',
    anchor_unverified: '锚点尚未验证，禁止点击'
  };
  return map[r] ? r + ' — ' + map[r] : String(r);
}

const PAGE_TITLES = {overview:'总览', tasks:'任务', running:'运行与画面', capture:'采集辅助', account:'账号', schedule:'调度计划', logs:'日志', settings:'设置与更新'};
function switchPage(name) {
  if (!PAGE_TITLES[name]) name = 'overview';
  PAGE = name;
  document.querySelectorAll('.nav[data-page]').forEach((el) => el.classList.toggle('active', el.dataset.page === name));
  document.querySelectorAll('.page').forEach((el) => el.classList.toggle('active', el.id === 'page-' + name));
  if ($('top-title')) $('top-title').textContent = PAGE_TITLES[name];
  if ($('sidebar')) $('sidebar').classList.remove('open');
  history.replaceState(null, '', '#' + name);
  if (name === 'running') startRunningPoll(); else stopRunningPoll();
  loadPageData(name);
}
function loadPageData(name) {
  if (name === 'overview' || name === 'tasks' || name === 'running' || name === 'capture') { refreshStatus(); loadRun(); }
  if (name === 'tasks') loadDiagnostics();
  if (name === 'account') loadAccount();
  if (name === 'schedule') loadSchedule();
  if (name === 'logs') loadLogPage();
  if (name === 'settings') loadSettings();
}

