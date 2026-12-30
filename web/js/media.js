/* ================= 媒体库 ================= */
let _allMedia = [];
let _selectedMedia = new Set();
let _mediaKind = '';
let _mediaPage = 1;
let _mediaPageSize = 24;
let _previewingMediaName = '';

function releaseMediaPlayer(){
  const video = $('mediaPlayer').querySelector('video');
  if (video){
    video.pause();
    video.removeAttribute('src');
    video.load();
  }
  $('mediaPlayer').replaceChildren();
}

function closeMediaPreview(){
  _previewingMediaName = '';
  releaseMediaPlayer();
  if ($('mediaDialog').open) $('mediaDialog').close();
}

$('mediaDialog').addEventListener('close', () => { _previewingMediaName = ''; releaseMediaPlayer(); });
$('mediaDialog').addEventListener('click', e => {
  if (e.target === $('mediaDialog')) closeMediaPreview();
});

function openMediaPreview(name){
  const media = _allMedia.find(m => m.name === name);
  if (!media) return;
  releaseMediaPlayer();
  $('mediaPreviewTitle').textContent = name;
  if (media.kind === 'video') {
    const video = document.createElement('video');
    video.controls = true;
    video.playsInline = true;
    video.preload = 'none';
    // The original video URL is assigned only after an explicit click.
    video.src = safeUrl(media.url);
    $('mediaPlayer').appendChild(video);
    _previewingMediaName = name;
    if (!$('mediaDialog').open) $('mediaDialog').showModal();
    video.play().catch(() => {}); // Controls remain available if autoplay is blocked.
  } else {
    const img = document.createElement('img');
    img.src = safeUrl(media.url);
    img.alt = name;
    $('mediaPlayer').appendChild(img);
    _previewingMediaName = name;
    if (!$('mediaDialog').open) $('mediaDialog').showModal();
  }
  const info = document.createElement('div');
  info.style.cssText = 'margin-top:10px;padding:10px 12px;border:1px solid var(--line);border-radius:8px;background:var(--bg2);font-size:12px;display:flex;flex-direction:column;gap:6px';
  const metaLine = [media.model || '', media.elapsed ? `${Number(media.elapsed).toFixed(1)}s` : '', media.storage === 's3' ? '云端外链' : fmtBytes(media.bytes), fmtTime(media.mtime)].filter(Boolean).join(' · ');
  const metaDiv = document.createElement('div');
  metaDiv.className = 'mono';
  metaDiv.style.color = 'var(--muted)';
  metaDiv.textContent = metaLine;
  info.appendChild(metaDiv);
  if (media.prompt) {
    const pDiv = document.createElement('div');
    pDiv.style.cssText = 'color:var(--text);white-space:pre-wrap;line-height:1.5';
    pDiv.textContent = media.prompt;
    info.appendChild(pDiv);
  }
  const isViewer = typeof currentRole !== 'undefined' && currentRole === 'viewer';
  const actionsDiv = document.createElement('div');
  actionsDiv.style.cssText = 'display:flex;gap:8px;flex-wrap:wrap';
  if (!isViewer) {
    const favBtn = document.createElement('button');
    favBtn.type = 'button';
    favBtn.className = 'ghost mini';
    favBtn.textContent = media.favorite ? '★ 取消收藏' : '☆ 收藏保护';
    favBtn.onclick = async () => {
      const nextFav = !media.favorite;
      const ok = await toggleMediaFavorite(media.name, nextFav);
      if (ok) {
        media.favorite = nextFav;
        favBtn.textContent = nextFav ? '★ 取消收藏' : '☆ 收藏保护';
      }
    };
    actionsDiv.appendChild(favBtn);
  }
  const useRefBtn = document.createElement('button');
  useRefBtn.type = 'button';
  useRefBtn.className = 'ghost mini';
  useRefBtn.textContent = '作参考图';
  useRefBtn.onclick = () => { closeMediaPreview(); useMediaAsRef(media.name, media.url, media.kind); };
  actionsDiv.appendChild(useRefBtn);
  if (!isViewer) {
    const toCanvasBtn = document.createElement('button');
    toCanvasBtn.type = 'button';
    toCanvasBtn.className = 'ghost mini';
    toCanvasBtn.textContent = '发到画布';
    toCanvasBtn.onclick = () => { closeMediaPreview(); if (typeof sendMediaToCanvas === 'function') sendMediaToCanvas(media.name); };
    actionsDiv.appendChild(toCanvasBtn);
    const shareBtn = document.createElement('button');
    shareBtn.type = 'button';
    shareBtn.className = 'ghost mini';
    shareBtn.textContent = '分享链接';
    shareBtn.onclick = () => shareMediaLink(media.name, shareBtn);
    actionsDiv.appendChild(shareBtn);
  }
  if (media.kind === 'video' && media.storage !== 's3') {
    const probeDiv = document.createElement('div');
    probeDiv.className = 'mono';
    probeDiv.style.cssText = 'color:var(--muted);font-size:11px';
    probeDiv.textContent = '正在读取视频规格…';
    info.appendChild(probeDiv);
    api('/admin/media/' + encodeURIComponent(media.name) + '/probe').then(pr => {
      if (_previewingMediaName !== media.name || !probeDiv.isConnected) return;
      const parts = [
        pr.width && pr.height ? `${pr.width}×${pr.height}` : '',
        pr.fps ? `${pr.fps}fps` : '',
        pr.duration ? `${pr.duration}s` : '',
        pr.codec ? String(pr.codec).toUpperCase() : '',
        pr.audio_codec ? String(pr.audio_codec).toUpperCase() : '',
      ].filter(Boolean);
      probeDiv.textContent = parts.length ? parts.join(' · ') : '';
    }).catch(() => {
      if (_previewingMediaName !== media.name || !probeDiv.isConnected) return;
      probeDiv.textContent = '';
    });
    if (!isViewer) {
      const f1 = document.createElement('button');
      f1.type = 'button'; f1.className = 'ghost mini'; f1.textContent = '截首帧';
      f1.onclick = () => extractMediaFrame(media.name, 'first', f1);
      const f2 = document.createElement('button');
      f2.type = 'button'; f2.className = 'ghost mini'; f2.textContent = '截尾帧';
      f2.onclick = () => extractMediaFrame(media.name, 'last', f2);
      const sheetBtn = document.createElement('button');
      sheetBtn.type = 'button'; sheetBtn.className = 'ghost mini'; sheetBtn.textContent = '生成分镜拼图';
      sheetBtn.onclick = () => generateMediaContactSheet(media.name, sheetBtn);
      actionsDiv.append(f1, f2, sheetBtn);
    }
  }
  if (media.prompt) {
    const cpBtn = document.createElement('button');
    cpBtn.type = 'button';
    cpBtn.className = 'ghost mini';
    cpBtn.textContent = '复制提示词';
    cpBtn.onclick = () => copyText(media.prompt);
    actionsDiv.append(cpBtn);
    if (!isViewer) {
      const tplBtn = document.createElement('button');
      tplBtn.type = 'button';
      tplBtn.className = 'ghost mini';
      tplBtn.textContent = '存为模板';
      tplBtn.onclick = () => saveMediaAsTemplate(media);
      actionsDiv.append(tplBtn);
    }
  }
  info.appendChild(actionsDiv);
  $('mediaPlayer').appendChild(info);
}

async function generateMediaContactSheet(name, btn){
  if (btn) btn.disabled = true;
  const myGen = typeof _sessionGen !== 'undefined' ? _sessionGen : 0;
  toast('正在生成 3×2 分镜拼图…');
  try{
    const r = await api('/admin/media/' + encodeURIComponent(name) + '/contact-sheet', {method:'POST', body: JSON.stringify({cols: 3, rows: 2})});
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    toast(`✓ 已生成分镜拼图：${r.filename}`, 'ok');
    loadMedia();
  }catch(e){
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    toast('生成分镜拼图失败：' + e.message, 'bad');
  }finally{ if (btn) btn.disabled = false; }
}

async function shareMediaLink(name, btn){
  if (btn) btn.disabled = true;
  const myGen = typeof _sessionGen !== 'undefined' ? _sessionGen : 0;
  try{
    const r = await api('/admin/media/' + encodeURIComponent(name) + '/share', {method:'POST', body: JSON.stringify({ttl_sec: 86400})});
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    const raw = r.path || r.url || '';
    if (!raw) throw new Error('未返回分享地址');
    const fullUrl = /^https?:\/\//i.test(r.url || '') ? r.url : (location.origin + raw);
    await copyText(fullUrl);
  }catch(e){
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    toast('生成分享链接失败：' + e.message, 'bad');
  }finally{ if (btn) btn.disabled = false; }
}

async function scanMediaDuplicates(){
  const btn = $('btnScanDuplicates');
  if (btn) btn.disabled = true;
  const myGen = typeof _sessionGen !== 'undefined' ? _sessionGen : 0;
  toast('正在扫描重复媒体文件…');
  try{
    const scan = await api('/admin/media/duplicates');
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    if (!scan.duplicate_files) {
      toast('未发现可清理的重复文件', 'ok');
      return;
    }
    const mb = (Number(scan.reclaimable_bytes || 0) / (1024 * 1024)).toFixed(2);
    if (!confirm(`发现 ${scan.groups.length} 组重复文件（可安全清理 ${scan.duplicate_files} 个，释放约 ${mb} MB，保留收藏与最新副本）。确认清理？`)) return;
    const res = await api('/admin/media/duplicates/clean', {method:'POST', body: JSON.stringify({keep: 'newest'})});
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    toast(`✓ 已清理 ${res.removed} 个重复文件，释放 ${fmtBytes(res.freed_bytes || 0)}`, 'ok');
    loadMedia();
  }catch(e){
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    toast('查重清理失败：' + e.message, 'bad');
  }finally{ if (btn) btn.disabled = false; }
}

$('mediaGrid').addEventListener('click', e => {
  const favBtn = e.target.closest('[data-fav-media]');
  if (favBtn) {
    e.preventDefault();
    e.stopPropagation();
    const fname = favBtn.dataset.favMedia || '';
    const nextFav = favBtn.dataset.favNext === '1';
    toggleMediaFavorite(fname, nextFav);
    return;
  }
  const copyBtn = e.target.closest('[data-copy-media]');
  if (copyBtn) {
    e.preventDefault();
    e.stopPropagation();
    const raw = copyBtn.dataset.copyMedia || '';
    const fullUrl = raw.startsWith('/') ? (location.origin + raw) : raw;
    copyText(fullUrl);
    return;
  }
  const delBtn = e.target.closest('[data-del-media]');
  if (delBtn) {
    e.preventDefault();
    e.stopPropagation();
    delSingleMedia(delBtn.dataset.delMedia || '');
    return;
  }
  const trigger = e.target.closest('[data-play-video],[data-preview-image]');
  if (!trigger || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
  e.preventDefault();
  openMediaPreview(trigger.closest('.tile').dataset.name);
});

function getFilteredMedia(){
  const q = ($('mediaSearch')?.value || '').trim().toLowerCase();
  const tag = ($('mediaTagFilter')?.value || '').trim().toLowerCase();
  return _allMedia.filter(m => {
    if (_mediaKind === 'favorite') { if (!m.favorite) return false; }
    else if (_mediaKind && m.kind !== _mediaKind) return false;
    if (tag) {
      const mtags = Array.isArray(m.tags) ? m.tags.map(x => String(x).toLowerCase()) : [];
      if (!mtags.includes(tag)) return false;
    }
    if (q) {
      const mtags = Array.isArray(m.tags) ? m.tags.join(' ') : '';
      const hay = `${m.name || ''} ${m.prompt || ''} ${m.model || ''} ${mtags}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
}

function renderMediaTagOptions(){
  const sel = $('mediaTagFilter');
  if (!sel) return;
  const prev = sel.value;
  const tags = Array.from(new Set(_allMedia.flatMap(m => Array.isArray(m.tags) ? m.tags : []))).sort();
  sel.innerHTML = `<option value="">${LANG === 'en' ? 'All tags' : '全部标签'}</option>` +
    tags.map(tg => `<option value="${esc(tg)}">${esc(tg)}</option>`).join('');
  if (prev && tags.includes(prev)) sel.value = prev;
}

async function batchFavoriteMedia(fav){
  const names = Array.from(_selectedMedia);
  if (!names.length) return toast('请先选择媒体文件', 'warn');
  try{
    const r = await api('/admin/media/favorite-batch', {method: 'POST', body: JSON.stringify({names, favorite: !!fav})});
    toast(`已批量更新 ${r.updated || 0} 个文件的收藏状态`, 'ok');
    loadMedia();
  }catch(e){ toast('操作失败：' + e.message, 'bad'); }
}

async function batchTagMedia(){
  const names = Array.from(_selectedMedia);
  if (!names.length) return toast('请先选择媒体文件', 'warn');
  const raw = (prompt('输入标签（多个用逗号分隔，追加模式）：', '') || '').trim();
  if (!raw) return;
  try{
    const r = await api('/admin/media/tags', {method: 'POST', body: JSON.stringify({names, tags: raw, mode: 'add'})});
    toast(`已为 ${r.updated || 0} 个文件添加标签`, 'ok');
    loadMedia();
  }catch(e){ toast('打标失败：' + e.message, 'bad'); }
}

async function saveMediaAsTemplate(media){
  if (!media || !media.prompt) return;
  const name = (prompt('请输入模板名称：', String(media.prompt).slice(0, 16)) || '').trim();
  if (!name) return;
  try{
    await api('/admin/templates', {
      method: 'POST',
      body: JSON.stringify({
        name,
        kind: media.kind === 'video' ? 'video' : 'image',
        prompt: String(media.prompt),
        model: String(media.model || ''),
      }),
    });
    toast('✓ 已保存为提示词模板', 'ok');
    if (typeof loadTemplates === 'function') loadTemplates();
  }catch(e){ toast('保存模板失败：' + e.message, 'bad'); }
}

async function extractMediaFrame(name, mode, btn){
  if (btn) btn.disabled = true;
  const myGen = typeof _sessionGen !== 'undefined' ? _sessionGen : 0;
  toast(mode === 'first' ? '正在截取首帧…' : '正在截取尾帧…');
  try{
    const r = await api('/admin/media/' + encodeURIComponent(name) + '/frame', {method:'POST', body: JSON.stringify({mode})});
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    toast(`✓ 已生成帧图片：${r.filename}`, 'ok');
    loadMedia();
  }catch(e){
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    toast('抽帧失败：' + e.message, 'bad');
  }finally{ if (btn) btn.disabled = false; }
}
function useMediaAsRef(name, url, kind){
  if (typeof stagePlayRef === 'function') {
    stagePlayRef(name, url, kind);
    goTab('play');
    toast(`已将 ${name} 带入测试页参考区`, 'ok');
  }
}
async function toggleMediaFavorite(name, fav){
  try{
    await api('/admin/media/favorite', {method:'POST', body: JSON.stringify({name, favorite: !!fav})});
    const hit = _allMedia.find(m => m.name === name);
    if (hit) hit.favorite = !!fav;
    toast(fav ? '★ 已收藏（自动清理时将永久保留）' : '已取消收藏', 'ok');
    renderMedia();
    return true;
  }catch(e){ toast('操作失败：' + e.message, 'bad'); return false; }
}

function onMediaSearchChange(){ _mediaPage = 1; renderMedia(); }

function updateMediaSelectionUI(){
  const count = _selectedMedia.size;
  const list = getFilteredMedia();
  const allSelected = list.length > 0 && list.every(m => _selectedMedia.has(m.name));
  const btnSelAll = $('btnSelectAllMedia');
  const btnDel = $('btnDelSelectedMedia');
  const btnZip = $('btnDownloadZipMedia');
  const btnFav = $('btnBatchFavMedia');
  const btnTag = $('btnBatchTagMedia');
  const btnCanvas = $('btnBatchCanvasMedia');
  const countEl = $('selMediaCount');
  const zipCountEl = $('zipMediaCount');

  if (countEl) countEl.textContent = count;
  if (zipCountEl) zipCountEl.textContent = count;
  if (btnZip) btnZip.style.display = count > 0 ? 'inline-flex' : 'none';
  if (btnFav) btnFav.style.display = count > 0 ? 'inline-flex' : 'none';
  if (btnTag) btnTag.style.display = count > 0 ? 'inline-flex' : 'none';
  if (btnCanvas) btnCanvas.style.display = count > 0 ? 'inline-flex' : 'none';
  if (btnDel) {
    btnDel.style.display = count > 0 ? 'inline-flex' : 'none';
    const delTip = LANG === 'en' ? `Delete selected (${count})` : `删除选中 (${count})`;
    btnDel.title = delTip;
    btnDel.setAttribute('aria-label', delTip);
  }
  if (btnSelAll) {
    btnSelAll.classList.toggle('is-active', allSelected);
    const tip = allSelected
      ? (LANG === 'en' ? 'Deselect all' : '取消全选')
      : (LANG === 'en' ? 'Select all' : '全选');
    btnSelAll.title = tip;
    btnSelAll.setAttribute('aria-label', tip);
  }

  document.querySelectorAll('.tile[data-name]').forEach(el => {
    const name = el.getAttribute('data-name');
    const chk = el.querySelector('.tile-check');
    const isSel = _selectedMedia.has(name);
    if (chk) chk.checked = isSel;
    if (isSel) el.classList.add('selected');
    else el.classList.remove('selected');
  });
}

function toggleMediaSelect(name){
  if (_selectedMedia.has(name)) {
    _selectedMedia.delete(name);
  } else {
    _selectedMedia.add(name);
  }
  updateMediaSelectionUI();
}

function toggleSelectAllMedia(){
  const list = getFilteredMedia();
  if (!list.length) return;
  const allSelected = list.every(m => _selectedMedia.has(m.name));
  if (allSelected) {
    list.forEach(m => _selectedMedia.delete(m.name));
  } else {
    list.forEach(m => _selectedMedia.add(m.name));
  }
  updateMediaSelectionUI();
}

function setMediaKind(kind){
  _mediaKind = kind;
  _mediaPage = 1;
  document.querySelectorAll('.media-seg .seg-btn').forEach(b => {
    b.classList.toggle('active', b.dataset.mkind === kind);
  });
  renderMedia();
}

function goMediaPage(p){ _mediaPage = Math.max(1, p); renderMedia(); }
function onMediaPageSizeChange(){
  _mediaPageSize = Number($('mediaPageSize')?.value) || 24;
  _mediaPage = 1;
  renderMedia();
}

function renderMedia(){
  const list = getFilteredMedia();
  const total = list.length;
  const pages = Math.max(1, Math.ceil(total / _mediaPageSize));
  if (_mediaPage > pages) _mediaPage = pages;
  const start = (_mediaPage - 1) * _mediaPageSize;
  const slice = list.slice(start, start + _mediaPageSize);

  const hasMediaFilter = !!(_mediaKind || ($('mediaSearch')?.value || '').trim() || ($('mediaTagFilter')?.value || '').trim());
  if ($('mediaPagerInfo')){
    $('mediaPagerInfo').textContent = hasMediaFilter
      ? (LANG === 'en' ? `Showing ${total} of ${_allMedia.length} files` : `筛选出 ${total} / ${_allMedia.length} 个文件`)
      : (LANG === 'en' ? `${total} files total` : `共 ${total} 个文件`);
  }

  if ($('mediaPagerBtns')){
    const btns = [];
    btns.push(`<button type="button" class="pg-btn" ${_mediaPage <= 1 ? 'disabled' : ''} onclick="goMediaPage(${_mediaPage - 1})" aria-label="上一页">‹</button>`);
    const winStart = Math.max(1, Math.min(_mediaPage - 2, pages - 4));
    const winEnd = Math.min(pages, winStart + 4);
    if (winStart > 1) btns.push(`<button type="button" class="pg-btn" onclick="goMediaPage(1)">1</button>${winStart > 2 ? '<span class="pg-dots">…</span>' : ''}`);
    for (let p = winStart; p <= winEnd; p++){
      btns.push(`<button type="button" class="pg-btn ${p === _mediaPage ? 'active' : ''}" onclick="goMediaPage(${p})">${p}</button>`);
    }
    if (winEnd < pages) btns.push(`${winEnd < pages - 1 ? '<span class="pg-dots">…</span>' : ''}<button type="button" class="pg-btn" onclick="goMediaPage(${pages})">${pages}</button>`);
    btns.push(`<button type="button" class="pg-btn" ${_mediaPage >= pages ? 'disabled' : ''} onclick="goMediaPage(${_mediaPage + 1})" aria-label="下一页">›</button>`);
    $('mediaPagerBtns').innerHTML = btns.join('');
  }

  if (!_allMedia.length){
    $('mediaGrid').innerHTML = '<div class="empty">还没有生成任何媒体文件</div>';
    updateMediaSelectionUI();
    return;
  }
  if (!slice.length){
    $('mediaGrid').innerHTML = '<div class="empty">该分类下暂无媒体文件</div>';
    updateMediaSelectionUI();
    return;
  }

  const isViewer = typeof currentRole !== 'undefined' && currentRole === 'viewer';
  $('mediaGrid').innerHTML = slice.map(m => {
    const isSel = _selectedMedia.has(m.name);
    const kindLabel = m.kind === 'video' ? '视频' : '图片';
    const openTip = m.kind === 'video' ? '播放视频' : '打开';
    return `
    <div class="tile ${isSel ? 'selected' : ''}" data-name="${esc(m.name)}">
      ${isViewer ? '' : `<label class="check-tag" title="勾选以批量操作" onclick="event.stopPropagation()">
        <input type="checkbox" class="tile-check" data-select-media="${esc(m.name)}" ${isSel ? 'checked' : ''}>
      </label>`}
      <span class="tile-kind ${m.kind === 'video' ? 'is-vid' : 'is-img'}">${kindLabel}</span>
      ${m.kind === 'video'
        ? `<button type="button" class="thumb" data-play-video aria-label="播放视频" title="播放视频">
            ${m.thumbnail_url ? `<img src="${esc(safeUrl(m.thumbnail_url))}" loading="lazy" decoding="async" alt="" onerror="this.hidden=true">` : ''}
            <span class="play-icon" aria-hidden="true">▶</span>
          </button>`
        : `<button type="button" class="thumb" data-preview-image aria-label="预览图片" title="点击查看大图"><img src="${esc(safeUrl(m.url))}" loading="lazy" alt=""></button>`}
      <div class="meta">
        <div class="nm" title="${esc(m.prompt || m.name)}">${m.favorite ? '★ ' : ''}${esc(m.name)}</div>
        ${m.prompt ? `<div class="ellip" style="font-size:11px;color:var(--muted);margin-top:2px" title="${esc(m.prompt)}">${esc(m.prompt)}</div>` : ''}
        <div style="margin-top:3px">${m.storage === 's3' ? `<span class="badge info" style="font-size:10px;padding:0 5px;margin-right:4px">S3</span>` : ''}${m.model ? `<span class="badge info" style="font-size:10px;padding:0 5px;margin-right:4px">${esc(m.model)}</span>` : ''}${Array.isArray(m.tags) && m.tags.length ? m.tags.slice(0, 3).map(tg => `<span class="badge mute" style="font-size:10px;padding:0 5px;margin-right:3px">#${esc(tg)}</span>`).join('') : ''}${m.storage === 's3' ? '云端外链' : fmtBytes(m.bytes)} · ${fmtTime(m.mtime)}</div>
        <div class="ac">
          ${isViewer ? '' : `<button type="button" class="tile-ic-btn" data-fav-media="${esc(m.name)}" data-fav-next="${m.favorite ? '0' : '1'}" title="${m.favorite ? '取消收藏' : '收藏保护'}" aria-label="收藏" style="${m.favorite ? 'color:var(--warn)' : ''}">${m.favorite ? '★' : '☆'}</button>`}
          <a class="tile-ic-btn info" href="${esc(safeUrl(m.url))}" target="_blank" rel="noopener noreferrer" ${m.kind === 'video' ? 'data-play-video' : ''} title="${openTip}" aria-label="${openTip}">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg>
          </a>
          <a class="tile-ic-btn" href="${esc(safeUrl(m.url))}" ${m.storage === 's3' ? 'target="_blank" rel="noopener noreferrer"' : 'download'} title="下载" aria-label="下载">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>
          </a>
          <button type="button" class="tile-ic-btn" data-copy-media="${esc(safeUrl(m.url))}" title="复制链接" aria-label="复制链接">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/></svg>
          </button>
          ${isViewer ? '' : `<button type="button" class="tile-ic-btn danger" data-del-media="${esc(m.name)}" title="删除" aria-label="删除">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/><path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/></svg>
          </button>`}
        </div>
      </div>
    </div>`;
  }).join('');
  $('mediaGrid').querySelectorAll('[data-select-media]').forEach(chk => {
    chk.addEventListener('change', () => toggleMediaSelect(chk.dataset.selectMedia || ''));
  });
  updateMediaSelectionUI();
}

async function delSingleMedia(name){
  if (!confirm(`确定要删除媒体文件「${name}」？此操作无法撤销。`)) return;
  try{
    const r = await api('/admin/media/delete', {
      method: 'POST',
      body: JSON.stringify({ names: [name] })
    });
    if (r.removed > 0) {
      toast('删除成功', 'ok');
      _selectedMedia.delete(name);
      loadMedia();
    } else {
      toast('文件不存在或已被删除', 'warn');
      loadMedia();
    }
  }catch(e){
    toast('删除失败：' + e.message, 'bad');
  }
}

async function downloadSelectedMediaZip(){
  const names = Array.from(_selectedMedia);
  if (!names.length) return toast('请先选择要打包下载的媒体文件', 'warn');
  const myGen = typeof _sessionGen !== 'undefined' ? _sessionGen : 0;
  const btn = $('btnDownloadZipMedia');
  if (btn) btn.disabled = true;
  try{
    const headers = {'Content-Type': 'application/json'};
    if (KEY) headers['Authorization'] = 'Bearer ' + KEY;
    const res = await fetch('/admin/media/download-zip', {
      method: 'POST',
      headers,
      body: JSON.stringify({names}),
    });
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    if (!res.ok) {
      let msg = `HTTP ${res.status}`;
      try { const j = await res.json(); if (j?.detail) msg = j.detail; } catch(_) {}
      throw new Error(msg);
    }
    const blob = await res.blob();
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    const s3Skipped = parseInt(res.headers.get('x-muse2api-s3-skipped') || '0', 10) || 0;
    const disp = res.headers.get('content-disposition') || '';
    const m = disp.match(/filename="?([^";]+)"?/i);
    const fname = m ? m[1] : `muse2api-media-${Date.now()}.zip`;
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = fname;
    document.body.appendChild(a);
    a.click();
    setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 200);
    toast(s3Skipped > 0
      ? `已打包本地文件（${s3Skipped} 个 S3 云端文件已写入 s3_links.txt）`
      : `已打包下载 ${names.length} 个文件`, 'ok');
  }catch(e){
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    toast('打包下载失败：' + e.message, 'bad');
  }finally{
    if (btn) btn.disabled = false;
  }
}

async function delSelectedMedia(){
  const count = _selectedMedia.size;
  if (!count) return toast('请先选择要删除的媒体文件', 'warn');
  if (!confirm(`确定要永久删除选中的 ${count} 个媒体文件？此操作无法撤销。`)) return;

  const names = Array.from(_selectedMedia);
  const btn = $('btnDelSelectedMedia');
  if (btn) btn.disabled = true;

  try{
    const r = await api('/admin/media/delete', {
      method: 'POST',
      body: JSON.stringify({ names })
    });
    toast(`已成功删除 ${r.removed || 0} 个文件`, 'ok');
    _selectedMedia.clear();
    loadMedia();
  }catch(e){
    toast('批量删除失败：' + e.message, 'bad');
  }finally{
    if (btn) btn.disabled = false;
  }
}

async function loadMedia(){
  const myGen = typeof _sessionGen !== 'undefined' ? _sessionGen : 0;
  try{
    const d = await api('/admin/media');
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    const ms = d.media || [];
    _allMedia = ms;
    const validNames = new Set(ms.map(m => m.name));
    if (_previewingMediaName && !validNames.has(_previewingMediaName)) {
      closeMediaPreview();
    }
    for (const name of Array.from(_selectedMedia)) {
      if (!validNames.has(name)) _selectedMedia.delete(name);
    }
    $('mediaCount').textContent = ms.length;
    $('sMedia').textContent = ms.length;
    renderMediaTagOptions();
    renderMedia();
  }catch(e){
    if (typeof _sessionGen !== 'undefined' && _sessionGen !== myGen) return;
    $('mediaGrid').innerHTML = `<div class="empty">加载失败：${esc(e.message)}</div>`;
  }
}
