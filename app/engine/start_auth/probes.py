"""START 登录/进游戏 JS 探针常量（阶段 1 从 start_cloud.py 逐字搬迁；纯常量模块，导入期零 I/O）。

25 个探针字符串逐字节不变（tests/ci-facade-baseline.json 的 sha256 必须全等）；
G13 的 QR host 四候选（graph.qq.com / xui.ptlogin2.qq.com / ssl.ptlogin2.qq.com / qr.qq.com）
随 JS 一并搬入本模块。StartCloudController 以同名类属性再导出，self.*_JS 调用点不变。
"""
from __future__ import annotations

QR_IFRAME_JS = r"""
return (() => { function vis(e){ if(!e) return false; const s=getComputedStyle(e), r=e.getBoundingClientRect();
  return s.display!=='none' && r.width>0 && r.height>0; }
  const hosts=[];
  for (const f of Array.from(document.querySelectorAll('iframe')).filter(vis)){
    try { const u=new URL(f.src), h=u.hostname; hosts.push(h);
      if (u.protocol==='https:' && ['graph.qq.com','xui.ptlogin2.qq.com',
          'ssl.ptlogin2.qq.com','qr.qq.com'].includes(h)){
        const r=f.getBoundingClientRect(); return [Math.floor(r.x),Math.floor(r.y),Math.ceil(r.width),Math.ceil(r.height)]; } }
    catch { /* 跨域 src */ } } if (hosts.length){ return {hosts: hosts}; } return null; })()
"""

# 只返回布尔值/固定枚举；不把账号、弹层文案或 iframe 地址传到日志。
_GUARD_JS = r"""
return (() => { function vis(e){ if(!e) return false; const s=getComputedStyle(e), r=e.getBoundingClientRect();
  return s.display!=='none' && s.visibility==='visible' && r.width>0 && r.height>0
    && (!e.checkVisibility || e.checkVisibility({opacityProperty:true,visibilityProperty:true})); }
  const visible=q=>Array.from(document.querySelectorAll(q)).filter(vis);
  function challenged(doc){
    const prompt=/人机|安全验证|安全检查|滑块|拖动拼图|完成验证|验证码|短信验证|异常登录|登录异常|实名|人脸识别|身份验证|captcha|security check|verify you are human/i;
    const markers='[id*=captcha i],[class*=captcha i],[id*=turing i],[class*=turing i],iframe[src*=captcha i],iframe[src*=turing i],iframe[src*=challenge i],iframe[title*=验证],iframe[title*=captcha i]';
    if(prompt.test(doc.body?.innerText||'') || Array.from(doc.querySelectorAll(markers)).some(vis)) return true;
    return Array.from(doc.querySelectorAll('iframe')).filter(vis).some(e=>e.contentDocument && challenged(e.contentDocument));
  }
  const challenge=challenged(document) || (location.href!=='about:blank' && location.origin!=='https://start.qq.com');
"""
SECURITY_JS = _GUARD_JS + "return challenge?'security_check':'clear'; })()"
OAUTH_SECURITY_JS = _GUARD_JS + r"""
  return challenged(document) || !['https://graph.qq.com','https://xui.ptlogin2.qq.com',
    'https://ssl.ptlogin2.qq.com','https://qr.qq.com'].includes(location.origin) ? 'security_check' : 'clear'; })()
"""
_ENTRY_JS = _GUARD_JS + r"""
  const oauth=visible('iframe').filter(f=>{
    try {return ['https://graph.qq.com','https://xui.ptlogin2.qq.com','https://ssl.ptlogin2.qq.com','https://qr.qq.com'].includes(new URL(f.src).origin);}
    catch {return false;}
  });
  function entry(){
    if(location.origin!=='https://start.qq.com' || oauth.length) return null;
    const boxes=visible('#start-login-box');
    let buttons=null;
    if(boxes.length===1){
      buttons=visible('#start-login-box .login-btn');
    } else if(boxes.length===0){
      // 0.1.26：当前详情页顶部登录入口（div.login-btn，位于 .t-header-main 内）；仍要求全页唯一。
      const all=visible('.login-btn');
      if(all.length===1 && all[0].closest('.t-header-main')) buttons=all;
    }
    if(!buttons || buttons.length!==1) return null;
    const el=buttons[0];
    if(el.closest('[disabled],[aria-disabled=true],dialog,[role=dialog],[aria-modal=true],.modal,.popup')) return null;
    return /^(登录|扫码登录|点击登录)$/.test((el.innerText||el.textContent||'').trim()) ? el : null;
  }
"""
LOGIN_BUTTON_JS = _ENTRY_JS + r"""
  if(challenge) return 'security_check';
  const el=entry(); if(!el) return null;
  const r=el.getBoundingClientRect();
  return [Math.floor(r.x),Math.floor(r.y),Math.ceil(r.width),Math.ceil(r.height)]; })()
"""
LOGIN_CLICK_JS = _ENTRY_JS + r"""
  if(challenge) return 'security_check';
  const el=entry(); if(!el || !el.contains(document.elementFromPoint(arguments[0],arguments[1]))) return false;
  el.click(); return true; })()
"""
# 0.1.20：移除未实证的昵称/账号区域硬门槛。登录完成必须同时满足：
# 官方详情页 URL、页面就绪、登录入口/OAuth/残留弹层消失、无安全验证。
# 关闭已知弹层时用 account(true) 只放行“弹层待关闭”，最终仍由严格 LOGIN_OK_JS 核验。
_ACCOUNT_JS = _ENTRY_JS + r"""
  const overlaySelector='[role=dialog],[aria-modal=true],dialog[open],.el-dialog,.login-dialog,.login-modal,.el-overlay,.modal-mask,.modal,.dialog,.popup';
  function account(allowDialog){
    if(challenge) return 'security_check';
    if(location.href==='about:blank' || location.origin!=='https://start.qq.com' ||
       location.pathname!=='/webgame/gamedetail/700724') return 'login_unconfirmed';
    if(document.readyState!=='complete') return 'login_unconfirmed';
    if(!document.body || !(document.body.innerText||'').trim()) return 'login_unconfirmed';
    if(entry()) return false;
    if(oauth.length>1) return 'login_unconfirmed';
    if(oauth.length===1) return 'authorizing';
    if(visible('#start-login-box,.login-btn').length) return false;
    if(allowDialog!==true && visible(overlaySelector).length) return 'blocked_by_overlay';
    return true;
  }
"""
LOGIN_OK_JS = _ACCOUNT_JS + 'return account(); })()'
LOGIN_PENDING_JS = _ACCOUNT_JS + 'return account(true); })()'

# 不把 iframe 地址交给驱动；仅允许唯一可见的受信框，返回元素及其内容区。
QR_FRAME_JS = _ENTRY_JS + r"""
  if(window===window.top ? challenge : challenged(document)) return 'security_check';
  if(!oauth.length) return visible('iframe').length ? 'ambiguous' : 'pending';
  if(oauth.length!==1 || visible('iframe').length!==1) return 'ambiguous';
  const f=oauth[0], r=f.getBoundingClientRect();
  if(r.width!==f.offsetWidth || r.height!==f.offsetHeight) return 'ambiguous';
  return [f,r.left+f.clientLeft,r.top+f.clientTop,f.clientWidth,f.clientHeight]; })()
"""
QR_ELEMENT_JS = _GUARD_JS + r"""
  if(challenged(document)) return 'security_check';
  if(visible('iframe').length) return 'ambiguous';
  const imgs=visible('img#qrlogin_img');
  if(!imgs.length) return 'pending';
  if(imgs.length!==1) return 'ambiguous';
  const e=imgs[0], r=e.getBoundingClientRect();
  if(e.tagName!=='IMG' || !e.complete || !e.naturalWidth || !e.naturalHeight) return 'pending';
  const u=new URL(e.currentSrc);
  if(!['https://ssl.ptlogin2.qq.com','https://xui.ptlogin2.qq.com','https://qr.qq.com'].includes(u.origin)
     || !['/ptqrshow','/ssl/ptqrshow'].includes(u.pathname)
     || r.width<80 || r.width>320 || Math.abs(r.width-r.height)>1) return 'ambiguous';
  // 0.1.27：QQ 二维码页在同一个 QR 容器（span#qr_area）内叠了一层透明的
  // span.qrlogin_img_out（hover 提示层），会挡住 elementFromPoint；
  // 只放行这一种同父 sibling 覆盖，其它任何遮挡仍判 ambiguous。
  // 0.1.28：码过期时页面会再叠 span.qr_mengban + span#qr_invalid_tips
  // （文案「二维码失效 请点击刷新」；真机结构：#qr_invalid_tips 的父是
  // SPAN#qr_invalid，#qr_invalid 的父才是 span#qr_area，所以过期层按
  // 「祖先链包含 qr_area」判定，不要求直接同父）。
  // 这两种已知过期层单独返回 'qr_expired'（不等于「正常可扫」，也不当未知遮挡），
  // 未知 class 的遮挡仍判 ambiguous（不得放宽）。
  function inQrArea(h){ if(!h) return false; const a=e.parentElement;
    return !!a && (h===a || (a.contains && a.contains(h))); }
  function isExpiredLayer(h){
    if(!inQrArea(h)) return false;
    const cls=typeof h.className==='string'?h.className:'';
    return h.id==='qr_mengban' || h.id==='qr_invalid_tips'
        || cls==='qr_mengban' || cls==='qr_invalid_tips';
  }
  function qrHit(h){
    return h===e || (h!==null && h.parentElement===e.parentElement
      && h.tagName==='SPAN' && h.classList.contains('qrlogin_img_out'));
  }
  let expired=false;
  for(const x of [r.left+1,r.left+r.width/2,r.right-1])
    for(const y of [r.top+1,r.top+r.height/2,r.bottom-1]){
      const h=document.elementFromPoint(x,y);
      if(qrHit(h)) continue;
      if(isExpiredLayer(h)){ expired=true; continue; }
      return 'ambiguous';
    }
  if(expired) return 'qr_expired';
  return [r.x,r.y,r.width,r.height]; })()
"""
# 0.1.28：点一次「二维码失效 请点击刷新」以换新码（架构师签署，判据收紧）。
# 前置五项缺一不可：① 唯一可见的过期层；② 文本严格等于 EXPIRED_TEXT；
# ③ 位于二维码同父容器 span#qr_area 内（祖先链）；④ 命中自检通过（elementFromPoint
# 落点确为该控件本身）；⑤ 整轮只点一次（调用方负责，点后未换码就停手不再点）。
# 实测（0.1.28 取证）：JS .click() 与 CDP 坐标点击都能换出新码；这里用 JS .click()
# ——控件在 L2 帧内，坐标需逐层投影，JS 点击免投影且真机实测有效。
QR_REFRESH_JS = _GUARD_JS + r"""
  if(challenged(document)) return 'security_check';
  const EXPIRED_TEXT='二维码失效 请点击刷新';
  const area=document.querySelector('#qr_area');
  const img=document.querySelector('img#qrlogin_img');
  if(!area || !img) return null;
  if(img.parentElement!==area) return null;
  const tips=[...document.querySelectorAll('#qr_invalid_tips,.qr_invalid_tips')]
    .filter(e=>{ const s=getComputedStyle(e), r=e.getBoundingClientRect();
      return s.display!=='none' && s.visibility==='visible' && r.width>0 && r.height>0
        && (!e.checkVisibility || e.checkVisibility({opacityProperty:true,visibilityProperty:true})); });
  if(tips.length!==1) return null;
  const t=tips[0];
  if(!area.contains(t)) return null;
  const text=(t.textContent||'').replace(/\s+/g,' ').trim();
  if(text!==EXPIRED_TEXT) return null;
  const r=t.getBoundingClientRect();
  const x=r.left+r.width/2, y=r.top+r.height/2;
  const hit=document.elementFromPoint(x,y);
  if(hit!==t) return null;
  return [r.x,r.y,r.width,r.height]; })()
"""
# 0.1.28：命中自检通过后，真正点一次过期提示层（元素自身 click）。
QR_REFRESH_CLICK_JS = _GUARD_JS + r"""
  if(challenged(document)) return 'security_check';
  const t=document.querySelector('#qr_invalid_tips')||document.querySelector('.qr_invalid_tips');
  if(!t) return false;
  t.click();
  return true; })()
"""
QR_CLIP_JS = _ENTRY_JS + r"""
  const [f,x,y,w,h,nested]=arguments;
  if(nested ? challenged(document) : challenge) return 'security_check';
  if(oauth.length!==1 || oauth[0]!==f) return null;
  for(const i of [1,w/2,w-1]) for(const j of [1,h/2,h-1])
    if(document.elementFromPoint(x+i,y+j)!==f) return null;
  return nested ? [x,y,w,h] : [x+scrollX,y+scrollY,w,h]; })()
"""

# 诊断在浏览器侧聚合，不传页面文案、路径或未知域名。
PAGE_DIAG_JS = r"""
return (() => { function vis(e){ if(!e) return false; const s=getComputedStyle(e), r=e.getBoundingClientRect();
  return s.display!=='none' && r.width>0 && r.height>0; }
  return {start:location.hostname==='start.qq.com',
    buttons:Array.from(document.querySelectorAll('button,a,[role=button],[class*=btn]')).filter(vis).length,
    frames:Array.from(document.querySelectorAll('iframe')).filter(vis).length}; })()
"""

# 0.1.17：「启动游戏」按钮定位（滚动到可见后取视口 rect）。
# JS .click() 在 START 实测不触发跳转（0.1.16 假成功根因 1），只用来定位/滚动，
# 实际点击走 CDP Input.dispatchMouseEvent（与 StartCloudExecutor.click 同款）。
# 0.1.18：真机 DOM 实证——按钮是 DIV（launch-box/launch-btn-container-label 等，
# 无 role=button），文本在最内层 DIV（launch-btn-text，88×30）；完整祖先链待真机复核。
# 同文案不是身份证明。定位和命中共用同一详情页、登录态和唯一控件检查。
_TARGET_JS = _ACCOUNT_JS + r"""
  const reject=reason=>arguments.length ? {hit:reason} : reason;
  if(location.pathname!=='/webgame/gamedetail/700724') return reject('wrong_detail_page');
  const state=account();
  if(state!==true) return reject(state==='authorizing'?'login_unconfirmed':state||'login_unconfirmed');
  const roots=visible('.user-playing-launch-container .launch-box .launch-box-right-btn');
  const labels=visible('.launch-btn-text');
  if(roots.length>1 || labels.length>1) return reject('ambiguous_button');
  if(!roots.length || !labels.length) return null;
  const target=labels[0];
  if(!roots[0].contains(target) || !/^(启动游戏|进入游戏)$/.test(target.innerText.trim()) ||
     target.closest('[disabled],[aria-disabled=true],dialog,[role=dialog],[aria-modal=true],.modal,.dialog,.popup'))
     return reject('untrusted_button');
  if(visible('button,[role=button],a,div,span').some(e=>!e.contains(target) && !target.contains(e) && /^(启动游戏|进入游戏)$/.test(e.innerText.trim())))
    return reject('ambiguous_button');
"""
ENTER_BUTTON_JS = _TARGET_JS + r"""
  target.scrollIntoView({block:'center', inline:'center'});
  const r=target.getBoundingClientRect();
  return [Math.floor(r.x),Math.floor(r.y),Math.ceil(r.width),Math.ceil(r.height)]; })()
"""

# 只报告固定枚举，不输出页面原文。
ENTER_DIAG_JS = r"""
return (() => { function vis(e){ if(!e) return false; const s=getComputedStyle(e), r=e.getBoundingClientRect();
  return s.display!=='none' && s.visibility!=='hidden' && r.width>0 && r.height>0; }
  const out={ready:document.readyState};
  out.candidates=Array.from(document.querySelectorAll('.launch-btn-text')).filter(vis).length;
  return out; })()
"""

# 窗口诊断仅返回布尔值、计数和枚举。
WINDOW_DUMP_JS = _GUARD_JS + r"""
  if(challenge) return 'security_check';
  const out={ready:document.readyState};
  out.start=location.hostname==='start.qq.com';
  const sel=['[role=dialog]','.modal','.dialog','[class*=modal]','[class*=dialog]','.toast','[class*=popup]','[class*=tip]'];
  out.modals=Array.from(document.querySelectorAll(sel.join(','))).filter(vis).length;
  const text=(document.body&&document.body.innerText||'').replace(/\s+/g,' ');
  out.queued=/排队|等候/.test(text);
  return out; })()
"""

# 0.1.17：排队识别（游戏页排队时没有 video/canvas，文案含「排队/等候/当前玩家」）。
# 兼容同源 iframe（arm-game 可能用 iframe 承载游戏/排队内容）；跨域 iframe 静默跳过。
QUEUE_TEXT_JS = _GUARD_JS + r"""
  if(challenge) return 'security_check';
  let t=(document.body&&document.body.innerText||'').replace(/\s+/g,' ');
  for (const f of Array.from(document.querySelectorAll('iframe'))) {
    try { if (f.contentDocument && f.contentDocument.body) {
      t += ' ' + (f.contentDocument.body.innerText||'').replace(/\s+/g,' '); } } catch(e) {} }
  if (!/排队|等候|当前玩家/.test(t)) return null;
  const m=t.match(/第\s*(\d+)\s*位/);
  return { queued:true, position:m?parseInt(m[1],10):null }; })()
"""

# 0.1.17：画面就绪收紧——video.videoWidth>0 或 canvas 尺寸>0（含同源 iframe）。
# 与 _canvas_ready() 的 /game/ URL 门联合用，消灭详情页 canvas 假阳性。
CANVAS_READY_JS = _GUARD_JS + r"""
  if(challenge) return 'security_check';
  function readyIn(d){ const v=d.querySelector('video'),c=d.querySelector('canvas');
  return (v && v.videoWidth>0 && v.videoHeight>0) || (c && c.width>0 && c.height>0); }
  if (readyIn(document)) return true;
  for (const f of Array.from(document.querySelectorAll('iframe'))) {
    try { if (f.contentDocument && readyIn(f.contentDocument)) return true; } catch(e) {} }
  return false; })()
"""
# 0.1.19：点「启动游戏」前的命中自检——elementFromPoint 确认坐标落在按钮（或其子节点）上，
# 不是登录弹层的全屏遮罩（真机 2026-12-19 00:00 连跑 3 次：登录弹层没关就去点按钮 →
# 点击打在遮罩上 → 60s no_game_window，稳定复现）。只接受目标自身及其子节点。
HIT_TEST_JS = _TARGET_JS + r"""
  const el=document.elementFromPoint(arguments[0],arguments[1]);
  if(!el) return null;
  if(visible('[role=dialog],[aria-modal=true],dialog[open],.el-overlay,.modal-mask,.modal,.dialog,.popup').length)
    return {hit:'other',tag:el.tagName,modal:true};
  const b=target.getBoundingClientRect();
  if(target.contains(el) && vis(el) && !el.closest('button,a,[role=button],[disabled],[aria-disabled=true]') &&
     arguments[0]===Math.floor(b.x)+Math.floor(Math.ceil(b.width)/2) &&
     arguments[1]===Math.floor(b.y)+Math.floor(Math.ceil(b.height)/2)) return {hit:'button'};
  const r=el.getBoundingClientRect();
  return {hit:'other', tag:el.tagName, full:r.width>=innerWidth*.95 && r.height>=innerHeight*.95,
    fixed:getComputedStyle(el).position==='fixed'}; })()
"""

# 只记录已通过授权子框复核的弹层根节点；iframe 消失后仅允许关闭这个根节点。
DIALOG_ROOT_JS = r"""
return (() => { function vis(e){ if(!e) return false; const s=getComputedStyle(e), r=e.getBoundingClientRect();
  return s.display!=='none' && s.visibility==='visible' && r.width>0 && r.height>0
    && (!e.checkVisibility || e.checkVisibility({opacityProperty:true,visibilityProperty:true})); }
  const f=arguments[0];
  const sel='[role=dialog],[aria-modal=true],dialog[open],.el-dialog,.login-dialog,.login-modal';
  if(!f || !f.isConnected) return null;
  const root=f.closest(sel);
  return root && vis(root) ? root : null; })()
"""

CLOSE_DIALOG_BTN_JS = _ACCOUNT_JS + r"""
  if(challenge) return 'security_check';
  if(account(true)!==true) return 'waiting';
  const sel='[role=dialog],[aria-modal=true],dialog[open],.el-dialog,.login-dialog,.login-modal';
  const allFrames=visible('iframe');
  const frames=allFrames.filter(f=>{
    try { const u=new URL(f.src); return u.protocol==='https:' &&
      ['graph.qq.com','xui.ptlogin2.qq.com','ssl.ptlogin2.qq.com','qr.qq.com'].includes(u.hostname); }
    catch { return false; }
  });
  if(allFrames.length!==frames.length) return 'waiting';
  const dialogs=visible(sel);
  const root=arguments[0], allow=arguments[1]===true;
  let dialog=null;
  if(dialogs.length){
    if(frames.length){
      if(frames.length!==1 || dialogs.some(d=>!d.contains(frames[0]))) return 'waiting';
      dialog=frames[0].closest(sel);
      if(!dialog || !vis(dialog)) return 'waiting';
      if(root && root!==dialog) return 'waiting';
    } else {
      // 授权 iframe 已消失：只关闭此前复核确认、当前唯一且可见的同一个根节点。
      if(dialogs.length!==1 || !root || !root.isConnected || !vis(root) || dialogs[0]!==root) return 'waiting';
      dialog=root;
    }
  } else {
    return frames.length ? 'waiting' : 'clear';
  }
  if(!allow) return 'waiting';
  const btn=dialog.querySelector('.el-dialog__headerbtn,button[aria-label="关闭"],button[aria-label="Close"],.close-btn,.icon-close');
  if(!vis(btn) || btn.closest('[disabled],[aria-disabled=true]')) return 'waiting';
  const r=btn.getBoundingClientRect(), top=document.elementFromPoint(r.x+r.width/2,r.y+r.height/2);
  if(!top || !btn.contains(top)) return 'waiting';
  btn.click(); return 'closing'; })()
"""
