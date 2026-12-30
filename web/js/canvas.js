/* ================= 内置无限画布工作台 ================= */
const MUSE2API_CANVAS_FIXED_STORES = [
  'app_state', 'projects_v1', 'works', 'device_preferences',
  'image_files', 'image_previews', 'media_files',
  'image_generation_logs', 'video_generation_logs', 'audio_generation_logs',
  'create_agent_records', 'agent_chat', 'prompt_cache',
  'workspace_config', 'channels', 'plugin_video_tasks',
  'local-forage-detect-blob-support'
];

const MUSE2API_CANVAS_MODELS = [
  { name: 'muse-spark', capability: 'text', scriptId: 'openai-text' },
  { name: 'muse-image-2.0', capability: 'image', scriptId: 'openai-image' },
  { name: 'muse-image', capability: 'image', scriptId: 'openai-image' },
  { name: 'muse-video-2.0', capability: 'video', scriptId: 'openai-multimodal-video' },
  { name: 'muse-video', capability: 'video', scriptId: 'openai-video' }
];

let _canvasInfo = null;
let _canvasMounted = false;

function renderCanvasKeySelect(){
  const sel = $('canvasApiKey');
  if (!sel) return;
  const prev = sel.value;
  const list = (typeof _apiKeys !== 'undefined' && Array.isArray(_apiKeys)) ? _apiKeys : [];
  const opts = ['<option value="">当前管理员主密钥</option>'];
  for (const k of list) {
    if (!k.enabled || k.expired) continue;
    const hint = (k.allowed_models && k.allowed_models.length) ? ` [${k.allowed_models.join(', ')}]` : '';
    opts.push(`<option value="${esc(k.id)}">${esc(k.name)}${esc(hint)}</option>`);
  }
  sel.innerHTML = opts.join('');
  if (prev && Array.from(sel.options).some(o => o.value === prev)) sel.value = prev;
}

function _selectedCanvasCreds(){
  const selId = $('canvasApiKey')?.value || '';
  const base = ((_canvasInfo && _canvasInfo.base_url) || (location.origin + '/v1')).replace(/\/+$/, '');
  if (selId && typeof _apiKeys !== 'undefined' && Array.isArray(_apiKeys)) {
    const hit = _apiKeys.find(k => String(k.id) === selId);
    if (hit && hit.key) {
      return {
        baseUrl: base,
        apiKey: String(hit.key),
        keyName: String(hit.name || hit.id),
        allowedModels: Array.isArray(hit.allowed_models) && hit.allowed_models.length ? hit.allowed_models : null
      };
    }
  }
  if (typeof currentRole !== 'undefined' && currentRole === 'viewer') {
    return {
      baseUrl: base,
      apiKey: '',
      keyName: '只读观察者（不可调用 /v1）',
      allowedModels: null,
      viewerBlocked: true,
    };
  }
  return {
    baseUrl: base,
    apiKey: String((typeof realKey !== 'undefined' && realKey) || KEY || ''),
    keyName: 'muse2api (主密钥)',
    allowedModels: null
  };
}

function syncMuse2apiToCanvasIdb(creds){
  const baseUrl = String(creds.baseUrl || (location.origin + '/v1')).replace(/\/+$/, '');
  const apiKey = String(creds.apiKey || '');
  const keyName = String(creds.keyName || 'muse2api');
  const allowed = Array.isArray(creds.allowedModels) && creds.allowedModels.length ? creds.allowedModels : null;
  const models = allowed
    ? MUSE2API_CANVAS_MODELS.filter(m => allowed.includes(m.name))
    : MUSE2API_CANVAS_MODELS;
  const finalModels = models.length ? models : MUSE2API_CANVAS_MODELS;

  try {
    localStorage.setItem('muse2api_canvas_bridge', JSON.stringify({
      baseUrl,
      apiKey,
      keyName,
      models: finalModels.map(m => m.name),
      updatedAt: Date.now()
    }));
  } catch (_) {}

  if (!apiKey || !window.indexedDB) return Promise.resolve(false);
  const fp = baseUrl + '|' + apiKey + '|' + finalModels.map(m => m.name).join(',');

  return new Promise(resolve => {
    let settled = false;
    let timer = null;
    const done = ok => {
      if (!settled) {
        settled = true;
        if (timer) { clearTimeout(timer); timer = null; }
        resolve(ok);
      }
    };
    timer = setTimeout(() => done(false), 5000);
    function upsert(db){
      if (!db.objectStoreNames.contains('channels')) { db.close(); done(false); return; }
      try {
        const tx = db.transaction(['channels'], 'readwrite');
        const st = tx.objectStore('channels');
        const getReq = st.get('channels');
        getReq.onsuccess = () => {
          const list = Array.isArray(getReq.result) ? getReq.result.slice() : [];
          const ch = {
            id: 'muse2api',
            name: 'muse2api (内置)',
            baseUrl,
            groups: [{
              id: 'muse2api-default',
              name: keyName,
              apiKey,
              hasApiKey: true,
              models: finalModels
            }]
          };
          const idx = list.findIndex(item => item && item.id === 'muse2api');
          if (idx >= 0) list[idx] = ch; else list.unshift(ch);
          st.put(list, 'channels');
        };
        tx.oncomplete = () => {
          try { localStorage.setItem('muse2api_canvas_synced_fp', fp); } catch (_) {}
          db.close();
          done(true);
        };
        tx.onerror = () => { db.close(); done(false); };
        tx.onabort = () => { db.close(); done(false); };
      } catch (_) { db.close(); done(false); }
    }
    const ensureStores = db => {
      for (const name of MUSE2API_CANVAS_FIXED_STORES) {
        if (!db.objectStoreNames.contains(name)) db.createObjectStore(name);
      }
    };
    const req = indexedDB.open('infinite-canvas-v1');
    req.onblocked = () => done(false);
    req.onupgradeneeded = () => ensureStores(req.result);
    req.onsuccess = () => {
      const db = req.result;
      if (!db.objectStoreNames.contains('channels')) {
        const nextVer = db.version + 1;
        db.close();
        const req2 = indexedDB.open('infinite-canvas-v1', nextVer);
        req2.onblocked = () => done(false);
        req2.onupgradeneeded = () => ensureStores(req2.result);
        req2.onsuccess = () => upsert(req2.result);
        req2.onerror = () => done(false);
        return;
      }
      upsert(db);
    };
    req.onerror = () => done(false);
  });
}

function clearMuse2apiFromCanvasIdb(){
  if (!window.indexedDB) return Promise.resolve(false);
  return new Promise(resolve => {
    let settled = false;
    const done = ok => { if (!settled) { settled = true; resolve(ok); } };
    const timer = setTimeout(() => done(false), 5000);
    const req = indexedDB.open('infinite-canvas-v1');
    req.onblocked = () => { clearTimeout(timer); done(false); };
    req.onerror = () => { clearTimeout(timer); done(false); };
    req.onupgradeneeded = () => {
      // Do not create an empty database just to clear it.
      try { req.transaction && req.transaction.abort(); } catch (_) {}
      clearTimeout(timer);
      done(false);
    };
    req.onsuccess = () => {
      clearTimeout(timer);
      const db = req.result;
      if (!db.objectStoreNames.contains('channels')) { db.close(); done(false); return; }
      try {
        const tx = db.transaction(['channels'], 'readwrite');
        const st = tx.objectStore('channels');
        const getReq = st.get('channels');
        getReq.onsuccess = () => {
          if (!Array.isArray(getReq.result)) return;
          const next = getReq.result.filter(item => !(item && item.id === 'muse2api'));
          if (next.length !== getReq.result.length) st.put(next, 'channels');
        };
        tx.oncomplete = () => { db.close(); done(true); };
        tx.onerror = () => { db.close(); done(false); };
        tx.onabort = () => { db.close(); done(false); };
      } catch (_) { db.close(); done(false); }
    };
  });
}

async function loadCanvasInfo(autoMount){
  const myGen = typeof _sessionGen !== 'undefined' ? _sessionGen : 0;
  renderCanvasKeySelect();
  const badge = $('canvasStatusBadge');
  const wrap = $('canvasFrameWrap');
  const miss = $('canvasUnavailableBox');
  try {
    const info = await api('/admin/canvas/info');
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    _canvasInfo = info;
  } catch (e) {
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    if (badge) { badge.className = 'badge bad'; badge.textContent = '检测失败'; }
    return;
  }
  const extBox = $('canvasExternalBox');
  const extLink = $('canvasExternalLink');
  if (_canvasInfo.mode === 'embedded') {
    const creds = _selectedCanvasCreds();
    if (creds.viewerBlocked) {
      if (badge) { badge.className = 'badge warn'; badge.textContent = '只读模式受限'; }
      if (wrap) wrap.style.display = 'none';
      if (miss) miss.style.display = 'none';
      if (extBox) extBox.style.display = 'none';
      toast('只读观察者模式无法调用 /v1/* 接口，请使用管理员主密钥登录以启用无限画布', 'warn');
      return;
    }
    if (badge) { badge.className = 'badge ok'; badge.textContent = '已内置就绪'; }
    if (wrap) wrap.style.display = '';
    if (miss) miss.style.display = 'none';
    if (extBox) extBox.style.display = 'none';
    if (autoMount && !_canvasMounted) await syncAndLoadCanvas(false);
  } else if (_canvasInfo.mode === 'external') {
    if (badge) { badge.className = 'badge info'; badge.textContent = '外接模式'; }
    if (wrap) wrap.style.display = 'none';
    if (miss) miss.style.display = 'none';
    if (extBox) extBox.style.display = '';
    if (extLink) extLink.href = safeUrl(_canvasInfo.canvas_url);
  } else {
    if (badge) { badge.className = 'badge warn'; badge.textContent = '未挂载'; }
    if (wrap) wrap.style.display = 'none';
    if (miss) miss.style.display = '';
    if (extBox) extBox.style.display = 'none';
  }
}

async function syncAndLoadCanvas(reloadFrame){
  const myGen = typeof _sessionGen !== 'undefined' ? _sessionGen : 0;
  if (!_canvasInfo) await loadCanvasInfo(false);
  if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
  const creds = _selectedCanvasCreds();
  if (creds.viewerBlocked) {
    toast('只读观察者密钥不能调用 /v1/* 接口，请在下拉框选择可用子密钥或使用管理员主密钥登录', 'warn');
    return;
  }
  if (_canvasInfo && _canvasInfo.mode === 'external') {
    openCanvasFullscreen();
    return;
  }
  if (!_canvasInfo || _canvasInfo.mode !== 'embedded') {
    toast('当前节点未挂载内置无限画布静态产物', 'warn');
    return;
  }
  await syncMuse2apiToCanvasIdb(creds);
  if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
  const frame = $('canvasFrame');
  if (frame) {
    if (reloadFrame || !_canvasMounted || !frame.getAttribute('src')) {
      frame.src = '/canvas?_m2a=' + Date.now();
      _canvasMounted = true;
    }
  }
  if (reloadFrame) toast('✓ 已同步密钥与 5 个模型并加载无限画布', 'ok');
}

async function openCanvasRoute(route){
  const myGen = typeof _sessionGen !== 'undefined' ? _sessionGen : 0;
  if (!_canvasInfo) await loadCanvasInfo(false);
  if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
  const creds = _selectedCanvasCreds();
  if (creds.viewerBlocked) {
    toast('只读观察者密钥不能调用 /v1/* 接口，请在下拉框选择可用子密钥或使用管理员主密钥登录', 'warn');
    return;
  }
  const target = (route && route.startsWith('/')) ? route : '/canvas';
  if (_canvasInfo && _canvasInfo.mode === 'external') {
    const ext = safeUrl(_canvasInfo.canvas_url);
    if (ext && ext !== '#') window.open(ext, '_blank', 'noopener,noreferrer');
    return;
  }
  await syncMuse2apiToCanvasIdb(creds);
  if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
  const frame = $('canvasFrame');
  if (frame && _canvasInfo && _canvasInfo.mode === 'embedded') {
    frame.src = target + '?_m2a=' + Date.now();
    _canvasMounted = true;
  }
}

async function openCanvasFullscreen(){
  const myGen = typeof _sessionGen !== 'undefined' ? _sessionGen : 0;
  if (!_canvasInfo) await loadCanvasInfo(false);
  if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
  const creds = _selectedCanvasCreds();
  if (creds.viewerBlocked) {
    toast('只读观察者密钥不能调用 /v1/* 接口，请在下拉框选择可用子密钥或使用管理员主密钥登录', 'warn');
    return;
  }
  if (_canvasInfo && _canvasInfo.mode === 'external') {
    const ext = safeUrl(_canvasInfo.canvas_url);
    if (ext && ext !== '#') {
      window.open(ext, '_blank', 'noopener,noreferrer');
      toast('已打开外接画布（出于安全考虑，未在 URL 参数中传递 API Key）', 'ok');
      return;
    }
  }
  if (!_canvasInfo || _canvasInfo.mode !== 'embedded') {
    toast('当前节点未挂载内置无限画布静态产物', 'warn');
    return;
  }
  await syncMuse2apiToCanvasIdb(creds);
  if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
  window.open('/canvas', '_blank', 'noopener,noreferrer');
}

function pushMediaAssetsToCanvasIdb(items){
  if (!Array.isArray(items) || !items.length || !window.indexedDB) return Promise.resolve(0);
  const ensureStores = db => {
    for (const name of MUSE2API_CANVAS_FIXED_STORES) {
      if (!db.objectStoreNames.contains(name)) db.createObjectStore(name);
    }
  };
  const nowIso = new Date().toISOString();
  const buildAsset = m => {
    const rawUrl = safeUrl(String(m.external_url || m.url || ''));
    const fullUrl = rawUrl.startsWith('/') ? (location.origin + rawUrl) : rawUrl;
    const isVid = m.kind === 'video';
    const ext = String(m.name || '').split('.').pop().toLowerCase();
    const mime = isVid
      ? (ext === 'webm' ? 'video/webm' : 'video/mp4')
      : (ext === 'webp' ? 'image/webp' : ext === 'jpg' || ext === 'jpeg' ? 'image/jpeg' : 'image/png');
    const safeId = 'm2a_' + String(m.name || '').replace(/[^A-Za-z0-9_-]/g, '_');
    const thumbSafe = m.thumbnail_url ? safeUrl(String(m.thumbnail_url)) : '';
    return {
      id: safeId,
      title: String(m.prompt || m.name || 'muse2api').slice(0, 60),
      coverUrl: isVid && thumbSafe && thumbSafe !== '#' ? (thumbSafe.startsWith('/') ? location.origin + thumbSafe : thumbSafe) : '',
      createdAt: nowIso,
      updatedAt: nowIso,
      source: 'muse2api 媒体库',
      kind: isVid ? 'video' : 'image',
      data: isVid
        ? { url: fullUrl, width: 1280, height: 720, bytes: Number(m.bytes || 0), mimeType: mime }
        : { dataUrl: fullUrl, width: 1024, height: 1024, bytes: Number(m.bytes || 0), mimeType: mime }
    };
  };
  return new Promise(resolve => {
    let settled = false;
    let timer = null;
    const done = val => {
      if (!settled) {
        settled = true;
        if (timer) { clearTimeout(timer); timer = null; }
        resolve(val);
      }
    };
    timer = setTimeout(() => done(0), 5000);
    function write(db){
      if (!db.objectStoreNames.contains('app_state')) { db.close(); done(0); return; }
      let added = 0;
      try {
        const tx = db.transaction(['app_state'], 'readwrite');
        const st = tx.objectStore('app_state');
        const key = 'infinite-canvas:asset_store';
        const req = st.get(key);
        req.onsuccess = () => {
          let doc = { state: { assets: [] }, version: 0 };
          try {
            if (typeof req.result === 'string' && req.result) doc = JSON.parse(req.result);
            else if (req.result && typeof req.result === 'object') doc = req.result;
          } catch (_) {}
          if (!doc || typeof doc !== 'object') doc = { state: { assets: [] }, version: 0 };
          if (!doc.state || typeof doc.state !== 'object') doc.state = { assets: [] };
          const list = Array.isArray(doc.state.assets) ? doc.state.assets.slice() : [];
          for (const m of items) {
            const rec = buildAsset(m);
            const idx = list.findIndex(x => x && x.id === rec.id);
            if (idx >= 0) list[idx] = rec; else list.unshift(rec);
            added++;
          }
          doc.state.assets = list;
          doc.version = 0;
          st.put(JSON.stringify(doc), key);
        };
        tx.oncomplete = () => { db.close(); done(added); };
        tx.onerror = () => { db.close(); done(0); };
        tx.onabort = () => { db.close(); done(0); };
      } catch (_) { db.close(); done(0); }
    }
    const openReq = indexedDB.open('infinite-canvas-v1');
    openReq.onblocked = () => done(0);
    openReq.onupgradeneeded = () => ensureStores(openReq.result);
    openReq.onsuccess = () => {
      const db = openReq.result;
      if (!db.objectStoreNames.contains('app_state')) {
        const nextVer = db.version + 1;
        db.close();
        const r2 = indexedDB.open('infinite-canvas-v1', nextVer);
        r2.onblocked = () => done(0);
        r2.onupgradeneeded = () => ensureStores(r2.result);
        r2.onsuccess = () => write(r2.result);
        r2.onerror = () => done(0);
        return;
      }
      write(db);
    };
    openReq.onerror = () => done(0);
  });
}

async function sendMediaToCanvas(name){
  const myGen = typeof _sessionGen !== 'undefined' ? _sessionGen : 0;
  if (_selectedCanvasCreds().viewerBlocked) {
    toast('只读观察者模式无法调用 /v1/* 接口，请使用管理员主密钥登录以启用无限画布', 'warn');
    return;
  }
  if (!_canvasInfo) await loadCanvasInfo(false);
  if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
  if (!_canvasInfo || _canvasInfo.mode !== 'embedded') {
    toast('当前节点未内置同源无限画布，无法自动写入浏览器素材库', 'warn');
    return;
  }
  const item = (typeof _allMedia !== 'undefined' && Array.isArray(_allMedia))
    ? _allMedia.find(m => m.name === name) : null;
  if (!item) return toast('未找到该媒体文件', 'warn');
  const n = await pushMediaAssetsToCanvasIdb([item]);
  if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
  if (n > 0) {
    toast(`✓ 已推送 ${item.name} 到无限画布素材库`, 'ok');
    goTab('canvas', {skipAutoMount: true});
    await openCanvasRoute('/assets');
  } else {
    toast('推送到画布素材库失败', 'bad');
  }
}

async function batchSendMediaToCanvas(){
  const myGen = typeof _sessionGen !== 'undefined' ? _sessionGen : 0;
  if (_selectedCanvasCreds().viewerBlocked) {
    toast('只读观察者模式无法调用 /v1/* 接口，请使用管理员主密钥登录以启用无限画布', 'warn');
    return;
  }
  if (!_canvasInfo) await loadCanvasInfo(false);
  if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
  if (!_canvasInfo || _canvasInfo.mode !== 'embedded') {
    toast('当前节点未内置同源无限画布，无法自动写入浏览器素材库', 'warn');
    return;
  }
  const names = Array.from(_selectedMedia);
  if (!names.length) return toast('请先选择媒体文件', 'warn');
  const items = _allMedia.filter(m => names.includes(m.name));
  const n = await pushMediaAssetsToCanvasIdb(items);
  if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
  if (n > 0) {
    toast(`✓ 已推送 ${n} 个文件到无限画布素材库`, 'ok');
    goTab('canvas', {skipAutoMount: true});
    await openCanvasRoute('/assets');
  } else {
    toast('推送到画布素材库失败', 'bad');
  }
}
