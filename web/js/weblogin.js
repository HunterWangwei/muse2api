/* ================= 方式四：网页直接登录导入 ================= */
let _wlSessionId = '';
let _wlPollTimer = null;

function renderWebLoginAccountSelect(){
  const sel = $('wlAccountSel');
  if (!sel) return;
  const prev = sel.value;
  const list = (typeof accounts !== 'undefined' && Array.isArray(accounts)) ? accounts : [];
  const opts = [`<option value="">${LANG === 'en' ? 'New account (add to pool)' : '新建账号（自动添加到账号池）'}</option>`];
  const now = Math.floor(Date.now() / 1000);
  for (const a of list) {
    const tags = [];
    if (a.ok === false) tags.push(LANG === 'en' ? 'Error' : '异常');
    if (a.expires_at && a.expires_at <= now) tags.push(LANG === 'en' ? 'Expired' : '已过期');
    if (a.proxy && a.proxy.server) tags.push(LANG === 'en' ? 'Proxy' : '已绑定代理');
    const suffix = tags.length ? ` [${tags.join('/')}]` : '';
    opts.push(`<option value="${esc(a.id)}">${esc((a.label || a.id) + suffix)}</option>`);
  }
  sel.innerHTML = opts.join('');
  if (prev && Array.from(sel.options).some(o => o.value === prev)) sel.value = prev;
  onWebLoginAccountChange();
}

function onWebLoginAccountChange(){
  const accId = ($('wlAccountSel')?.value || '').trim();
  const proxySel = $('wlProxySel');
  if (proxySel && proxySel.options && proxySel.options.length > 0) {
    proxySel.options[0].textContent = accId
      ? (LANG === 'en' ? 'Inherit bound proxy / default network' : '沿用该账号已绑定代理 / 默认网络')
      : (LANG === 'en' ? 'Default network (no proxy)' : '默认网络（不使用代理）');
  }
  const list = (typeof accounts !== 'undefined' && Array.isArray(accounts)) ? accounts : [];
  const acc = accId ? list.find(a => a.id === accId) : null;
  if ($('wlLabel')) {
    $('wlLabel').placeholder = acc
      ? (LANG === 'en' ? `Keep "${acc.label || acc.id}"` : `留空保持「${acc.label || acc.id}」`)
      : (LANG === 'en' ? 'e.g. muse-web-01 (auto if empty)' : '例如 muse-web-01（留空自动生成）');
  }
  if ($('wlGroups')) {
    const gTxt = acc && Array.isArray(acc.groups) && acc.groups.length ? acc.groups.join(', ') : '';
    $('wlGroups').placeholder = gTxt
      ? (LANG === 'en' ? `Keep: ${gTxt}` : `留空沿用：${gTxt}`)
      : (LANG === 'en' ? 'e.g. vip, us-node' : '例如 vip, us-node');
  }
}

function renderWebLoginProxySelect(){
  const sel = $('wlProxySel');
  if (!sel) return;
  const prev = sel.value;
  const accId = ($('wlAccountSel')?.value || '').trim();
  const list = (typeof _proxies !== 'undefined' && Array.isArray(_proxies)) ? _proxies : [];
  const defText = accId
    ? (LANG === 'en' ? 'Inherit bound proxy / default network' : '沿用该账号已绑定代理 / 默认网络')
    : (LANG === 'en' ? 'Default network (no proxy)' : '默认网络（不使用代理）');
  const opts = [`<option value="">${defText}</option>`];
  for (const p of list) {
    if (p.enabled === false) continue;
    const srv = p.proxy?.server || '';
    const text = srv ? `${p.name} (${srv})` : p.name;
    opts.push(`<option value="${esc(p.id)}">${esc(text)}</option>`);
  }
  sel.innerHTML = opts.join('');
  if (prev && Array.from(sel.options).some(o => o.value === prev)) sel.value = prev;
  const vn = $('wlViewerNote');
  if (vn) vn.style.display = (typeof currentRole !== 'undefined' && currentRole === 'viewer') ? '' : 'none';
}

function resetWebLoginUi(){
  if (_wlPollTimer) { clearTimeout(_wlPollTimer); _wlPollTimer = null; }
  _wlSessionId = '';
  if (_poolReloginTimer) { clearTimeout(_poolReloginTimer); _poolReloginTimer = null; }
  _poolReloginSid = '';
  _poolReloginUrl = '';
  _poolReloginLabel = '';
  if ($('poolReloginStrip')) { $('poolReloginStrip').style.display = 'none'; $('poolReloginStrip').innerHTML = ''; }
  if ($('wlLinkBox')) $('wlLinkBox').style.display = 'none';
  if ($('wlLinkUrl')) $('wlLinkUrl').value = '';
  if ($('wlOpenLink')) $('wlOpenLink').href = '#';
  if ($('wlStatusBox')) $('wlStatusBox').innerHTML = '';
  if ($('btnCancelWebLogin')) $('btnCancelWebLogin').style.display = 'none';
  if ($('btnStartWebLogin')) {
    $('btnStartWebLogin').disabled = false;
    $('btnStartWebLogin').textContent = LANG === 'en' ? '🚀 Create Link & Open Login Page' : '🚀 生成导入链接并打开登录页';
  }
}

function _renderWebLoginStatus(s){
  const box = $('wlStatusBox');
  if (!box || !s) return;
  const ttl = Math.max(0, Number(s.ttl_left || 0));
  const mm = String(Math.floor(ttl / 60)).padStart(2, '0');
  const ss = String(ttl % 60).padStart(2, '0');
  if (s.status === 'imported' && s.result) {
    const r = s.result;
    box.innerHTML = `<span class="badge ok">${LANG === 'en' ? '✓ Auto-imported' : '✓ 已自动导入'}</span> ` +
      `<b>${esc(r.label || '')}</b> (<code class="mono">${esc(r.id || '')}</code>) · ` +
      `${LANG === 'en' ? 'Cookies' : 'Cookie'}: <b>${esc(r.cookie_count || 0)}</b>` +
      (r.one_tap_ready ? ` · <span style="color:var(--ok)">${LANG === 'en' ? 'One-Tap ready' : '免密续签已就绪'}</span>` : '');
  } else if (s.status === 'ready' || s.status === 'starting') {
    box.innerHTML = `<span class="badge warn">${LANG === 'en' ? 'Waiting for login' : '等待网页登录'}</span> ` +
      `<span class="mono">${mm}:${ss}</span> · ${LANG === 'en' ? 'Finish login in the opened tab to auto-import.' : '请在打开的登录页完成登录，成功后将自动入库。'}`;
  } else if (s.status === 'importing') {
    box.innerHTML = `<span class="badge warn">${LANG === 'en' ? 'Verifying & importing…' : '正在验证并导入…'}</span>`;
  } else {
    box.innerHTML = `<span class="badge bad">${esc(s.status || 'stopped')}</span> ${esc(s.error || '')}`;
  }
}

function _renderActiveWebLoginSessions(sessions){
  const box = $('wlActiveSessionsList');
  if (!box) return;
  if (!Array.isArray(sessions) || !sessions.length) {
    box.textContent = LANG === 'en' ? 'No active sessions' : '暂无活跃会话';
    return;
  }
  const terminal = new Set(['imported', 'cancelled', 'expired', 'error']);
  const rows = sessions.map(s => {
    const ttl = Math.max(0, Number(s.ttl_left || 0));
    const mm = String(Math.floor(ttl / 60)).padStart(2, '0');
    const ss = String(ttl % 60).padStart(2, '0');
    const isTerm = terminal.has(s.status);
    const badgeCls = s.status === 'imported' ? 'ok' : (isTerm ? 'mute' : 'warn');
    const title = s.label || s.account_id || s.id || '';
    const px = s.proxy_label ? ` · ${esc(s.proxy_label)}` : '';
    const cancelBtn = isTerm ? '' : ` <button type="button" class="ghost mini" onclick="cancelWebLoginSessionById('${esc(s.id)}')">${LANG === 'en' ? 'Cancel' : '取消'}</button>`;
    return `<div style="display:flex;align-items:center;justify-content:space-between;gap:8px;padding:4px 0;border-bottom:1px dashed var(--line);flex-wrap:wrap">` +
      `<span><span class="badge ${badgeCls}">${esc(s.status || '')}</span> <b class="mono">${esc(title)}</b> <span class="mono" style="color:var(--muted)">${esc(s.id || '')}</span>${px}</span>` +
      `<span><span class="mono" style="color:var(--muted)">${isTerm ? '' : `${mm}:${ss}`}</span>${cancelBtn}</span></div>`;
  });
  box.innerHTML = rows.join('');
}

async function loadActiveWebLoginSessions(){
  const box = $('wlActiveSessionsList');
  if (!box) return;
  if (typeof currentRole !== 'undefined' && currentRole === 'viewer') return;
  try{
    const d = await api('/admin/login-sessions');
    _renderActiveWebLoginSessions(d && d.sessions ? d.sessions : []);
  }catch(_e){
    // Leave existing list intact on transient errors or unauthenticated initial load.
  }
}

async function cancelWebLoginSessionById(sid){
  if (!sid) return;
  try{
    await api('/admin/login-sessions/' + encodeURIComponent(sid), {method: 'DELETE'});
    toast('已取消指定登录会话', 'ok');
    if (sid === _wlSessionId) resetWebLoginUi();
    loadActiveWebLoginSessions();
  }catch(e){
    toast('取消失败：' + e.message, 'bad');
  }
}

async function pollWebLoginSession(sid, myGen, errCount = 0){
  if (!sid || sid !== _wlSessionId) return;
  if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
  let nextErr = errCount;
  try{
    const d = await api('/admin/login-sessions/' + encodeURIComponent(sid));
    if (sid !== _wlSessionId || (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen)) return;
    nextErr = 0;
    const s = d && d.session;
    if (!s) return;
    _renderWebLoginStatus(s);
    if (s.status === 'imported') {
      _wlPollTimer = null;
      _wlSessionId = '';
      if ($('btnCancelWebLogin')) $('btnCancelWebLogin').style.display = 'none';
      if ($('btnStartWebLogin')) $('btnStartWebLogin').disabled = false;
      const msg = (s.result && s.result.deduplicated)
        ? `✓ 已识别为同一账户，已自动原位更新：${s.result?.label || s.result?.id || ''}`
        : `✓ 网页登录导入成功：${s.result?.label || s.result?.id || ''}`;
      toast(msg, 'ok');
      if (typeof loadPool === 'function') loadPool();
      loadActiveWebLoginSessions();
      return;
    }
    if (['cancelled', 'expired', 'error'].includes(s.status)) {
      _wlPollTimer = null;
      _wlSessionId = '';
      if ($('btnCancelWebLogin')) $('btnCancelWebLogin').style.display = 'none';
      if ($('btnStartWebLogin')) $('btnStartWebLogin').disabled = false;
      loadActiveWebLoginSessions();
      return;
    }
  }catch(e){
    if (sid !== _wlSessionId || (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen)) return;
    nextErr = errCount + 1;
    const msg = String((e && e.message) || '');
    if (/HTTP (401|403|404|410)\b/i.test(msg) || nextErr >= 5) {
      _wlPollTimer = null;
      _wlSessionId = '';
      if ($('btnCancelWebLogin')) $('btnCancelWebLogin').style.display = 'none';
      if ($('btnStartWebLogin')) $('btnStartWebLogin').disabled = false;
      if ($('wlStatusBox')) {
        $('wlStatusBox').innerHTML = `<span class="badge bad">${LANG === 'en' ? 'Stopped' : '已停止'}</span> ` +
          `${LANG === 'en' ? 'Session ended or expired; please generate a new link.' : '登录会话已结束或已失效，请重新生成导入链接。'}`;
      }
      loadActiveWebLoginSessions();
      return;
    }
  }
  _wlPollTimer = setTimeout(() => pollWebLoginSession(sid, myGen, nextErr), 2000);
}

async function startWebLoginImport(){
  const btn = $('btnStartWebLogin');
  if (!btn || btn.disabled) return;
  const myGen = typeof _sessionGen !== 'undefined' ? _sessionGen : 0;
  const account_id = ($('wlAccountSel')?.value || '').trim();
  const label = ($('wlLabel')?.value || '').trim();
  const proxy_id = ($('wlProxySel')?.value || '').trim();
  const groups = ($('wlGroups')?.value || '').split(/[,，;；\s]+/).map(s => s.trim().toLowerCase()).filter(Boolean);
  const payload = {};
  if (account_id) payload.account_id = account_id;
  if (label) payload.label = label;
  if (proxy_id) payload.proxy_id = proxy_id;
  if (groups.length) payload.groups = groups;
  btn.disabled = true;
  btn.textContent = LANG === 'en' ? 'Starting browser session…' : '正在启动隔离登录会话…';
  try{
    const r = await api('/admin/login-sessions', {method: 'POST', body: JSON.stringify(payload)});
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    if (_wlPollTimer) { clearTimeout(_wlPollTimer); _wlPollTimer = null; }
    const s = r.session || {};
    _wlSessionId = s.id || '';
    const rel = r.import_path || ('/login-import/' + encodeURIComponent(r.token || ''));
    const url = /^https?:\/\//i.test(r.import_url || '') ? r.import_url : (location.origin + rel);
    if ($('wlLinkUrl')) $('wlLinkUrl').value = url;
    if ($('wlOpenLink')) $('wlOpenLink').href = url;
    if ($('wlLinkBox')) $('wlLinkBox').style.display = 'block';
    if ($('btnCancelWebLogin')) $('btnCancelWebLogin').style.display = _wlSessionId ? '' : 'none';
    _renderWebLoginStatus(s);
    loadActiveWebLoginSessions();
    const win = window.open(url, '_blank', 'noopener,noreferrer');
    if (!win) {
      toast('浏览器拦截了新标签弹窗，请点击下方「打开登录导入页」链接', 'warn');
    } else if (r.inherited_proxy) {
      toast('已沿用目标账号代理并打开网页登录导入页', 'ok');
    } else {
      toast('已生成并打开网页登录导入页，登录后将自动入库', 'ok');
    }
    if (_wlSessionId) {
      _wlPollTimer = setTimeout(() => pollWebLoginSession(_wlSessionId, myGen), 2000);
    }
  }catch(e){
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    toast('启动网页登录导入失败：' + e.message, 'bad');
  }finally{
    if (typeof _sessionGen === 'undefined' || _sessionGen === myGen) {
      btn.disabled = false;
      btn.textContent = LANG === 'en' ? '🚀 Create Link & Open Login Page' : '🚀 生成导入链接并打开登录页';
    }
  }
}

async function cancelWebLoginImport(){
  const sid = _wlSessionId;
  if (!sid) return;
  const btn = $('btnCancelWebLogin');
  if (btn && btn.disabled) return;
  const myGen = typeof _sessionGen !== 'undefined' ? _sessionGen : 0;
  if (btn) btn.disabled = true;
  try{
    await api('/admin/login-sessions/' + encodeURIComponent(sid), {method: 'DELETE'});
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    toast('已取消当前网页登录会话', 'ok');
    resetWebLoginUi();
    loadActiveWebLoginSessions();
  }catch(e){
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    toast('取消失败：' + e.message, 'bad');
  }finally{
    if (btn && (typeof _sessionGen === 'undefined' || _sessionGen === myGen)) {
      btn.disabled = false;
    }
  }
}

function copyWebLoginUrl(){
  if (typeof copyEl === 'function') copyEl('wlLinkUrl');
}

/* ================= 账号池一键网页重登录（原位更新） ================= */
let _poolReloginSid = '';
let _poolReloginTimer = null;
let _poolReloginUrl = '';
let _poolReloginLabel = '';

function hidePoolReloginStrip(){
  if (_poolReloginTimer) { clearTimeout(_poolReloginTimer); _poolReloginTimer = null; }
  _poolReloginSid = '';
  _poolReloginUrl = '';
  _poolReloginLabel = '';
  const strip = $('poolReloginStrip');
  if (strip) {
    strip.style.display = 'none';
    strip.innerHTML = '';
  }
}

function copyPoolReloginUrl(){
  if (_poolReloginUrl && typeof copyText === 'function') {
    copyText(_poolReloginUrl);
  }
}

function _renderPoolReloginStrip(s, inheritedProxy){
  const strip = $('poolReloginStrip');
  if (!strip || !s) return;
  const isEn = LANG === 'en';
  const ttl = Math.max(0, Number(s.ttl_left || 0));
  const mm = String(Math.floor(ttl / 60)).padStart(2, '0');
  const ss = String(ttl % 60).padStart(2, '0');
  const label = _poolReloginLabel || s.label || s.account_id || '';
  const pxBadge = inheritedProxy
    ? ` <span class="badge info">${isEn ? 'Inherited proxy' : '已沿用原代理'}</span>`
    : '';
  if (s.status === 'error') {
    strip.innerHTML = `<div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap">` +
      `<span><span class="badge bad">${isEn ? 'Re-login failed' : '重登录失败'}</span> <b>${esc(label)}</b> · ${esc(s.error || '')}</span>` +
      `<button type="button" class="ghost mini" onclick="hidePoolReloginStrip()">${isEn ? 'Close' : '关闭'}</button></div>`;
    strip.style.display = '';
    return;
  }
  const safeHref = /^https?:\/\//i.test(_poolReloginUrl) || _poolReloginUrl.startsWith('/') ? esc(_poolReloginUrl) : '#';
  strip.innerHTML = `<div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap">` +
    `<span><span class="badge warn">${s.status === 'importing' ? (isEn ? 'Verifying…' : '正在验证…') : (isEn ? 'Waiting for re-login' : '等待网页重登录')}</span> ` +
    `<b>${esc(label)}</b>${pxBadge} <span class="mono" style="color:var(--muted)">${mm}:${ss}</span></span>` +
    `<span style="display:flex;gap:6px;flex-wrap:wrap;align-items:center">` +
    `<a class="btnlike" style="padding:4px 8px;font-size:11px" href="${safeHref}" target="_blank" rel="noopener noreferrer">${isEn ? 'Open login page ↗' : '打开登录页 ↗'}</a>` +
    `<button type="button" class="ghost mini" onclick="copyPoolReloginUrl()">${isEn ? 'Copy link' : '复制链接'}</button>` +
    `<button type="button" class="danger mini" onclick="cancelPoolRelogin()">${isEn ? 'Cancel' : '取消'}</button>` +
    `</span></div>`;
  strip.style.display = '';
}

async function pollPoolRelogin(sid, myGen, inheritedProxy, errCount = 0){
  if (!sid || sid !== _poolReloginSid) return;
  if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
  let nextErr = errCount;
  try{
    const d = await api('/admin/login-sessions/' + encodeURIComponent(sid));
    if (sid !== _poolReloginSid || (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen)) return;
    nextErr = 0;
    const s = d && d.session;
    if (!s) return;
    if (s.status === 'imported') {
      const label = (s.result && s.result.label) || _poolReloginLabel || sid;
      hidePoolReloginStrip();
      toast(`✓ 已自动更新账号「${label}」的 Cookie（未重复导入）`, 'ok');
      if (typeof loadPool === 'function') loadPool();
      loadActiveWebLoginSessions();
      return;
    }
    if (s.status === 'error') {
      if (_poolReloginTimer) { clearTimeout(_poolReloginTimer); _poolReloginTimer = null; }
      _poolReloginSid = '';
      _renderPoolReloginStrip(s, inheritedProxy);
      toast('网页重登录失败：' + (s.error || ''), 'bad');
      loadActiveWebLoginSessions();
      return;
    }
    if (s.status === 'cancelled' || s.status === 'expired') {
      const expired = s.status === 'expired';
      hidePoolReloginStrip();
      if (expired) toast('网页重登录会话已过期，请重新点击「重登录」', 'warn');
      loadActiveWebLoginSessions();
      return;
    }
    _renderPoolReloginStrip(s, inheritedProxy);
  }catch(e){
    if (sid !== _poolReloginSid || (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen)) return;
    nextErr = errCount + 1;
    const msg = String((e && e.message) || '');
    if (/HTTP (401|403|404|410)\b/i.test(msg) || nextErr >= 5) {
      hidePoolReloginStrip();
      return;
    }
  }
  _poolReloginTimer = setTimeout(() => pollPoolRelogin(sid, myGen, inheritedProxy, nextErr), 2000);
}

async function startAccountWebRelogin(aid){
  if (!aid) return;
  const myGen = typeof _sessionGen !== 'undefined' ? _sessionGen : 0;
  const acc = (typeof accounts !== 'undefined' && Array.isArray(accounts))
    ? accounts.find(a => String(a.id) === String(aid))
    : null;
  const targetLabel = acc ? (acc.label || acc.id) : String(aid);
  try{
    const r = await api('/admin/login-sessions', {
      method: 'POST',
      body: JSON.stringify({account_id: String(aid)}),
    });
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    if (_poolReloginTimer) { clearTimeout(_poolReloginTimer); _poolReloginTimer = null; }
    const s = r.session || {};
    _poolReloginSid = s.id || '';
    _poolReloginLabel = targetLabel;
    const rel = r.import_path || ('/login-import/' + encodeURIComponent(r.token || ''));
    _poolReloginUrl = /^https?:\/\//i.test(r.import_url || '') ? r.import_url : (location.origin + rel);
    const inherited = Boolean(r.inherited_proxy);
    _renderPoolReloginStrip(s, inherited);
    loadActiveWebLoginSessions();
    const win = window.open(_poolReloginUrl, '_blank', 'noopener,noreferrer');
    if (!win) {
      toast('浏览器拦截了新标签弹窗，请点击账号池上方「打开登录页」', 'warn');
    } else if (inherited) {
      toast('已沿用该账号代理并打开 muse.ai 重登录页', 'ok');
    } else {
      toast('已打开 muse.ai 网页重登录页，登录后将自动覆写原账号 Cookie', 'ok');
    }
    if (_poolReloginSid) {
      _poolReloginTimer = setTimeout(() => pollPoolRelogin(_poolReloginSid, myGen, inherited), 2000);
    }
  }catch(e){
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    toast('启动网页重登录失败：' + e.message, 'bad');
  }
}

async function cancelPoolRelogin(){
  const sid = _poolReloginSid;
  if (!sid) {
    hidePoolReloginStrip();
    return;
  }
  try{
    await api('/admin/login-sessions/' + encodeURIComponent(sid), {method: 'DELETE'});
    hidePoolReloginStrip();
    toast('已取消当前网页重登录会话', 'ok');
    loadActiveWebLoginSessions();
  }catch(e){
    toast('取消失败：' + e.message, 'bad');
  }
}
