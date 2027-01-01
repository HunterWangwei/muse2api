async function loadPoolCapacity(){
  const strip = $('poolCapacityStrip');
  if (!strip) return;
  try{
    const cap = await api('/admin/pool/capacity');
    renderPoolCapacity(cap);
  }catch(_e){
    strip.style.display = 'none';
  }
}

function renderPoolCapacity(cap){
  const strip = $('poolCapacityStrip');
  if (!strip || !cap || typeof cap !== 'object') return;
  const isEn = LANG === 'en';
  const parts = [];
  if (cap.concurrency && cap.concurrency.limit) {
    parts.push(`<span class="badge info">${isEn ? 'Concurrency' : '并发'}: ${esc(cap.concurrency.in_use || 0)} / ${esc(cap.concurrency.limit)}</span>`);
  }
  parts.push(`<span class="badge ${cap.chat_ready > 0 ? 'ok' : 'bad'}">${isEn ? 'Chat/Image ready' : '对话/生图可用'}: ${esc(cap.chat_ready || 0)}</span>`);
  parts.push(`<span class="badge ${cap.video_ready > 0 ? 'ok' : 'warn'}">${isEn ? 'Video ready' : '视频可用'}: ${esc(cap.video_ready || 0)}</span>`);
  parts.push(`<span class="badge info">${isEn ? '24h video slots' : '24h 视频余量'}: ${esc(cap.video_slots_remaining || 0)} / ${esc(cap.video_slots_total || 0)}</span>`);
  const blocked = (Number(cap.video_cooldown_count || 0) + Number(cap.circuit_open_count || 0));
  if (blocked > 0) {
    parts.push(`<span class="badge warn">${isEn ? 'Cooldown/Circuit' : '冷却/熔断'}: ${esc(blocked)}</span>`);
  }
  if (cap.next_recovery_at) {
    const dt = new Date(Number(cap.next_recovery_at) * 1000);
    const hhmm = `${String(dt.getHours()).padStart(2, '0')}:${String(dt.getMinutes()).padStart(2, '0')}`;
    parts.push(`<span class="mono" style="color:var(--muted)">${isEn ? 'Next recovery' : '下次恢复'}: ${esc(hhmm)}</span>`);
  }
  if (Array.isArray(cap.groups) && cap.groups.length) {
    const grpBadges = cap.groups.slice(0, 6).map(g =>
      `<span class="badge mute">${esc(g.group)}: ${esc(g.chat_ready || 0)}/${esc(g.video_ready || 0)}</span>`
    ).join('');
    parts.push(grpBadges);
  }
  strip.innerHTML = parts.join('');
  strip.style.display = 'flex';
}

/* ================= 额度显示 ================= */
function fmtCooldownLeft(sec){
  const s = Math.max(0, Number(sec) || 0);
  if (s < 60) return '<1m';
  const h = Math.floor(s / 3600);
  const m = Math.ceil((s % 3600) / 60);
  return h > 0 ? `${h}h${m}m` : `${m}m`;
}
function videoUsageLine(a){
  if (a.video_24h_count == null) return '';
  const cnt = Number(a.video_24h_count || 0);
  const cls = cnt >= 30 ? 'color:var(--bad)' : cnt >= 20 ? 'color:var(--warn)' : 'color:var(--muted)';
  const nextStr = a.video_next_slot_at ? `\n最早一条将于 ${fmtTime(Number(a.video_next_slot_at))} 滚出24h窗口` : '';
  return `<div class="mono" style="font-size:11px;margin-top:2px;${cls}" title="${esc('近24小时滚动视频完成数' + nextStr)}">24h视频: ${cnt}条</div>`;
}
function quotaBadge(a){
  const q = a.quota;
  const vline = videoUsageLine(a);
  if (!q || !q.found){
    return '<span class="badge mute" title="还没查过。点「操作」里的「额度」实时查询">未查</span>' + vline;
  }
  const pct = (q.weekly_used_pct != null) ? q.weekly_used_pct : null;
  const cls = pct == null ? 'info' : pct < 50 ? 'ok' : pct < 80 ? 'warn' : 'bad';
  const plan = (q.plan || '').replace(/\s*plan\s*$/i, '') || '—';
  let title = `计划：${q.plan || '?'}`;
  if (q.weekly_reset) title += `\n周限额重置：${q.weekly_reset}`;
  if (pct != null) title += `\n周用量：已用 ${pct}%`;
  if (q.extra_left) title += `\n额外代币：剩 ${q.extra_left}（已用 ${q.extra_used_pct ?? '?'}%）`;
  if (q.checked_at) title += `\n查询时间：${fmtTime(q.checked_at)}`;
  if (q.checked_at && Date.now()/1000 - q.checked_at > 3600) title += '\n额度数据已超过 1 小时，需重新查询';
  const main = pct != null ? `${plan} · 已用 ${pct}%` : plan;
  const age = q.checked_at ? `<div class="mono" style="font-size:10px;color:var(--muted);margin-top:2px">查询 ${ago(q.checked_at)}</div>` : '';
  const sub = (q.extra_left ? `<div class="mono" style="font-size:11px;color:var(--muted);margin-top:2px">+${esc(q.extra_left)}</div>` : '') + age;
  return `<span class="badge ${cls}" title="${esc(title)}">${esc(main)}</span>${sub}${vline}`;
}

async function queryQuota(aid, btn){
  const origHtml = btn ? btn.innerHTML : '';
  if (btn){ btn.disabled = true; btn.textContent = '查询中…'; }
  const myGen = typeof _sessionGen !== 'undefined' ? _sessionGen : 0;
  try{
    const q = await api(`/admin/accounts/${encodeURIComponent(aid)}/quota`, {method:'POST'});
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    if (q.found){
      const extra = q.extra_left ? `，额外剩 ${q.extra_left}` : '';
      toast(`额度：${q.plan || '?'}，周用量已用 ${q.weekly_used_pct ?? '?'}%${extra}`, 'ok');
    }else{
      toast('设置面板里没有读到额度数据（可能是页面结构变了）', 'warn');
    }
    loadPool();
  }catch(e){
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    toast('额度查询失败：' + e.message, 'bad');
  }finally{
    if (btn){ btn.disabled = false; btn.innerHTML = origHtml; }
  }
}

/* ================= 有效期显示 ================= */
function expiryBadge(a){
  const ts = a && a.expires_at;
  if (!ts) return '<span class="badge mute" title="未记录有效期">未知</span>';
  const nowSec = Math.floor(Date.now() / 1000);
  const est = a.expires_estimated
    ? '（按 hatch_vml 约 2 天寿命推算，未取到精确 expires）'
    : '（VM 租约 / 登录会话实测最早到期时间）';
  let tip = `当前租约到期：${fmtTime(ts)}${est}`;
  if (a.sess_expires_at) tip += `\n登录会话 (hatch_sess)：${fmtTime(a.sess_expires_at)}`;
  if (a.onetap_expires_at) tip += `\n免密续签令牌 (One-Tap)：${fmtTime(a.onetap_expires_at)}`;
  else if (a.one_tap_ready) tip += `\n免密续签令牌 (One-Tap)：已就绪`;
  const left = ts - nowSec;
  if (left <= 0) return `<span class="badge bad" title="${esc(tip)}">已过期</span>`;
  const days = left / 86400;
  const txt = days >= 1
    ? `剩 ${days >= 10 ? Math.round(days) : days.toFixed(1)} 天`
    : `剩 ${Math.max(1, Math.floor(left / 3600))} 小时`;
  const cls = days < 1 ? 'bad' : (days < 1.5 && !a.one_tap_ready) ? 'warn' : 'ok';
  let sub = '';
  if (a.sess_expires_at){
    const sDays = Math.max(0, Math.round((a.sess_expires_at - nowSec) / 86400));
    const ot = a.one_tap_ready ? ' · 免密✓' : '';
    sub = `<div class="mono" style="font-size:10px;color:var(--muted);margin-top:2px">会话 ${sDays}d${ot}</div>`;
  }
  return `<span class="badge ${cls}" title="${esc(tip)}">${txt}</span>${sub}`;
}

/* ================= 账号池 ================= */
let accounts = [];

function proxyStatus(account){
  if (!account.proxy) return '';
  const status = account.proxy_status;
  const label = !status?.checked_at ? '代理未测试'
    : status.proxy_reachable === true ? '代理已连通'
    : status.proxy_reachable === false ? '代理未通过' : '代理未确认';
  const title = status?.checked_at ? fmtTime(status.checked_at) : '';
  return '<div class="proxy-summary" title="' + esc(title) + '">' + esc(t(label)) + '</div>';
}

async function loadPool(){
  const myGen = typeof _sessionGen !== 'undefined' ? _sessionGen : 0;
  try{
    const d = await api('/admin/accounts');
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    accounts = d.accounts || [];
    const st = d.stats || {};
    $('sTotal').textContent = st.total ?? accounts.length;
    $('sOk').textContent    = st.healthy ?? 0;
    $('sBad').textContent   = st.error ?? 0;
    $('sDis').textContent   = st.disabled ?? 0;
    $('poolCount').textContent = accounts.length;
    $('pAcc').className = 'pill ' + (accounts.length ? 'on' : 'off');
    $('pAcc').innerHTML = `<span class="led"></span>账号 <b>${accounts.length}</b>`;

    // 快过期 / 已过期提醒。hatch_vml 只有约 2 天寿命，且不会因为使用而延长，
    // 所以这里是刚需提醒，不是锦上添花。
    const now = Math.floor(Date.now() / 1000);
    const soon = accounts.filter(a => a.enabled && a.expires_at &&
                                      a.expires_at - now < 12 * 3600);
    const bar = $('expWarn');
    if (soon.length){
      const deadList = soon.filter(a => a.expires_at <= now);
      const expiringList = soon.filter(a => a.expires_at > now);
      const dead = deadList.length;
      const fmtNames = list => list.slice(0, 4).map(a => esc(a.label)).join('、') +
                               (list.length > 4 ? ` 等 ${list.length} 个` : '');
      const names = fmtNames(expiringList.length ? expiringList : soon);
      const firstTarget = deadList[0] || expiringList[0];
      const isViewerExp = typeof currentRole !== 'undefined' && currentRole === 'viewer';
      const reloginBtn = (!isViewerExp && firstTarget)
        ? ` <button type="button" class="primary mini" style="margin-left:8px" onclick="startAccountWebRelogin(decodeURIComponent('${encodeURIComponent(String(firstTarget.id))}'))">${LANG === 'en' ? `🔄 Re-login (${esc(firstTarget.label || firstTarget.id)})` : `🔄 一键网页重登（${esc(firstTarget.label || firstTarget.id)}）`}</button>`
        : '';
      $('expWarnText').innerHTML = (dead
        ? `⚠️ <b>${dead} 个账号已过期</b>，${expiringList.length ? `另有 ${expiringList.length} 个即将过期（${names}）` : fmtNames(deadList)}。` +
          `过期的账号无法生成，请重新登录一次（约 30 秒）。`
        : `⏳ <b>${names}</b> 的有效期不足 12 小时。muse.ai 的会话约 2 天到期且不会因使用而延长，` +
          `建议现在重新登录一次，避免生成时突然失败。`) + reloginBtn;
      bar.style.display = '';
    }else{
      bar.style.display = 'none';
    }

    const grpSel = $('poolGroupFilter');
    if (grpSel) {
      const prevGrp = grpSel.value;
      const allGrps = Array.from(new Set(accounts.flatMap(a => Array.isArray(a.groups) ? a.groups : []))).sort();
      grpSel.innerHTML = '<option value="">全部分组</option>' +
        allGrps.map(g => `<option value="${esc(g)}">${esc(g)}</option>`).join('');
      if (prevGrp && allGrps.includes(prevGrp)) grpSel.value = prevGrp;
    }
    const disabledReadyCount = accounts.filter(a => !a.enabled && (a.cookie_count || 0) > 0).length;
    const enAllBtn = $('btnEnableAllAccs');
    if (enAllBtn) {
      enAllBtn.style.display = disabledReadyCount > 0 ? '' : 'none';
      enAllBtn.textContent = (LANG === 'en' ? `Enable all (${disabledReadyCount})` : `启用全部 (${disabledReadyCount})`);
    }
    const errorCount = accounts.filter(a => a.enabled && a.ok === false).length;
    const disErrBtn = $('btnDisableErrorAccs');
    const recErrBtn = $('btnRecoverErrorAccs');
    if (disErrBtn) {
      disErrBtn.style.display = errorCount > 0 ? '' : 'none';
      disErrBtn.textContent = (LANG === 'en' ? `Disable errors (${errorCount})` : `禁用异常 (${errorCount})`);
    }
    if (recErrBtn) {
      recErrBtn.style.display = errorCount > 0 ? '' : 'none';
      recErrBtn.textContent = (LANG === 'en' ? `Recover errors (${errorCount})` : `尝试恢复异常 (${errorCount})`);
    }
    const circuitCount = accounts.filter(a => a.enabled && a.circuit_open_left > 0).length;
    const clearCircBtn = $('btnClearAllCircuits');
    if (clearCircBtn) {
      clearCircBtn.style.display = circuitCount > 0 ? '' : 'none';
      clearCircBtn.textContent = (LANG === 'en' ? `Clear circuits (${circuitCount})` : `解除全部熔断 (${circuitCount})`);
    }
    const coolingCount = accounts.filter(a => a.enabled && a.video_cooldown_left > 0).length;
    const clearCoolBtn = $('btnClearAllCooldowns');
    if (clearCoolBtn) {
      clearCoolBtn.style.display = coolingCount > 0 ? '' : 'none';
      clearCoolBtn.textContent = (LANG === 'en' ? `Clear all cooldowns (${coolingCount})` : `解除全部冷却 (${coolingCount})`);
    }
    if (document.querySelector('#poolBody .more-menu.open')) {
      _poolRenderDeferred = true;
    } else {
      renderPool();
    }
    if (typeof loadPoolAdvisor === 'function') loadPoolAdvisor();
    if (typeof loadPoolCapacity === 'function') loadPoolCapacity();
    if (typeof renderWebLoginAccountSelect === 'function') renderWebLoginAccountSelect();
    if (typeof renderApiKeys === 'function') renderApiKeys();
  }catch(e){
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    $('poolBody').innerHTML = authOK === false
      ? '<tr><td colspan="10" class="empty">🔑 请先在右上角填入 API Key 并点「保存」</td></tr>'
      : `<tr><td colspan="10" class="empty">加载失败：${esc(e.message)}</td></tr>`;
  }
}

function bindPoolActions(){
  $('poolBody').querySelectorAll('input[type="checkbox"][data-toggle-acc]').forEach(chk => {
    chk.addEventListener('change', () => toggleAcc(decodeURIComponent(chk.dataset.toggleAcc), chk.checked));
  });
  $('poolBody').querySelectorAll('[data-pool-act]').forEach(btn => {
    btn.addEventListener('click', (ev) => {
      ev.stopPropagation();
      const id = decodeURIComponent(btn.dataset.aid || '');
      const acc = accounts.find(a => String(a.id) === id);
      const label = acc ? acc.label : id;
      const act = btn.dataset.poolAct;
      closeRowMenus();
      if (act === 'test') testAcc(id);
      else if (act === 'keepalive') keepaliveOne(id);
      else if (act === 'quota') queryQuota(id, btn);
      else if (act === 'proxy') openProxy(id);
      else if (act === 'rename') renameAcc(id, label);
      else if (act === 'groups') editGroups(id, acc ? (acc.groups || []) : []);
      else if (act === 'note') editNote(id, acc ? (acc.note || '') : '');
      else if (act === 'webrelogin') {
        if (typeof startAccountWebRelogin === 'function') startAccountWebRelogin(id);
      }
      else if (act === 'cookies') updateCookies(id);
      else if (act === 'cooldown') clearCooldown(id);
      else if (act === 'circuit') clearCircuit(id);
      else if (act === 'del') delAcc(id, label);
      else if (act === 'health') openAccHealth(id);
    });
  });
}

let _poolRenderDeferred = false;

async function clearCooldown(aid){
  try{
    await api(`/admin/accounts/${encodeURIComponent(aid)}/clear-cooldown`, {method:'POST'});
    toast('已解除该账号的视频冷却', 'ok');
    loadPool();
  }catch(e){
    toast('解除冷却失败：' + e.message, 'bad');
  }
}
function closeRowMenus(keepDeferred){
  document.querySelectorAll('.more-menu.open').forEach(m => m.classList.remove('open'));
  document.querySelectorAll('.more-trigger[aria-expanded="true"]').forEach(b => b.setAttribute('aria-expanded', 'false'));
  if (!keepDeferred && _poolRenderDeferred) {
    _poolRenderDeferred = false;
    renderPool();
  }
}
function toggleRowMenu(ev, btn){
  ev.stopPropagation();
  const menu = btn.nextElementSibling;
  const wasOpen = menu.classList.contains('open');
  closeRowMenus(!wasOpen);
  if (wasOpen) return;
  menu.classList.add('open');
  btn.setAttribute('aria-expanded', 'true');
  const r = btn.getBoundingClientRect();
  const mw = menu.offsetWidth || 142;
  const mh = menu.offsetHeight || 160;
  let left = r.right - mw;
  if (left < 8) left = 8;
  let top = r.bottom + 6;
  if (top + mh > window.innerHeight - 8) top = Math.max(8, r.top - mh - 6);
  menu.style.left = left + 'px';
  menu.style.top = top + 'px';
}
document.addEventListener('click', () => closeRowMenus());
document.addEventListener('keydown', e => { if (e.key === 'Escape') closeRowMenus(); });
window.addEventListener('scroll', () => closeRowMenus(), true);

async function addAccount(fromManual){
  const labelEl = $(fromManual ? 'mLabel' : 'newLabel');
  const ckEl    = $(fromManual ? 'mCookie' : 'newCookie');
  const label = labelEl.value.trim();
  const raw = ckEl.value.trim();
  if (!raw) return toast('请先粘贴 Cookie', 'warn');
  const lines = raw.split('\n').map(s => s.trim()).filter(Boolean);
  const looksJsonObj = raw.startsWith('{') || raw.startsWith('[');
  const singleBatch = lines.length === 1 && /^[^=|]+\|.+/.test(lines[0]);
  const body = (!looksJsonObj && (lines.length > 1 || singleBatch))
    ? {batch: raw}
    : {label: label, cookie_header: raw};
  const myGen = typeof _sessionGen !== 'undefined' ? _sessionGen : 0;
  try{
    const r = await api('/admin/accounts', {method:'POST', body: JSON.stringify(body)});
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    if (r.warning) toast(r.warning, 'warn');
    else toast(`成功导入 ${r.count} 个账号`, 'ok');
    ckEl.value = ''; labelEl.value = '';
    loadPool();
  }catch(e){
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    // 请求失败后立即重新读取后端，避免页面继续显示旧的账号数量。
    await loadPool();
    toast('导入失败：' + e.message, 'bad');
  }
}

async function testAcc(id){
  const myGen = typeof _sessionGen !== 'undefined' ? _sessionGen : 0;
  toast('正在真实打开 muse.ai 校验会话…');
  try{
    const r = await api(`/admin/accounts/${encodeURIComponent(id)}/test`, {method:'POST'});
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    const quotaStatus = r.quota_error ? `；额度读取失败：${r.quota_error}` : r.quota ? `；额度已刷新：${r.quota.weekly_used_pct ?? '?'}%` : '';
    toast((r.ok ? '✓ ' : '✗ ') + r.message + quotaStatus, r.ok && !r.quota_error ? 'ok' : 'warn');
    loadPool();
  }catch(e){
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    toast('测试失败：' + e.message, 'bad');
  }
}

let proxyAccountId = null;
let proxyBusy = false;
function updateProxyMode(){
  const enabled = $('proxyMode').value === 'proxy';
  $('proxyFields').hidden = !enabled;
  for (const id of ['proxyServer', 'proxyUsername', 'proxyPassword']) $(id).disabled = !enabled || proxyBusy;
  $('proxyServer').required = enabled;
  $('proxyMode').disabled = proxyBusy;
  $('proxySave').disabled = proxyBusy;
  const saved = accounts.find(a => a.id === proxyAccountId)?.proxy;
  $('proxyRemove').disabled = proxyBusy || !saved;
  $('proxyTest').disabled = proxyBusy || !enabled || !$('proxyServer').value.trim();
}
function proxyHasChanges(){
  const saved = accounts.find(a => a.id === proxyAccountId)?.proxy;
  if ($('proxyMode').value !== (saved ? 'proxy' : 'default')) return true;
  return !!saved && ($('proxyServer').value.trim() !== saved.server
    || $('proxyUsername').value !== (saved.username || '') || !!$('proxyPassword').value);
}
function openProxy(id){
  const account = accounts.find(a => a.id === id);
  if (!account) return;
  proxyAccountId = id;
  proxyBusy = false;
  $('proxyForm').reset();
  $('proxyMode').value = account.proxy ? 'proxy' : 'default';
  $('proxyServer').value = account.proxy?.server || '';
  $('proxyUsername').value = account.proxy?.username || '';
  $('proxyError').textContent = '';
  $('proxyResult').textContent = '';
  updateProxyMode();
  $('proxyDialog').showModal();
  $(account.proxy ? 'proxyServer' : 'proxyMode').focus();
}
$('proxyDialog').addEventListener('close', () => {
  $('proxyForm').reset();
  proxyAccountId = null;
  proxyBusy = false;
});
$('proxyMode').addEventListener('change', updateProxyMode);
$('proxyForm').addEventListener('input', () => {
  $('proxyResult').textContent = '';
  $('proxyError').textContent = '';
  updateProxyMode();
});
async function saveProxy(remove){
  const id = proxyAccountId;
  if (!id || proxyBusy) return;
  let proxy = null;
  if (!remove && $('proxyMode').value === 'proxy'){
    proxy = {server: $('proxyServer').value.trim(), username: $('proxyUsername').value};
    if ($('proxyPassword').value) proxy.password = $('proxyPassword').value;
  }
  proxyBusy = true;
  updateProxyMode();
  $('proxyError').textContent = '';
  $('proxyResult').textContent = '';
  const myGen = typeof _sessionGen !== 'undefined' ? _sessionGen : 0;
  try{
    await api('/admin/accounts/' + encodeURIComponent(id), {method:'PATCH', body:JSON.stringify({proxy})});
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    if (proxyAccountId === id) $('proxyDialog').close();
    toast(proxy ? '代理已保存，下次请求生效' : '代理已移除，恢复默认网络', 'ok');
    await loadPool();
  }catch(e){
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    if (proxyAccountId === id) $('proxyError').textContent = e.message;
  }finally{
    if (proxyAccountId === id) { proxyBusy = false; updateProxyMode(); }
  }
}
async function testProxy(){
  const id = proxyAccountId;
  if (!id || proxyBusy) return;
  $('proxyError').textContent = '';
  if (!$('proxyServer').value.trim()) {
    $('proxyError').textContent = '请输入代理链接';
    return;
  }
  const proxy = {server: $('proxyServer').value.trim(), username: $('proxyUsername').value};
  if ($('proxyPassword').value) proxy.password = $('proxyPassword').value;
  proxyBusy = true;
  updateProxyMode();
  $('proxyResult').textContent = '正在通过当前输入的代理检测出口与 Muse 会话…';
  const myGen = typeof _sessionGen !== 'undefined' ? _sessionGen : 0;
  try{
    const r = await api('/admin/accounts/' + encodeURIComponent(id) + '/proxy/test', {method:'POST', body:JSON.stringify({proxy})});
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    const label = value => value === true ? '已确认' : value === false ? '未通过' : '未确认';
    const lines = ['代理连通：' + label(r.proxy_reachable)];
    if (r.exit_ip) lines.push('出口 IP：' + r.exit_ip);
    if ('session_ok' in r) lines.push('Muse 会话：' + label(r.session_ok));
    if (r.workspace_status) lines.push('工作区状态：' + r.workspace_status);
    if (r.message) lines.push(r.message);
    if (proxyAccountId === id) {
      $('proxyResult').textContent = lines.join('\n');
      $('proxyResult').style.color = r.ok ? 'var(--ok)' : 'var(--warn)';
    }
    await loadPool();
  }catch(e){
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    if (proxyAccountId === id) {
      $('proxyResult').textContent = '';
      $('proxyError').textContent = e.message;
    }
  }finally{
    if (proxyAccountId === id) { proxyBusy = false; updateProxyMode(); }
  }
}
$('proxyForm').addEventListener('submit', event => { event.preventDefault(); saveProxy(false); });
$('proxyRemove').addEventListener('click', () => saveProxy(true));
$('proxyTest').addEventListener('click', testProxy);

async function enableAllAccounts(){
  const cnt = accounts.filter(a => !a.enabled && (a.cookie_count || 0) > 0).length;
  if (!cnt) return toast('当前没有可启用的账号', 'warn');
  if (!confirm(LANG === 'en' ? `Enable all ${cnt} disabled account(s)?` : `确定批量启用当前 ${cnt} 个已禁用账号？`)) return;
  try{
    const r = await api('/admin/accounts/enable-all', {method:'POST'});
    toast(LANG === 'en' ? `Enabled ${r.enabled || 0} account(s)` : `已启用 ${r.enabled || 0} 个账号`, 'ok');
    loadPool();
  }catch(e){ toast('操作失败：' + e.message, 'bad'); }
}

async function recoverErrorAccounts(){
  const errCnt = accounts.filter(a => a.enabled && a.ok === false).length;
  if (!errCnt) return toast('当前没有异常账号', 'warn');
  if (!confirm(`确定逐个探测并尝试恢复当前 ${errCnt} 个异常账号？`)) return;
  const myGen = typeof _sessionGen !== 'undefined' ? _sessionGen : 0;
  const btn = $('btnRecoverErrorAccs');
  if (btn) btn.disabled = true;
  try{
    const r = await api('/admin/accounts/recover-errors', {method:'POST'});
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    toast(`已探测 ${r.tested || 0} 个：恢复 ${r.recovered || 0} 个，仍异常 ${r.still_failed || 0} 个`, r.recovered > 0 ? 'ok' : 'warn');
    loadPool();
  }catch(e){
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    toast('恢复探测失败：' + e.message, 'bad');
  }
  finally{ if (btn) btn.disabled = false; }
}

async function disableErrorAccounts(){
  const errCnt = accounts.filter(a => a.enabled && a.ok === false).length;
  if (!errCnt) return toast('当前没有异常账号', 'warn');
  if (!confirm(LANG === 'en' ? `Disable all ${errCnt} error account(s)?` : `确定禁用当前 ${errCnt} 个异常账号？`)) return;
  try{
    const r = await api('/admin/accounts/disable-error', {method:'POST'});
    toast(LANG === 'en' ? `Disabled ${r.disabled || 0} error account(s)` : `已禁用 ${r.disabled || 0} 个异常账号`, 'ok');
    loadPool();
  }catch(e){ toast('操作失败：' + e.message, 'bad'); }
}

async function deduplicateAccounts(){
  if (!confirm(LANG === 'en' ? 'Disable redundant accounts sharing identical hatch_sess cookies (keeping the highest-ranked copy)?' : '确定检测并禁用重复 hatch_sess 会话的冗余账号？（每组将自动保留状态最好的一份）')) return;
  try{
    const r = await api('/admin/accounts/deduplicate', {method:'POST', body: JSON.stringify({mode: 'disable'})});
    toast(LANG === 'en'
      ? `Found ${r.duplicate_groups || 0} duplicate group(s), disabled ${r.affected || 0} account(s)`
      : `检测到 ${r.duplicate_groups || 0} 组重复会话，已禁用 ${r.affected || 0} 个冗余账号`, r.affected > 0 ? 'ok' : 'warn');
    loadPool();
  }catch(e){ toast('去重失败：' + e.message, 'bad'); }
}

async function deleteDisabledAccounts(){
  const disCnt = accounts.filter(a => !a.enabled).length;
  if (!disCnt) return toast('当前没有已禁用账号', 'warn');
  if (!confirm(LANG === 'en' ? `Permanently delete all ${disCnt} disabled account(s)?` : `确定永久删除当前 ${disCnt} 个已禁用账号？（此操作不可撤销）`)) return;
  try{
    const r = await api('/admin/accounts/delete-disabled', {method:'POST', body: JSON.stringify({})});
    toast(LANG === 'en' ? `Deleted ${r.deleted || 0} disabled account(s)` : `已清理 ${r.deleted || 0} 个已禁用账号`, 'ok');
    loadPool();
  }catch(e){ toast('清理失败：' + e.message, 'bad'); }
}

async function disableExpiredAccounts(){
  const nowSec = Math.floor(Date.now() / 1000);
  const expCnt = accounts.filter(a => a.enabled && a.expires_at && a.expires_at <= nowSec).length;
  if (!expCnt) return toast('当前没有已过期的启用账号', 'warn');
  if (!confirm(LANG === 'en' ? `Disable all ${expCnt} expired account(s)?` : `确定禁用当前 ${expCnt} 个已过期账号？`)) return;
  try{
    const r = await api('/admin/accounts/disable-expired', {method:'POST'});
    toast(`已禁用 ${r.disabled || 0} 个已过期账号${r.skipped_busy ? `，跳过忙碌 ${r.skipped_busy} 个` : ''}`, 'ok');
    loadPool();
  }catch(e){ toast('操作失败：' + e.message, 'bad'); }
}

async function exportAccountsCsv(){
  try{
    const headers = {};
    if (KEY) headers['Authorization'] = 'Bearer ' + KEY;
    const res = await fetch('/admin/accounts/export?format=csv', {headers});
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const blob = await res.blob();
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = `muse2api-accounts-${Date.now()}.csv`;
    document.body.appendChild(a);
    a.click();
    setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 200);
    toast('账号报表 CSV 已导出（不含敏感凭据）', 'ok');
  }catch(e){ toast('导出失败：' + e.message, 'bad'); }
}

function getFilteredAccounts(){
  const q = ($('poolSearch')?.value || '').trim().toLowerCase();
  const st = ($('poolFilter')?.value || '').trim();
  const grp = ($('poolGroupFilter')?.value || '').trim().toLowerCase();
  return accounts.filter(a => {
    if (st === 'healthy' && !(a.enabled && a.ok === true)) return false;
    if (st === 'error' && !(a.enabled && a.ok === false)) return false;
    if (st === 'cooling' && !(a.enabled && a.video_cooldown_left > 0)) return false;
    if (st === 'circuit' && !(a.enabled && a.circuit_open_left > 0)) return false;
    if (st === 'disabled' && a.enabled) return false;
    if (grp && !(Array.isArray(a.groups) && a.groups.map(x => String(x).toLowerCase()).includes(grp))) return false;
    if (q) {
      const hay = `${a.label || ''} ${a.id || ''} ${a.proxy?.server || ''} ${a.note || ''} ${(a.groups || []).join(' ')}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
}

async function batchGroupFilteredAccounts(){
  const targets = getFilteredAccounts();
  if (!targets.length) return toast('当前筛选结果没有账号', 'warn');
  const groups = (prompt(`将为当前筛选出的 ${targets.length} 个账号批量追加分组（逗号分隔）：`, '') || '').trim();
  if (!groups) return;
  try{
    const r = await api('/admin/accounts/groups-batch', {
      method: 'POST',
      body: JSON.stringify({account_ids: targets.map(a => a.id), groups, mode: 'add'}),
    });
    toast(`已为 ${r.updated || 0} 个账号追加分组`, 'ok');
    loadPool();
  }catch(e){ toast('批量分组失败：' + e.message, 'bad'); }
}

async function clearCircuit(aid){
  try{
    await api(`/admin/accounts/${encodeURIComponent(aid)}/clear-circuit`, {method:'POST'});
    toast('已解除该账号熔断状态', 'ok');
    loadPool();
  }catch(e){
    toast('解除熔断失败：' + e.message, 'bad');
  }
}

async function clearAllCircuits(){
  if (!confirm(LANG === 'en' ? 'Clear active circuit breakers for all accounts?' : '确定解除所有账号当前的熔断状态？')) return;
  try{
    const r = await api('/admin/accounts/clear-circuits', {method:'POST'});
    toast(`已解除 ${r.cleared || 0} 个账号的熔断状态`, 'ok');
    loadPool();
  }catch(e){ toast('操作失败：' + e.message, 'bad'); }
}

async function clearAllCooldowns(){
  if (!confirm(LANG === 'en' ? 'Clear active video cooldowns for all accounts?' : '确定解除所有账号当前的视频冷却？')) return;
  try{
    const r = await api('/admin/accounts/clear-cooldowns', {method:'POST'});
    toast(LANG === 'en' ? `Cleared cooldowns for ${r.cleared || 0} account(s)` : `已解除 ${r.cleared || 0} 个账号的视频冷却`, 'ok');
    loadPool();
  }catch(e){ toast('解除冷却失败：' + e.message, 'bad'); }
}

function _accountNeedsRelogin(a, nowTs){
  return Boolean(a && (a.ok === false || (a.expires_at && a.expires_at <= nowTs) || (a.cookie_count || 0) <= 0));
}

function renderPool(){
  if (!accounts.length){
    $('poolBody').innerHTML = '<tr><td colspan="10" class="empty">还没有账号。去「获取 Cookie」页签按三步导入一个</td></tr>';
    return;
  }
  const filtered = getFilteredAccounts();
  if (!filtered.length){
    $('poolBody').innerHTML = '<tr><td colspan="10" class="empty">没有符合筛选条件的账号</td></tr>';
    return;
  }
  const isViewer = typeof currentRole !== 'undefined' && currentRole === 'viewer';
  const nowTs = Math.floor(Date.now() / 1000);
  $('poolBody').innerHTML = filtered.map(a => {
    const safeId = encodeURIComponent(String(a.id));
    const ok = a.ok;
    const badge = !a.enabled ? '<span class="badge mute">已禁用</span>'
                : ok === true  ? '<span class="badge ok">● 可用</span>'
                : ok === false ? '<span class="badge bad">● 异常</span>'
                : '<span class="badge warn">○ 未检测</span>';
    const cool = (a.enabled && a.video_cooldown_left > 0)
                ? ` <span class="badge warn" title="视频自动冷却至 ${fmtTime(a.video_cooldown_until)}（期间自动跳过该号发视频，图片/对话不受影响）\n原因：${esc(a.video_cooldown_reason || '')}">⏳ 冷却 ${fmtCooldownLeft(a.video_cooldown_left)}</span>`
                : '';
    const circ = (a.enabled && a.circuit_open_left > 0)
                ? ` <span class="badge bad" title="连续失败触发熔断至 ${fmtTime(a.circuit_open_until)}\n原因：${esc(a.circuit_reason || '')}">⚡ 熔断 ${fmtCooldownLeft(a.circuit_open_left)}</span>`
                : '';
    const hScore = (a.health_score != null) ? Number(a.health_score) : 100;
    const hCls = hScore >= 80 ? 'color:var(--ok)' : hScore >= 50 ? 'color:var(--warn)' : 'color:var(--bad)';
    const latStr = (a.avg_latency_ms > 0) ? ` · ${(a.avg_latency_ms / 1000).toFixed(1)}s` : '';
    const prioStr = (a.priority && Number(a.priority) !== 0) ? ` · P${Number(a.priority)}` : '';
    const prefStr = (Array.isArray(a.preferred_kinds) && a.preferred_kinds.length) ? ` [${a.preferred_kinds.join('/')}]` : '';
    const healthLine = `<div class="mono" style="font-size:10px;margin-top:2px;cursor:pointer;text-decoration:underline dotted;${hCls}" title="点击查看近10次健康明细与路由优先级" data-pool-act="health" data-aid="${safeId}">健康分 ${hScore}${latStr}${esc(prioStr)}${esc(prefStr)}</div>`;
    const miss = a.essential_ok ? '' : ' <span class="badge bad" title="缺少核心 cookie，无法生成">缺核心</span>';
    const grpBadges = (Array.isArray(a.groups) && a.groups.length)
      ? '<div style="margin-top:3px;display:flex;flex-wrap:wrap;gap:3px">' + a.groups.map(g => `<span class="badge info" style="font-size:10px;padding:1px 5px">${esc(g)}</span>`).join('') + '</div>'
      : '';
    return `<tr>
      <td><b>${esc(a.label)}</b>${grpBadges}<div class="mono ellip proxy-summary" title="${esc(a.proxy?.server || '默认网络')}">${esc(a.proxy?.server || '默认网络')}</div>${proxyStatus(a)}</td>
      <td class="mono">${esc(a.id)}</td>
      <td>${badge}${cool}${circ}${miss}${healthLine}</td>
      <td>${expiryBadge(a)}</td>
      <td>${quotaBadge(a)}</td>
      <td>${isViewer
        ? `<span class="badge ${a.enabled ? 'ok' : 'mute'}">${a.enabled ? '启用' : '禁用'}</span>`
        : `<label class="switch" title="${a.enabled ? '点击禁用' : '点击启用'}"><input type="checkbox" data-toggle-acc="${safeId}" ${a.enabled ? 'checked' : ''}><span class="slider"></span></label>`}</td>
      <td class="mono">${a.cookie_count}</td>
      <td class="mono" title="${a.last_used ? fmtTime(a.last_used) : ''}">${ago(a.last_used)}</td>
      <td class="mono ellip" title="${esc(a.note||'')}"><div class="note-ellip" title="${esc(a.note||'')}">${esc(a.note || '—')}</div></td>
      <td><div class="acts">${isViewer
        ? `<span class="mono" style="font-size:11px;color:var(--muted)">只读</span>`
        : `${_accountNeedsRelogin(a, nowTs) ? `
        <button class="primary mini act-btn" data-pool-act="webrelogin" data-aid="${safeId}" title="跳转 muse.ai 网页重新登录并自动覆写该账号 Cookie"><span>重登录</span></button>` : ''}
        <button class="ghost mini act-btn" data-pool-act="test" data-aid="${safeId}"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polygon points="6 4 20 12 6 20 6 4"/></svg><span>测试</span></button>
        <button class="ghost mini act-btn" data-pool-act="keepalive" data-aid="${safeId}" title="静默刷新会话令牌与有效期"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/></svg><span>保活</span></button>
        <button class="ghost mini act-btn" data-pool-act="quota" data-aid="${safeId}"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="18" y1="20" x2="18" y2="10"/><line x1="12" y1="20" x2="12" y2="4"/><line x1="6" y1="20" x2="6" y2="14"/></svg><span>额度</span></button>
        <div class="more-wrap">
          <button class="ghost mini more-trigger" type="button" aria-label="更多操作" aria-expanded="false" onclick="toggleRowMenu(event, this)">···</button>
          <div class="more-menu" role="menu">
            <button type="button" role="menuitem" data-pool-act="proxy" data-aid="${safeId}">代理</button>
            <button type="button" role="menuitem" data-pool-act="rename" data-aid="${safeId}">改名</button>
            <button type="button" role="menuitem" data-pool-act="groups" data-aid="${safeId}">设置分组</button>
            <button type="button" role="menuitem" data-pool-act="note" data-aid="${safeId}">编辑备注</button>
            <button type="button" role="menuitem" data-pool-act="webrelogin" data-aid="${safeId}">网页重登录</button>
            <button type="button" role="menuitem" data-pool-act="cookies" data-aid="${safeId}">更新Cookie</button>${a.video_cooldown_left > 0 ? `
            <button type="button" role="menuitem" data-pool-act="cooldown" data-aid="${safeId}">解除视频冷却</button>` : ''}${a.circuit_open_left > 0 ? `
            <button type="button" role="menuitem" data-pool-act="circuit" data-aid="${safeId}">解除熔断</button>` : ''}
            <div class="menu-sep"></div>
            <button type="button" role="menuitem" class="danger-item" data-pool-act="del" data-aid="${safeId}">删除</button>
          </div>
        </div>`}
      </div></td>
    </tr>`;
  }).join('');
  bindPoolActions();
}

async function keepaliveOne(id){
  const myGen = typeof _sessionGen !== 'undefined' ? _sessionGen : 0;
  toast('正在为该账号执行会话静默续期…');
  try{
    const r = await api(`/admin/accounts/${encodeURIComponent(id)}/keepalive`, {method:'POST'});
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    toast(r.ok ? `✓ 账号保活成功，新到期时间已更新` : `✗ 保活失败: ${r.error||'未知错误'}`, r.ok ? 'ok' : 'bad');
    loadPool();
  }catch(e){
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    toast('保活失败：' + e.message, 'bad');
  }
}

async function testAllAccounts(){
  const list = accounts.filter(a => a.enabled);
  if (!list.length) return toast('没有已启用的账号', 'warn');
  const myGen = typeof _sessionGen !== 'undefined' ? _sessionGen : 0;
  const btn = $('btnTestAll');
  const origTxt = btn ? btn.textContent : '';
  if (btn) btn.disabled = true;
  let okCount = 0, failCount = 0;
  try{
    for (let i = 0; i < list.length; i++){
      if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
      const a = list[i];
      if (btn) btn.textContent = `测试 ${i + 1}/${list.length}…`;
      try{
        const r = await api(`/admin/accounts/${encodeURIComponent(a.id)}/test`, {method:'POST'});
        if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
        if (r && r.ok) okCount++;
        else failCount++;
      }catch(_){
        if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
        failCount++;
      }
    }
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    toast(`批量测试完成：有效 ${okCount} 个${failCount ? `，异常 ${failCount} 个` : ''}`, failCount ? 'warn' : 'ok');
    loadPool();
  }finally{
    if (btn) { btn.disabled = false; btn.textContent = origTxt || '批量测试'; }
  }
}

async function queryAllQuotas(){
  const list = accounts.filter(a => a.enabled);
  if (!list.length) return toast('没有已启用的账号', 'warn');
  const myGen = typeof _sessionGen !== 'undefined' ? _sessionGen : 0;
  const btn = $('btnQuotaAll');
  const origTxt = btn ? btn.textContent : '';
  if (btn) btn.disabled = true;
  let okCount = 0, failCount = 0;
  try{
    for (let i = 0; i < list.length; i++){
      if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
      const a = list[i];
      if (btn) btn.textContent = `查额度 ${i + 1}/${list.length}…`;
      try{
        await api(`/admin/accounts/${encodeURIComponent(a.id)}/quota`, {method:'POST'});
        if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
        okCount++;
      }catch(_){
        if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
        failCount++;
      }
    }
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    toast(`批量查额度完成：成功 ${okCount} 个${failCount ? `，失败 ${failCount} 个` : ''}`, failCount ? 'warn' : 'ok');
    loadPool();
  }finally{
    if (btn) { btn.disabled = false; btn.textContent = origTxt || '批量查额度'; }
  }
}

async function keepaliveAll(){
  const myGen = typeof _sessionGen !== 'undefined' ? _sessionGen : 0;
  const btn = $('btnKeepaliveAll');
  if (btn) { btn.disabled = true; btn.innerText = '保活执行中…'; }
  toast('正在唤醒无头浏览器，为账号池执行静默续期与保活…', 'warn');
  try{
    const r = await api('/admin/accounts/keepalive?force=true', {method:'POST'});
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    if (r.status === 'busy') {
      toast('保活任务正在后台运行中，请稍候查看', 'warn');
    } else {
      toast(`✓ 成功保活 ${r.refreshed_count || 0} 个账号，跳过 ${r.skipped_count || 0} 个`, 'ok');
    }
    loadPool();
  }catch(e){
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    toast('保活执行失败：' + e.message, 'bad');
  }
  finally{
    if (btn) { btn.disabled = false; btn.innerText = '⚡ 一键保活所有账号'; }
  }
}

async function toggleAcc(id, enabled){
  try{
    await api(`/admin/accounts/${encodeURIComponent(id)}`, {method:'PATCH', body: JSON.stringify({enabled})});
    toast(enabled ? '已启用' : '已禁用', 'ok'); loadPool();
  }catch(e){ toast('操作失败：' + e.message, 'bad'); loadPool(); }
}

async function renameAcc(id, old){
  const label = prompt('新的账号标签：', old);
  if (label === null || !label.trim()) return;
  try{
    await api(`/admin/accounts/${encodeURIComponent(id)}`, {method:'PATCH', body: JSON.stringify({label: label.trim()})});
    toast('标签已更新', 'ok'); loadPool();
  }catch(e){ toast('改名失败：' + e.message, 'bad'); }
}

async function editGroups(id, oldGroups){
  const cur = Array.isArray(oldGroups) ? oldGroups.join(', ') : '';
  const raw = prompt('输入账号分组标签（逗号分隔，如 vip, us-node；留空清空）：', cur);
  if (raw === null) return;
  const groups = raw.split(/[,，;；\s]+/).map(s => s.trim().toLowerCase()).filter(Boolean);
  try{
    await api(`/admin/accounts/${encodeURIComponent(id)}`, {method:'PATCH', body: JSON.stringify({groups})});
    toast('分组已更新', 'ok'); loadPool();
  }catch(e){ toast('更新分组失败：' + e.message, 'bad'); }
}

async function editNote(id, oldNote){
  const note = prompt('输入账号备注（留空可清空）：', oldNote || '');
  if (note === null) return;
  try{
    await api(`/admin/accounts/${encodeURIComponent(id)}`, {method:'PATCH', body: JSON.stringify({note: note.trim()})});
    toast('备注已更新', 'ok'); loadPool();
  }catch(e){ toast('更新备注失败：' + e.message, 'bad'); }
}

function closeCookieDialog(){
  const dlg = $('cookieUpdateDialog');
  if (dlg && typeof dlg.close === 'function' && dlg.open) dlg.close();
}

async function updateCookies(id){
  const dlg = $('cookieUpdateDialog');
  if (!dlg || typeof dlg.showModal !== 'function') {
    const v = prompt('粘贴该账号最新的 Cookie 字符串：');
    if (!v || !v.trim()) return;
    try{
      const r = await api(`/admin/accounts/${encodeURIComponent(id)}/cookies`, {method:'POST', body: JSON.stringify({cookie_header: v.trim()})});
      toast(`Cookie 已更新（${r.cookie_count} 条）`, 'ok'); loadPool();
    }catch(e){ toast('更新失败：' + e.message, 'bad'); }
    return;
  }
  const acc = accounts.find(a => String(a.id) === String(id));
  if ($('cuAccountId')) $('cuAccountId').value = String(id);
  if ($('cuAccLabel')) $('cuAccLabel').textContent = acc ? (acc.label || acc.id) : String(id);
  if ($('cuCookieInput')) $('cuCookieInput').value = '';
  dlg.showModal();
}

async function saveCookieDialog(){
  const id = ($('cuAccountId')?.value || '').trim();
  const v = ($('cuCookieInput')?.value || '').trim();
  if (!id || !v) {
    toast('请粘贴最新的 Cookie 字符串', 'warn');
    return;
  }
  try{
    const r = await api(`/admin/accounts/${encodeURIComponent(id)}/cookies`, {method:'POST', body: JSON.stringify({cookie_header: v})});
    closeCookieDialog();
    toast(`Cookie 已更新（${r.cookie_count} 条）`, 'ok');
    loadPool();
  }catch(e){ toast('更新失败：' + e.message, 'bad'); }
}

function startWebReloginFromCookieModal(){
  const id = ($('cuAccountId')?.value || '').trim();
  closeCookieDialog();
  if (id && typeof startAccountWebRelogin === 'function') startAccountWebRelogin(id);
}

async function delAcc(id, label){
  if (!confirm(`确定删除账号「${label}」？此操作不可撤销。`)) return;
  try{
    await api(`/admin/accounts/${encodeURIComponent(id)}`, {method:'DELETE'});
    toast('已删除', 'ok'); loadPool();
  }catch(e){ toast('删除失败：' + e.message, 'bad'); }
}

/* ================= 代理池管理 ================= */
let _proxies = [];

async function loadProxies(){
  const body = $('proxyPoolBody');
  if (!body) return;
  const myGen = typeof _sessionGen !== 'undefined' ? _sessionGen : 0;
  try{
    const d = await api('/admin/proxies');
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    _proxies = d.proxies || [];
    if (typeof renderWebLoginProxySelect === 'function') renderWebLoginProxySelect();
    if ($('proxyPoolCount')) $('proxyPoolCount').textContent = _proxies.length;
    if (!_proxies.length){
      body.innerHTML = '<tr><td colspan="5" class="empty">暂无代理，可在上方粘贴 HTTP / SOCKS5 代理链接导入。</td></tr>';
      return;
    }
    body.innerHTML = _proxies.map(p => {
      const safeId = esc(encodeURIComponent(String(p.id)));
      const st = p.status || {};
      const streak = Number(st.fail_streak || 0);
      const streakBadge = streak > 0 ? ` <span class="badge warn mono" style="font-size:10px;padding:1px 5px">连续失败 ${streak}</span>` : '';
      const autoDis = p.enabled === false ? ' <span class="badge mute" style="font-size:10px;padding:1px 5px">已禁用</span>' : '';
      const stBadge = !st.checked_at
        ? `<span class="badge mute">未测试</span>${autoDis}`
        : st.ok
          ? `<span class="badge ok">✓ ${esc(st.exit_ip || '连通')}</span> <span class="mono" style="font-size:11px;color:var(--muted)">${Number(st.latency_ms || 0)}ms</span>${autoDis}`
          : `<span class="badge bad">✗ 失败</span>${streakBadge}${autoDis} <span style="font-size:11px;color:var(--muted)">${esc(st.message || '')}</span>`;
      const tags = (p.tags || []).map(g => `<span class="badge info" style="font-size:10px;padding:1px 5px">${esc(g)}</span>`).join(' ');
      const isViewer = typeof currentRole !== 'undefined' && currentRole === 'viewer';
      const pxActs = isViewer
        ? '<span class="mono" style="font-size:11px;color:var(--muted)">只读</span>'
        : `<button type="button" class="ghost mini" data-px-act="test" data-px-id="${safeId}">测试</button>
          <button type="button" class="ghost mini" data-px-act="assign" data-px-id="${safeId}">分配</button>
          <button type="button" class="danger mini" data-px-act="del" data-px-id="${safeId}">删除</button>`;
      return `<tr>
        <td><b>${esc(p.name)}</b></td>
        <td class="mono">${esc(p.proxy?.server || '—')}</td>
        <td>${tags || '—'}</td>
        <td>${stBadge}</td>
        <td>${pxActs}</td>
      </tr>`;
    }).join('');
  }catch(e){
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    body.innerHTML = `<tr><td colspan="5" class="empty">加载失败：${esc(e.message)}</td></tr>`;
  }
}

$('proxyPoolBody')?.addEventListener('click', (e) => {
  const btn = e.target.closest('button[data-px-act]');
  if (!btn) return;
  const pid = btn.dataset.pxId || '';
  const act = btn.dataset.pxAct;
  if (act === 'test') testProxyEntry(pid);
  else if (act === 'assign') openAssignProxy(pid, 'single');
  else if (act === 'del') delProxyEntry(pid);
});

async function addProxies(){
  const raw = ($('pxNewBatch')?.value || '').trim();
  if (!raw) return toast('请填写代理地址', 'warn');
  const tags = ($('pxNewTags')?.value || '').split(/[,，;\s]+/).map(s => s.trim()).filter(Boolean);
  const body = (raw.includes('\n') || raw.includes('|')) ? {batch: raw, tags} : {server: raw, tags};
  try{
    const r = await api('/admin/proxies', {method:'POST', body: JSON.stringify(body)});
    toast(`已导入 ${r.count || 1} 个代理`, 'ok');
    if ($('pxNewBatch')) $('pxNewBatch').value = '';
    loadProxies();
  }catch(e){ toast('导入失败：' + e.message, 'bad'); }
}

async function testProxyEntry(encId){
  const pid = decodeURIComponent(encId);
  const myGen = typeof _sessionGen !== 'undefined' ? _sessionGen : 0;
  toast('正在检测代理连通性与出口 IP…');
  try{
    const r = await api('/admin/proxies/' + encodeURIComponent(pid) + '/test', {method:'POST'});
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    toast(r.ok ? `✓ 代理连通：${r.result?.exit_ip || ''} (${r.result?.latency_ms || 0}ms)` : `✗ 代理失败：${r.result?.message || ''}`, r.ok ? 'ok' : 'bad');
    loadProxies();
  }catch(e){
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    toast('检测失败：' + e.message, 'bad');
  }
}

let _failoverInFlight = false;
async function failoverDeadProxies(){
  if (_failoverInFlight) return;
  _failoverInFlight = true;
  const myGen = typeof _sessionGen !== 'undefined' ? _sessionGen : 0;
  try{
    const preview = await api('/admin/proxies/failover', {method:'POST', body: JSON.stringify({dry_run: true})});
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    if (!preview.migrated) {
      toast(preview.healthy_proxies ? '没有绑定失效代理的账号需要迁移' : '代理池暂无健康可用代理', 'warn');
      return;
    }
    if (!confirm(`检测到 ${preview.migrated} 个账号绑定了失效/禁用代理（跳过繁忙 ${preview.skipped_busy} 个），将轮询迁移至 ${preview.healthy_proxies} 个健康代理。确认执行？`)) return;
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    const res = await api('/admin/proxies/failover', {method:'POST', body: JSON.stringify({dry_run: false})});
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    toast(`✓ 已故障转移 ${res.migrated} 个账号`, 'ok');
    loadPool();
    loadProxies();
  }catch(e){
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    toast('故障转移失败：' + e.message, 'bad');
  }finally{ _failoverInFlight = false; }
}

async function testAllProxies(){
  const myGen = typeof _sessionGen !== 'undefined' ? _sessionGen : 0;
  const btn = $('btnTestAllProxies');
  if (btn) btn.disabled = true;
  try{
    const r = await api('/admin/proxies/test-all', {method:'POST'});
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    toast(`批量检测完成：通过 ${r.passed || 0} / ${r.total || 0}`, (r.passed === r.total) ? 'ok' : 'warn');
    loadProxies();
  }catch(e){
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    toast('批量检测失败：' + e.message, 'bad');
  }
  finally{ if (btn) btn.disabled = false; }
}

async function delProxyEntry(encId){
  const pid = decodeURIComponent(encId);
  if (!confirm('确定从代理池删除该代理？')) return;
  try{
    await api('/admin/proxies/' + encodeURIComponent(pid), {method:'DELETE'});
    toast('已删除代理', 'ok');
    loadProxies();
  }catch(e){ toast('删除失败：' + e.message, 'bad'); }
}

function openAssignProxy(encId, mode){
  const pid = encId ? decodeURIComponent(encId) : '';
  const dlg = $('assignProxyDialog');
  if (!dlg) return;
  if ($('apProxyId')) $('apProxyId').value = pid;
  if ($('apMode')) $('apMode').value = mode || (pid ? 'single' : 'round_robin');
  if ($('apGroup')) $('apGroup').value = '';
  const box = $('apAccountsBox');
  if (box) {
    box.innerHTML = accounts.length
      ? accounts.map(a =>
          `<label style="display:inline-flex;align-items:center;gap:5px;padding:4px 8px;border:1px solid var(--line);border-radius:7px;font-size:12px;cursor:pointer">` +
          `<input type="checkbox" name="apAcc" value="${esc(a.id)}"><span>${esc(a.label)}</span></label>`
        ).join('')
      : '<span style="color:var(--muted);font-size:12px">暂无账号</span>';
  }
  if (!dlg.open) dlg.showModal();
}

async function submitAssignProxy(){
  const btn = $('apSubmitBtn');
  if (btn) btn.disabled = true;
  const mode = $('apMode')?.value || 'single';
  const payload = {
    mode,
    proxy_id: $('apProxyId')?.value || '',
    group: ($('apGroup')?.value || '').trim(),
    account_ids: Array.from(document.querySelectorAll('#apAccountsBox input[name="apAcc"]:checked')).map(x => x.value),
  };
  const myGen = typeof _sessionGen !== 'undefined' ? _sessionGen : 0;
  try{
    const r = await api('/admin/proxies/assign', {method:'POST', body: JSON.stringify(payload)});
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    toast(`已分配 ${r.assigned || 0} 个账号${r.skipped_busy ? `，跳过忙碌 ${r.skipped_busy} 个` : ''}`, 'ok');
    $('assignProxyDialog').close();
    loadPool();
  }catch(e){
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    toast('分配失败：' + e.message, 'bad');
  }
  finally{ if (btn) btn.disabled = false; }
}

/* ================= 账号健康明细与路由权重 ================= */
function openAccHealth(aid){
  const acc = accounts.find(a => a.id === aid);
  const dlg = $('accHealthDialog');
  if (!acc || !dlg) return;
  if ($('accHealthTitle')) $('accHealthTitle').textContent = `健康明细 · ${acc.label}`;
  if ($('ahAccountId')) $('ahAccountId').value = aid;
  const isViewer = typeof currentRole !== 'undefined' && currentRole === 'viewer';
  if ($('ahPriority')) { $('ahPriority').value = String(acc.priority || 0); $('ahPriority').disabled = isViewer; }
  const pref = new Set(Array.isArray(acc.preferred_kinds) ? acc.preferred_kinds : []);
  document.querySelectorAll('#ahKindsBox input[name="ahKind"]').forEach(cb => { cb.checked = pref.has(cb.value); cb.disabled = isViewer; });
  const evBox = $('ahEventsList');
  if (evBox) {
    const evs = Array.isArray(acc.health_events) ? acc.health_events.slice().reverse() : [];
    evBox.innerHTML = evs.length
      ? evs.map(ev => `<div style="display:flex;gap:8px;padding:4px 0;border-bottom:1px solid var(--line)">` +
          `<span class="badge ${ev.ok ? 'ok' : 'bad'}">${ev.ok ? '成功' : '失败'}</span>` +
          `<span class="mono" style="color:var(--muted)">${fmtTime(ev.ts)}</span>` +
          `<span class="mono">${ev.latency_ms ? (ev.latency_ms / 1000).toFixed(1) + 's' : '—'}</span>` +
          `<span class="ellip" style="flex:1">${esc(ev.reason || '')}</span></div>`).join('')
      : '<span style="color:var(--muted)">暂无近期调用明细</span>';
  }
  if (!dlg.open) dlg.showModal();
}

async function saveAccRouting(){
  const aid = $('ahAccountId')?.value || '';
  if (!aid) return;
  const payload = {
    priority: Number($('ahPriority')?.value || 0),
    preferred_kinds: Array.from(document.querySelectorAll('#ahKindsBox input[name="ahKind"]:checked')).map(cb => cb.value),
  };
  try{
    await api('/admin/accounts/' + encodeURIComponent(aid), {method:'PATCH', body: JSON.stringify(payload)});
    toast('账号路由权重已更新', 'ok');
    $('accHealthDialog').close();
    loadPool();
  }catch(e){ toast('保存失败：' + e.message, 'bad'); }
}

/* ================= 智能巡检建议 ================= */
let _advisorInFlight = false;
async function loadPoolAdvisor(){
  const body = $('poolAdvisorBody');
  const badge = $('poolAdvisorScore');
  if (!body || !badge || _advisorInFlight) return;
  const myGen = typeof _sessionGen !== 'undefined' ? _sessionGen : 0;
  _advisorInFlight = true;
  const btn = $('btnAdvisorRefresh');
  if (btn) btn.disabled = true;
  try{
    const d = await api('/admin/pool/advisor');
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    const score = Number.isFinite(Number(d.score)) ? Number(d.score) : 0;
    const cls = d.grade === 'healthy' ? 'ok' : (d.grade === 'degraded' ? 'warn' : 'bad');
    badge.className = `badge ${cls} mono`;
    badge.textContent = `${score}/100`;
    const recs = Array.isArray(d.recommendations) ? d.recommendations : [];
    if (!recs.length){
      body.innerHTML = `<span style="color:var(--ok)">✓ 账号池状态健康，暂无需要处理的告警或优化项。</span>`;
      return;
    }
    body.innerHTML = recs.map(r => {
      const sCls = r.severity === 'critical' ? 'bad' : (r.severity === 'warn' ? 'warn' : 'info');
      const sLbl = r.severity === 'critical' ? '严重' : (r.severity === 'warn' ? '警告' : '建议');
      return `<div style="display:flex;gap:8px;align-items:flex-start;padding:5px 0;border-bottom:1px solid var(--line)">` +
        `<span class="badge ${sCls}" style="flex-shrink:0">${sLbl}</span>` +
        `<div style="flex:1;min-width:0"><b>${esc(r.title || '')}</b> <span style="color:var(--muted)">${esc(r.detail || '')}</span></div>` +
        `</div>`;
    }).join('');
  }catch(e){
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    badge.className = 'badge mute mono';
    badge.textContent = '—';
    body.innerHTML = `<span style="color:var(--muted)">巡检加载失败：${esc(e.message || '')}</span>`;
  }finally{
    _advisorInFlight = false;
    if (btn) btn.disabled = false;
  }
}
async function runPoolAdvisorAutofix(){
  const btn = $('btnAdvisorAutofix');
  if (!btn || btn.disabled) return;
  const myGen = typeof _sessionGen !== 'undefined' ? _sessionGen : 0;
  btn.disabled = true;
  try{
    const preview = await api('/admin/pool/advisor/auto-fix', {method:'POST', body: JSON.stringify({dry_run: true})});
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    const total = Number(preview.total_affected || 0);
    if (!total){
      toast('✓ 当前无需自动修复的项目', 'ok');
      return;
    }
    const dis = preview.actions?.disable_expired?.count || 0;
    const cir = preview.actions?.clear_circuits?.count || 0;
    const msg = `检测到可自动修复项（共 ${total} 个账号）：禁用已过期 ${dis} 个，解除熔断 ${cir} 个。确定执行？`;
    if (!confirm(msg)) return;
    const res = await api('/admin/pool/advisor/auto-fix', {method:'POST', body: JSON.stringify({dry_run: false})});
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    toast(`✓ 已自动修复 ${res.total_affected || 0} 个账号，当前评分 ${res.advisor?.score ?? '—'}/100`, 'ok');
    loadPool();
  }catch(e){
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    toast('自动修复失败：' + e.message, 'bad');
  }finally{
    btn.disabled = false;
  }
}
document.addEventListener('click', (e) => {
  if (e.target.closest('[data-advisor-refresh]')) loadPoolAdvisor();
  else if (e.target.closest('[data-advisor-autofix]')) runPoolAdvisorAutofix();
});

