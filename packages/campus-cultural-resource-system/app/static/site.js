'use strict';
const $ = id => document.getElementById(id);
const html = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const val = id => $(id)?.value ?? '';

let site = null;
let page = 'catalog';
let channel = 'all';
let filters = {};
let items = [];
let activeWork = null;
let inboxItems = [];
let pendingUploads = [];
let boundUpload = null;
let adminTab = 'works';
let sendBusy = false;
let paused = false;
let mainFile = null;
let posterFile = null;
let attachFiles = [];
let uploadProg = null;
let autoTimer = null;
let queryTimer = null;
let proxyPollTimer = null;
let reqSeq = 0;
let manualKind = false;
let manualTags = false;

const pagesMap = {
  catalog: '媒体库大厅',
  upload: '上传作品',
  inbox: '盘内导入认领',
  mine: '我的上传',
  s1: '供给权利分析',
  manage: '巡检与后台',
};

function tip(err) {
  const el = $('modal')?.open && $('message') ? $('message') : $('alert');
  if (el) {
    el.textContent = err?.message || String(err);
    el.scrollIntoView({ block: 'center', behavior: 'smooth' });
  }
}

async function api(path, body, method = body === undefined ? 'GET' : 'POST', extra = {}) {
  const head = { ...extra };
  let data;
  if (method !== 'GET') {
    head['X-CSRF'] = site?.csrf || '';
    if (body instanceof Blob) {
      head['Content-Type'] = 'application/octet-stream';
      data = body;
    } else {
      head['Content-Type'] = 'application/json';
      data = JSON.stringify(body ?? {});
    }
  }
  const resp = await fetch('/api/' + path, { method, credentials: 'same-origin', headers: head, body: data });
  const payload = await resp.json().catch(() => ({ error: '服务未响应，请保留原文件并稍后重试。' }));
  if (!resp.ok || payload.error) throw Error(payload.error || '操作未完成');
  return payload;
}

function fmtSize(bytes) {
  if (!bytes) return '0 B';
  if (bytes >= 1024 ** 3) return (bytes / 1024 ** 3).toFixed(2) + ' GiB';
  if (bytes >= 1024 ** 2) return (bytes / 1024 ** 2).toFixed(2) + ' MiB';
  return Math.ceil(bytes / 1024) + ' KiB';
}

function fmtDuration(sec) {
  if (!sec || sec <= 0) return '';
  const total = Math.round(sec);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  const pad = n => String(n).padStart(2, '0');
  return h ? `${h}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`;
}

function mediaSummary(x) {
  const m = x.media || {};
  return [
    m.type,
    m.format,
    m.width && m.height ? `${m.width}×${m.height}` : '',
    m.orientation || '',
    m.seconds ? fmtDuration(m.seconds) : '',
    m.codec || '',
    fmtSize(x.bytes || m.bytes),
  ].filter(Boolean).join(' · ');
}

function opts(list, selected = '', prompt = '') {
  return (prompt ? '<option value="">' + html(prompt) + '</option>' : '') +
    list.map(t => '<option value="' + html(t) + '" ' + (t === selected ? 'selected' : '') + '>' + html(t) + '</option>').join('');
}

function courseTagShort(info) {
  const m = info.major_label || '';
  const shortM = m === '双专业共享' ? '双专业' : m === '广播电视编导' ? '电编' : m === '智能影像艺术' ? '智影' : m === '专转本/学期延续' ? '延续' : '';
  const core = info.is_core ? '★核心' : '';
  const parts = [shortM, core].filter(Boolean);
  return parts.length ? '［' + parts.join('·') + '］' : '';
}

function courseMatchesCurriculum(info, curr) {
  if (!curr) return true;
  if (curr === 'major:双专业共享') return info.major_label === '双专业共享';
  if (curr.startsWith('major:')) return (info.majors || []).includes(curr.slice(6));
  if (curr.startsWith('module:')) return (info.module || '') === curr.slice(7);
  return true;
}

function sortedCourseEntries(filterText = '', curriculumFilter = '', keepCode = '') {
  const q = String(filterText || '').trim().toLowerCase();
  const entries = Object.entries(site.courses || {});
  const out = entries.filter(([k, info]) => {
    if (k === keepCode) return true;
    if (!courseMatchesCurriculum(info, curriculumFilter)) return false;
    if (!q) return true;
    const hay = [k, info.name, info.major_label, ...(info.majors || []), info.module, info.direction, info.topic, ...(info.aliases || [])]
      .filter(Boolean).join(' ').toLowerCase();
    return q.split(/\s+/).every(w => hay.includes(w));
  });
  const modOrder = site.course_modules || [];
  out.sort(([ka, a], [kb, b]) => {
    const ma = modOrder.indexOf(a.module || '');
    const mb = modOrder.indexOf(b.module || '');
    const oa = ma >= 0 ? ma : 99;
    const ob = mb >= 0 ? mb : 99;
    if (oa !== ob) return oa - ob;
    const da = a.order ?? 9999;
    const db = b.order ?? 9999;
    if (da !== db) return da - db;
    return ka.localeCompare(kb, undefined, { numeric: true });
  });
  return out;
}

function courseOpts(selected = '', prompt = '选择关联课程', filterText = '', curriculumFilter = '') {
  const entries = sortedCourseEntries(filterText, curriculumFilter, selected);
  const groups = new Map();
  for (const [k, info] of entries) {
    const mod = info.module || '在线新增与拓展课程';
    if (!groups.has(mod)) groups.set(mod, []);
    groups.get(mod).push([k, info]);
  }
  let s = prompt ? '<option value="">' + html(prompt) + '</option>' : '';
  for (const [mod, list] of groups.entries()) {
    s += '<optgroup label="' + html(mod + '（' + list.length + '）') + '">';
    for (const [k, info] of list) {
      const lbl = k + ' · ' + info.name + courseTagShort(info);
      s += '<option value="' + html(k) + '" ' + (k === selected ? 'selected' : '') + '>' + html(lbl) + '</option>';
    }
    s += '</optgroup>';
  }
  return s;
}

function curriculumOpts(selected = '') {
  const majors = [
    ['major:广播电视编导', '广播电视编导（130305）'],
    ['major:智能影像艺术', '智能影像艺术（130318T）'],
    ['major:双专业共享', '双专业共享课程'],
  ];
  const mods = (site.course_modules || []).filter(m => m !== '跨课程与通用参考' && m !== '在线新增与拓展课程');
  return '<option value="">全部专业与培养模块</option>' +
    '<optgroup label="按学院本科专业">' +
    majors.map(([v, l]) => `<option value="${html(v)}" ${v === selected ? 'selected' : ''}>${html(l)}</option>`).join('') +
    '</optgroup><optgroup label="按培养方案课程模块">' +
    mods.map(m => `<option value="module:${html(m)}" ${('module:' + m) === selected ? 'selected' : ''}>${html(m)}</option>`).join('') +
    '</optgroup>';
}

function modal(title, bodyHtml) {
  $('modal').innerHTML =
    '<div class="dialogTop"><h2 id="dialogTitle">' + html(title) + '</h2>' +
    btn('close', ic('x'), 'calm', '', 'aria-label="关闭"') +
    '</div><div class="dialogBody">' + bodyHtml + '<div id="message" class="err" role="alert"></div></div>';
  if (!$('modal').open) $('modal').showModal();
  $('modal').scrollTop = 0;
}

function allowedPages() {
  const r = site?.user?.role || 'teacher';
  const base = ['catalog', 'upload', 'inbox', 'mine'];
  if (r === 'admin' || r === 'inspector') base.push('s1', 'manage');
  return base;
}

function renderLogin() {
  $('nav').innerHTML = '';
  $('identity').innerHTML = tag('院内媒体库');
  const demoBtns = [
    ['teacher_demo', '任课教师（林老师）', '浏览播放、上传作品与盘内认领'],
    ['inspector_demo', '课程巡检人（陈老师）', '含事后改标、下架隐藏与导出'],
    ['admin_demo', '管理员（徐老师）', '全权管理账号、课程与空间'],
  ].map(([k, title, sub], i) => btn('demo-login', `${title}<small>${sub}</small>`, i ? 'role' : 'solid role', k)).join('');

  $('main').innerHTML =
    '<div class="panel login">' + art(0) + '<div class="inner">' +
    '<div class="over">' + html(site.term) + ' · 威联通内网版</div>' +
    '<h1>影像作品媒体库</h1>' +
    '<p class="cardDesc">' +
    (site.demo
      ? '本机预览模式：点击下方身份体验六维分类、视频流式拉片播放与盘内导入认领。'
      : (site.qnap_auth
        ? '请直接使用学院此前发放的威联通（SMB）账号密码登录，支持中文账号。'
        : '请使用学院分配的教师账号密码登录访问媒体库。')) +
    '</p>' +
    (site.demo
      ? demoBtns
      : '<form id="loginForm" method="post" class="stack">' +
        '<label class="field">教师账号（原威联通账号）<input id="uid" name="uid" autocomplete="username" required maxlength="48" placeholder="支持中文姓名或字母账号"></label>' +
        '<label class="field">登录密码<input id="pw" type="password" autocomplete="current-password" required maxlength="128"></label>' +
        '<button type="submit" class="solid">登录进入媒体库</button></form>') +
    '</div></div>';
}

async function boot() {
  site = await api('boot');
  $('mode').innerHTML =
    '<span><strong>' + (site.demo ? '本机预览站' : '威联通内网媒体库') + '</strong>　' +
    (site.demo ? '当前为合成演示数据，用于验收 V2.0 功能与六维元数据标准。' : '支持动态内网地址直连 · 账号直登 · 本院原创与经典影视分账管理') +
    '</span><span class="status">' + html(site.term) + ' / 单件上限 ' + Math.round(site.limit / 1048576) + ' MiB</span>';

  if (!site.user) {
    renderLogin();
    return;
  }
  $('identity').innerHTML =
    tag(site.user.display_name || site.user.uid) +
    btn('logout', site.demo ? '切换身份' : '退出登录', 'calm');
  await gotoPage(allowedPages().includes(page) ? page : 'catalog');
}

async function gotoPage(target) {
  if (!allowedPages().includes(target)) target = 'catalog';
  page = target;
  ++reqSeq;
  clearTimeout(autoTimer);
  clearTimeout(queryTimer);
  $('alert').textContent = '';
  $('nav').innerHTML = allowedPages()
    .map(k => btn('tab', pagesMap[k], '', k, k === page ? 'aria-current="page"' : ''))
    .join('');

  if (page === 'catalog') await renderCatalog();
  else if (page === 'upload') renderUpload();
  else if (page === 'inbox') await renderInbox();
  else if (page === 'mine') await renderMine();
  else if (page === 's1') await renderS1Analysis();
  else if (page === 'manage') await renderManage();
  window.scrollTo(0, 0);
}

// ---------- 1. 媒体库大厅 ----------
async function renderCatalog(keepShell = false) {
  const seq = ++reqSeq;
  const params = new URLSearchParams({ scope: 'catalog', channel, ...filters });
  const res = await api('works?' + params.toString());
  if (seq !== reqSeq || page !== 'catalog') return;
  items = res.items;

  if (!keepShell || !$('q')) {
    $('main').innerHTML =
      '<div class="heading"><div><h1>影像作品媒体库</h1><p>虚构、非虚构、AI 创作、教师作品与经典影视教学片一站式检索、在线拉片与受控复用。</p></div>' +
      '<div class="actions">' + btn('tab', ic('plus') + '快速上传作品', 'solid', 'upload') + '</div></div>' +
      '<div class="channels" id="channels">' +
      site.channels.map(c => btn('channel', html(c.label), 'chan ' + (c.id === channel ? 'active' : ''), c.id)).join('') +
      '</div>' +
      '<div class="statsBar" id="statsBar"></div>' +
      '<div class="search">' +
      '<input id="q" type="search" maxlength="100" placeholder="搜片名、课程/别名、AI工具或同义词（如：一镜到底 虚拟制作）" value="' + html(filters.q || '') + '">' +
      '<select data-filter="curriculum" aria-label="培养方案专业与模块">' + curriculumOpts(filters.curriculum || '') + '</select>' +
      '<select id="f_course" data-filter="course" aria-label="关联课程">' + courseOpts(filters.course || '', '全部专业课程', '', filters.curriculum || '') + '</select>' +
      '<select data-filter="ai_level" aria-label="AI参与度">' + opts(site.ai_levels, filters.ai_level || '', '全部 AI 等级') + '</select>' +
      '<select data-filter="orientation" aria-label="画幅方向">' + opts(['横屏', '竖屏', '方画幅'], filters.orientation || '', '全部画幅') + '</select>' +
      '<select data-filter="tp" aria-label="教学示范点">' + opts(site.teaching_points, filters.tp || '', '全部教学示范点') + '</select>' +
      btn('clear-filters', '重置筛选', 'mini') +
      '</div>' +
      '<div class="tagbar" id="facets"></div>' +
      '<div id="results"></div>';
  } else {
    document.querySelectorAll('#channels .chan').forEach(el => el.classList.toggle('active', el.dataset.id === channel));
  }

  const st = res.stats || {};
  $('statsBar').innerHTML =
    `<span>当前命中 <b>${items.length}</b> 部</span>` +
    `<span>本院师生原创 <b>${st.original || 0}</b>（学生 ${st.student || 0} · 教师 ${st.teacher || 0}）</span>` +
    `<span>AI 参与作品 <b>${st.ai_works || 0}</b></span>` +
    `<span>经典影视参考 <b>${st.classic || 0}</b>（独立分账）</span>` +
    (filters.tag ? btn('untag', html(filters.tag) + ic('x'), 'mini') : '');

  $('facets').innerHTML = (res.facets || [])
    .map(([t, n]) => btn('topic', html(t) + ' · ' + n, 'chip ' + (filters.tag === t ? 'active' : ''), t))
    .join('');

  $('results').innerHTML = !items.length
    ? '<div class="empty panel">当前筛选条件下暂无作品。您可以切换频道、清空筛选，或点击右上角上传新作品。</div>'
    : '<div class="catalog">' + items.map(renderCard).join('') + '</div>';
}

function renderCard(x) {
  const m = x.media || {};
  const isAi = site.ai_active_levels.includes(x.ai_level);
  const poolCls = x.pool === 'classic' ? 'classic' : x.pool === 'teacher' ? 'teacher' : '';
  const dur = m.seconds ? fmtDuration(m.seconds) : (m.orientation || m.type || '');
  return (
    '<article class="panel card">' +
    '<div class="thumbWrap" data-act="open-work" data-id="' + html(x.id) + '">' +
    '<img loading="lazy" src="/api/media/' + encodeURIComponent(x.id) + '/poster?v=' + encodeURIComponent(x.updated) + '" alt="' + html(x.title) + '">' +
    '<div class="thumbBadges"><span class="pill ' + poolCls + '">' + html(x.pool_label) + '</span>' +
    (isAi ? '<span class="pill ai">' + html(x.ai_level.replace(/（.*）/, '')) + '</span>' : '') + '</div>' +
    (dur ? '<span class="thumbDuration">' + html(dur) + '</span>' : '') +
    '</div>' +
    '<div class="meta">' +
    '<h2 data-act="open-work" data-id="' + html(x.id) + '">' + html(x.title) + '</h2>' +
    '<div class="chips">' +
    tag(x.kind, 'gray') +
    (m.orientation ? tag(m.orientation, 'gray') : '') +
    (x.attachments?.length ? tag(x.attachments.length + ' 附件', 'warn') : '') +
    '</div>' +
    '<p class="desc">' + html(x.note) + '</p>' +
    '<div class="muted">' + html([x.courseName, x.term_or_year, x.creators].filter(Boolean).join(' · ')) + '</div>' +
    '<div class="line">' +
    tag(x.can_download ? '可播放 · 可下载' : '院内在线播放', x.can_download ? '' : 'warn') +
    btn('open-work', ic('play') + '观看与详情', 'mini solid', x.id) +
    '</div></div></article>'
  );
}

function stopProxyPoll() {
  if (proxyPollTimer) {
    clearInterval(proxyPollTimer);
    proxyPollTimer = null;
  }
}

async function openWorkDetail(workId) {
  stopProxyPoll();
  const x = await api('works/' + encodeURIComponent(workId));
  activeWork = x;
  const m = x.media || {};
  const streamUrl = '/api/media/' + encodeURIComponent(x.id) + '/stream';
  const posterUrl = '/api/media/' + encodeURIComponent(x.id) + '/poster?v=' + encodeURIComponent(x.updated);
  const subs = (x.attachments || []).filter(a => ['srt', 'vtt', 'ass', 'ssa'].includes(a.ext));
  const noDlAttr = x.can_download ? '' : ' controlsList="nodownload"';
  const proxyState = m.proxy_state || 'none';
  const fmtUpper = html(m.format || '');

  let playerHtml = '';
  if (m.type === '视频') {
    const tracks = subs.map((s, idx) =>
      `<track kind="subtitles" srclang="zh" label="${html(s.filename)}" src="/api/media/${encodeURIComponent(x.id)}/subtitle/${encodeURIComponent(s.id)}.vtt"${idx === 0 ? ' default' : ''}>`
    ).join('');
    if (proxyState === 'pending' || proxyState === 'processing') {
      const waitNote = `<div class="tip" id="proxyStatusBar" style="margin-top:8px">正在后台生成全浏览器兼容播放流（H.264/AAC），原始 ${fmtUpper} 母本完整保留在威联通盘内，完成后将自动切换高清播放…</div>`;
      if (m.partial_direct_ok) {
        playerHtml = `<div class="playerBox" id="workPlayerBox"><video id="workMediaEl" controls preload="metadata" poster="${posterUrl}"${noDlAttr}><source src="${streamUrl}?raw=1">${tracks}当前浏览器暂不支持直接解码该视频，请等待后台兼容流生成完成。</video></div>${waitNote}`;
      } else {
        playerHtml = `<div class="playerBox" id="workPlayerBox"><img src="${posterUrl}" alt="${html(x.title)}"></div>${waitNote}`;
      }
    } else {
      const srcWithTag = proxyState === 'ready' ? `${streamUrl}?proxy=1` : streamUrl;
      const readyNote = proxyState === 'ready'
        ? `<div class="muted" style="margin-top:6px;font-size:12.5px">已自动启用全浏览器兼容播放流（H.264/AAC） · 威联通盘内完整保留原始 ${fmtUpper} 原片供无损归档与下载。</div>`
        : (proxyState === 'failed'
          ? `<div class="notice" style="margin-top:8px">后台兼容流生成未成功，可尝试直接播放或点击重新生成。${btn('trigger-transcode', '重新生成兼容流', 'mini', x.id)}</div>`
          : '');
      playerHtml = `<div class="playerBox" id="workPlayerBox"><video id="workMediaEl" controls preload="metadata" poster="${posterUrl}"${noDlAttr}><source src="${srcWithTag}">${tracks}您的浏览器不支持在线视频播放。</video></div>${readyNote}`;
    }
  } else if (m.type === '声音') {
    if (proxyState === 'pending' || proxyState === 'processing') {
      playerHtml = `<div class="playerBox" id="workPlayerBox"><div class="tip">正在后台生成浏览器兼容音频流（AAC），原始 ${fmtUpper} 音频完整保留…</div></div>`;
    } else {
      const srcWithTag = proxyState === 'ready' ? `${streamUrl}?proxy=1` : streamUrl;
      playerHtml = `<div class="playerBox" id="workPlayerBox"><audio id="workMediaEl" controls preload="metadata"${noDlAttr} src="${srcWithTag}"></audio></div>`;
    }
  } else {
    playerHtml = `<div class="playerBox" id="workPlayerBox"><img src="${streamUrl}" alt="${html(x.title)}"></div>` +
      (m.web_preview ? `<div class="muted" style="margin-top:6px;font-size:12.5px">网页端展示高清预览图，下载仍获取原始 ${fmtUpper} 档案。</div>` : '');
  }

  const pairs = [
    ['归属与来源', `${x.pool_label}（${x.is_original ? '计入本院原创' : '教学参考·独立分账'}） · ${x.origin_type || ''}`],
    ['体裁与 AI', `${x.kind} ｜ ${x.ai_level}`],
    ['AI 环节与工具', (x.ai_stages?.length || x.ai_tools) ? [x.ai_stages?.join('、'), x.ai_tools].filter(Boolean).join(' ｜ ') : '无 / 未登记'],
    ['课程与培养方案', `${x.course} ${x.courseName}${x.course_majors_label ? '（' + x.course_majors_label + (x.course_module ? ' · ' + x.course_module : '') + '）' : ''} · ${x.term_or_year}`],
    ['主创 / 导演', x.creators || '未填'],
    ['指导 / 推荐', x.instructor || x.owner_name],
    ['技术参数', mediaSummary(x)],
    ['开放权限', x.access_level],
    ['归档位置', x.folder_rel],
  ];

  const attHtml = (x.attachments || []).length
    ? '<div class="attList">' + x.attachments.map(a =>
      `<a class="attItem" href="/api/media/${encodeURIComponent(x.id)}/attachment/${encodeURIComponent(a.id)}">${ic('doc')}${html(a.filename)}（${html(a.kind)} · ${fmtSize(a.bytes)}）</a>`
    ).join('') + '</div>'
    : '<span class="muted">暂无配套剧本、提示词或字幕附件</span>';

  const body =
    `<p class="over">${html(x.id)} · ${x.visibility_state === 'hidden' ? '已下架隐藏（保留原件）' : '院内可见'}</p>` +
    `<h3>${html(x.title)}</h3>` +
    playerHtml +
    (x.reuse_note ? `<div class="reuseCallout"><b>课堂拉片与教学复用提示：</b>${html(x.reuse_note)}</div>` : '') +
    `<p style="margin:8px 0 12px;font-size:14px">${html(x.note)}</p>` +
    '<dl class="details">' + pairs.map(([k, v]) => `<dt>${html(k)}</dt><dd>${html(v)}</dd>`).join('') + '</dl>' +
    '<hr><b>题材标签与教学示范点</b>' +
    '<div class="tagbar" style="margin-top:8px">' +
    (x.tags || []).map(t => btn('related-tag', html(t), 'chip', t)).join('') +
    (x.teaching_points || []).map(t => btn('related-tp', '教学点：' + html(t), 'chip', t)).join('') +
    '</div>' +
    '<hr><b>配套作品包附件（剧本 / 提示词 / 字幕）</b>' + attHtml +
    '<div class="actions" style="margin-top:18px">' +
    (x.can_download ? `<a href="/api/media/${encodeURIComponent(x.id)}/download"><button type="button" class="solid">${ic('down')}下载原片备课</button></a>` : tag('仅限在线播放，未开放原片下载', 'warn')) +
    (x.can_edit ? btn('edit-work', '编辑分类元数据', 'mini', x.id) : '') +
    ((site.user.role === 'admin' || site.user.role === 'inspector')
      ? btn('toggle-hide', x.visibility_state === 'hidden' ? '恢复上架' : '下架隐藏（留原件）', 'mini', x.id)
      : '') +
    (x.can_delete ? btn('ask-delete', '删除作品', 'mini danger', x.id) : '') +
    '</div>';

  modal('媒体播放与六维档案', body);
  const mediaEl = $('workMediaEl');
  if (mediaEl) {
    mediaEl.addEventListener('error', () => {
      const box = $('workPlayerBox');
      if (!box || box.dataset.errShown) return;
      box.dataset.errShown = '1';
      box.insertAdjacentHTML(
        'afterend',
        '<div class="notice" style="margin-top:8px">当前浏览器解码器暂不支持直接渲染该编码，点击下方按钮即可在威联通后台生成全浏览器兼容播放流（H.264/AAC，原片保持不变）：' +
        '<div class="actions" style="margin-top:8px">' + btn('trigger-transcode', '一键生成网页兼容播放流', 'mini solid', x.id) + '</div></div>'
      );
    }, { once: true });
  }
  if (proxyState === 'pending' || proxyState === 'processing') {
    proxyPollTimer = setInterval(async () => {
      if (!$('modal')?.open || !activeWork || activeWork.id !== x.id) {
        stopProxyPoll();
        return;
      }
      try {
        const fresh = await api('works/' + encodeURIComponent(x.id));
        const st = fresh?.media?.proxy_state || 'none';
        if (st === 'ready' || st === 'failed') {
          stopProxyPoll();
          openWorkDetail(x.id).catch(tip);
        }
      } catch (_) {}
    }, 2500);
  }
}

// ---------- 2. 极简 5 项必填上传 + 折叠深度编目 ----------
function renderUpload(prebound = null) {
  mainFile = null;
  posterFile = null;
  attachFiles = [];
  uploadProg = null;
  boundUpload = prebound || null;
  manualKind = false;
  manualTags = false;

  const poolKeys = Object.keys(site.pools);
  $('main').innerHTML =
    '<div class="heading"><div><h1>上传影像作品（5 项必填 · 30 秒直通入库）</h1>' +
    '<p>认证教师上传后自动探测分辨率/画幅/时长、抽取封面并直接上架；支持大文件分块断点续传与配套附件。</p></div>' +
    (site.demo ? btn('fill-sample', ic('film') + '载入演示样片', 'mini') : '') + '</div>' +
    '<div id="pendingBanner"></div>' +
    '<div class="editor"><div id="edit" class="panel">' +
    '<section class="piece"><div class="sectionTitle"><h2><span class="num">01</span>必填核心 5 项</h2><span class="muted">上传即自动入库</span></div>' +
    '<div class="fields">' +
    '<label class="field">① 资源归属主库 *<select id="u_pool">' +
    poolKeys.map(k => `<option value="${k}">${html(site.pools[k].label)}${site.pools[k].is_original ? '' : '（教学参考·独立分账）'}</option>`).join('') +
    '</select></label>' +
    '<label class="field">② 作品名称 *<input id="u_title" maxlength="100" placeholder="填写正式片名，不写学号或成绩"></label>' +
    '<div class="filebox full">' + ic('film') + '<div class="grow"><label class="field">③ 主媒体文件 *' +
    '<span class="pickfile"><span>选择视频 / 音频 / 图像</span><input type="file" id="u_main" accept="' + html((site.main_formats || []).map(e => '.' + e).join(',') + ',video/*,audio/*,image/*') + '"></span></label>' +
    '<div id="u_main_label" class="hint">支持 MP4 / MOV / AVI / MKV / MPG / WMV / FLV / RMVB / WebM / WAV / MP3 / M4A / JPG / PNG / TIFF 等；非通用编码将在后台自动生成兼容播放流（原片完整保留）</div></div></div>' +
    '<label class="field full">一句话简介 / 创作说明 *<textarea id="u_note" rows="2" maxlength="600" placeholder="简述题材内容、拍摄或 AI 制作亮点、课堂可展示片段"></textarea></label>' +
    '<label class="field">④ 内容体裁（与 AI 正交）*<select id="u_kind">' + opts(site.kinds, '', '请选择体裁') + '</select></label>' +
    '<label class="field">AI 参与等级 *<select id="u_ai">' + opts(site.ai_levels, site.pools.student.default_ai) + '</select></label>' +
    '<div id="ai_extra" class="full" hidden>' +
    '<label class="field">AI 介入环节（多选）<div class="checkGrid">' +
    site.ai_stages.map(s => `<label class="checkPill"><input type="checkbox" name="ai_stage" value="${html(s)}">${html(s)}</label>`).join('') +
    '</div></label>' +
    '<label class="field" style="margin-top:10px">所用 AI 模型/工具（选填）<input id="u_ai_tools" maxlength="120" placeholder="如：可灵 Kling、Sora、Midjourney、Suno"></label>' +
    '<div class="tagbar" style="margin-top:6px">' + site.ai_tool_presets.map(t => btn('add-tool', '+ ' + html(t), 'chip', t)).join('') + '</div>' +
    '</div>' +
    '<label class="field full">⑤ 院内开放与下载权限 *<select id="u_access">' + opts(site.access_levels, site.pools.student.default_access) + '</select></label>' +
    '</div></section>' +
    '<section class="piece"><details class="fold" open><summary>展开教学复用详情与配套附件包（选填 · 便于后期课堂拉片检索）</summary>' +
    '<div class="fields">' +
    '<div class="field coursePicker"><span>关联课程（已内置双专业培养方案全部 ' + Math.max(0, Object.keys(site.courses || {}).length - 1) + ' 门专业课）</span>' +
    '<input id="u_course_q" type="search" maxlength="40" placeholder="输入课名、专业或别名速筛（如：虚拟制作、微短剧、智影）">' +
    '<select id="u_course" aria-label="关联课程">' + courseOpts('C00', '') + '</select></div>' +
    '<label class="field">学期或上映年代<input id="u_term" maxlength="32" value="' + html(site.term) + '"></label>' +
    '<label class="field">子来源标签<select id="u_origin">' + opts(site.pools.student.origins) + '</select></label>' +
    '<label class="field">导演（片头片尾可自动识读）<input id="u_director" maxlength="80" placeholder="可自动提取，或手工填写"></label>' +
    '<label class="field">编剧<input id="u_screenwriter" maxlength="80" placeholder="可自动提取，或手工填写"></label>' +
    '<label class="field">主创补充 / 经典片导演国别<input id="u_creators" maxlength="160" placeholder="留空时自动按导演/编剧汇总"></label>' +
    '<label class="field">指导教师 / 推荐教师<input id="u_instructor" maxlength="80" value="' + html(site.user.display_name || site.user.uid) + '"></label>' +
    '<label class="field full">检索题材标签（逗号分隔，系统自动推荐，也可手工增删）<textarea id="u_tags" rows="2" maxlength="300" placeholder="系统自动推荐，也可手工增删"></textarea></label>' +
    '<div class="full"><label class="field">课堂教学示范点（便于教师备课拉片快筛）</label><div class="checkGrid">' +
    site.teaching_points.map(tp => `<label class="checkPill"><input type="checkbox" name="tp_chk" value="${html(tp)}">${html(tp)}</label>`).join('') +
    '</div></div>' +
    '<label class="field full">课堂拉片时间点与复用备注<textarea id="u_reuse" rows="2" maxlength="300" placeholder="例：01:15-02:30 阶梯长镜头适合《导演艺术基础》课堂示范"></textarea></label>' +
    '<div class="full inline">' +
    '<label class="pickfile" style="margin-left:0"><span>自定义海报封面（可选）</span><input type="file" id="u_poster" accept=".jpg,.jpeg,.png,.webp"></label>' +
    '<label class="pickfile"><span>添加剧本 / AI提示词 / 字幕附件（可多选）</span><input type="file" id="u_att" multiple accept="' + html(Object.keys(site.attachment_formats || {}).map(e => '.' + e).join(',')) + '"></label>' +
    '</div><div id="u_att_list" class="fileList full"></div>' +
    '</div></details></section></div>' +
    '<aside class="panel preview"><div class="info">' +
    '<div class="line"><b>智能分类推荐</b>' + tag('本地规则', 'gray') + '</div>' +
    '<h2 id="p_title">等待选择作品</h2><p class="desc" id="p_sub">自动抽帧生成真实封面，无需外网模型。</p>' +
    '<div id="p_evidence" class="after"></div><hr>' +
    '<div id="report" role="status"></div>' +
    '<progress id="progress" max="100" value="0" hidden></progress>' +
    '<div id="sendbox" class="after">' + btn('do-upload', '上传并直接上架媒体库' + ic('arrow'), 'big solid') + '</div>' +
    '<p class="asideNote">归档后将在威联通自动保存带后缀原片与脱机 metadata.json 卡片。</p>' +
    '</div></aside></div>';
  syncPoolDefaults();
  if (boundUpload) {
    applyBoundUploadUI();
  } else {
    loadUploadPendingBanner();
  }
  refreshSuggest();
}

function applyBoundUploadUI() {
  if (!boundUpload || !$('u_main_label')) return;
  $('u_main_label').innerHTML =
    `<b>已直接绑定威联通已传文件（免重传）：</b>${html(boundUpload.filename)} · ${fmtSize(boundUpload.size)} ` +
    btn('ocr-bound-upload', '智能识读片头片尾预填', 'mini solid', boundUpload.id) +
    btn('unbind-upload', '取消绑定改选本地文件', 'mini');
  if (!val('u_title').trim() && boundUpload.suggested_title) {
    $('u_title').value = boundUpload.suggested_title;
  }
  if ($('pendingBanner')) $('pendingBanner').innerHTML = '';
}

async function loadUploadPendingBanner() {
  try {
    const res = await api('uploads');
    pendingUploads = res.items || [];
    const ready = pendingUploads.filter(u => u.complete);
    if (!ready.length || boundUpload || page !== 'upload' || !$('pendingBanner')) return;
    $('pendingBanner').innerHTML =
      '<div class="panel" style="padding:14px 18px;margin-bottom:16px;border-left:4px solid var(--brand)">' +
      `<div class="line"><b>检测到您账号下有 ${ready.length} 个已 100% 传至威联通、待补充信息入库的文件（无需在电脑上重选）：</b></div>` +
      '<div class="actions" style="margin-top:8px;flex-wrap:wrap">' +
      ready.map(u => btn('bind-upload-full', `直接载入免重传：${u.filename}（${fmtSize(u.size)}）`, 'mini solid', u.id)).join('') +
      '</div></div>';
  } catch (_) {}
}

function syncPoolDefaults() {
  const pool = val('u_pool');
  const cfg = site.pools[pool];
  if (!cfg) return;
  $('u_origin').innerHTML = opts(cfg.origins);
  $('u_access').value = cfg.default_access;
  $('u_ai').value = cfg.default_ai;
  syncAiExtra();
}

function syncAiExtra() {
  const active = site.ai_active_levels.includes(val('u_ai'));
  if ($('ai_extra')) $('ai_extra').hidden = !active;
}

function refreshSuggest() {
  if (page !== 'upload') return;
  const activeName = mainFile ? mainFile.name : (boundUpload ? boundUpload.filename : '');
  const activeSize = mainFile ? mainFile.size : (boundUpload ? boundUpload.size : 0);
  $('p_title').textContent = val('u_title').trim() || '等待选择作品';
  $('p_sub').textContent = [site.pools[val('u_pool')]?.label, activeName ? `${activeName} (${fmtSize(activeSize)})` : '未选择主文件'].filter(Boolean).join(' · ');
  clearTimeout(autoTimer);
  const seq = ++reqSeq;
  autoTimer = setTimeout(async () => {
    try {
      const res = await api('suggest', {
        course: val('u_course') || 'C00',
        title: val('u_title'),
        note: val('u_note'),
        filename: activeName,
      });
      if (seq !== reqSeq || page !== 'upload') return;
      if (!manualKind && res.suggested_kind) $('u_kind').value = res.suggested_kind;
      if (!manualTags && Object.keys(res.evidence || {}).length) {
        $('u_tags').value = Object.keys(res.evidence).slice(0, 10).join('，');
      }
      $('p_evidence').innerHTML = Object.entries(res.evidence || {})
        .map(([k, s]) => `<div class="evidence">${tag(k)}<small>${html(s.join(' / '))}</small></div>`)
        .join('') || '<p class="muted">输入片名或说明后自动推荐主题标签。</p>';
    } catch (_) {}
  }, 180);
}

async function uploadSingleFile(file, roleKind, onProgress) {
  const fp = `${file.name}:${file.size}:${file.lastModified || 0}:${roleKind}`;
  const sess = await api('uploads', { filename: file.name, bytes: file.size, role_kind: roleKind, fingerprint: fp });
  uploadProg = sess;
  let at = sess.offset || 0;
  if (at >= file.size && onProgress) onProgress(file.size, file.size, sess.resumed);
  const retryDelays = [1000, 2000, 4000, 6000];
  while (at < file.size) {
    if (paused) throw Error('已暂停传输，保持页面或稍后重选同一文件即可断点续传。');
    const chunk = file.slice(at, Math.min(at + site.block, file.size));
    let sent = false;
    let lastErr = null;
    for (let attempt = 0; attempt <= retryDelays.length; attempt++) {
      try {
        const r = await api('uploads/' + sess.id, chunk, 'PUT', { 'Upload-Offset': String(at) });
        at = r.offset;
        sent = true;
        break;
      } catch (err) {
        if (paused) throw Error('已暂停传输，保持页面或稍后重选同一文件即可断点续传。');
        lastErr = err;
        if (attempt >= retryDelays.length) break;
        if ($('report')) $('report').textContent = `校园网短暂波动，正在自动重连续传 (${attempt + 1}/${retryDelays.length})…`;
        await new Promise(res => setTimeout(res, retryDelays[attempt]));
        try {
          const st = await api('uploads/' + sess.id);
          if (typeof st.offset === 'number' && st.offset >= 0 && st.offset <= file.size) {
            at = st.offset;
            if (at >= file.size) { sent = true; break; }
          }
        } catch (_) {}
      }
    }
    if (!sent) throw lastErr || Error('网络中断，请稍后重选同一文件自动续传。');
    if (onProgress) onProgress(at, file.size, sess.resumed);
  }
  return sess.id;
}

async function doUploadWork() {
  if (sendBusy) return;
  const title = val('u_title').trim();
  const note = val('u_note').trim();
  const kind = val('u_kind');
  const aiLevel = val('u_ai');
  if (!title || !note || (!mainFile && !boundUpload) || !kind || !aiLevel) {
    $('report').textContent = '请先补齐必填 5 项（资源主库、作品名称、主媒体文件、简介、体裁与 AI 等级）。';
    return;
  }

  sendBusy = true;
  paused = false;
  $('sendbox').innerHTML = btn('pause-upload', '暂停上传', 'big');
  $('progress').hidden = false;
  try {
    let mainId = '';
    if (mainFile) {
      mainId = await uploadSingleFile(mainFile, 'main', (done, total, resumed) => {
        const pct = Math.floor((done / total) * 100);
        $('progress').value = pct;
        $('report').textContent = `${resumed ? '断点续传' : '分块上传'}主片 · ${pct}%（${fmtSize(done)} / ${fmtSize(total)}）`;
      });
    } else {
      mainId = boundUpload.id;
      $('progress').value = 100;
      $('report').textContent = `已命中威联通盘内 100% 原文件（${fmtSize(boundUpload.size)}），跳过上传直接入库…`;
    }

    let posterId = '';
    if (posterFile) {
      $('report').textContent = '正在上传自定义封面…';
      posterId = await uploadSingleFile(posterFile, 'poster');
    }

    const attIds = [];
    for (let i = 0; i < attachFiles.length; i++) {
      $('report').textContent = `正在上传附件 (${i + 1}/${attachFiles.length})：${attachFiles[i].name}`;
      attIds.push(await uploadSingleFile(attachFiles[i], 'attachment'));
    }

    $('report').textContent = '正在探测视频参数、自动抽帧生成封面并归档…';
    const tags = [...new Set(val('u_tags').split(/[,，;；、\n]/).map(s => s.trim()).filter(Boolean))].slice(0, 16);
    const aiStages = [...document.querySelectorAll('input[name="ai_stage"]:checked')].map(el => el.value);
    const tps = [...document.querySelectorAll('input[name="tp_chk"]:checked')].map(el => el.value);

    const res = await api('works', {
      upload: mainId,
      poster_upload: posterId,
      attachment_uploads: attIds,
      pool: val('u_pool'),
      title,
      note,
      kind,
      ai_level: aiLevel,
      ai_stages: aiStages,
      ai_tools: val('u_ai_tools').trim(),
      access_level: val('u_access'),
      course: val('u_course') || 'C00',
      term_or_year: val('u_term').trim() || site.term,
      origin_type: val('u_origin'),
      director: val('u_director').trim(),
      screenwriter: val('u_screenwriter').trim(),
      creators: val('u_creators').trim(),
      instructor: val('u_instructor').trim(),
      tags,
      teaching_points: tps,
      reuse_note: val('u_reuse').trim(),
    });
    uploadProg = null;
    boundUpload = null;
    sendBusy = false;
    await gotoPage('catalog');
    await openWorkDetail(res.id);
  } catch (e) {
    $('report').textContent = e.message;
    sendBusy = false;
    $('sendbox').innerHTML = btn('do-upload', '继续 / 重新提交' + ic('arrow'), 'big solid');
  }
}

// ---------- 3. 盘内大文件一键扫描认领 ----------
async function renderInbox() {
  const res = await api('import/scan');
  inboxItems = res.items || [];
  $('main').innerHTML =
    '<div class="heading"><div><h1>盘内大文件批量导入认领</h1>' +
    '<p>几十 GB 的历史作品或经典影视可直接拷入威联通受管目录的 <code>import_inbox/</code>，在此一键扫描认领、片头片尾自动识读演职员并入库。</p></div>' +
    '<div class="actions">' +
    ((site.user.role === 'admin' || site.user.role === 'inspector') && inboxItems.length ? btn('auto-ingest-inbox', '一键批量智能编目入库', 'mini solid') : '') +
    btn('reload-inbox', ic('replace') + '重新扫描目录', 'mini') + '</div></div>' +
    (!inboxItems.length
      ? '<div class="empty panel">当前 <code>import_inbox/</code> 中没有待认领的媒体文件。将大视频拷入该目录后点击右上角“重新扫描目录”即可认领。</div>'
      : '<div class="panel"><div class="tableRow head"><div>待认领文件</div><div>媒体类型 / 大小</div><div>预填建议</div><div>操作</div></div>' +
        inboxItems.map(f =>
          `<div class="tableRow"><div><b>${html(f.filename)}</b><div class="mono">${html(f.rel_path)}</div></div>` +
          `<div>${tag(f.type, 'gray')} <span class="muted">${fmtSize(f.bytes)}</span></div>` +
          `<div class="muted">${html(f.suggested_kind || '待选体裁')} · ${html((f.suggested_tags || []).slice(0, 3).join('、') || '无')}</div>` +
          `<div class="actions">${btn('open-claim', '填写分类并认领入库', 'mini solid', f.rel_path)}</div></div>`
        ).join('') + '</div>');
}

function openClaimModal(relPath) {
  const f = inboxItems.find(x => x.rel_path === relPath);
  if (!f) return;
  const poolKeys = Object.keys(site.pools);
  modal('盘内文件认领入库',
    `<div class="stack">` +
    `<div class="tip">盘内原件：<b>${html(f.rel_path)}</b>（${fmtSize(f.bytes)}），认领后将同卷原子移入规范归档目录并自动抽帧。</div>` +
    `<input type="hidden" id="c_path" value="${html(f.rel_path)}">` +
    `<label class="field">资源主库 *<select id="c_pool">${poolKeys.map(k => `<option value="${k}">${html(site.pools[k].label)}</option>`).join('')}</select></label>` +
    `<label class="field">作品名称 *<input id="c_title" maxlength="100" value="${html(f.suggested_title)}"></label>` +
    `<label class="field">简介与说明 *<textarea id="c_note" rows="2" maxlength="600" placeholder="说明来源、题材或课堂拉片看点"></textarea></label>` +
    `<div class="fields">` +
    `<label class="field">内容体裁 *<select id="c_kind">${opts(site.kinds, f.suggested_kind || '虚构叙事')}</select></label>` +
    `<label class="field">AI 参与等级 *<select id="c_ai">${opts(site.ai_levels, site.pools.student.default_ai)}</select></label>` +
    `<label class="field">关联课程<select id="c_course">${courseOpts('C00', '')}</select></label>` +
    `<label class="field">学期或上映年代<input id="c_term" maxlength="32" value="${html(site.term)}"></label>` +
    `</div>` +
    `<label class="field">开放与下载权限 *<select id="c_access">${opts(site.access_levels, site.pools.student.default_access)}</select></label>` +
    `<div class="actions">${btn('do-claim', '确认探测并认领入库', 'solid')}</div></div>`
  );
}

// ---------- 4. 我的上传 ----------
async function renderMine() {
  const [res, upRes] = await Promise.all([api('works?scope=mine'), api('uploads')]);
  items = res.items || [];
  pendingUploads = upRes.items || [];
  const pendingHtml = !pendingUploads.length
    ? ''
    : '<div class="panel" style="padding:16px 18px;margin-bottom:16px;border-left:4px solid var(--brand)">' +
      `<h3 style="margin-bottom:4px">已传至威联通 · 待补充分类入库（${pendingUploads.length} 个文件）</h3>` +
      '<p class="muted" style="margin-bottom:12px">以下文件已保存在您账号的威联通暂存区（尚未生成正式作品卡片，因此暂不出现在媒体库大厅）。已传 100% 的文件无需重选本地文件，点击下方按钮即可 1 秒入库。</p>' +
      pendingUploads.map(u => {
        const pct = u.size ? Math.floor((u.offset / u.size) * 100) : 0;
        return (
          `<div class="tableRow"><div><b>${html(u.filename)}</b><div class="mono">${fmtSize(u.size)} · 上传于 ${html(u.updated_at)}</div></div>` +
          `<div>${tag(u.complete ? '已传 100% · 免重传就绪' : `已传 ${pct}% · 待续传`, u.complete ? '' : 'warn')}<div class="muted">${html(u.type)}</div></div>` +
          `<div class="muted">${u.complete ? '点击右侧直接补填片名与分类入库' : '到上传页重选同名原文件可继续断点续传'}</div>` +
          `<div class="actions">${u.complete ? btn('open-finalize-upload', '补充分类并立即入库', 'mini solid', u.id) + btn('bind-upload-full', '去上传页完整编目', 'mini', u.id) : ''}${btn('discard-pending-upload', '放弃暂存', 'mini danger', u.id)}</div></div>`
        );
      }).join('') +
      '</div>';

  $('main').innerHTML =
    '<div class="heading"><div><h1>我的上传</h1><p>查看您已上传的作品与暂存待入库文件，支持随时在线修正分类标签、调整权限，或删除本人误传的测试作品。</p></div>' +
    '<div class="actions"><a href="/api/export/csv?scope=mine"><button type="button" class="mini">' + ic('down') + '导出本人清单 CSV</button></a></div></div>' +
    pendingHtml +
    (!items.length
      ? '<div class="empty panel">您还没有已正式入库的作品。' + (pendingUploads.length ? '请先点击上方「补充分类并立即入库」完成入库。' : '') + '</div>'
      : '<div class="panel"><div class="tableRow head"><div>作品 / 编号</div><div>归属与体裁</div><div>权限与状态</div><div>操作</div></div>' +
        items.map(x =>
          `<div class="tableRow"><div><b>${html(x.title)}</b><div class="mono">${html(x.id)} · ${html(x.term_or_year)}</div></div>` +
          `<div>${tag(x.pool_label)} ${tag(x.kind, 'gray')}<div class="muted">${html(x.ai_level)}</div></div>` +
          `<div>${tag(x.visibility_state === 'hidden' ? '已下架隐藏' : '院内可见', x.visibility_state === 'hidden' ? 'warn' : '')}<div class="muted">${html(x.access_level)}</div></div>` +
          `<div class="actions">${btn('open-work', '播放/详情', 'mini', x.id)}${btn('edit-work', '改标', 'mini', x.id)}${x.can_delete ? btn('ask-delete', '删除', 'mini danger', x.id) : ''}</div></div>`
        ).join('') + '</div>');
}

function openFinalizeUploadModal(uploadId) {
  const u = pendingUploads.find(x => x.id === uploadId);
  if (!u) return;
  const poolKeys = Object.keys(site.pools);
  modal('补充分类信息并立即入库（免重传）',
    `<div class="stack">` +
    `<div class="tip">已传文件：<b>${html(u.filename)}</b>（${fmtSize(u.size)} · 已 100% 落盘威联通），确认后直接抽帧归档并上架媒体库。</div>` +
    `<input type="hidden" id="f_uid" value="${html(u.id)}">` +
    `<label class="field">资源主库 *<select id="f_pool">${poolKeys.map(k => `<option value="${k}">${html(site.pools[k].label)}</option>`).join('')}</select></label>` +
    `<label class="field">作品名称 *<input id="f_title" maxlength="100" value="${html(u.suggested_title)}"></label>` +
    `<label class="field">一句话简介与说明 *<textarea id="f_note" rows="2" maxlength="600" placeholder="简述题材内容、拍摄亮点或课堂拉片看点"></textarea></label>` +
    `<div class="fields">` +
    `<label class="field">内容体裁 *<select id="f_kind">${opts(site.kinds, u.suggested_kind || '虚构叙事')}</select></label>` +
    `<label class="field">AI 参与等级 *<select id="f_ai">${opts(site.ai_levels, site.pools.student.default_ai)}</select></label>` +
    `<label class="field">关联课程<select id="f_course">${courseOpts('C00', '')}</select></label>` +
    `<label class="field">学期或上映年代<input id="f_term" maxlength="32" value="${html(site.term)}"></label>` +
    `</div>` +
    `<label class="field">开放与下载权限 *<select id="f_access">${opts(site.access_levels, site.pools.student.default_access)}</select></label>` +
    `<div class="actions">${btn('do-finalize-upload', '确认立即入库上架', 'solid')}</div></div>`
  );
}

// ---------- 4b. S1 高校文化资源供给分析与受控导出 ----------
let s1Purpose = '区域公共文化场馆展映';
let s1EvalDate = new Date().toISOString().slice(0, 10);

async function renderS1Analysis() {
  const res = await api(`s1/analysis?purpose=${encodeURIComponent(s1Purpose)}&eval_date=${encodeURIComponent(s1EvalDate)}`);
  const sum = res.summary || {};
  const sc = sum.status_counts || {};
  const batches = res.batches || [];
  const rows = res.items || [];
  $('main').innerHTML =
    '<div class="heading"><div><h1>高校文化资源供给分析与受控导出（S1）</h1>' +
    '<p>按目标用途与评估基准日判定四态供给结论（可供 / 限用 / 待核 / 不可供），支持目录批次导入回滚与脱敏交换目录导出（对接 S2 区域供给系统）。</p></div>' +
    '<div class="actions">' +
    btn('open-s1-import', '批量导入目录 CSV', 'mini solid') +
    `<a href="/api/s1/export-supply?fmt=json&eval_date=${encodeURIComponent(s1EvalDate)}"><button type="button" class="mini">${ic('down')}导出受控 JSON</button></a>` +
    `<a href="/api/s1/export-supply?fmt=csv&eval_date=${encodeURIComponent(s1EvalDate)}"><button type="button" class="mini">${ic('down')}导出受控 CSV</button></a>` +
    '</div></div>' +
    '<div class="search" style="margin-bottom:14px">' +
    `<select id="s1_purpose">${(res.purposes || []).map(p => `<option value="${html(p)}" ${p === s1Purpose ? 'selected' : ''}>用途：${html(p)}</option>`).join('')}</select>` +
    `<input id="s1_date" type="date" value="${html(s1EvalDate)}" aria-label="评估日期">` +
    btn('refresh-s1', '按日期重算供给判定', 'mini solid') +
    '</div>' +
    `<div class="statsBar"><span>原始条目 <b>${sum.raw_count || 0}</b></span><span>去重资源组 <b>${sum.dedup_group_count || 0}</b></span><span>可供 <b>${sc['可供'] || 0}</b></span><span>限用 <b>${sc['限用'] || 0}</b></span><span>待核 <b>${sc['待核'] || 0}</b></span><span>不可供 <b>${sc['不可供'] || 0}</b></span><span>供给就绪率 <b>${html(sum.supply_ready_rate || 'NA')}</b></span></div>` +
    (batches.length
      ? '<div class="panel" style="padding:14px 18px;margin-bottom:16px"><h3 style="margin-bottom:8px">结构化目录导入批次与撤回记录</h3>' +
        batches.slice(0, 8).map(b =>
          `<div class="tableRow"><div><b>${html(b.batch_id)}</b><div class="mono">${html(b.created)} · 操作人：${html(b.actor)}</div></div>` +
          `<div>导入 <b>${b.imported_count}</b> 条 · 去重跳过 ${b.skipped_dup} 条</div>` +
          `<div>${tag(b.status === 'active' ? '生效中' : '已撤销', b.status === 'active' ? '' : 'warn')}</div>` +
          `<div class="actions">${b.status === 'active' ? btn('rollback-s1-batch', '撤销本批次', 'mini danger', b.batch_id) : '<span class="muted">已回滚</span>'}</div></div>`
        ).join('') + '</div>'
      : '') +
    '<div class="panel"><div class="tableRow head"><div>作品 / 版本号</div><div>四维权利与有效期</div><div>判定结论与依据</div><div>操作</div></div>' +
    (!rows.length
      ? '<div class="empty">当前尚无资源条目。</div>'
      : rows.map(x => {
        const sup = x.supply || {};
        const r = sup.rights || {};
        const badgeCls = sup.status === '可供' ? '' : (sup.status === '不可供' ? 'warn' : 'gray');
        return `<div class="tableRow"><div><b>${html(x.title)}</b><div class="mono">${html(x.id)} · ${html(r.resource_code || '-')} ${html(r.version_code || 'V1.0')}</div></div>` +
          `<div class="muted">浏览:${r.can_browse ? '✓' : '✗'} 复制:${r.can_copy ? '✓' : '✗'} 展映:${r.can_exhibit ? '✓' : '✗'} 改编:${r.can_adapt ? '✓' : '✗'}<br>凭据：${html(r.evidence_state)} · 止：${html(r.valid_until || '未设')}</div>` +
          `<div>${tag(sup.status, badgeCls)}<div class="muted">${html((sup.reasons || []).join('；'))}</div></div>` +
          `<div class="actions">${btn('edit-s1-rights', '修订权利', 'mini', x.id)}</div></div>`;
      }).join('')) + '</div>';
}

// ---------- 5. 后台巡检与账号/课程管理 ----------
async function renderManage() {
  const isAdmin = site.user.role === 'admin';
  $('main').innerHTML =
    '<div class="heading"><div><h1>事后巡检与系统管理</h1><p>对全库作品进行标签修订、下架隐藏、结构化导出；管理员可实时调整威联通账号角色与课程词典（免重启）。</p></div>' +
    '<div class="actions">' +
    `<a href="/api/export/csv?scope=manage"><button type="button" class="mini">${ic('down')}导出全库 CSV 宽表</button></a>` +
    `<a href="/api/export/json?scope=manage"><button type="button" class="mini">${ic('down')}导出结构化 JSON</button></a>` +
    '</div></div>' +
    '<div class="adminTabs">' +
    btn('admin-tab', '全库内容巡检', adminTab === 'works' ? 'solid mini' : 'mini', 'works') +
    (isAdmin ? btn('admin-tab', '教师账号与角色', adminTab === 'users' ? 'solid mini' : 'mini', 'users') : '') +
    btn('admin-tab', isAdmin ? '课程词典、回收站与空间' : '课程词典与空间维护', adminTab === 'courses' ? 'solid mini' : 'mini', 'courses') +
    '</div><div id="adminBody"></div>';

  if (adminTab === 'works') {
    const res = await api('works?scope=manage');
    const govRes = await api('admin/governance').catch(() => ({ items: [] }));
    const govItems = govRes.items || [];
    items = res.items;
    const st = res.stats || {};
    const govHtml =
      '<div class="panel" style="padding:14px 18px;margin-bottom:16px"><div class="line">' +
      `<div><h3>片头片尾静默治理待复核建议（${govItems.length} 条）</h3><p class="muted">后台只自动补空白字段，凡与人工已填存在差异的均暂存此处待审核，绝不静默覆盖。</p></div>` +
      btn('trigger-gov-scan', '扫描全库片头片尾', 'mini') + '</div>' +
      (!govItems.length
        ? '<p class="muted" style="margin-top:6px">当前暂无冲突待复核建议。</p>'
        : govItems.map(g => {
          const diffs = Object.entries(g.proposed || {}).map(([k, v]) => `${k}: ${v.current} → ${v.suggested}`).join('；');
          return `<div class="tableRow"><div><b>${html(g.title)}</b><div class="mono">${html(g.work_id)}</div></div>` +
            `<div class="muted">${html(diffs)}</div>` +
            `<div class="muted">${html((g.evidence || []).join(' / '))}</div>` +
            `<div class="actions">${btn('accept-gov', '采纳建议', 'mini solid', g.work_id)}${btn('dismiss-gov', '忽略', 'mini', g.work_id)}</div></div>`;
        }).join('')) + '</div>';
    $('adminBody').innerHTML =
      govHtml +
      `<div class="statsBar"><span>全库合计 <b>${st.total || 0}</b></span><span>本院原创 <b>${st.original || 0}</b></span><span>经典参考 <b>${st.classic || 0}</b></span><span>AI作品 <b>${st.ai_works || 0}</b></span></div>` +
      '<div class="panel"><div class="tableRow head"><div>作品 / 上传人</div><div>分类与 AI</div><div>状态 / 权限</div><div>巡检操作</div></div>' +
      items.map(x =>
        `<div class="tableRow"><div><b>${html(x.title)}</b><div class="mono">${html(x.id)} · ${html(x.owner_name)}</div></div>` +
        `<div>${tag(x.pool_label)} ${tag(x.kind, 'gray')}<div class="muted">${html(x.ai_level)} · ${html(x.courseName)}</div></div>` +
        `<div>${tag(x.visibility_state === 'hidden' ? '已隐藏' : '正常上架', x.visibility_state === 'hidden' ? 'warn' : '')}<div class="muted">${html(x.access_level)}</div></div>` +
        `<div class="actions">${btn('open-work', '查验', 'mini', x.id)}${btn('edit-work', '修订标签', 'mini', x.id)}${btn('toggle-hide', x.visibility_state === 'hidden' ? '上架' : '下架', 'mini', x.id)}${x.can_delete ? btn('ask-delete', '删除', 'mini danger', x.id) : ''}</div></div>`
      ).join('') + '</div>';
  } else if (adminTab === 'users' && isAdmin) {
    const res = await api('admin/users');
    const users = res.items || [];
    $('adminBody').innerHTML =
      '<div class="panel" style="padding:18px;margin-bottom:16px"><h3>新增 / 修改账号与角色（即时生效，无需重启）</h3>' +
      '<div class="fields" style="margin-top:10px">' +
      '<label class="field">账号名（威联通账号或新账号）<input id="au_uid" maxlength="48" placeholder="支持中文姓名或字母数字"></label>' +
      '<label class="field">显示姓名<input id="au_name" maxlength="48"></label>' +
      '<label class="field">角色<select id="au_role"><option value="teacher">认证教师</option><option value="inspector">课程巡检人</option><option value="admin">系统管理员</option></select></label>' +
      '<label class="field">本地密码（选填，留空则沿用威联通核验）<input id="au_pw" type="password" maxlength="128" placeholder="至少6位"></label>' +
      '</div><div class="actions" style="margin-top:12px">' + btn('save-user', '保存账号', 'solid mini') + btn('open-csv-import', 'CSV 批量导入账号', 'mini') + '</div></div>' +
      '<div class="panel"><div class="tableRow head"><div>账号 / 姓名</div><div>角色与来源</div><div>状态 / 最近登录</div><div>操作</div></div>' +
      users.map(u =>
        `<div class="tableRow"><div><b>${html(u.uid)}</b><div class="muted">${html(u.display_name)}</div></div>` +
        `<div>${tag(site.role_labels[u.role] || u.role)} <span class="muted">${html(u.source)}</span></div>` +
        `<div>${tag(u.disabled ? '已停用' : '正常', u.disabled ? 'warn' : '')}<div class="muted">${html(u.last_login || '尚未登录')}</div></div>` +
        `<div class="actions">${u.uid !== site.user.uid ? btn('toggle-user', u.disabled ? '启用' : '停用', 'mini', u.uid) : '<span class="muted">当前账号</span>'}</div></div>`
      ).join('') + '</div>';
  } else {
    const allC = sortedCourseEntries('', '', '');
    const profCount = allC.filter(([k]) => k !== 'C00').length;
    const btvCount = allC.filter(([, v]) => (v.majors || []).includes('广播电视编导')).length;
    const iiaCount = allC.filter(([, v]) => (v.majors || []).includes('智能影像艺术')).length;
    const sharedCount = allC.filter(([, v]) => v.major_label === '双专业共享').length;
    let trashHtml = '';
    if (isAdmin) {
      const tr = await api('admin/trash');
      const trItems = tr.items || [];
      trashHtml =
        '<div class="panel" style="padding:18px;margin-bottom:16px"><div class="line" style="margin-bottom:10px">' +
        `<div><h3>媒体库回收站（防误删兜底 · 当前 ${trItems.length} 部 / ${fmtSize(tr.total_bytes || 0)}）</h3><p class="muted">教师删除本人作品或管理员常规删除后文件暂存此处，可一键恢复上架，或彻底清理释放磁盘空间。</p></div>` +
        (trItems.length ? btn('ask-empty-trash', '一键清空回收站', 'mini danger') : '') +
        '</div>' +
        (!trItems.length
          ? '<p class="muted">回收站当前为空。</p>'
          : '<div class="dictScroll">' + trItems.map(t =>
            `<div class="tableRow"><div><b>${html(t.title)}</b><div class="mono">${html(t.id)} · 原上传：${html(t.owner_name)}</div></div>` +
            `<div class="muted">删除人：${html(t.deleted_by)}<br>${html(t.deleted_at)}</div>` +
            `<div class="muted">${fmtSize(t.bytes)}</div>` +
            `<div class="actions">${btn('restore-trash', '一键恢复', 'mini solid', t.id)}${btn('purge-trash', '彻底删除', 'mini danger', t.id)}</div></div>`
          ).join('') + '</div>') +
        '</div>';
    }
    $('adminBody').innerHTML =
      `<div class="statsBar"><span>词典覆盖专业课 <b>${profCount}</b> 门（含 C00 共 ${allC.length} 项）</span><span>广播电视编导 <b>${btvCount}</b></span><span>智能影像艺术 <b>${iiaCount}</b></span><span>双专业共享 <b>${sharedCount}</b></span></div>` +
      trashHtml +
      '<div class="panel" style="padding:18px;margin-bottom:16px"><h3>在线新增学院课程（免重启即时生效）</h3>' +
      '<div class="fields" style="margin-top:10px">' +
      '<label class="field">课程代码 *<input id="nc_code" maxlength="12" placeholder="如 C120、AI01"></label>' +
      '<label class="field">课程名称 *<input id="nc_name" maxlength="48" placeholder="如：AIGC短片工作坊"></label>' +
      '<label class="field">适用专业<select id="nc_major"><option value="双专业共享">双专业共享</option><option value="广播电视编导">广播电视编导</option><option value="智能影像艺术">智能影像艺术</option></select></label>' +
      '<label class="field">培养方案模块<select id="nc_module">' + opts((site.course_modules || []).filter(m => m !== '跨课程与通用参考'), '在线新增与拓展课程') + '</select></label>' +
      '<label class="field">方向词（选填）<input id="nc_topic" maxlength="24" placeholder="如：AI短片"></label>' +
      '<label class="field">默认体裁建议（选填）<select id="nc_kind">' + opts(site.kinds, '', '不预设') + '</select></label>' +
      '</div><div class="actions" style="margin-top:12px">' + btn('add-course', '添加课程', 'solid mini') + '</div></div>' +
      '<div class="panel" style="padding:18px;margin-bottom:16px"><div class="line" style="margin-bottom:10px"><h3>双专业培养方案内置课程词典速查</h3>' +
      '<input id="dict_q" type="search" maxlength="40" style="max-width:300px" placeholder="搜课名、专业、模块或别名…"></div>' +
      '<div id="dictTable" class="dictScroll"></div></div>' +
      (isAdmin ? '<div class="panel" style="padding:18px"><h3>超时未完成上传残片清理</h3><p class="muted" style="margin:6px 0 12px">清理超过 7 天（168 小时）未提交的断传临时分块，绝不影响已入库作品。</p>' + btn('cleanup-uploads', '一键清理 7 天超时残片', 'mini') + '</div>' : '');
    renderCourseDict('');
  }
}

function renderCourseDict(qText) {
  const box = $('dictTable');
  if (!box) return;
  const rows = sortedCourseEntries(qText, '', '');
  box.innerHTML = !rows.length
    ? '<div class="empty">未匹配到对应课程</div>'
    : rows.map(([k, v]) =>
      `<div class="tableRow"><div><b>${html(k)} · ${html(v.name)}</b>${v.is_core ? ' ' + tag('核心课') : ''}<div class="muted">${html((v.aliases || []).length ? '别名：' + v.aliases.join(' / ') : (v.direction || ''))}</div></div>` +
      `<div>${tag(v.major_label || '通用', 'gray')}<div class="muted">${html(v.module || '')}</div></div>` +
      `<div class="muted">${html([v.nature, v.semester ? '第' + v.semester + '学期' : '', v.credits ? v.credits + '学分' : ''].filter(Boolean).join(' · '))}</div>` +
      `<div class="muted">${html(v.kind || '跨体裁')}</div></div>`
    ).join('');
}

async function openEditWorkModal(workId) {
  const x = await api('works/' + encodeURIComponent(workId));
  activeWork = x;
  modal('在线修订六维元数据',
    `<div class="stack">` +
    `<label class="field">资源主库<select id="e_pool">${Object.keys(site.pools).map(k => `<option value="${k}" ${k === x.pool ? 'selected' : ''}>${html(site.pools[k].label)}</option>`).join('')}</select></label>` +
    `<label class="field">作品名称<input id="e_title" maxlength="100" value="${html(x.title)}"></label>` +
    `<label class="field">简介与说明<textarea id="e_note" rows="2" maxlength="600">${html(x.note)}</textarea></label>` +
    `<div class="fields">` +
    `<label class="field">内容体裁<select id="e_kind">${opts(site.kinds, x.kind)}</select></label>` +
    `<label class="field">AI 参与等级<select id="e_ai">${opts(site.ai_levels, x.ai_level)}</select></label>` +
    `<label class="field">关联课程<select id="e_course">${courseOpts(x.course, '')}</select></label>` +
    `<label class="field">学期或年代<input id="e_term" maxlength="32" value="${html(x.term_or_year)}"></label>` +
    `</div>` +
    `<label class="field">题材标签（逗号分隔）<input id="e_tags" maxlength="300" value="${html((x.tags || []).join('，'))}"></label>` +
    `<label class="field">课堂拉片备注<textarea id="e_reuse" rows="2" maxlength="300">${html(x.reuse_note || '')}</textarea></label>` +
    `<label class="field">开放与下载权限<select id="e_access">${opts(site.access_levels, x.access_level)}</select></label>` +
    `<div class="actions">${btn('save-work-edit', '保存修订并同步脱机卡片', 'solid', x.id)}</div></div>`
  );
}

function openDeleteConfirmModal(workId) {
  const x = items.find(i => i.id === workId) || (activeWork && activeWork.id === workId ? activeWork : null);
  if (!x) return;
  const isAdmin = site?.user?.role === 'admin';
  modal('确认删除作品',
    '<div class="stack">' +
    `<div class="notice">即将删除：<b>${html(x.title)}</b>（<code>${html(x.id)}</code> · 上传人：${html(x.owner_name || x.owner)} · ${fmtSize(x.bytes)}）</div>` +
    '<p style="font-size:13.5px">确认后该作品将立即从媒体库大厅和「我的上传」中移除（同文件可随时重新上传）；原文件将暂移入威联通媒体库回收站以防误删。</p>' +
    (isAdmin
      ? '<label class="check"><input type="checkbox" id="del_perm"><span>彻底物理删除原片与附件并立即释放威联通磁盘空间（不进回收站，不可恢复）</span></label>'
      : '') +
    '<div class="actions">' +
    btn('close', '取消', 'mini') +
    btn('confirm-delete', '确认删除作品', 'danger solid', x.id) +
    '</div></div>'
  );
}

// ---------- 事件分发 ----------
async function handleAct(act, id) {
  if (act === 'close') { stopProxyPoll(); return $('modal').close(); }
  if (act === 'trigger-transcode') {
    await api('works/' + encodeURIComponent(id) + '/transcode', { force: false });
    $('alert').textContent = '已提交后台生成全浏览器兼容播放流（H.264/AAC），完成后将自动刷新播放器。';
    return openWorkDetail(id);
  }
  if (act === 'demo-login') { await api('login', { uid: id }); return boot(); }
  if (act === 'logout') { await api('logout', {}); page = 'catalog'; channel = 'all'; filters = {}; return boot(); }
  if (act === 'tab') return gotoPage(id);
  if (act === 'channel') { channel = id; return renderCatalog(true); }
  if (act === 'clear-filters') { filters = {}; channel = 'all'; return renderCatalog(false); }
  if (act === 'topic' || act === 'untag') { filters.tag = (act === 'untag' || filters.tag === id) ? '' : id; return renderCatalog(true); }
  if (act === 'open-work') return openWorkDetail(id);
  if (act === 'related-tag') { $('modal').close(); filters = { tag: id }; channel = 'all'; page = 'catalog'; return renderCatalog(false); }
  if (act === 'related-tp') { $('modal').close(); filters = { tp: id }; channel = 'all'; page = 'catalog'; return renderCatalog(false); }
  if (act === 'add-tool') {
    const cur = val('u_ai_tools').trim();
    const parts = cur ? cur.split(/[,，、]\s*/).filter(Boolean) : [];
    if (!parts.includes(id)) parts.push(id);
    $('u_ai_tools').value = parts.join('、');
    return;
  }
  if (act === 'fill-sample') {
    const r = await fetch('/static/sample.mp4');
    if (!r.ok) throw Error('未找到内置样片');
    mainFile = new File([await r.blob()], '南京_城市记忆_AI协同样片.mp4', { type: 'video/mp4' });
    $('u_main_label').textContent = `${mainFile.name} · ${fmtSize(mainFile.size)}`;
    $('u_pool').value = 'student';
    syncPoolDefaults();
    $('u_title').value = '渡口光影：城市记忆 AI 协同短片';
    $('u_note').value = '合成演示片：记录南京老城街巷变迁与口述史，结合可灵视频生成与实拍长镜头调度。';
    $('u_kind').value = '非虚构纪实';
    $('u_ai').value = 'AI核心协同（人机混创）';
    syncAiExtra();
    $('u_ai_tools').value = '可灵 Kling、DeepSeek';
    $('u_course').value = 'C15';
    $('u_creators').value = '导演/摄影/AIGC生成（课程演示组）';
    $('u_reuse').value = '00:01—00:03 展示画面节奏与 AI 场景衔接对比';
    manualKind = true;
    refreshSuggest();
    return;
  }
  if (act === 'do-upload') return doUploadWork();
  if (act === 'pause-upload') { paused = true; return; }
  if (act === 'reload-inbox') return renderInbox();
  if (act === 'ocr-bound-upload') {
    $('report').textContent = '正在识读片头片尾字幕并自动脱敏提取导演、编剧、指导教师…';
    const r = await api('uploads/' + encodeURIComponent(id) + '/extract-credits', {});
    const ex = r.extracted || {};
    if (ex.title && !val('u_title').trim()) $('u_title').value = ex.title;
    if (ex.director) $('u_director').value = ex.director;
    if (ex.screenwriter) $('u_screenwriter').value = ex.screenwriter;
    if (ex.instructor) $('u_instructor').value = ex.instructor;
    if (ex.creators) $('u_creators').value = ex.creators;
    if (ex.suggested_kind && $('u_kind')) $('u_kind').value = ex.suggested_kind;
    $('report').textContent = `识读完成（置信度 ${ex.confidence}，来源：${(ex.evidence || []).join('、') || '文件名'}，自动脱敏隐私 ${ex.redacted_pii_count || 0} 处）。`;
    refreshSuggest();
    return;
  }
  if (act === 'auto-ingest-inbox') {
    const r = await api('import/auto-ingest', { pool: 'student', limit: 20 });
    $('alert').textContent = `已完成盘内批量自动治理入库：成功 ${r.imported.length} 部，跳过 ${r.skipped.length} 部。`;
    return renderInbox();
  }
  if (act === 'trigger-gov-scan') {
    const r = await api('admin/governance/scan', {});
    $('alert').textContent = `已将 ${r.queued} 部视频加入后台低优先级片头片尾静默治理队列。`;
    return;
  }
  if (act === 'accept-gov' || act === 'dismiss-gov') {
    await api('admin/governance/' + encodeURIComponent(id) + '/resolve', { decision: act === 'accept-gov' ? 'accept' : 'dismiss' });
    $('alert').textContent = act === 'accept-gov' ? '已采纳片头片尾治理建议并同步脱机卡片。' : '已忽略该条建议。';
    return renderManage();
  }
  if (act === 'refresh-s1') {
    s1Purpose = val('s1_purpose') || s1Purpose;
    s1EvalDate = val('s1_date') || s1EvalDate;
    return renderS1Analysis();
  }
  if (act === 'open-s1-import') {
    modal('批量导入高校文化资源目录（CSV）',
      '<div class="stack"><p class="muted">必填列：<code>resource_code,title,version_code</code>；可选列：<code>kind,can_browse,can_copy,can_exhibit,can_adapt,allowed_scopes,valid_from,valid_until,evidence_state,has_subtitle,duration_minutes,tags</code></p>' +
      '<textarea id="s1_csv" rows="7" placeholder="resource_code,title,version_code,kind,can_browse,can_copy,can_exhibit,can_adapt,allowed_scopes,valid_from,valid_until,evidence_state,has_subtitle,duration_minutes,tags"></textarea>' +
      '<div class="actions">' + btn('do-s1-import', '校验并导入批次', 'solid') + '</div></div>'
    );
    return;
  }
  if (act === 'do-s1-import') {
    const r = await api('s1/batches/import', { csv: val('s1_csv') });
    $('modal').close();
    $('alert').textContent = `批次 ${r.batch_id} 导入完成：新增 ${r.imported} 条，去重跳过 ${r.skipped_dup} 条。`;
    return renderS1Analysis();
  }
  if (act === 'rollback-s1-batch') {
    const r = await api('s1/batches/' + encodeURIComponent(id) + '/rollback', {});
    $('alert').textContent = `已撤销批次 ${r.batch_id}（移除 ${r.removed} 条记录并登记撤回清单）。`;
    return renderS1Analysis();
  }
  if (act === 'edit-s1-rights') {
    const x = await api('works/' + encodeURIComponent(id));
    const r = x.rights || {};
    modal('修订四维权利与供给许可',
      `<div class="stack"><div class="tip">${html(x.title)}（${html(x.id)}）</div>` +
      `<div class="fields">` +
      `<label class="field">资源编号<input id="r_code" value="${html(r.resource_code || '')}"></label>` +
      `<label class="field">版本号<input id="r_ver" value="${html(r.version_code || 'V1.0')}"></label>` +
      `<label class="field">授权生效日<input id="r_vf" type="date" value="${html(r.valid_from || '')}"></label>` +
      `<label class="field">授权截止日<input id="r_vu" type="date" value="${html(r.valid_until || '')}"></label>` +
      `</div>` +
      `<label class="field">授权凭据状态<select id="r_ev">${opts(['已核实', '待核', '权利冲突', '仅内网参考'], r.evidence_state || '待核')}</select></label>` +
      `<label class="field">允许供给范围（顿号分隔）<input id="r_scopes" value="${html((r.allowed_scopes || []).join('、'))}" placeholder="校内教学、跨校交流、区域公共文化场馆"></label>` +
      `<div class="checkGrid">` +
      `<label class="checkPill"><input type="checkbox" id="r_browse" ${r.can_browse ? 'checked' : ''}>可浏览</label>` +
      `<label class="checkPill"><input type="checkbox" id="r_copy" ${r.can_copy ? 'checked' : ''}>可复制下载</label>` +
      `<label class="checkPill"><input type="checkbox" id="r_exhibit" ${r.can_exhibit ? 'checked' : ''}>可公开展映</label>` +
      `<label class="checkPill"><input type="checkbox" id="r_adapt" ${r.can_adapt ? 'checked' : ''}>可二次改编</label>` +
      `<label class="checkPill"><input type="checkbox" id="r_sub" ${r.has_subtitle ? 'checked' : ''}>已配中文字幕</label>` +
      `</div><div class="actions">${btn('save-s1-rights', '保存权利并重算', 'solid', x.id)}</div></div>`
    );
    return;
  }
  if (act === 'save-s1-rights') {
    await api('works/' + encodeURIComponent(id) + '/rights', {
      resource_code: val('r_code').trim(),
      version_code: val('r_ver').trim() || 'V1.0',
      valid_from: val('r_vf').trim(),
      valid_until: val('r_vu').trim(),
      evidence_state: val('r_ev'),
      allowed_scopes: val('r_scopes').trim(),
      can_browse: Boolean($('r_browse')?.checked),
      can_copy: Boolean($('r_copy')?.checked),
      can_exhibit: Boolean($('r_exhibit')?.checked),
      can_adapt: Boolean($('r_adapt')?.checked),
      has_subtitle: Boolean($('r_sub')?.checked),
    }, 'PATCH');
    $('modal').close();
    $('alert').textContent = '已更新权利许可并同步至脱机卡片。';
    return renderS1Analysis();
  }
  if (act === 'open-claim') return openClaimModal(id);
  if (act === 'open-finalize-upload') return openFinalizeUploadModal(id);
  if (act === 'do-finalize-upload') {
    const res = await api('works', {
      upload: val('f_uid'),
      pool: val('f_pool'),
      title: val('f_title').trim(),
      note: val('f_note').trim(),
      kind: val('f_kind'),
      ai_level: val('f_ai'),
      course: val('f_course') || 'C00',
      term_or_year: val('f_term').trim() || site.term,
      access_level: val('f_access'),
    });
    $('modal').close();
    await gotoPage('catalog');
    await openWorkDetail(res.id);
    return;
  }
  if (act === 'bind-upload-full') {
    const u = pendingUploads.find(x => x.id === id);
    if (!u) return;
    page = 'upload';
    $('nav').innerHTML = allowedPages()
      .map(k => btn('tab', pagesMap[k], '', k, k === page ? 'aria-current="page"' : ''))
      .join('');
    renderUpload(u);
    window.scrollTo(0, 0);
    return;
  }
  if (act === 'unbind-upload') {
    boundUpload = null;
    if ($('u_main_label')) $('u_main_label').textContent = '未选择主文件';
    loadUploadPendingBanner();
    refreshSuggest();
    return;
  }
  if (act === 'discard-pending-upload') {
    await api('uploads/' + encodeURIComponent(id), {}, 'DELETE');
    $('alert').textContent = '已清理该未入库暂存文件并释放威联通空间。';
    return renderMine();
  }
  if (act === 'do-claim') {
    const res = await api('import/claim', {
      rel_path: val('c_path'),
      pool: val('c_pool'),
      title: val('c_title').trim(),
      note: val('c_note').trim(),
      kind: val('c_kind'),
      ai_level: val('c_ai'),
      course: val('c_course') || 'C00',
      term_or_year: val('c_term').trim() || site.term,
      access_level: val('c_access'),
    });
    $('modal').close();
    await gotoPage('catalog');
    await openWorkDetail(res.id);
    return;
  }
  if (act === 'edit-work') return openEditWorkModal(id);
  if (act === 'ask-delete') return openDeleteConfirmModal(id);
  if (act === 'confirm-delete') {
    const permanent = Boolean($('del_perm')?.checked);
    await api('works/' + encodeURIComponent(id), { permanent }, 'DELETE');
    $('modal').close();
    activeWork = null;
    $('alert').textContent = permanent
      ? '已彻底物理删除该作品并释放威联通磁盘空间。'
      : '已删除该作品（已移入媒体库回收站防误删，同文件可重新上传）。';
    return gotoPage(page);
  }
  if (act === 'restore-trash') {
    await api('admin/trash/' + encodeURIComponent(id) + '/restore', {});
    $('alert').textContent = '已从回收站恢复该作品并重新上架媒体库。';
    return renderManage();
  }
  if (act === 'purge-trash') {
    await api('admin/trash/' + encodeURIComponent(id), {}, 'DELETE');
    $('alert').textContent = '已从回收站彻底清除该作品并释放磁盘空间。';
    return renderManage();
  }
  if (act === 'ask-empty-trash') {
    modal('确认清空媒体库回收站',
      '<div class="stack"><div class="notice">清空回收站将彻底删除其中所有已删作品的原片与附件，释放威联通磁盘空间且不可恢复。</div>' +
      '<div class="actions">' + btn('close', '取消', 'mini') + btn('confirm-empty-trash', '确认彻底清空', 'danger solid') + '</div></div>'
    );
    return;
  }
  if (act === 'confirm-empty-trash') {
    const r = await api('admin/trash/empty', {});
    $('modal').close();
    $('alert').textContent = `已清空回收站，共彻底清除 ${r.removed} 部作品，释放 ${fmtSize(r.freed_bytes)}。`;
    return renderManage();
  }
  if (act === 'save-work-edit') {
    const tags = [...new Set(val('e_tags').split(/[,，;；、\n]/).map(s => s.trim()).filter(Boolean))].slice(0, 16);
    await api('works/' + encodeURIComponent(id), {
      pool: val('e_pool'),
      title: val('e_title').trim(),
      note: val('e_note').trim(),
      kind: val('e_kind'),
      ai_level: val('e_ai'),
      course: val('e_course'),
      term_or_year: val('e_term').trim(),
      tags,
      reuse_note: val('e_reuse').trim(),
      access_level: val('e_access'),
    }, 'PATCH');
    $('modal').close();
    $('alert').textContent = '已保存分类修订，并同步更新威联通目录内脱机 metadata.json。';
    return gotoPage(page);
  }
  if (act === 'toggle-hide') {
    const target = items.find(x => x.id === id) || activeWork;
    const nextState = target?.visibility_state === 'hidden' ? 'published' : 'hidden';
    await api('works/' + encodeURIComponent(id), { visibility_state: nextState, reason: '后台巡检调整可见状态' }, 'PATCH');
    if ($('modal').open) $('modal').close();
    $('alert').textContent = nextState === 'hidden' ? '已下架隐藏（威联通原片与档案完整保留）。' : '已恢复院内上架。';
    return gotoPage(page);
  }
  if (act === 'admin-tab') { adminTab = id; return renderManage(); }
  if (act === 'save-user') {
    await api('admin/users', {
      uid: val('au_uid').trim(),
      display_name: val('au_name').trim(),
      role: val('au_role'),
      password: val('au_pw'),
    });
    $('alert').textContent = '账号与角色已即时生效。';
    return renderManage();
  }
  if (act === 'toggle-user') {
    const res = await api('admin/users');
    const u = (res.items || []).find(x => x.uid === id);
    if (!u) return;
    await api('admin/users', { uid: u.uid, display_name: u.display_name, role: u.role, disabled: !u.disabled });
    return renderManage();
  }
  if (act === 'open-csv-import') {
    modal('CSV 批量导入教师账号',
      '<div class="stack"><p class="muted">每行格式：<code>账号,姓名,角色(teacher/inspector/admin),初始密码(可选)</code></p>' +
      '<textarea id="csv_text" rows="6" placeholder="账号,姓名,角色,密码&#10;zhangsan,张老师,teacher,123456"></textarea>' +
      '<div class="actions">' + btn('do-csv-import', '立即导入', 'solid') + '</div></div>'
    );
    return;
  }
  if (act === 'do-csv-import') {
    const r = await api('admin/users/import', { csv: val('csv_text') });
    $('modal').close();
    $('alert').textContent = `已导入或更新 ${r.count} 个教师账号。`;
    return renderManage();
  }
  if (act === 'add-course') {
    const r = await api('admin/courses', {
      code: val('nc_code').trim(),
      name: val('nc_name').trim(),
      major_label: val('nc_major') || '双专业共享',
      module: val('nc_module') || '在线新增与拓展课程',
      topic: val('nc_topic').trim(),
      kind: val('nc_kind'),
    });
    site.courses = r.courses;
    $('alert').textContent = '新课程已加入词典，上传与检索页立即生效。';
    return renderManage();
  }
  if (act === 'cleanup-uploads') {
    const r = await api('admin/cleanup-uploads', {});
    $('alert').textContent = `已清理 ${r.removed} 个超时未完成上传残片。`;
    return;
  }
}

document.addEventListener('click', async e => {
  const b = e.target.closest('[data-act]');
  if (!b || b.disabled) return;
  b.disabled = true;
  try { await handleAct(b.dataset.act, b.dataset.id || ''); }
  catch (err) { tip(err); }
  finally { if (b.isConnected) b.disabled = false; }
});

document.addEventListener('input', e => {
  const t = e.target;
  if (t.id === 'q') {
    filters.q = t.value;
    clearTimeout(queryTimer);
    queryTimer = setTimeout(() => renderCatalog(true).catch(tip), 180);
  } else if (t.id === 'u_tags') {
    manualTags = true;
  } else if (t.id === 'u_course_q') {
    const cur = val('u_course') || 'C00';
    $('u_course').innerHTML = courseOpts(cur, '', t.value, '');
  } else if (t.id === 'dict_q') {
    renderCourseDict(t.value);
  } else if (t.id === 'u_title' || t.id === 'u_note') {
    refreshSuggest();
  }
});

document.addEventListener('change', e => {
  const t = e.target;
  if (t.dataset.filter) {
    filters[t.dataset.filter] = t.value;
    if (t.dataset.filter === 'curriculum' && $('f_course')) {
      if (filters.course && !courseMatchesCurriculum(site.courses[filters.course] || {}, filters.curriculum)) {
        filters.course = '';
      }
      $('f_course').innerHTML = courseOpts(filters.course || '', '全部专业课程', '', filters.curriculum || '');
    }
    renderCatalog(true).catch(tip);
    return;
  }
  if (t.id === 'u_pool') { syncPoolDefaults(); refreshSuggest(); }
  else if (t.id === 'u_ai') { syncAiExtra(); }
  else if (t.id === 'u_kind') { manualKind = true; }
  else if (t.id === 'u_course') { manualKind = false; refreshSuggest(); }
  else if (t.id === 'u_main') {
    mainFile = t.files[0] || null;
    if (mainFile) boundUpload = null;
    $('u_main_label').textContent = mainFile ? `${mainFile.name} · ${fmtSize(mainFile.size)}` : '未选择主文件';
    refreshSuggest();
  } else if (t.id === 'f_pool') {
    const cfg = site.pools[t.value];
    if (cfg) { $('f_access').value = cfg.default_access; $('f_ai').value = cfg.default_ai; }
  } else if (t.id === 'u_poster') {
    posterFile = t.files[0] || null;
    renderAttSummary();
  } else if (t.id === 'u_att') {
    attachFiles = Array.from(t.files || []).slice(0, 8);
    renderAttSummary();
  } else if (t.id === 'c_pool') {
    const cfg = site.pools[t.value];
    if (cfg) { $('c_access').value = cfg.default_access; $('c_ai').value = cfg.default_ai; }
  }
});

function renderAttSummary() {
  if (!$('u_att_list')) return;
  const lines = [];
  if (posterFile) lines.push(`自定义封面：${posterFile.name} (${fmtSize(posterFile.size)})`);
  attachFiles.forEach((f, i) => lines.push(`附件 ${i + 1}：${f.name} (${fmtSize(f.size)})`));
  $('u_att_list').innerHTML = lines.map(l => `<div>${html(l)}</div>`).join('');
}

document.addEventListener('submit', async e => {
  if (e.target.id !== 'loginForm') return;
  e.preventDefault();
  try {
    await api('login', { uid: val('uid'), password: val('pw') });
    $('alert').textContent = '';
    await boot();
  } catch (err) {
    $('pw').value = '';
    tip(err);
  }
});

let lastPingAt = 0;
async function keepAlivePing() {
  if (!site?.user) return;
  try {
    const r = await fetch('/api/ping', { credentials: 'same-origin' });
    if (r.ok) lastPingAt = Date.now();
  } catch (_) {}
}
setInterval(() => { keepAlivePing(); }, 10 * 60 * 1000);
document.addEventListener('visibilitychange', () => {
  if (!document.hidden && site?.user && Date.now() - lastPingAt > 5 * 60 * 1000) {
    keepAlivePing();
  }
});

boot().catch(tip);
