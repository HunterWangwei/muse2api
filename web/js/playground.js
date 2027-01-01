let _chatAbort = null;
let _chatTurns = [];
let _playTemplates = [];

function _updateChatTurnBadge(){
  const badge = $('chatTurnBadge');
  if (!badge) return;
  const turns = Math.floor(_chatTurns.length / 2);
  badge.textContent = LANG === 'en' ? `${turns} turns` : `${turns} 轮`;
}

function clearChatHistory(){
  _chatTurns = [];
  _updateChatTurnBadge();
  toast('已清空对话上下文', 'ok');
}

async function loadTemplates(){
  const myGen = typeof _sessionGen !== 'undefined' ? _sessionGen : 0;
  try{
    const d = await api('/admin/templates');
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    _playTemplates = Array.isArray(d.templates) ? d.templates : [];
  }catch(_){
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    try{
      const d2 = await _playApi('/v1/templates');
      if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
      _playTemplates = Array.isArray(d2.data) ? d2.data : [];
    }catch(__){
      if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
      _playTemplates = [];
    }
  }
  const map = {chat: 'tplSelectChat', image: 'tplSelectImg', video: 'tplSelectVid'};
  for (const [kind, id] of Object.entries(map)) {
    const sel = $(id);
    if (!sel) continue;
    const prev = sel.value;
    const items = _playTemplates.filter(t => t.kind === kind);
    sel.innerHTML = `<option value="">${LANG === 'en' ? 'Select template…' : '选择模板…'}</option>` +
      items.map(t => `<option value="${esc(t.id)}">${t.builtin ? '[内置] ' : ''}${esc(t.name)}</option>`).join('');
    if (prev && items.some(t => t.id === prev)) sel.value = prev;
  }
  renderTemplatesTable();
}

function renderTemplatesTable(){
  const body = $('tplTableBody');
  if ($('tplCount')) $('tplCount').textContent = _playTemplates.length;
  if (!body) return;
  if (!_playTemplates.length) {
    body.innerHTML = '<tr><td colspan="5" class="empty">暂无模板</td></tr>';
    return;
  }
  const isViewer = typeof currentRole !== 'undefined' && currentRole === 'viewer';
  body.innerHTML = _playTemplates.map(t => {
    const meta = [t.model, t.size, t.duration ? `${t.duration}s` : ''].filter(Boolean).join(' · ') || '—';
    const vars = Array.isArray(t.variables) && t.variables.length
      ? ' ' + t.variables.map(v => `<span class="badge purple mono">{{${esc(v.name)}}}</span>`).join('')
      : '';
    const act = t.builtin
      ? `<button type="button" class="ghost mini" data-tpl-act="use" data-tpl-id="${esc(encodeURIComponent(String(t.id)))}">试用</button> <span class="badge mute">内置</span>`
      : isViewer
        ? `<button type="button" class="ghost mini" data-tpl-act="use" data-tpl-id="${esc(encodeURIComponent(String(t.id)))}">试用</button>`
        : `<button type="button" class="ghost mini" data-tpl-act="use" data-tpl-id="${esc(encodeURIComponent(String(t.id)))}">试用</button> ` +
          `<button type="button" class="ghost mini" data-tpl-act="edit" data-tpl-id="${esc(encodeURIComponent(String(t.id)))}">编辑</button> ` +
          `<button type="button" class="danger mini" data-tpl-act="del" data-tpl-id="${esc(encodeURIComponent(String(t.id)))}">删除</button>`;
    return `<tr><td><b>${esc(t.name)}</b>${vars}</td><td><span class="badge info">${esc(t.kind)}</span></td>` +
      `<td class="mono">${esc(meta)}</td><td class="ellip" style="max-width:260px" title="${esc(t.prompt || '')}">${esc(t.prompt || '')}</td><td>${act}</td></tr>`;
  }).join('');
}

$('tplTableBody')?.addEventListener('click', (e) => {
  const btn = e.target.closest('button[data-tpl-act]');
  if (!btn) return;
  let tid = btn.dataset.tplId || '';
  try { tid = decodeURIComponent(tid); } catch(_) {}
  const act = btn.dataset.tplAct;
  if (act === 'use') useTemplateInPlay(tid);
  else if (act === 'edit') editTemplateItem(tid);
  else if (act === 'del') deleteTemplateItem(tid);
});

async function exportTemplatePack(){
  const myGen = typeof _sessionGen !== 'undefined' ? _sessionGen : 0;
  try{
    const pack = await api('/admin/templates/export');
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    const blob = new Blob([JSON.stringify(pack, null, 2)], {type: 'application/json'});
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `muse2api-templates-${new Date().toISOString().slice(0,10)}.json`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    toast(`✓ 已导出 ${pack.count || 0} 条自定义模板`, 'ok');
  }catch(e){
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    toast('导出模板包失败：' + e.message, 'bad');
  }
}

document.addEventListener('click', (e) => {
  if (e.target.closest('[data-tpl-export]')) exportTemplatePack();
  else if (e.target.closest('[data-tpl-import]')) $('tplImportFile')?.click();
});

$('tplImportFile')?.addEventListener('change', async (e) => {
  const inp = e.target;
  const file = inp.files && inp.files[0];
  inp.value = '';
  if (!file) return;
  const myGen = typeof _sessionGen !== 'undefined' ? _sessionGen : 0;
  try{
    const text = await file.text();
    const parsed = JSON.parse(text);
    const list = Array.isArray(parsed) ? parsed : (Array.isArray(parsed && parsed.templates) ? parsed.templates : null);
    if (!list || !list.length) return toast('模板包文件格式无效或为空', 'warn');
    const mode = confirm('点击「确定」合并导入（同名更新），点击「取消」取消操作？') ? 'merge' : '';
    if (!mode) return;
    const r = await api('/admin/templates/import', {method: 'POST', body: JSON.stringify({mode, templates: list})});
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    toast(`✓ 导入完成：新增 ${r.imported || 0}，更新 ${r.updated || 0}，跳过 ${r.skipped || 0}`, 'ok');
    loadTemplates();
  }catch(err){
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    toast('导入模板包失败：' + err.message, 'bad');
  }
});

function _renderTemplateVarsBar(kind, tpl){
  const barId = kind === 'chat' ? 'tplVarsChat' : kind === 'image' ? 'tplVarsImg' : 'tplVarsVid';
  const targetId = kind === 'chat' ? 'chatPrompt' : kind === 'image' ? 'imgPrompt' : 'vidPrompt';
  const bar = $(barId);
  if (!bar) return;
  const vars = Array.isArray(tpl && tpl.variables) ? tpl.variables : [];
  if (!vars.length) {
    bar.style.display = 'none';
    bar.innerHTML = '';
    return;
  }
  bar.style.display = 'flex';
  bar.innerHTML = vars.map(v =>
    `<label style="margin:0;display:inline-flex;align-items:center;gap:4px;font-size:12px">` +
    `<span class="mono" style="color:var(--muted)">${esc(v.name)}</span>` +
    `<input type="text" data-tpl-var="${esc(v.name)}" value="${esc(v.default || '')}" placeholder="${esc(v.default || v.name)}" style="width:130px;padding:3px 6px;font-size:12px">` +
    `</label>`
  ).join('');
  const raw = String(tpl.prompt || '');
  const apply = () => {
    const map = {};
    bar.querySelectorAll('input[data-tpl-var]').forEach(inp => { map[inp.dataset.tplVar] = inp.value; });
    const rendered = raw.replace(/\{\{\s*([A-Za-z_][A-Za-z0-9_]*)(?:\|([^}]*))?\s*\}\}/g, (_, k, def) => {
      const val = (map[k] ?? '').trim();
      if (val) return val;
      return def !== undefined ? def.trim() : `{{${k}}}`;
    });
    if ($(targetId)) $(targetId).value = rendered;
  };
  bar.querySelectorAll('input[data-tpl-var]').forEach(inp => inp.addEventListener('input', apply));
  apply();
}

function useTemplateInPlay(tid){
  const tpl = _playTemplates.find(t => t.id === tid);
  if (!tpl) return;
  if (tpl.kind === 'chat') {
    if ($('chatPrompt')) $('chatPrompt').value = tpl.prompt || '';
  } else if (tpl.kind === 'image') {
    if ($('imgPrompt')) $('imgPrompt').value = tpl.prompt || '';
    if ($('imgModel') && tpl.model) $('imgModel').value = tpl.model;
    if ($('imgSize') && tpl.size) $('imgSize').value = tpl.size;
  } else if (tpl.kind === 'video') {
    if ($('vidPrompt')) $('vidPrompt').value = tpl.prompt || '';
    if ($('vidModel') && tpl.model) $('vidModel').value = tpl.model;
    if ($('vidSize') && tpl.size) $('vidSize').value = tpl.size;
    if ($('vidDur') && tpl.duration) $('vidDur').value = String(tpl.duration);
  }
  _renderTemplateVarsBar(tpl.kind, tpl);
  goTab('play');
  toast(`已载入模板：${tpl.name}`, 'ok');
}

async function editTemplateItem(tid){
  const tpl = _playTemplates.find(t => t.id === tid);
  if (!tpl) return;
  const newName = (prompt('修改模板名称：', tpl.name || '') || '').trim();
  if (!newName) return;
  const newPrompt = (prompt('修改提示词内容：', tpl.prompt || '') || '').trim();
  if (!newPrompt) return;
  try{
    await api('/admin/templates/' + encodeURIComponent(tid), {method: 'PATCH', body: JSON.stringify({name: newName, prompt: newPrompt})});
    toast('✓ 模板已更新', 'ok');
    loadTemplates();
  }catch(e){ toast('更新失败：' + e.message, 'bad'); }
}

async function createTemplatePrompt(){
  const name = (prompt('请输入模板名称：', '') || '').trim();
  if (!name) return;
  const kind = (prompt('模板类型（chat / image / video）：', 'image') || '').trim().toLowerCase();
  if (!['chat', 'image', 'video'].includes(kind)) return toast('类型仅支持 chat / image / video', 'warn');
  const text = (prompt('请输入模板提示词内容：', '') || '').trim();
  if (!text) return;
  try{
    await api('/admin/templates', {method: 'POST', body: JSON.stringify({name, kind, prompt: text})});
    toast('✓ 模板已创建', 'ok');
    loadTemplates();
  }catch(e){ toast('创建失败：' + e.message, 'bad'); }
}

async function deleteTemplateItem(tid){
  if (!confirm('确定删除该自定义模板？')) return;
  try{
    await api('/admin/templates/' + encodeURIComponent(tid), {method: 'DELETE'});
    toast('已删除模板', 'ok');
    loadTemplates();
  }catch(e){ toast('删除失败：' + e.message, 'bad'); }
}

function applyTemplate(kind){
  const map = {chat: 'tplSelectChat', image: 'tplSelectImg', video: 'tplSelectVid'};
  const tid = $(map[kind])?.value || '';
  if (!tid) return toast('请先选择一个模板', 'warn');
  const tpl = _playTemplates.find(t => t.id === tid);
  if (!tpl) return;
  if (kind === 'chat') {
    if ($('chatPrompt')) $('chatPrompt').value = tpl.prompt || '';
  } else if (kind === 'image') {
    if ($('imgPrompt')) $('imgPrompt').value = tpl.prompt || '';
    if ($('imgModel') && tpl.model) $('imgModel').value = tpl.model;
    if ($('imgSize') && tpl.size) $('imgSize').value = tpl.size;
  } else if (kind === 'video') {
    if ($('vidPrompt')) $('vidPrompt').value = tpl.prompt || '';
    if ($('vidModel') && tpl.model) $('vidModel').value = tpl.model;
    if ($('vidSize') && tpl.size) $('vidSize').value = tpl.size;
    if ($('vidDur') && tpl.duration) $('vidDur').value = String(tpl.duration);
  }
  _renderTemplateVarsBar(kind, tpl);
  toast(`已载入模板：${tpl.name}`, 'ok');
}

async function saveCurrentAsTemplate(kind){
  const promptEl = $(kind === 'chat' ? 'chatPrompt' : kind === 'image' ? 'imgPrompt' : 'vidPrompt');
  const promptTxt = (promptEl?.value || '').trim();
  if (!promptTxt) return toast('当前提示词为空，无法保存模板', 'warn');
  const name = (prompt('请输入模板名称：', promptTxt.slice(0, 16)) || '').trim();
  if (!name) return;
  const payload = {name, kind, prompt: promptTxt};
  if (kind === 'image') {
    payload.model = $('imgModel')?.value || '';
    payload.size = $('imgSize')?.value || '';
  } else if (kind === 'video') {
    payload.model = $('vidModel')?.value || '';
    payload.size = $('vidSize')?.value || '';
    payload.duration = Number($('vidDur')?.value || 5);
  } else {
    payload.model = 'muse-spark';
  }
  try{
    await api('/admin/templates', {method: 'POST', body: JSON.stringify(payload)});
    toast('✓ 已保存为模板', 'ok');
    loadTemplates();
  }catch(e){
    toast('保存模板失败：' + e.message, 'bad');
  }
}

async function extendFromVideoResult(filename){
  if (!filename) return;
  const myGen = typeof _sessionGen !== 'undefined' ? _sessionGen : 0;
  toast('正在截取尾帧并准备续拍…');
  try{
    const r = await api('/admin/media/' + encodeURIComponent(filename) + '/frame', {method: 'POST', body: JSON.stringify({mode: 'last'})});
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    stagePlayRef(r.filename, r.url, 'image');
    if ($('vidMode')) $('vidMode').value = 'extend';
    if ($('vidPrompt')) $('vidPrompt').focus();
    toast('✓ 已截取尾帧并切换至续拍模式', 'ok');
  }catch(e){
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    toast('截取尾帧失败：' + e.message, 'bad');
  }
}

function renderPlaygroundKeySelect(){
  const sel = $('playApiKey');
  if (!sel) return;
  const prev = sel.value;
  const list = (typeof _apiKeys !== 'undefined' && Array.isArray(_apiKeys)) ? _apiKeys : [];
  const opts = ['<option value="">当前管理员主密钥</option>'];
  for (const k of list) {
    if (!k.enabled || k.expired) continue;
    const hint = (k.allowed_models && k.allowed_models.length) ? ` [${k.allowed_models.join(', ')}]` : '';
    opts.push(`<option value="${esc(k.key)}">${esc(k.name)}${esc(hint)}</option>`);
  }
  sel.innerHTML = opts.join('');
  if (prev && Array.from(sel.options).some(o => o.value === prev)) sel.value = prev;
}

function _playKey(){
  const sel = $('playApiKey');
  if (sel && sel.value) return sel.value;
  if (typeof currentRole !== 'undefined' && currentRole === 'viewer') return '';
  return KEY;
}

function _guardPlayViewer(){
  const sel = $('playApiKey');
  if (typeof currentRole !== 'undefined' && currentRole === 'viewer' && !(sel && sel.value)) {
    toast('只读观察者密钥不能调用 /v1/* 测试接口，请使用管理员主密钥登录', 'warn');
    return true;
  }
  return false;
}

async function _playApi(path, opts){
  opts = opts || {};
  const headers = Object.assign({'Content-Type':'application/json'}, opts.headers || {});
  const tok = _playKey();
  if (tok) headers['Authorization'] = 'Bearer ' + tok;
  const r = await fetch(path, Object.assign({}, opts, {headers}));
  const txt = await r.text();
  let data = null; try { data = JSON.parse(txt); } catch(_) {}
  if (!r.ok) {
    const msg = (data && (data.detail || (data.error && (data.error.message || data.error)))) || txt.slice(0, 200) || `HTTP ${r.status}`;
    throw new Error(typeof msg === 'string' ? msg : JSON.stringify(msg));
  }
  return data;
}

function stopChat(){
  if (_chatAbort) { _chatAbort.abort(); _chatAbort = null; }
}

async function runChat(){
  if (_guardPlayViewer()) return;
  const btn = $('chatBtn'), stopBtn = $('chatStopBtn'), box = $('chatRes');
  const prompt = ($('chatPrompt')?.value || '').trim();
  if (!prompt) return toast('请输入对话内容', 'warn');
  if (_chatAbort) _chatAbort.abort();
  const ctrl = new AbortController();
  _chatAbort = ctrl;
  btn.disabled = true;
  if (stopBtn) stopBtn.style.display = '';
  box.className = 'result show';
  box.innerHTML = '<span class="spin"></span>正在建立流式对话连接…';
  const t0 = performance.now();
  const myGen = typeof _sessionGen !== 'undefined' ? _sessionGen : 0;
  let ttft = null;
  let full = '';
  let reader = null;
  try{
    const refImgs = await _readFilesAsDataUrls('chatRefs', 5);
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    const msgContent = refImgs.length
      ? [{type: 'text', text: prompt}, ...refImgs.map(u => ({type: 'image_url', image_url: {url: u}}))]
      : prompt;
    const headers = {'Content-Type': 'application/json'};
    const tok = _playKey();
    if (tok) headers['Authorization'] = 'Bearer ' + tok;
    const multiTurn = !!$('chatMultiTurn')?.checked;
    const reqMessages = multiTurn
      ? [..._chatTurns, {role: 'user', content: msgContent}]
      : [{role: 'user', content: msgContent}];
    const res = await fetch('/v1/chat/completions', {
      method: 'POST',
      headers,
      signal: ctrl.signal,
      body: JSON.stringify({model: 'muse-spark', stream: true, messages: reqMessages}),
    });
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) {
      res.body?.cancel?.().catch(() => {});
      return;
    }
    _savePlayHistory({kind: 'chat', model: 'muse-spark', prompt, ts: Date.now()});
    if (!res.ok) {
      const txt = await res.text();
      if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
      throw new Error(`HTTP ${res.status}: ${txt.slice(0, 200)}`);
    }
    reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buf = '';
    const pre = document.createElement('pre');
    pre.className = 'out';
    pre.style.whiteSpace = 'pre-wrap';
    const meta = document.createElement('div');
    meta.className = 'mono';
    meta.style.cssText = 'color:var(--muted);font-size:12px;margin-bottom:6px';
    box.replaceChildren(meta, pre);
    while (true) {
      const {value, done} = await reader.read();
      if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
      if (done) break;
      buf += decoder.decode(value, {stream: true});
      const lines = buf.split('\n');
      buf = lines.pop() || '';
      for (const rawLine of lines) {
        const line = rawLine.trim();
        if (!line.startsWith('data:')) continue;
        const payload = line.slice(5).trim();
        if (!payload || payload === '[DONE]') continue;
        let obj;
        try { obj = JSON.parse(payload); } catch(_) { continue; }
        if (obj.error) throw new Error(obj.error.message || JSON.stringify(obj.error));
        const delta = obj.choices?.[0]?.delta?.content || '';
        if (delta) {
          if (ttft === null) ttft = Math.round(performance.now() - t0);
          full += delta;
          pre.textContent = full;
          meta.textContent = `TTFT ${ttft}ms · ${((performance.now() - t0) / 1000).toFixed(1)}s`;
        }
      }
    }
    const total = ((performance.now() - t0) / 1000).toFixed(1);
    meta.textContent = `✓ 完成 · TTFT ${ttft ?? '—'}ms · 总耗时 ${total}s · ${full.length} 字符`;
    if (multiTurn && full) {
      _chatTurns.push({role: 'user', content: prompt});
      _chatTurns.push({role: 'assistant', content: full});
      if (_chatTurns.length > 20) _chatTurns = _chatTurns.slice(-20);
      _updateChatTurnBadge();
    }
  }catch(e){
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    if (e.name === 'AbortError') {
      if (!full) box.innerHTML = '<b style="color:var(--warn)">已手动停止</b>';
      else box.insertAdjacentHTML('afterbegin', '<b style="color:var(--warn)">已手动停止</b> ');
    } else {
      box.innerHTML = `<b style="color:var(--bad)">✗ 对话失败</b><pre class="out">${esc(e.message)}</pre>`;
    }
  }finally{
    if (reader) { try { reader.cancel().catch(() => {}); } catch(_) {} }
    if (_chatAbort === ctrl) _chatAbort = null;
    if (typeof _sessionGen === 'undefined' || _sessionGen === myGen) {
      btn.disabled = false;
      if (stopBtn) stopBtn.style.display = 'none';
    }
  }
}

/* ================= 在线测试 ================= */
function onPlayRefChange(inputId, infoId){
  const el = $(inputId), info = $(infoId);
  if (!el || !info) return;
  const n = el.files ? el.files.length : 0;
  info.textContent = n > 0 ? (n > 10 ? `已选 ${n} 张（将仅使用前 10 张）` : `已选 ${n} 张`) : '';
}
function clearPlayRefs(inputId, infoId){
  const el = $(inputId), info = $(infoId);
  if (el) el.value = '';
  if (info) info.textContent = '';
}
async function _readFilesAsDataUrls(inputId, maxCount = 10){
  const el = $(inputId);
  if (!el || !el.files || !el.files.length) return [];
  const files = Array.from(el.files).slice(0, maxCount);
  const out = [];
  for (const f of files) {
    const url = await new Promise((resolve, reject) => {
      const fr = new FileReader();
      fr.onload = () => resolve(String(fr.result || ''));
      fr.onerror = () => reject(new Error(`读取文件失败: ${f.name}`));
      fr.readAsDataURL(f);
    });
    if (url) out.push(url);
  }
  return out;
}

let _stagedPlayRefs = [];
function stagePlayRef(name, url, kind){
  _stagedPlayRefs = [{name, url: safeUrl(url), kind: kind || 'image'}];
  renderStagedPlayRefs();
}
function clearStagedPlayRefs(){
  _stagedPlayRefs = [];
  renderStagedPlayRefs();
}
function renderStagedPlayRefs(){
  const bar = $('playStagedRefBar');
  if (!bar) return;
  if (!_stagedPlayRefs.length){ bar.style.display = 'none'; bar.innerHTML = ''; return; }
  bar.style.display = 'flex';
  bar.innerHTML = `<span>已从媒体库带入参考素材：</span>` +
    _stagedPlayRefs.map(r => `<span class="badge info">${esc(r.name)}</span>`).join(' ') +
    `<button type="button" class="ghost mini" onclick="clearStagedPlayRefs()">移除</button>`;
}
async function _readStagedPlayRefs(filterKind){
  const out = [];
  for (const r of _stagedPlayRefs) {
    if (filterKind && r.kind && r.kind !== filterKind) continue;
    try{
      const resp = await fetch(r.url);
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const blob = await resp.blob();
      const du = await new Promise((resolve, reject) => {
        const fr = new FileReader();
        fr.onload = () => resolve(String(fr.result || ''));
        fr.onerror = reject;
        fr.readAsDataURL(blob);
      });
      if (du) out.push(du);
    }catch(err){
      toast(`参考素材读取失败（${r.name}）：${err.message || '跨域或网络受限'}`, 'warn');
    }
  }
  return out;
}
async function enhancePlayPrompt(kind){
  if (_guardPlayViewer()) return;
  const myGen = typeof _sessionGen !== 'undefined' ? _sessionGen : 0;
  const el = $(kind === 'video' ? 'vidPrompt' : 'imgPrompt');
  const btn = $(kind === 'video' ? 'btnEnhanceVid' : 'btnEnhanceImg');
  if (!el) return;
  const orig = el.value.trim();
  if (!orig) return toast('请先输入简短提示词', 'warn');
  if (btn) btn.disabled = true;
  try{
    const r = await _playApi('/v1/prompts/enhance', {method:'POST', body: JSON.stringify({prompt: orig, kind})});
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    if (r.enhanced) { el.value = r.enhanced; toast('✨ 已润色提示词', 'ok'); }
  }catch(e){
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    toast('润色失败：' + e.message, 'bad');
  }
  finally{ if (btn) btn.disabled = false; }
}

function toggleImgBatchMode(){
  const on = !!$('imgBatchMode')?.checked;
  if ($('imgBatchWrap')) $('imgBatchWrap').style.display = on ? '' : 'none';
}

async function runImage(){
  if (_guardPlayViewer()) return;
  const btn = $('imgBtn'), box = $('imgRes');
  const batchMode = !!$('imgBatchMode')?.checked;
  const imgModel = $('imgModel')?.value || 'muse-image';
  const imgSize = $('imgSize').value;
  const imgCount = Math.max(1, Math.min(4, Number($('imgCount')?.value || 1)));
  if (batchMode) {
    const prompts = ($('imgBatchPrompts')?.value || '').split('\n').map(s => s.trim()).filter(Boolean).slice(0, 4);
    if (!prompts.length) return toast('请至少填写一行提示词', 'warn');
    btn.disabled = true; btn.innerHTML = '<span class="spin"></span>批量出图中…';
    box.className = 'result show';
    box.innerHTML = `<span class="spin"></span>正在并发提交 ${prompts.length} 条生图请求…`;
    const t0 = Date.now();
    const myGen = typeof _sessionGen !== 'undefined' ? _sessionGen : 0;
    try{
      const refImgs = [...(await _readStagedPlayRefs('image')), ...(await _readFilesAsDataUrls('imgRefs', 10))].slice(0, 10);
      if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
      const settled = await Promise.allSettled(prompts.map(p => {
        const body = {model: imgModel, prompt: p, size: imgSize, timeout: 600};
        if (refImgs.length) body.images = refImgs;
        _savePlayHistory({kind: 'image', model: imgModel, size: imgSize, prompt: p, ts: Date.now()});
        return _playApi('/v1/images/generations', {method:'POST', body: JSON.stringify(body)}).then(r => ({prompt: p, data: r.data || []}));
      }));
      if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
      const cards = settled.map((res, idx) => {
        if (res.status === 'fulfilled' && res.value.data[0]) {
          const it = res.value.data[0];
          return `<div style="border:1px solid var(--line);border-radius:9px;padding:8px;background:var(--bg2)"><img src="${esc(safeUrl(it.url))}" alt="" style="width:100%;border-radius:6px"><div style="font-size:11px;color:var(--muted);margin-top:4px">${esc(res.value.prompt)}</div></div>`;
        }
        const msg = res.status === 'rejected' ? (res.reason?.message || '失败') : '无返回图片';
        return `<div style="border:1px solid var(--bad);border-radius:9px;padding:10px;font-size:12px;color:var(--bad)">#${idx + 1} ${esc(prompts[idx])}<br>${esc(msg)}</div>`;
      }).join('');
      box.innerHTML = `<b style="color:var(--ok)">✓ 批量完成</b> <span class="mono" style="color:var(--muted);margin-left:8px">${((Date.now()-t0)/1000).toFixed(1)}s</span><div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:10px;margin-top:10px">${cards}</div>`;
      loadMedia();
    }catch(e){
      if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
      box.innerHTML = `<b style="color:var(--bad)">✗ 批量失败</b><pre class="out">${esc(e.message)}</pre>`;
    }finally{
      if (typeof _sessionGen === 'undefined' || _sessionGen === myGen) {
        btn.disabled = false; btn.textContent = '开始生成图片';
      }
    }
    return;
  }

  const prompt = $('imgPrompt').value.trim();
  if (!prompt) return toast('请输入提示词', 'warn');
  btn.disabled = true; btn.innerHTML = '<span class="spin"></span>生成中…';
  box.className = 'result show';
  box.innerHTML = imgCount > 1
    ? `<span class="spin"></span>正在并发生成 ${imgCount} 张图片…`
    : '<span class="spin"></span>正在提交图片任务，生成期间会持续查询状态…';
  const t0 = Date.now();
  const myGen = typeof _sessionGen !== 'undefined' ? _sessionGen : 0;
  try{
    const refImgs = [...(await _readStagedPlayRefs('image')), ...(await _readFilesAsDataUrls('imgRefs', 10))].slice(0, 10);
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    const imgPayload = {model: imgModel, prompt, size: imgSize, n: imgCount, timeout:600};
    if (refImgs.length) imgPayload.images = refImgs;
    _savePlayHistory({kind: 'image', model: imgModel, size: imgSize, prompt, ts: Date.now()});
    let r;
    if (imgCount > 1) {
      r = await _playApi('/v1/images/generations', {method:'POST', body: JSON.stringify(imgPayload)});
      if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    } else {
      r = await _playApi('/v1/images/tasks', {method:'POST', body: JSON.stringify(imgPayload)});
      if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
      const taskId = r.id;
      const deadline = Date.now() + 15 * 60 * 1000;
      let failures = 0;
      while (r.status !== 'completed') {
        if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
        if (Date.now() >= deadline) throw new Error('等待超过 15 分钟，请在任务记录查看结果，勿重复提交');
        if (r.status === 'failed') throw new Error(r.error || '图片生成失败');
        if (r.status === 'cancelled' || r.status === 'canceled') throw new Error(r.error || '任务已取消');
        box.textContent = `任务 ${taskId} · ${r.status} · 已等待 ${Math.floor((Date.now()-t0)/1000)} 秒`;
        await new Promise(resolve => setTimeout(resolve, 3000));
        if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
        try {
          r = await _playApi('/v1/images/tasks/' + encodeURIComponent(taskId));
          if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
          failures = 0;
        } catch (e) {
          if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
          if (++failures >= 6) throw new Error('状态查询暂时失败，请在任务记录查看，勿重复提交');
        }
      }
    }
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    const items = Array.isArray(r.data) ? r.data : [];
    if (!items.length) throw new Error('任务已完成但未返回图片数据');
    const imgsHtml = items.length > 1
      ? `<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:10px;margin-top:8px">` +
        items.map(it => `<img src="${esc(safeUrl(it.url))}" alt="" style="width:100%;border-radius:8px">`).join('') + `</div>`
      : `<img src="${esc(safeUrl(items[0].url))}" alt="">`;
    box.innerHTML = `<b style="color:var(--ok)">✓ 生成成功（${items.length} 张）</b>
      <span class="mono" style="color:var(--muted);margin-left:10px">${((Date.now()-t0)/1000).toFixed(1)}s · ${fmtBytes(items[0].bytes)}</span>
      ${imgsHtml}
      <pre class="out">${esc(JSON.stringify(r, null, 2))}</pre>`;
    loadMedia();
  }catch(e){
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    box.innerHTML = `<b style="color:var(--bad)">✗ 生成失败</b><pre class="out">${esc(e.message)}</pre>`;
  }finally{
    if (typeof _sessionGen === 'undefined' || _sessionGen === myGen) {
      btn.disabled = false; btn.textContent = '开始生成图片';
    }
  }
}

async function estimatePlay(kind){
  if (_guardPlayViewer()) return;
  const myGen = typeof _sessionGen !== 'undefined' ? _sessionGen : 0;
  const isVid = kind === 'video';
  const infoEl = $(isVid ? 'vidEstimateInfo' : 'imgEstimateInfo');
  if (infoEl) { infoEl.style.color = 'var(--muted)'; infoEl.textContent = '预检中…'; }
  const payload = isVid
    ? {
        model: $('vidModel')?.value || 'muse-video-2.0',
        kind: 'video',
        duration: parseInt($('vidDur')?.value || '5', 10) || 5,
      }
    : {
        model: $('imgModel')?.value || 'muse-image-2.0',
        kind: 'image',
        n: parseInt($('imgCount')?.value || '1', 10) || 1,
      };
  try{
    const r = await _playApi('/v1/estimate', {method:'POST', body: JSON.stringify(payload)});
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    const parts = [
      `预计 ${r.total_credits} 积分`,
      r.credits_remaining !== null && r.credits_remaining !== undefined ? `剩余 ${r.credits_remaining}` : '不限额',
      `可用账号 ${r.available_accounts}`,
      `超时 ${r.estimated_timeout_sec}s`,
    ];
    if (r.can_afford && r.available_accounts > 0) {
      if (infoEl) { infoEl.style.color = 'var(--ok)'; infoEl.textContent = '✓ ' + parts.join(' · '); }
    } else {
      const why = r.reason || (r.available_accounts <= 0 ? '暂无可用账号' : '额度/权限受限');
      if (infoEl) { infoEl.style.color = 'var(--bad)'; infoEl.textContent = `✗ ${why} · ` + parts.join(' · '); }
    }
  }catch(e){
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    if (infoEl) { infoEl.style.color = 'var(--bad)'; infoEl.textContent = '预检失败：' + e.message; }
  }
}

async function runVideo(){
  if (_guardPlayViewer()) return;
  const btn = $('vidBtn'), box = $('vidRes');
  const prompt = $('vidPrompt').value.trim();
  if (!prompt) return toast('请输入提示词', 'warn');
  btn.disabled = true; btn.innerHTML = '<span class="spin"></span>生成中…';
  box.className = 'result show';
  box.innerHTML = '<span class="spin"></span>正在创建视频任务…';
    const t0 = Date.now();
    const myGen = typeof _sessionGen !== 'undefined' ? _sessionGen : 0;
    try{
    const refAll = [...(await _readStagedPlayRefs()), ...(await _readFilesAsDataUrls('vidRefs', 10))].slice(0, 10);
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    const refImgs = [], refVids = [], refAuds = [];
    for (const u of refAll) {
      if (u.startsWith('data:video/')) refVids.push(u);
      else if (u.startsWith('data:audio/')) refAuds.push(u);
      else refImgs.push(u);
    }
    const vidModel = $('vidModel')?.value || 'muse-video';
    const vidDur = parseInt($('vidDur').value) || 5;
    const vidSize = $('vidSize').value;
    const vidMode = ($('vidMode')?.value || '').trim();
    const vidPayload = {model: vidModel, prompt, duration: vidDur, size: vidSize};
    if (vidMode) vidPayload.video_mode = vidMode;
    if (refImgs.length) vidPayload.images = refImgs;
    if (refVids.length) vidPayload.videos = refVids;
    if (refAuds.length) vidPayload.audios = refAuds;
    _savePlayHistory({kind: 'video', model: vidModel, duration: vidDur, size: vidSize, prompt, ts: Date.now()});
    const t = await _playApi('/v1/videos', {method:'POST', body: JSON.stringify(vidPayload)});
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    const deadline = Date.now() + 20 * 60 * 1000;
    let failures = 0;
    while (true){
      if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
      if (Date.now() >= deadline) throw new Error('等待超过 20 分钟，请在任务记录查看结果，勿重复提交');
      let s;
      try{
        s = await _playApi('/v1/videos/' + encodeURIComponent(t.id));
        if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
        failures = 0;
      }catch(e){
        if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
        if (++failures >= 6) throw new Error('状态查询暂时失败，请在任务记录查看，勿重复提交');
        await new Promise(resolve => setTimeout(resolve, 4000));
        continue;
      }
      if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
      const el = ((Date.now()-t0)/1000).toFixed(0);
      if (s.status === 'succeeded' || s.status === 'completed'){
        const vurl = (s.result && s.result.url) || s.url || '';
        const vbytes = (s.result && s.result.bytes) || 0;
        const vfile = (s.result && s.result.filename) || (vurl.split('/').pop() || '').split('?')[0];
        const extendBtn = vfile
          ? `<div style="margin-top:8px"><button type="button" class="ghost mini" data-extend-video="${esc(encodeURIComponent(String(vfile)))}">截取尾帧并续拍下一段</button></div>`
          : '';
        box.innerHTML = `<b style="color:var(--ok)">✓ 生成成功</b>
          <span class="mono" style="color:var(--muted);margin-left:10px">${el}s · ${fmtBytes(vbytes)}</span>
          <video src="${esc(safeUrl(vurl))}" controls playsinline></video>
          ${extendBtn}
          <pre class="out">${esc(JSON.stringify(s, null, 2))}</pre>`;
        loadMedia(); loadTasks();
        break;
      }else if (s.status === 'failed'){
        box.innerHTML = `<b style="color:var(--bad)">✗ 生成失败</b><pre class="out">${esc(s.error||'')}</pre>`;
        break;
      }else if (s.status === 'cancelled' || s.status === 'canceled'){
        box.innerHTML = `<b style="color:var(--warn)">⚠ 任务已取消</b><pre class="out">${esc(s.error||'任务已取消')}</pre>`;
        break;
      }else{
        box.innerHTML = `<span class="spin"></span>任务 ${esc(s.status)} · 已等待 ${el}s（视频通常 60–120 秒）…`;
        await new Promise(resolve => setTimeout(resolve, 4000));
      }
    }
  }catch(e){
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    box.innerHTML = `<b style="color:var(--bad)">✗ 生成失败</b><pre class="out">${esc(e.message)}</pre>`;
  }finally{
    if (typeof _sessionGen === 'undefined' || _sessionGen === myGen) {
      btn.disabled = false; btn.textContent = '开始生成视频';
    }
  }
}

$('vidRes')?.addEventListener('click', (e) => {
  const btn = e.target.closest('button[data-extend-video]');
  if (!btn) return;
  let vf = btn.dataset.extendVideo || '';
  try { vf = decodeURIComponent(vf); } catch(_) {}
  if (vf && typeof extendFromVideoResult === 'function') extendFromVideoResult(vf);
});

const _PLAY_HIST_KEY = 'muse2api_play_history';
const _PLAY_PRESETS = {
  chat: [
    '请用三句话介绍一下 muse2api 的核心功能。',
    '用 Python 写一个简洁的快速排序函数并附带类型注解和测试用例。',
    'Translate the following into natural English: 这个服务支持多账号轮转、独立代理和自动会话续签。',
  ],
  image: [
    {prompt: '一只戴宇航头盔的柴犬，赛博朋克风格，霓虹灯背景', size: '1:1'},
    {prompt: '极简北欧风咖啡品牌海报，留白构图，顶部清晰文字「MUSE COFFEE」', size: '3:4'},
    {prompt: '水墨国风山水画卷，云雾缭绕的青峰与孤舟，细腻宣纸质感', size: '16:9'},
  ],
  video: [
    {prompt: '一只橙色小猫在草地上慢慢走动，阳光明媚，微风吹动青草', size: '16:9', duration: 5},
    {prompt: '金色日落海边，海浪轻拍沙滩，镜头缓慢向前推进，电影感', size: '16:9', duration: 8},
    {prompt: '雨夜赛博朋克街道，霓虹灯倒映在湿漉漉的地面上，慢镜头穿行', size: '9:16', duration: 6},
  ],
};

function applyPlayPreset(kind, idx){
  const list = _PLAY_PRESETS[kind];
  if (!list || !list[idx]) return;
  const item = list[idx];
  if (kind === 'chat') {
    if ($('chatPrompt')) $('chatPrompt').value = item;
  } else if (kind === 'image') {
    if ($('imgPrompt')) $('imgPrompt').value = item.prompt;
    if ($('imgSize')) $('imgSize').value = item.size;
  } else if (kind === 'video') {
    if ($('vidPrompt')) $('vidPrompt').value = item.prompt;
    if ($('vidSize')) $('vidSize').value = item.size;
    if ($('vidDur')) $('vidDur').value = String(item.duration);
  }
}

function _loadPlayHistory(){
  try {
    const arr = JSON.parse(localStorage.getItem(_PLAY_HIST_KEY) || '[]');
    return Array.isArray(arr) ? arr : [];
  } catch(_) { return []; }
}

function _savePlayHistory(entry){
  try {
    const arr = _loadPlayHistory();
    arr.unshift(entry);
    localStorage.setItem(_PLAY_HIST_KEY, JSON.stringify(arr.slice(0, 15)));
    renderPlayHistory();
  } catch(_) {}
}

function clearPlayHistory(){
  try { localStorage.removeItem(_PLAY_HIST_KEY); } catch(_) {}
  renderPlayHistory();
}

function restorePlayHistory(idx){
  const item = _loadPlayHistory()[idx];
  if (!item) return;
  if (item.kind === 'chat') {
    if ($('chatPrompt')) $('chatPrompt').value = item.prompt || '';
  } else if (item.kind === 'image') {
    if ($('imgPrompt')) $('imgPrompt').value = item.prompt || '';
    if ($('imgModel') && item.model) $('imgModel').value = item.model;
    if ($('imgSize') && item.size) $('imgSize').value = item.size;
  } else if (item.kind === 'video') {
    if ($('vidPrompt')) $('vidPrompt').value = item.prompt || '';
    if ($('vidModel') && item.model) $('vidModel').value = item.model;
    if ($('vidSize') && item.size) $('vidSize').value = item.size;
    if ($('vidDur') && item.duration) $('vidDur').value = String(item.duration);
  }
  toast('已回填测试参数', 'ok');
}

function renderPlayHistory(){
  const box = $('playHistoryList');
  if (!box) return;
  const arr = _loadPlayHistory();
  if (!arr.length) {
    box.innerHTML = '<span style="color:var(--muted);font-size:12px">暂无测试记录</span>';
    return;
  }
  box.innerHTML = arr.map((item, i) => {
    const badgeCls = item.kind === 'video' ? 'info' : item.kind === 'image' ? 'purple' : 'ok';
    const meta = [item.model, item.size, item.duration ? `${item.duration}s` : ''].filter(Boolean).join(' · ');
    return `<div style="display:flex;align-items:center;gap:8px;padding:6px 10px;border:1px solid var(--line);border-radius:8px;font-size:12px">` +
      `<span class="badge ${badgeCls}">${esc(item.kind)}</span>` +
      `<span class="mono" style="color:var(--muted);white-space:nowrap">${esc(meta)}</span>` +
      `<span class="ellip" style="flex:1;min-width:0" title="${esc(item.prompt || '')}">${esc(item.prompt || '')}</span>` +
      `<button type="button" class="ghost mini" onclick="restorePlayHistory(${i})">回填</button>` +
      `</div>`;
  }).join('');
}

