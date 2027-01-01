/* ================= 基础 ================= */
const $ = id => document.getElementById(id);
function _lsGet(k){ try{ return localStorage.getItem(k); }catch(e){ return null; } }
function _lsSet(k, v){ try{ localStorage.setItem(k, v); return true; }catch(e){ return false; } }
function _lsRemove(k){ try{ localStorage.removeItem(k); return true; }catch(e){ return false; } }
let currentRole = _lsGet('muse2api_role') === 'viewer' ? 'viewer' : 'admin';
document.body.classList.toggle('role-viewer', currentRole === 'viewer');
const KEY_STORE = 'muse2api_key';
const _urlKey = new URLSearchParams(location.search).get('key') || '';
let KEY = _urlKey || _lsGet(KEY_STORE) || '';
if (_urlKey) {
  try {
    const u = new URL(location.href);
    u.searchParams.delete('key');
    history.replaceState(null, '', u.pathname + (u.search ? u.search : '') + u.hash);
  } catch (e) { /* ignore */ }
}
$('key').value = KEY;
$('dBase').textContent = location.origin + '/v1';

/* 登录状态：控制提示条和 Key 输入框高亮 */
let authOK = null;
function setAuth(ok){
  if (authOK === ok) return;
  authOK = ok;
  $('authBanner').classList.toggle('show', !ok);
  $('keyBox').classList.toggle('ok', ok);
  $('keyBox').classList.toggle('miss', !ok);
  $('keyLbl').textContent = ok ? '✓ 已登录' : KEY ? 'API Key 无效' : 'API Key 必填';
  if (!ok && typeof stopAdminEventStream === 'function') stopAdminEventStream();
  if (ok && typeof startAdminEventStream === 'function') startAdminEventStream();
}

let keyAttempt = 0;
$('key').addEventListener('input', event => {
  ++keyAttempt; // Ignore pending validation if the user edits the field.
  if (event.inputType === 'insertFromPaste' && event.target.value.trim()) saveKey(false);
});
$('key').addEventListener('keydown', event => {
  if (event.key === 'Enter' && !event.isComposing) saveKey();
});

let _sessionGen = 0;

function resetSessionState(){
  ++_sessionGen;
  if (typeof taskLoadSequence !== 'undefined') ++taskLoadSequence;
  if (typeof _adminEventForbiddenKey !== 'undefined') _adminEventForbiddenKey = null;
  if (typeof _repoSeq !== 'undefined') ++_repoSeq;
  if (typeof _repoInFlight !== 'undefined') _repoInFlight = false;
  if (typeof _advisorInFlight !== 'undefined') _advisorInFlight = false;
  if (typeof _statusInFlightGen !== 'undefined') _statusInFlightGen = null;
  if (typeof stopChat === 'function') stopChat();
  if ($('imgBtn')) { $('imgBtn').disabled = false; $('imgBtn').textContent = '开始生成图片'; }
  if ($('vidBtn')) { $('vidBtn').disabled = false; $('vidBtn').textContent = '开始生成视频'; }
  if ($('chatBtn')) { $('chatBtn').disabled = false; }
  if ($('chatStopBtn')) { $('chatStopBtn').style.display = 'none'; }
  if (typeof _chatTurns !== 'undefined') _chatTurns = [];
  if (typeof _updateChatTurnBadge === 'function') _updateChatTurnBadge();
  if (typeof _stagedPlayRefs !== 'undefined') {
    _stagedPlayRefs = [];
    if (typeof renderStagedPlayRefs === 'function') renderStagedPlayRefs();
  }
  if (typeof _lastAuditEvents !== 'undefined') _lastAuditEvents = [];
  if (typeof _lastServerLogs !== 'undefined') _lastServerLogs = [];
  if (typeof _lastRepoStatus !== 'undefined') _lastRepoStatus = null;
  if (typeof _poolRenderDeferred !== 'undefined') _poolRenderDeferred = false;
  if ($('poolAdvisorBody')) $('poolAdvisorBody').innerHTML = '';
  if ($('poolAdvisorScore')) { $('poolAdvisorScore').textContent = '—'; $('poolAdvisorScore').className = 'badge mute mono'; }
  for (const tid of ['tplSelectChat','tplSelectImg','tplSelectVid']) {
    if ($(tid)) $(tid).innerHTML = `<option value="">${LANG === 'en' ? 'Select template…' : '选择模板…'}</option>`;
  }
  for (const vid of ['tplVarsChat','tplVarsImg','tplVarsVid']) {
    if ($(vid)) { $(vid).style.display = 'none'; $(vid).innerHTML = ''; }
  }
  if ($('imgEstimateInfo')) $('imgEstimateInfo').textContent = '';
  if ($('vidEstimateInfo')) $('vidEstimateInfo').textContent = '';
  for (const cid of ['canvasFrameWrap','canvasExternalBox','canvasUnavailableBox']) {
    if ($(cid)) $(cid).style.display = 'none';
  }
  if ($('canvasStatusBadge')) { $('canvasStatusBadge').className = 'badge mute'; $('canvasStatusBadge').textContent = '检测中…'; }
  if ($('canvasExternalLink')) $('canvasExternalLink').href = '#';
  if ($('updateBanner')) $('updateBanner').classList.remove('show');
  if ($('repoCommitsBox')) $('repoCommitsBox').innerHTML = '';
  if ($('repoBadge')) { $('repoBadge').className = 'badge mute'; $('repoBadge').textContent = '待鉴权'; }
  if (typeof resetWebLoginUi === 'function') resetWebLoginUi();
  if (typeof taskHistoryTotal !== 'undefined') taskHistoryTotal = 0;
  realKey = '';
  keyShown = false;
  currentRole = 'admin';
  _apiKeys = [];
  _selectedApiKeys.clear();
  if (typeof accounts !== 'undefined') accounts = [];
  if (typeof allTasks !== 'undefined') allTasks = [];
  if (typeof _allMedia !== 'undefined') _allMedia = [];
  if (typeof _selectedMedia !== 'undefined') _selectedMedia.clear();
  if (typeof _proxies !== 'undefined') _proxies = [];
  if (typeof _playTemplates !== 'undefined') _playTemplates = [];
  if (typeof generationQueueLoaded !== 'undefined') generationQueueLoaded = false;
  if (typeof _canvasInfo !== 'undefined') _canvasInfo = null;
  if (typeof _canvasMounted !== 'undefined') _canvasMounted = false;
  _lsRemove('muse2api_canvas_bridge');
  _lsRemove('muse2api_canvas_synced_fp');
  _lsRemove('muse2api_role');
  if (typeof clearMuse2apiFromCanvasIdb === 'function') clearMuse2apiFromCanvasIdb();
  if (typeof _snippetKey !== 'undefined') _snippetKey = '';
  if (typeof _snippetLabel !== 'undefined') _snippetLabel = '';
  if ($('snippetCode')) $('snippetCode').textContent = '';
  if (typeof closeMediaPreview === 'function') closeMediaPreview();
  document.querySelectorAll('dialog[open]').forEach(dlg => { try { dlg.close(); } catch (_) {} });
  if ($('bakCopyBtn')) $('bakCopyBtn').style.display = 'none';
  if ($('batchAkResult')) { $('batchAkResult').value = ''; $('batchAkResult').style.display = 'none'; }
  if ($('cmdText')) $('cmdText').textContent = '';
  if ($('roleViewerPill')) $('roleViewerPill').style.display = 'none';
  document.body.classList.remove('role-viewer');
  if ($('canvasFrame')) $('canvasFrame').src = 'about:blank';
  if ($('chatRes')) { $('chatRes').innerHTML = ''; $('chatRes').className = 'result'; }
  if ($('imgRes')) { $('imgRes').innerHTML = ''; $('imgRes').className = 'result'; }
  if ($('vidRes')) { $('vidRes').innerHTML = ''; $('vidRes').className = 'result'; }
  if ($('auditBody')) $('auditBody').innerHTML = '';
  if ($('serverLogBox')) $('serverLogBox').textContent = '';
  if ($('reqBody')) $('reqBody').innerHTML = '';
  if ($('nodesBody')) $('nodesBody').innerHTML = '';
  if ($('proxyPoolBody')) $('proxyPoolBody').innerHTML = '';
  if ($('proxyPoolCount')) $('proxyPoolCount').textContent = '0';
  if ($('tplTableBody')) $('tplTableBody').innerHTML = '';
  if ($('tplCount')) $('tplCount').textContent = '0';
  for (const id of ['sTotal','sOk','sBad','sDis','sMedia','poolCount','tTotal','tDone','tRun','tQueue','tFail','taskCount','apiKeyCount','auditCount','serverLogCount','reqCount','nodesCount','mediaCount']) {
    if ($(id)) $(id).textContent = '0';
  }
  for (const id of ['rtVersion','rtUptime','rtConcurrency','rtActiveTasks','rtMediaBytes']) {
    if ($(id)) $(id).textContent = '—';
  }
  if ($('whDeliveriesBody')) $('whDeliveriesBody').innerHTML = '';
  if ($('analyticsKpis')) $('analyticsKpis').innerHTML = '';
  if ($('analyticsFailReasons')) $('analyticsFailReasons').innerHTML = '';
  if ($('analyticsDailyChart')) $('analyticsDailyChart').innerHTML = '';
  if ($('analyticsHourlyChart')) $('analyticsHourlyChart').innerHTML = '';
  if ($('anModelBody')) $('anModelBody').innerHTML = '';
  if ($('anKeyBody')) $('anKeyBody').innerHTML = '';
  if ($('anAccBody')) $('anAccBody').innerHTML = '';
  if ($('mtLastDigest')) $('mtLastDigest').textContent = '';
  if ($('selfCheckBox')) { $('selfCheckBox').style.display = 'none'; $('selfCheckBox').innerHTML = ''; }
  if ($('ahEventsList')) $('ahEventsList').innerHTML = '';
  if ($('expWarn')) $('expWarn').style.display = 'none';
  if ($('btnLoadMoreTasks')) { $('btnLoadMoreTasks').hidden = true; $('btnLoadMoreTasks').disabled = false; }
  if (typeof updateTaskStats === 'function') updateTaskStats([]);
  if (typeof renderTaskHistoryScope === 'function') renderTaskHistoryScope();
  if ($('inKey')) $('inKey').value = '';
  if ($('exKey')) $('exKey').value = '';
  if ($('whEnabled')) $('whEnabled').checked = false;
  if ($('whUrl')) $('whUrl').value = '';
  if ($('whChatId')) $('whChatId').value = '';
  if ($('whSecret')) $('whSecret').value = '';
  if ($('whSecretStatus')) $('whSecretStatus').textContent = '';
  if ($('whQuietEnabled')) $('whQuietEnabled').checked = false;
  if ($('s3Enabled')) $('s3Enabled').checked = false;
  if ($('s3DeleteLocal')) $('s3DeleteLocal').checked = false;
  if ($('s3Endpoint')) $('s3Endpoint').value = '';
  if ($('s3Bucket')) $('s3Bucket').value = '';
  if ($('s3AccessKey')) $('s3AccessKey').value = '';
  if ($('s3SecretKey')) $('s3SecretKey').value = '';
  if ($('s3PublicBase')) $('s3PublicBase').value = '';
  if ($('s3SecretState')) $('s3SecretState').textContent = '';
  renderKey();
  if (typeof renderPool === 'function') renderPool();
  if (typeof renderTasks === 'function') renderTasks();
  if (typeof renderMedia === 'function') renderMedia();
  if (typeof renderApiKeys === 'function') renderApiKeys();
  if (typeof renderPlaygroundKeySelect === 'function') renderPlaygroundKeySelect();
  if (typeof renderCanvasKeySelect === 'function') renderCanvasKeySelect();
}

async function saveKey(remember = true){
  const candidate = $('key').value.trim();
  const attempt = ++keyAttempt;
  if (!candidate){
    KEY = '';
    _lsRemove(KEY_STORE);
    authOK = null;
    if (typeof stopAdminEventStream === 'function') stopAdminEventStream();
    resetSessionState();
    setAuth(false);
    toast('已清除 API Key', 'warn');
    return;
  }
  // Validate before replacing a working key or writing to browser storage.
  let nextRole = 'admin';
  try {
    const r = await fetch('/admin/status', {headers:{Authorization:'Bearer ' + candidate}});
    if (attempt !== keyAttempt) return;
    if (r.status === 401){
      $('key').value = KEY;
      return toast('密钥无效，请检查粘贴的内容', 'bad');
    }
    if (r.status === 403){
      let detail = '该密钥无权访问管理台（子 API Key 仅可用于 /v1/* 接口）';
      try { const j = await r.json(); if (j && typeof j.detail === 'string' && j.detail) detail = j.detail; } catch(_) {}
      $('key').value = KEY;
      return toast(detail, 'bad');
    }
    const statusJson = r.ok ? await r.json() : null;
    if (!statusJson || typeof statusJson.browser_running !== 'boolean') throw new Error();
    nextRole = statusJson.role === 'viewer' ? 'viewer' : 'admin';
  } catch (e) {
    if (attempt === keyAttempt) toast('无法验证密钥，请稍后重试', 'warn');
    return;
  }
  if (attempt !== keyAttempt) return;
  KEY = candidate;
  if (typeof stopAdminEventStream === 'function') stopAdminEventStream();
  resetSessionState();
  currentRole = nextRole;
  document.body.classList.toggle('role-viewer', currentRole === 'viewer');
  _lsSet('muse2api_role', currentRole);
  setAuth(true);
  if (remember){
    if (_lsSet(KEY_STORE, KEY)) toast('API Key 已保存到本机浏览器，下次打开自动带上', 'ok');
    else toast('本页已登录，浏览器未能保存密钥', 'warn');
  } else {
    toast('已验证，仅本页有效。点击「保存」可记住密钥', 'ok');
  }
  refreshAll();
}

function toast(msg, kind){
  const d = document.createElement('div');
  d.className = 'toast ' + (kind || '');
  d.textContent = msg;
  $('toasts').appendChild(d);
  setTimeout(() => { d.style.opacity = '0'; d.style.transition = '.3s'; }, 3600);
  setTimeout(() => d.remove(), 4000);
}

async function api(path, opts){
  opts = opts || {};
  opts.headers = Object.assign({'Content-Type':'application/json'}, opts.headers || {});
  const requestKey = KEY;
  const method = String(opts.method || 'GET').toUpperCase();
  const cleanPath = String(path || '').split('?')[0];
  const checksAuth = method === 'GET' && ['/admin/status', '/admin/accounts', '/admin/apikey'].includes(cleanPath);
  if (requestKey) opts.headers['Authorization'] = 'Bearer ' + requestKey;
  const r = await fetch(path, opts);
  const txt = await r.text();
  let data; try { data = JSON.parse(txt); } catch(e){ data = null; }
  // Public update checks, proxy errors and responses for previous keys cannot prove login.
  if (checksAuth && requestKey === KEY){
    if (r.status === 401 || (r.status === 403 && (cleanPath === '/admin/status' || cleanPath === '/admin/accounts'))) setAuth(false);
    else if (r.ok && data) setAuth(true);
  }
  if (r.status === 401){
    if (!checksAuth && data && typeof data.detail === 'string' && data.detail) {
      throw new Error(data.detail);
    }
    throw new Error('API Key 未填写或填写错误');
  }
  if (!r.ok) {
    let msg = '';
    if (data) {
      if (typeof data.detail === 'string') msg = data.detail;
      else if (Array.isArray(data.detail)) msg = data.detail.map(e => e.msg || 'Invalid value').join('; ');
      else if (typeof data.message === 'string') msg = data.message;
      else if (data.error) msg = typeof data.error === 'string' ? data.error : (data.error.message || JSON.stringify(data.error));
    }
    if (!msg && txt) {
      const statusHints = {
        400: '请求参数有误 (HTTP 400)，请检查输入内容',
        403: '服务器拒绝了该请求 (HTTP 403)，请确认登录状态与访问权限',
        404: '接口不存在 (HTTP 404)，可能是版本不匹配，请刷新页面或更新服务端',
        409: '账号或任务正在使用中，请稍后重试 (HTTP 409)',
        405: '服务端不支持该请求方式 (HTTP 405)，请刷新页面或更新服务端',
        413: '提交内容过大 (HTTP 413)，请减少本次提交的数据量后重试',
        429: '请求过于频繁 (HTTP 429)，请稍等片刻后重试',
        500: '服务端内部错误 (HTTP 500)，请稍后重试或查看服务器日志',
        502: '服务返回网关错误 (HTTP 502)，请稍后重试；持续失败请查看服务器日志',
        503: '服务暂时不可用 (HTTP 503)，可能正在重启或过载，请稍后重试',
        504: '网关超时 (HTTP 504)，上游处理时间过长，请稍后重试或调整反代超时设置',
      };
      msg = statusHints[r.status] || ('服务返回了无法解析的响应 (HTTP ' + r.status + ')，请稍后重试或查看服务器日志');
    }
    throw new Error(msg || ('HTTP ' + r.status));
  }
  return data;
}

function esc(s){
  return String(s == null ? '' : s).replace(/[&<>"']/g, c =>
    ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}
function fmtBytes(n){
  if (!n && n !== 0) return '—';
  if (n < 1024) return n + ' B';
  if (n < 1048576) return (n/1024).toFixed(1) + ' KB';
  return (n/1048576).toFixed(2) + ' MB';
}
function fmtTime(ts){
  if (!ts) return '—';
  const d = new Date(ts * 1000);
  const p = n => String(n).padStart(2,'0');
  return `${d.getFullYear()}-${p(d.getMonth()+1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}
function fmtDateLocal(ts){
  if (!ts) return '';
  const d = new Date(ts * 1000);
  const p = n => String(n).padStart(2,'0');
  return `${d.getFullYear()}-${p(d.getMonth()+1)}-${p(d.getDate())}`;
}
function safeUrl(u){
  const s = String(u == null ? '' : u).trim();
  if ((s.startsWith('/') && !s.startsWith('//')) || /^https?:\/\//i.test(s)) return s;
  return '#';
}
function ago(ts){
  if (!ts) return '从未';
  const s = Math.max(0, Math.floor(Date.now()/1000) - ts);
  if (s < 60) return s + ' 秒前';
  if (s < 3600) return Math.floor(s/60) + ' 分钟前';
  if (s < 86400) return Math.floor(s/3600) + ' 小时前';
  return Math.floor(s/86400) + ' 天前';
}
function cp(el){
  const t = el.parentElement.innerText.replace(/^(复制|Copy)\n?/, '');
  copyText(t);
}

/* ================= 页签 ================= */
let _skipCanvasAutoMountOnce = false;
function goTab(name, opts){
  if (name === 'canvas' && opts && opts.skipAutoMount) _skipCanvasAutoMountOnce = true;
  const b = document.querySelector(`nav.tabs button[data-t="${name}"]`);
  if (b) b.click();
}
function setCookieOpt(opt){
  document.querySelectorAll('.subtab[data-copt]').forEach(b => {
    const on = b.dataset.copt === opt;
    b.classList.toggle('active', on);
    b.setAttribute('aria-selected', on ? 'true' : 'false');
  });
  document.querySelectorAll('.copt-panel[data-copt-panel]').forEach(p => {
    p.classList.toggle('active', p.dataset.coptPanel === opt);
  });
  document.querySelectorAll('.copt-meta[data-copt-meta]').forEach(m => {
    m.classList.toggle('active', m.dataset.coptMeta === opt);
  });
  if (opt === 'cli' && $('inBase')) $('cmdText').textContent = buildCmd($('inBase').value);
  if (opt === 'weblogin') {
    if (typeof renderWebLoginProxySelect === 'function') renderWebLoginProxySelect();
    if (typeof renderWebLoginAccountSelect === 'function') renderWebLoginAccountSelect();
    if (typeof loadActiveWebLoginSessions === 'function') loadActiveWebLoginSessions();
  }
}
document.querySelectorAll('nav.tabs button').forEach(b => {
  b.onclick = () => {
    closeMediaPreview();
    document.querySelectorAll('nav.tabs button').forEach(x => x.classList.remove('active'));
    document.querySelectorAll('.tab').forEach(x => x.classList.remove('active'));
    b.classList.add('active');
    $('tab-' + b.dataset.t).classList.add('active');
    if (b.dataset.t === 'tasks') loadTasks();
    if (b.dataset.t === 'canvas' && typeof loadCanvasInfo === 'function') {
      const skip = _skipCanvasAutoMountOnce;
      _skipCanvasAutoMountOnce = false;
      loadCanvasInfo(!skip);
    }
    if (b.dataset.t === 'media') loadMedia();
    if (b.dataset.t === 'pool' && typeof loadProxies === 'function') loadProxies();
    if (b.dataset.t === 'settings') {
      const isViewer = typeof currentRole !== 'undefined' && currentRole === 'viewer';
      if (!isViewer) {
        loadApiKeys();
        if (typeof loadWebhook === 'function') loadWebhook();
        if (typeof loadS3Config === 'function') loadS3Config();
      } else if ($('apiKeyBody')) {
        $('apiKeyBody').innerHTML = '<tr><td colspan="8" class="empty">只读观察者模式无法查看或管理密钥</td></tr>';
      }
      if (typeof loadWebhookDeliveries === 'function') loadWebhookDeliveries();
      if (typeof loadAuditLog === 'function') loadAuditLog();
      if (typeof loadServerLogs === 'function') loadServerLogs();
      if (typeof loadAnalytics === 'function') loadAnalytics();
      if (typeof loadMaintenance === 'function') loadMaintenance();
      if (typeof loadNodes === 'function') loadNodes();
      if (typeof loadRequests === 'function') loadRequests();
    }
    if (b.dataset.t === 'play' && typeof renderPlayHistory === 'function') renderPlayHistory();
    if (b.dataset.t === 'cookie') $('cmdText').textContent = buildCmd($('inBase').value);
  };
});
(() => {
  const hdr = document.querySelector('body > header');
  if (!hdr) return;
  const sync = () => document.documentElement.style.setProperty('--header-h', Math.ceil(hdr.getBoundingClientRect().height) + 'px');
  sync();
  if (typeof ResizeObserver !== 'undefined') new ResizeObserver(sync).observe(hdr);
  window.addEventListener('resize', sync);
})();

/* ================= 接入信息 / API Key ================= */
let realKey = '';
let keyShown = false;

async function loadApikey(){
  const myGen = _sessionGen;
  try{
    const d = await api('/admin/apikey');
    if (myGen !== _sessionGen) return;
    realKey = d.api_key || '';
    $('inBase').value = d.base_url || (location.origin + '/v1');
    renderKey();
    fillExtFields(d.base_url);
    $('cmdText').textContent = buildCmd(d.base_url);
  }catch(e){
    if (myGen !== _sessionGen) return;
    realKey = '';
    renderKey();
    $('inBase').value = location.origin + '/v1';
    fillExtFields(location.origin);
    $('cmdText').textContent = '（先在右上角填入管理员 API Key，这里会生成完整命令）';
  }
}

function maskKey(k){
  if (!k) return '';
  return k.length <= 14 ? k : k.slice(0, 8) + '••••••••••••••' + k.slice(-4);
}
function renderKey(){
  $('inKey').value = keyShown ? realKey : maskKey(realKey);
  $('keyEye').textContent = keyShown ? '隐藏' : '显示';
}
function toggleKey(){ keyShown = !keyShown; renderKey(); }

function buildCmd(baseUrl){
  const root = (baseUrl || location.origin).replace(/\/v1\/?$/, '').replace(/\/+$/, '');
  return `python get_muse_cookie.py --base ${root} --key ${realKey || '你的API_KEY'} --label muse-01`;
}

async function copyText(v){
  if (!v) return toast('没有可复制的内容', 'warn');
  try{
    await navigator.clipboard.writeText(v);
    toast('已复制到剪贴板', 'ok');
  }catch(e){
    const ta = document.createElement('textarea');   // 非 https 时的兜底
    ta.value = v; ta.style.position = 'fixed'; ta.style.opacity = '0';
    document.body.appendChild(ta); ta.select();
    try { document.execCommand('copy'); toast('已复制到剪贴板', 'ok'); }
    catch(_){ toast('复制失败，请手动选中复制', 'warn'); }
    ta.remove();
  }
}
async function copyEl(id){ await copyText($(id).value); }
async function copyKey(){ await copyText(realKey); }
async function copyCmd(){ await copyText($('cmdText').textContent); }
async function copyExKey(){ await copyText($('exKey').value); }

/* 扩展方案：把 BASE URL / API Key 填进页面上的复制框 */
function fillExtFields(baseUrl){
  const root = (baseUrl || location.origin)
    .replace(/\/v1\/?$/i, '').replace(/\/+$/, '');
  if ($('exBase')) $('exBase').value = root;
  if ($('exKey')) $('exKey').value = realKey || '';
}
async function loadExtFiles(){
  const el = $('extFiles');
  if (!el) return;
  el.textContent = '读取中…';
  try{
    const d = await api('/admin/extension/files');
    const files = d.files || [];
    el.innerHTML = files.length
      ? `包含 ${files.length} 个文件：` + files.map(f => `<code>${esc(f)}</code>`).join('、')
      : '（扩展目录为空，请检查部署）';
  }catch(e){
    el.textContent = '读取失败：' + e.message;
  }
}

async function rotateKey(){
  if (!confirm('重新生成 API Key？\n\n旧 Key 会立即失效，已经接入的下游项目必须同步更新，否则会报 401。')) return;
  try{
    const d = await api('/admin/apikey/rotate', {method:'POST'});
    realKey = d.api_key;
    ++keyAttempt;
    KEY = d.api_key;
    const saved = _lsSet(KEY_STORE, KEY);
    $('key').value = KEY;
    keyShown = true; renderKey();
    fillExtFields($('inBase').value);
    $('cmdText').textContent = buildCmd($('inBase').value);
    if (typeof stopAdminEventStream === 'function') stopAdminEventStream();
    if (typeof startAdminEventStream === 'function') startAdminEventStream();
    if (typeof syncMuse2apiToCanvasIdb === 'function' && typeof _selectedCanvasCreds === 'function' && !$('canvasApiKey')?.value) syncMuse2apiToCanvasIdb(_selectedCanvasCreds());
    toast(saved ? '已生成新 Key 并立即生效，本页已自动更新' : '已生成新 Key 并立即生效（浏览器本地存储不可用，请手动复制保存）', saved ? 'ok' : 'warn');
  }catch(e){ toast('生成失败：' + e.message, 'bad'); }
}

async function setCustomMasterKey(){
  const raw = prompt('输入新的管理员主 API Key（至少 8 位可见 ASCII 字符，不含空格）：', '');
  if (raw === null) return;
  const val = raw.trim();
  if (val.length < 8) return toast('自定义 API Key 长度至少 8 位', 'warn');
  try{
    const d = await api('/admin/apikey', {method:'PUT', body: JSON.stringify({api_key: val})});
    realKey = d.api_key;
    ++keyAttempt;
    KEY = d.api_key;
    _lsSet(KEY_STORE, KEY);
    $('key').value = KEY;
    keyShown = true; renderKey();
    fillExtFields($('inBase').value);
    $('cmdText').textContent = buildCmd($('inBase').value);
    if (typeof stopAdminEventStream === 'function') stopAdminEventStream();
    if (typeof startAdminEventStream === 'function') startAdminEventStream();
    if (typeof syncMuse2apiToCanvasIdb === 'function' && typeof _selectedCanvasCreds === 'function' && !$('canvasApiKey')?.value) syncMuse2apiToCanvasIdb(_selectedCanvasCreds());
    toast('主 API Key 已更新并立即生效', 'ok');
  }catch(e){ toast('设置失败：' + e.message, 'bad'); }
}

/* ================= 多 API Key 与权限管理 ================= */
let _apiKeys = [];
let _apiKeyModels = [];

let _selectedApiKeys = new Set();

async function loadApiKeys(){
  const body = $('apiKeyBody');
  if (!body) return;
  const myGen = _sessionGen;
  try{
    const d = await api('/admin/apikeys');
    if (myGen !== _sessionGen) return;
    _apiKeys = d.api_keys || [];
    _apiKeyModels = d.models || [];
    const aliveIds = new Set(_apiKeys.map(k => String(k.id)));
    for (const sid of Array.from(_selectedApiKeys)) {
      if (!aliveIds.has(sid)) _selectedApiKeys.delete(sid);
    }
    if ($('apiKeyCount')) $('apiKeyCount').textContent = _apiKeys.length;
    renderApiKeys();
    if (typeof renderPlaygroundKeySelect === 'function') renderPlaygroundKeySelect();
    if (typeof renderCanvasKeySelect === 'function') renderCanvasKeySelect();
  }catch(e){
    if (myGen !== _sessionGen) return;
    _apiKeys = [];
    _selectedApiKeys.clear();
    if ($('apiKeyCount')) $('apiKeyCount').textContent = '0';
    updateApiKeyBatchBar();
    if (typeof renderPlaygroundKeySelect === 'function') renderPlaygroundKeySelect();
    if (typeof renderCanvasKeySelect === 'function') renderCanvasKeySelect();
    body.innerHTML = `<tr><td colspan="8" class="empty">加载失败：${esc(e.message)}</td></tr>`;
  }
}

function updateApiKeyBatchBar(){
  const bar = $('akBatchBar');
  const cntEl = $('akSelectedCount');
  const allCb = $('akSelectAll');
  const cnt = _selectedApiKeys.size;
  if (cntEl) cntEl.textContent = cnt;
  if (bar) bar.style.display = cnt > 0 ? 'flex' : 'none';
  if (allCb) {
    allCb.checked = _apiKeys.length > 0 && _apiKeys.every(k => _selectedApiKeys.has(String(k.id)));
  }
}

function toggleSelectAllApiKeys(checked){
  if (checked) {
    _apiKeys.forEach(k => _selectedApiKeys.add(String(k.id)));
  } else {
    _selectedApiKeys.clear();
  }
  document.querySelectorAll('#apiKeyBody input[data-ak-sel]').forEach(cb => { cb.checked = !!checked; });
  updateApiKeyBatchBar();
}

async function batchApiKeyAction(action){
  const ids = Array.from(_selectedApiKeys);
  if (!ids.length) return toast('请先勾选至少一个子密钥', 'warn');
  const labels = {enable:'批量启用', disable:'批量禁用', reset_daily:'重置今日配额', delete:'批量删除'};
  const lbl = labels[action] || action;
  if (!confirm(`确定对已选的 ${ids.length} 个子密钥执行「${lbl}」？`)) return;
  const myGen = _sessionGen;
  try{
    const r = await api('/admin/apikeys/batch-action', {
      method: 'POST',
      body: JSON.stringify({ids, action}),
    });
    if (_sessionGen !== myGen) return;
    toast(`✓ ${lbl}完成（影响 ${r.affected || 0} 个）`, 'ok');
    if (action === 'delete') _selectedApiKeys.clear();
    loadApiKeys();
  }catch(e){
    if (_sessionGen !== myGen) return;
    toast(`${lbl}失败：` + e.message, 'bad');
  }
}

function renderApiKeys(){
  const body = $('apiKeyBody');
  if (!body) return;
  if (!_apiKeys.length){
    body.innerHTML = '<tr><td colspan="8" class="empty">还没有子 API Key。点击右上角「+ 新建 API Key」创建并分配模型/账号权限。</td></tr>';
    updateApiKeyBatchBar();
    return;
  }
  const accList = (typeof accounts !== 'undefined' && Array.isArray(accounts)) ? accounts : [];
  body.innerHTML = _apiKeys.map(k => {
    const safeId = esc(encodeURIComponent(String(k.id)));
    const modelsTxt = (k.allowed_models && k.allowed_models.length)
      ? k.allowed_models.map(m => `<span class="badge info" style="margin:1px">${esc(m)}</span>`).join(' ')
      : '<span class="badge mute">全部模型</span>';
    const accBadges = (k.allowed_accounts && k.allowed_accounts.length)
      ? k.allowed_accounts.map(aid => {
          const hit = accList.find(a => a.id === aid);
          return `<span class="badge ok" style="margin:1px">${esc(hit ? hit.label : aid)}</span>`;
        })
      : [];
    const grpBadges = (k.allowed_groups && k.allowed_groups.length)
      ? k.allowed_groups.map(g => `<span class="badge info" style="margin:1px">#${esc(g)}</span>`)
      : [];
    const accsTxt = (accBadges.length || grpBadges.length)
      ? [...grpBadges, ...accBadges].join(' ')
      : '<span class="badge mute">全部账号</span>';
    const limits = [];
    if (k.rpm_limit > 0) limits.push(`${k.rpm_limit} RPM`);
    if (k.max_concurrency > 0) limits.push(`并发≤${k.max_concurrency}`);
    if (k.daily_limit > 0) limits.push(`今日 ${k.daily_count || 0}/${k.daily_limit}`);
    if (k.monthly_limit > 0) limits.push(`本月 ${k.monthly_count || 0}/${k.monthly_limit}`);
    if (k.total_limit > 0) limits.push(`总量 ${k.use_count || 0}/${k.total_limit}`);
    if (k.credit_limit > 0) limits.push(`积分 ${k.credits_used || 0}/${k.credit_limit}`);
    if (k.allowed_endpoints && k.allowed_endpoints.length) limits.push(`端点:${k.allowed_endpoints.join('/')}`);
    if (k.allowed_ips && k.allowed_ips.length) limits.push(`IP:${k.allowed_ips.length}条`);
    if (k.expires_at) {
      const expDay = fmtDateLocal(k.expires_at);
      limits.push(k.expired ? `已过期 ${expDay}` : `至 ${expDay}`);
    }
    const limitsHtml = limits.length
      ? `<div style="font-size:11px;margin-top:2px;color:${k.expired ? 'var(--bad)' : 'var(--muted)'}">${esc(limits.join(' · '))}</div>`
      : '';
    const isChecked = _selectedApiKeys.has(String(k.id));
    return `<tr>
      <td><input type="checkbox" data-ak-sel="${safeId}" ${isChecked ? 'checked' : ''} aria-label="选择 ${esc(k.name)}"></td>
      <td><b>${esc(k.name)}</b>${k.note ? `<div style="font-size:11px;color:var(--muted)">${esc(k.note)}</div>` : ''}${limitsHtml}</td>
      <td class="mono">${esc(k.masked_key || '')} <button type="button" class="ghost mini" data-ak-act="copy" data-ak-id="${safeId}">复制</button> <button type="button" class="ghost mini" data-ak-act="copycfg" data-ak-id="${safeId}">配置</button></td>
      <td>${modelsTxt}</td>
      <td>${accsTxt}</td>
      <td class="mono">${k.use_count || 0}${k.last_used ? `<br><small>${ago(k.last_used)}</small>` : ''}</td>
      <td><label class="switch"><input type="checkbox" data-ak-toggle="${safeId}" ${k.enabled ? 'checked' : ''}><span class="slider"></span></label></td>
      <td>
        <button type="button" class="ghost mini" data-ak-act="test" data-ak-id="${safeId}">测试</button>
        <button type="button" class="ghost mini" data-ak-act="topup" data-ak-id="${safeId}">充值</button>
        <button type="button" class="ghost mini" data-ak-act="rotate" data-ak-id="${safeId}">轮换</button>
        ${(k.daily_limit > 0 || k.daily_count > 0 || k.monthly_limit > 0 || k.monthly_count > 0 || k.credit_limit > 0 || k.credits_used > 0 || k.rpm_limit > 0) ? `<button type="button" class="ghost mini" data-ak-act="reset" data-ak-id="${safeId}">重置配额</button>` : ''}
        <button type="button" class="ghost mini" data-ak-act="edit" data-ak-id="${safeId}">编辑</button>
        <button type="button" class="danger mini" data-ak-act="del" data-ak-id="${safeId}">删除</button>
      </td>
    </tr>`;
  }).join('');
  updateApiKeyBatchBar();
}

$('apiKeyBody')?.addEventListener('click', (e) => {
  const btn = e.target.closest('button[data-ak-act]');
  if (!btn) return;
  const kid = decodeURIComponent(btn.dataset.akId || '');
  const act = btn.dataset.akAct;
  if (act === 'copy') {
    const hit = _apiKeys.find(x => x.id === kid);
    if (hit) copyText(hit.key);
  } else if (act === 'copycfg') {
    const hit = _apiKeys.find(x => x.id === kid);
    if (hit) openClientSnippets(hit.key, hit.name);
  } else if (act === 'test') {
    testApiKey(kid);
  } else if (act === 'topup') {
    topupApiKey(kid);
  } else if (act === 'rotate') {
    rotateApiKey(kid);
  } else if (act === 'reset') {
    resetApiKeyUsage(kid);
  } else if (act === 'edit') {
    openApiKeyDialog(kid);
  } else if (act === 'del') {
    deleteApiKey(kid);
  }
});

$('apiKeyBody')?.addEventListener('change', (e) => {
  const sel = e.target.closest('input[data-ak-sel]');
  if (sel) {
    const kid = decodeURIComponent(sel.dataset.akSel || '');
    if (sel.checked) _selectedApiKeys.add(kid);
    else _selectedApiKeys.delete(kid);
    updateApiKeyBatchBar();
    return;
  }
  const cb = e.target.closest('input[data-ak-toggle]');
  if (!cb) return;
  const kid = decodeURIComponent(cb.dataset.akToggle || '');
  toggleApiKey(kid, cb.checked);
});

async function exportApiKeysCsv(){
  try{
    const headers = {};
    if (KEY) headers['Authorization'] = 'Bearer ' + KEY;
    const res = await fetch('/admin/apikeys/export?format=csv', {headers});
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const blob = await res.blob();
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = `muse2api-apikeys-${Date.now()}.csv`;
    document.body.appendChild(a);
    a.click();
    setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 200);
    toast('子密钥报表 CSV 已导出（不含明文密钥）', 'ok');
  }catch(e){ toast('导出失败：' + e.message, 'bad'); }
}

function openBatchApiKeyDialog(){
  const dlg = $('batchApiKeyDialog');
  if (!dlg) return;
  if ($('batchAkResult')) { $('batchAkResult').value = ''; $('batchAkResult').style.display = 'none'; }
  if ($('bakCopyBtn')) $('bakCopyBtn').style.display = 'none';
  const box = $('bakModelsBox');
  if (box) {
    const models = _apiKeyModels.length ? _apiKeyModels : [
      {id:'muse-spark'},{id:'muse-image-2.0'},{id:'muse-image'},{id:'muse-video-2.0'},{id:'muse-video'}
    ];
    box.innerHTML = models.map(m =>
      `<label style="display:inline-flex;align-items:center;gap:4px;font-size:12px"><input type="checkbox" name="bakModel" value="${esc(m.id)}">${esc(m.id)}</label>`
    ).join('');
  }
  if (!dlg.open) dlg.showModal();
}

async function submitBatchApiKeys(){
  const myGen = _sessionGen;
  const btn = $('bakSubmitBtn');
  if (btn) btn.disabled = true;
  const payload = {
    prefix: ($('bakPrefix')?.value || 'team').trim(),
    count: Number($('bakCount')?.value || 5),
    daily_limit: Number($('bakDaily')?.value || 0),
    credit_limit: Number($('bakCredit')?.value || 0),
    allowed_models: Array.from(document.querySelectorAll('#bakModelsBox input[name="bakModel"]:checked')).map(x => x.value),
  };
  try{
    const r = await api('/admin/apikeys/batch', {method:'POST', body: JSON.stringify(payload)});
    if (_sessionGen !== myGen) return;
    const lines = (r.api_keys || []).map(k => `${k.name}: ${k.key}`).join('\n');
    if ($('batchAkResult')) { $('batchAkResult').value = lines; $('batchAkResult').style.display = ''; }
    if ($('bakCopyBtn')) $('bakCopyBtn').style.display = '';
    toast(`✓ 已批量生成 ${r.count || 0} 个子密钥`, 'ok');
    loadApiKeys();
  }catch(e){
    if (_sessionGen !== myGen) return;
    toast('批量生成失败：' + e.message, 'bad');
  }
  finally{ if (btn) btn.disabled = false; }
}

function openApiKeyDialog(kid){
  const dlg = $('apiKeyDialog');
  if (!dlg) return;
  const item = kid ? _apiKeys.find(x => x.id === kid) : null;
  $('apiKeyDialogTitle').textContent = item ? '编辑 API Key' : '新建 API Key';
  $('akId').value = item ? item.id : '';
  $('akName').value = item ? (item.name || '') : '';
  $('akSecret').value = '';
  $('akSecret').placeholder = item ? '留空保持原密钥不变，或输入新密钥' : '留空自动生成，或填写自定义密钥';
  $('akNote').value = item ? (item.note || '') : '';
  if ($('akRpm')) $('akRpm').value = item ? String(item.rpm_limit || 0) : '0';
  if ($('akDaily')) $('akDaily').value = item ? String(item.daily_limit || 0) : '0';
  if ($('akMonthly')) $('akMonthly').value = item ? String(item.monthly_limit || 0) : '0';
  if ($('akTotal')) $('akTotal').value = item ? String(item.total_limit || 0) : '0';
  if ($('akCreditLimit')) $('akCreditLimit').value = item ? String(item.credit_limit || 0) : '0';
  if ($('akMaxConc')) $('akMaxConc').value = item ? String(item.max_concurrency || 0) : '0';
  if ($('akAllowedIps')) $('akAllowedIps').value = (item && Array.isArray(item.allowed_ips)) ? item.allowed_ips.join(', ') : '';
  if ($('akDefaultCallback')) $('akDefaultCallback').value = item ? (item.default_callback_url || '') : '';
  const selEps = new Set((item && item.allowed_endpoints) || []);
  document.querySelectorAll('#akEndpointsBox input[name="akEndpoint"]').forEach(cb => { cb.checked = selEps.has(cb.value); });
  if ($('akExpires')) {
    $('akExpires').value = (item && item.expires_at)
      ? fmtDateLocal(item.expires_at)
      : '';
  }
  $('akError').textContent = '';

  const selModels = new Set((item && item.allowed_models) || []);
  const mBox = $('akModelsBox');
  const models = _apiKeyModels.length ? _apiKeyModels : [
    {id:'muse-spark', name:'Muse Spark'},
    {id:'muse-image', name:'Muse Image'},
    {id:'muse-image-2.0', name:'Muse Image 2.0'},
    {id:'muse-video', name:'Muse Video'},
    {id:'muse-video-2.0', name:'Muse Video 2.0'},
  ];
  mBox.innerHTML = models.map(m =>
    `<label style="display:inline-flex;align-items:center;gap:5px;padding:4px 8px;border:1px solid var(--line);border-radius:7px;font-size:12px;cursor:pointer">` +
    `<input type="checkbox" name="akModel" value="${esc(m.id)}" ${selModels.has(m.id) ? 'checked' : ''}>` +
    `<span>${esc(m.id)}</span></label>`
  ).join('');

  const selAccs = new Set((item && item.allowed_accounts) || []);
  const aBox = $('akAccountsBox');
  const accList = (typeof accounts !== 'undefined' && Array.isArray(accounts)) ? accounts : [];
  const existingIds = new Set(accList.map(a => a.id));
  const missingBound = Array.from(selAccs).filter(aid => !existingIds.has(aid));
  const boxes = accList.map(a =>
    `<label style="display:inline-flex;align-items:center;gap:5px;padding:4px 8px;border:1px solid var(--line);border-radius:7px;font-size:12px;cursor:pointer">` +
    `<input type="checkbox" name="akAcc" value="${esc(a.id)}" ${selAccs.has(a.id) ? 'checked' : ''}>` +
    `<span>${esc(a.label)} <small style="color:var(--muted)">(${esc(a.id)})</small></span></label>`
  );
  for (const deadId of missingBound) {
    boxes.push(
      `<label style="display:inline-flex;align-items:center;gap:5px;padding:4px 8px;border:1px solid var(--bad);border-radius:7px;font-size:12px;cursor:pointer">` +
      `<input type="checkbox" name="akAcc" value="${esc(deadId)}" checked>` +
      `<span style="color:var(--bad)">已删除账号 (${esc(deadId)})</span></label>`
    );
  }
  aBox.innerHTML = boxes.length
    ? boxes.join('')
    : '<span style="color:var(--muted);font-size:12px">暂无账号，请先在账号池导入。</span>';

  const selGroups = new Set((item && item.allowed_groups) || []);
  const gBox = $('akGroupsBox');
  if (gBox) {
    const knownGroups = Array.from(new Set([
      ...accList.flatMap(a => Array.isArray(a.groups) ? a.groups : []),
      ...Array.from(selGroups),
    ])).sort();
    gBox.innerHTML = knownGroups.length
      ? knownGroups.map(g =>
          `<label style="display:inline-flex;align-items:center;gap:5px;padding:4px 8px;border:1px solid var(--line);border-radius:7px;font-size:12px;cursor:pointer">` +
          `<input type="checkbox" name="akGroup" value="${esc(g)}" ${selGroups.has(g) ? 'checked' : ''}>` +
          `<span>#${esc(g)}</span></label>`
        ).join('')
      : '<span style="color:var(--muted);font-size:12px">暂无账号分组（可在账号池菜单设置分组或下方手动填写）。</span>';
  }
  if ($('akGroupsCustom')) $('akGroupsCustom').value = '';

  if (!dlg.open) dlg.showModal();
}

$('apiKeyForm')?.addEventListener('submit', async (e) => {
  e.preventDefault();
  const kid = $('akId').value.trim();
  const checkedGroups = Array.from(document.querySelectorAll('#akGroupsBox input[name="akGroup"]:checked')).map(x => x.value);
  const customGroups = ($('akGroupsCustom')?.value || '').split(/[,，;；\s]+/).map(s => s.trim().toLowerCase()).filter(Boolean);
  const allowedGroups = Array.from(new Set([...checkedGroups, ...customGroups]));
  const payload = {
    name: $('akName').value.trim(),
    allowed_models: Array.from(document.querySelectorAll('#akModelsBox input[name="akModel"]:checked')).map(x => x.value),
    allowed_accounts: Array.from(document.querySelectorAll('#akAccountsBox input[name="akAcc"]:checked')).map(x => x.value),
    allowed_groups: allowedGroups,
    rpm_limit: Number($('akRpm')?.value || 0) || 0,
    daily_limit: Number($('akDaily')?.value || 0) || 0,
    monthly_limit: Number($('akMonthly')?.value || 0) || 0,
    total_limit: Number($('akTotal')?.value || 0) || 0,
    credit_limit: Number($('akCreditLimit')?.value || 0) || 0,
    max_concurrency: Number($('akMaxConc')?.value || 0) || 0,
    allowed_endpoints: Array.from(document.querySelectorAll('#akEndpointsBox input[name="akEndpoint"]:checked')).map(x => x.value),
    allowed_ips: ($('akAllowedIps')?.value || '').split(/[,，;\s]+/).map(s => s.trim()).filter(Boolean),
    default_callback_url: ($('akDefaultCallback')?.value || '').trim(),
    expires_at: ($('akExpires')?.value || '').trim() || null,
    note: $('akNote').value.trim(),
  };
  const secretVal = $('akSecret').value.trim();
  if (secretVal) payload.key = secretVal;
  const saveBtn = $('akSaveBtn');
  if (saveBtn) saveBtn.disabled = true;
  $('akError').textContent = '';
  const myGen = _sessionGen;
  try{
    if (kid) {
      await api('/admin/apikeys/' + encodeURIComponent(kid), {method:'PATCH', body: JSON.stringify(payload)});
      if (_sessionGen !== myGen) return;
      toast('API Key 已更新', 'ok');
    } else {
      await api('/admin/apikeys', {method:'POST', body: JSON.stringify(payload)});
      if (_sessionGen !== myGen) return;
      toast('API Key 已创建', 'ok');
    }
    $('apiKeyDialog').close();
    loadApiKeys();
  }catch(err){
    if (_sessionGen !== myGen) return;
    $('akError').textContent = err.message;
  }finally{
    if (saveBtn) saveBtn.disabled = false;
  }
});

async function toggleApiKey(kid, enabled){
  try{
    await api('/admin/apikeys/' + encodeURIComponent(kid), {method:'PATCH', body: JSON.stringify({enabled})});
    toast(enabled ? '已启用该 API Key' : '已禁用该 API Key', 'ok');
    loadApiKeys();
  }catch(e){ toast('操作失败：' + e.message, 'bad'); loadApiKeys(); }
}

async function testApiKey(kid){
  const hit = _apiKeys.find(x => x.id === kid);
  if (!hit) return;
  const myGen = _sessionGen;
  try{
    const res = await fetch('/v1/models', {headers: {'Authorization': 'Bearer ' + hit.key}});
    if (_sessionGen !== myGen) return;
    const txt = await res.text();
    if (_sessionGen !== myGen) return;
    let data = {};
    try { data = JSON.parse(txt); } catch(_) {}
    if (!res.ok) {
      const msg = data?.error?.message || data?.detail || `HTTP ${res.status}`;
      return toast(`✗ ${hit.name} 测试失败：${msg}`, 'bad');
    }
    const ids = (data.data || []).map(m => m.id).join(', ') || '无可用模型';
    toast(`✓ ${hit.name} 可用（${(data.data || []).length} 个模型）：${ids}`, 'ok');
    loadApiKeys();
  }catch(e){
    if (_sessionGen !== myGen) return;
    toast(`✗ 测试失败：${e.message}`, 'bad');
  }
}

async function topupApiKey(kid){
  const hit = _apiKeys.find(x => x.id === kid);
  const rawC = prompt(`为 API Key「${hit ? hit.name : kid}」增加积分上限（留空或 0 表示不增加）：`, '100');
  if (rawC === null) return;
  const rawD = prompt('可选：延长有效期天数（留空或 0 表示不延长）：', '0');
  if (rawD === null) return;
  const addCredits = parseInt(String(rawC).trim() || '0', 10);
  const extendDays = parseInt(String(rawD).trim() || '0', 10);
  if (Number.isNaN(addCredits) || addCredits < 0 || Number.isNaN(extendDays) || extendDays < 0 || (addCredits === 0 && extendDays === 0)) {
    return toast('请输入大于 0 的积分或延长天数', 'warn');
  }
  try{
    await api('/admin/apikeys/' + encodeURIComponent(kid) + '/topup', {
      method: 'POST',
      body: JSON.stringify({add_credits: addCredits, extend_days: extendDays}),
    });
    toast(`已充值（+${addCredits} 积分 / +${extendDays} 天）`, 'ok');
    loadApiKeys();
  }catch(e){ toast('充值失败：' + e.message, 'bad'); }
}

async function rotateApiKey(kid){
  const hit = _apiKeys.find(x => x.id === kid);
  if (!confirm(`确定轮换 API Key「${hit ? hit.name : kid}」？轮换后旧密钥将立即失效，允许的模型/账号范围保持不变。`)) return;
  try{
    const r = await api('/admin/apikeys/' + encodeURIComponent(kid) + '/rotate', {method:'POST'});
    const newKey = r?.api_key?.key || '';
    if (newKey) {
      try { await navigator.clipboard.writeText(newKey); toast('已轮换并复制新密钥', 'ok'); }
      catch(_) { toast('已轮换密钥，请手动复制新值', 'ok'); }
    } else {
      toast('已轮换密钥', 'ok');
    }
    loadApiKeys();
  }catch(e){ toast('轮换失败：' + e.message, 'bad'); }
}

async function resetApiKeyUsage(kid){
  const hit = _apiKeys.find(x => x.id === kid);
  const hasMonthly = !!(hit && (hit.monthly_limit > 0 || hit.monthly_count > 0));
  const hasCredits = !!(hit && (hit.credit_limit > 0 || hit.credits_used > 0));
  const msg = (hasMonthly || hasCredits)
    ? `确定重置 API Key「${hit ? hit.name : kid}」的今日/本月/积分/限流计数？`
    : `确定重置 API Key「${hit ? hit.name : kid}」的今日配额与限流计数？`;
  if (!confirm(msg)) return;
  try{
    await api('/admin/apikeys/' + encodeURIComponent(kid) + '/reset-usage', {
      method:'POST',
      body: JSON.stringify({reset_monthly: hasMonthly, reset_credits: hasCredits}),
    });
    toast('已重置配额与限流计数', 'ok');
    loadApiKeys();
  }catch(e){ toast('重置失败：' + e.message, 'bad'); }
}

async function deleteApiKey(kid){
  const hit = _apiKeys.find(x => x.id === kid);
  if (!confirm(`确定删除 API Key「${hit ? hit.name : kid}」？删除后使用该密钥的下游将立即失效。`)) return;
  try{
    await api('/admin/apikeys/' + encodeURIComponent(kid), {method:'DELETE'});
    toast('已删除 API Key', 'ok');
    loadApiKeys();
  }catch(e){ toast('删除失败：' + e.message, 'bad'); }
}

/* ================= 多客户端配置生成器（含无限画布） ================= */
let _snippetKey = '';
let _snippetLabel = '';
let _snippetTab = 'canvas';

function openClientSnippets(apiKey, label){
  _snippetKey = apiKey || realKey || 'm2a_YOUR_API_KEY';
  _snippetLabel = label || 'API Key';
  const dlg = $('clientSnippetDialog');
  if (!dlg) return;
  if ($('clientSnippetTitle')) $('clientSnippetTitle').textContent = `客户端配置 · ${_snippetLabel}`;
  selectSnippetTab(_snippetTab || 'canvas');
  if (!dlg.open) dlg.showModal();
}

function selectSnippetTab(tab){
  _snippetTab = tab;
  document.querySelectorAll('#snippetTabs .seg-btn').forEach(b => {
    b.classList.toggle('active', b.dataset.snip === tab);
  });
  const base = ($('inBase')?.value || (location.origin + '/v1')).replace(/\/+$/, '');
  const root = base.replace(/\/v1$/i, '');
  const key = _snippetKey || 'm2a_YOUR_API_KEY';
  const noteEl = $('snippetNote');
  const codeEl = $('snippetCode');
  if (!noteEl || !codeEl) return;

  if (tab === 'canvas') {
    noteEl.textContent = '适用 hetun925/infinite-canvas：在「设置 → 模型渠道」添加 OpenAI 兼容渠道并拉取模型，全部 5 个模型均开箱即用。';
    codeEl.textContent = JSON.stringify({
      name: "muse2api",
      baseUrl: base,
      groups: [{
        id: "muse-default",
        name: _snippetLabel,
        apiKey: key,
        models: [
          { name: "muse-spark", capability: "text", scriptId: "openai-text" },
          { name: "muse-image", capability: "image", scriptId: "openai-image" },
          { name: "muse-image-2.0", capability: "image", scriptId: "openai-image" },
          { name: "muse-video", capability: "video", scriptId: "openai-video" },
          { name: "muse-video-2.0", capability: "video", scriptId: "openai-multimodal-video" }
        ]
      }]
    }, null, 2) +
    `\n\n# 备注：muse-video / muse-video-2.0 也支持内置 grok2api-video 脚本（返回 request_id）；\n# 若需在无限画布上传视频/音频参考素材进行编辑或续拍，请切换到上方「无限画布 Video 2.0 脚本」标签页复制自定义脚本。`;
  } else if (tab === 'canvas-video') {
    noteEl.textContent = '在无限画布中新建「自定义视频脚本」并粘贴下方代码，解锁多图/参考视频/音频与 edit/extend 全能力。';
    codeEl.textContent = `const { model, prompt, images, videos, audios, taskId, options, baseUrl, utils } = params;
if (taskId) {
  const state = await utils.http.get("/videos/" + encodeURIComponent(taskId));
  if (state.status === "failed" || state.status === "cancelled") {
    return { status: "failed" };
  }
  const rawUrl = state.video_url || state.url || state.video?.url || state.result?.url;
  if (rawUrl) {
    const url = /^(?:https?:|data:|blob:|asset:)/i.test(rawUrl)
      ? rawUrl
      : new URL(rawUrl, baseUrl).toString();
    return { status: "completed", result: { url } };
  }
  return { status: "pending" };
}
const toUrl = async (src) => (src.startsWith("blob:") ? await utils.toDataUrl(src) : src);
const body = {
  model: model || "muse-video-2.0",
  prompt,
  duration: Number(options.seconds) || 6,
  aspect_ratio: options.ratio && options.ratio !== "auto" ? options.ratio : undefined,
  resolution: options.resolution || undefined,
  video_mode: options.videoMode || (options.mode === "edit" ? "edit" : (options.mode === "extend" ? "extend" : undefined)),
};
if (images.length) body.images = await Promise.all(images.map(toUrl));
if (videos.length) body.videos = await Promise.all(videos.map(toUrl));
if (audios.length) body.audios = await Promise.all(audios.map(toUrl));
const created = await utils.http.post("/videos", body);
const id = created.id || created.task_id || created.request_id;
if (!id) throw new Error("video request failed");
return { id };`;
  } else if (tab === 'python') {
    noteEl.textContent = '使用官方 openai Python SDK（对话、流式、生图 n=1..4）。';
    codeEl.textContent = `from openai import OpenAI

client = OpenAI(base_url="${base}", api_key="${key}")

# 对话
resp = client.chat.completions.create(
    model="muse-spark",
    messages=[{"role": "user", "content": "你好，介绍一下你自己"}],
)
print(resp.choices[0].message.content)

# 并发生成多张图片
img = client.images.generate(
    model="muse-image-2.0",
    prompt="赛博朋克柴犬，霓虹灯背景",
    size="1:1",
    n=2,
)
for item in img.data:
    print(item.url)`;
  } else if (tab === 'node') {
    noteEl.textContent = '使用官方 openai Node.js / TypeScript SDK。';
    codeEl.textContent = `import OpenAI from "openai";

const client = new OpenAI({
  baseURL: "${base}",
  apiKey: "${key}",
});

const chat = await client.chat.completions.create({
  model: "muse-spark",
  messages: [{ role: "user", content: "Write a hello world in TS" }],
});
console.log(chat.choices[0].message.content);`;
  } else if (tab === 'claude') {
    noteEl.textContent = 'Anthropic Messages 兼容端点（适合问答/看图，不支持自主工具调用）。';
    codeEl.textContent = `# Linux / macOS
export ANTHROPIC_BASE_URL="${root}"
export ANTHROPIC_AUTH_TOKEN="${key}"
export ANTHROPIC_MODEL="muse-spark"

# PowerShell
$env:ANTHROPIC_BASE_URL="${root}"
$env:ANTHROPIC_AUTH_TOKEN="${key}"
$env:ANTHROPIC_MODEL="muse-spark"`;
  } else if (tab === 'mcp') {
    noteEl.textContent = '原生 MCP Server（Streamable HTTP JSON-RPC 2.0）：可直接接入 Cursor、Claude Desktop 或 Antigravity。';
    codeEl.textContent = JSON.stringify({
      mcpServers: {
        muse2api: {
          url: `${root}/mcp`,
          headers: {
            Authorization: `Bearer ${key}`
          }
        }
      }
    }, null, 2);
  } else if (tab === 'lobechat') {
    noteEl.textContent = '通用第三方平台（LobeChat / New-API / One-API / Cherry Studio）。';
    codeEl.textContent = `渠道类型: OpenAI 兼容
API Base URL: ${base}
API Key: ${key}
模型列表: muse-spark,muse-image,muse-image-2.0,muse-video,muse-video-2.0`;
  } else {
    noteEl.textContent = '通过 /v1/models 拉取模型能力，通过 /v1/usage 自助查询子密钥剩余配额。';
    codeEl.textContent = `# 获取模型与能力列表
curl "${base}/models" -H "Authorization: Bearer ${key}"

# 查询当前密钥剩余配额与并发
curl "${base}/usage" -H "Authorization: Bearer ${key}"

# 创建视频任务
curl -X POST "${base}/videos" \\
  -H "Authorization: Bearer ${key}" \\
  -H "Content-Type: application/json" \\
  -d '{"model":"muse-video-2.0","prompt":"海边日落，镜头缓慢推进","duration":6,"size":"16:9"}'`;
  }
}

/* ================= 主题切换 & Ctrl+K 快捷命令面板 ================= */
function initTheme(){
  const saved = _lsGet('muse2api_theme') || 'dark';
  document.documentElement.dataset.theme = saved === 'light' ? 'light' : 'dark';
  if ($('themeToggleBtn')) $('themeToggleBtn').textContent = saved === 'light' ? '☀️' : '🌙';
}
function toggleTheme(){
  const cur = document.documentElement.dataset.theme === 'light' ? 'light' : 'dark';
  const next = cur === 'light' ? 'dark' : 'light';
  document.documentElement.dataset.theme = next;
  _lsSet('muse2api_theme', next);
  if ($('themeToggleBtn')) $('themeToggleBtn').textContent = next === 'light' ? '☀️' : '🌙';
}
initTheme();

const _CMD_ITEMS = [
  {label: '跳转到：账号池', key: 'pool', run: () => goTab('pool')},
  {label: '跳转到：获取 Cookie', key: 'cookie', run: () => goTab('cookie')},
  {label: '跳转到：任务记录', key: 'tasks', run: () => goTab('tasks')},
  {label: '跳转到：媒体库', key: 'media', run: () => goTab('media')},
  {label: '跳转到：无限画布（内置创作工作台）', key: 'canvas infinite', run: () => goTab('canvas')},
  {label: '打开：无限画布全屏 (/canvas)', key: 'canvas fullscreen', run: () => typeof openCanvasFullscreen === 'function' ? openCanvasFullscreen() : window.open('/canvas', '_blank', 'noopener')},
  {label: '跳转到：接口测试', key: 'play', run: () => goTab('play')},
  {label: '跳转到：接入文档', key: 'docs', run: () => goTab('docs')},
  {label: '跳转到：系统设置', key: 'settings', run: () => goTab('settings')},
  {label: '打开：客户端配置（无限画布 / MCP）', key: 'canvas mcp config', run: () => openClientSnippets(realKey, '主密钥')},
  {label: '打开：子密钥自助门户 (/portal)', key: 'portal usage', run: () => window.open('/portal', '_blank', 'noopener')},
  {label: '操作：切换亮色 / 暗色主题', key: 'theme dark light', run: () => toggleTheme()},
  {label: '操作：立即刷新全部数据', key: 'refresh reload', run: () => refreshAll()},
];
function openCmdPalette(){
  const dlg = $('cmdPaletteDialog');
  if (!dlg) return;
  if ($('cmdPaletteInput')) $('cmdPaletteInput').value = '';
  renderCmdPalette();
  if (!dlg.open) dlg.showModal();
  $('cmdPaletteInput')?.focus();
}
function renderCmdPalette(){
  const listEl = $('cmdPaletteList');
  if (!listEl) return;
  const q = ($('cmdPaletteInput')?.value || '').trim().toLowerCase();
  const hits = _CMD_ITEMS.filter(it => !q || it.label.toLowerCase().includes(q) || it.key.includes(q));
  listEl.innerHTML = hits.length
    ? hits.map((it, idx) => `<button type="button" class="ghost" style="text-align:left;justify-content:flex-start" onclick="runCmdItem(${_CMD_ITEMS.indexOf(it)})">${esc(it.label)}</button>`).join('')
    : '<span style="color:var(--muted);font-size:12px">无匹配命令</span>';
}
function runCmdItem(idx){
  const dlg = $('cmdPaletteDialog');
  if (dlg?.open) dlg.close();
  const it = _CMD_ITEMS[idx];
  if (it) it.run();
}
document.addEventListener('keydown', e => {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
    e.preventDefault();
    openCmdPalette();
  }
});

