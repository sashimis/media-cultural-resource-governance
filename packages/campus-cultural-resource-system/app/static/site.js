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
let keepUploadCtx = false;
let lastUploadCtx = null;
let uploadReuseCourses = [];
let heroWorkId = '';
let showAdvFilters = false;
const heroCueCache = new Map();

const CREW_ROLE_PRESETS = ['导演', '编剧', '摄影', '剪辑', 'AIGC/视效', '制片/声音', '美术/置景', '灯光', '策划/撰稿', '出镜/采访', '调色', '录音/配乐'];
const DEFAULT_STUDENT_CREW = ['导演', '编剧', '摄影', '剪辑', 'AIGC/视效', '制片/声音'];
const DEFAULT_TEACHER_CREW = ['主创/导演', '联合主创', '摄影/制作', 'AIGC/后期'];

function crewDatalistHtml() {
  return '<datalist id="crewRoleList">' + CREW_ROLE_PRESETS.map(r => `<option value="${html(r)}">`).join('') + '</datalist>';
}

function renderCrewRowHtml(role = '', name = '', removable = true) {
  return '<div class="crewItem">' +
    `<input type="text" class="crewRole" list="crewRoleList" maxlength="24" value="${html(role)}" placeholder="岗位" aria-label="主创岗位">` +
    `<input type="text" class="crewName" maxlength="80" value="${html(name)}" placeholder="姓名（同岗多人用顿号，不写学号）" aria-label="主创姓名">` +
    (removable ? '<button type="button" class="crewDel" data-act="del-crew-row" title="删除此栏">×</button>' : '') +
    '</div>';
}

function renderCrewGrid(gridId, rows) {
  const box = $(gridId);
  if (!box) return;
  box.innerHTML = rows.map(r => renderCrewRowHtml(r.role || '', r.name || '')).join('');
}

function collectCrewMembers(gridId) {
  const box = $(gridId);
  if (!box) return [];
  const out = [];
  const seen = new Set();
  box.querySelectorAll('.crewItem').forEach(el => {
    const role = (el.querySelector('.crewRole')?.value || '').trim().slice(0, 24) || '主创';
    const name = (el.querySelector('.crewName')?.value || '').trim().slice(0, 80);
    if (!name) return;
    const key = role + '::' + name;
    if (!seen.has(key) && out.length < 16) {
      seen.add(key);
      out.push({ role, name });
    }
  });
  return out;
}

function applyCrewEntriesToGrid(gridId, entries) {
  const box = $(gridId);
  if (!box || !entries?.length) return;
  const items = [...box.querySelectorAll('.crewItem')];
  for (const ent of entries) {
    const r = String(ent.role || '主创').trim();
    const n = String(ent.name || '').trim();
    if (!n) continue;
    let target = items.find(el => {
      const er = (el.querySelector('.crewRole')?.value || '').trim();
      const en = (el.querySelector('.crewName')?.value || '').trim();
      return !en && (er === r || er.includes(r) || r.includes(er));
    });
    if (!target) {
      target = items.find(el => !(el.querySelector('.crewName')?.value || '').trim());
      if (target) target.querySelector('.crewRole').value = r;
    }
    if (target) {
      target.querySelector('.crewName').value = n;
    } else if (box.querySelectorAll('.crewItem').length < 16) {
      box.insertAdjacentHTML('beforeend', renderCrewRowHtml(r, n));
      items.push(box.lastElementChild);
    }
  }
}

function parsePastedCrewText(rawText) {
  const out = [];
  const chunks = String(rawText || '').split(/[\n;；｜|]+/).map(s => s.trim()).filter(Boolean);
  for (const ch of chunks) {
    const m = ch.match(/^([^：:\/]{1,16})\s*[：:]\s*(.+)$/);
    if (m) {
      out.push({ role: m[1].trim(), name: m[2].trim() });
    } else {
      const names = ch.split(/[、，,]+/).map(s => s.trim()).filter(Boolean);
      names.forEach(n => out.push({ role: '主创', name: n }));
    }
  }
  return out.slice(0, 16);
}

function isFullWidth() {
  try { return localStorage.getItem('medialib_wide_mode') === 'full'; } catch (_) { return false; }
}

function applyWidthMode() {
  const full = isFullWidth();
  document.body.classList.toggle('wideFull', full);
  const b = document.querySelector('button[data-act="toggle-width"]');
  if (b) b.textContent = full ? '适中屏宽' : '满屏展开';
}

function cleanTitleFromFilename(name) {
  let stem = String(name || '').trim().split(/[\\/]/).pop() || '';
  if (stem.includes('.')) stem = stem.slice(0, stem.lastIndexOf('.'));
  const m = stem.match(/《([^《》]{1,60})》/);
  if (m) return m[1].trim();
  return stem
    .replace(/【\d{6,8}】/g, ' ')
    .replace(/(?:^|[^A-Za-z0-9])[A-Za-z]?\d{8,14}(?![A-Za-z0-9])/g, ' ')
    .replace(/(?:^|[^A-Za-z0-9])(COURSE|C\d{2,3})\d*(?![A-Za-z0-9])/gi, ' ')
    .replace(/[_\-\s]+/g, ' ')
    .replace(/^[\s\-_·.]+|[\s\-_·.]+$/g, '')
    .slice(0, 60);
}

function getRecentCourses() {
  try {
    const arr = JSON.parse(localStorage.getItem('medialib_recent_courses') || '[]');
    return Array.isArray(arr) ? arr.filter(c => c && c !== 'C00' && site?.courses?.[c]).slice(0, 4) : [];
  } catch (_) { return []; }
}

function rememberRecentCourse(code) {
  if (!code || code === 'C00') return;
  try {
    const next = [code, ...getRecentCourses().filter(c => c !== code)].slice(0, 4);
    localStorage.setItem('medialib_recent_courses', JSON.stringify(next));
  } catch (_) {}
}

function subseqScore(q, target) {
  if (!q || !target) return 0;
  if (q === target) return 100;
  if (target.startsWith(q)) return 92;
  const idx = target.indexOf(q);
  if (idx >= 0) return Math.max(78, 86 - Math.min(idx, 8));
  let qi = 0, gaps = 0, last = -1;
  for (let i = 0; i < target.length; i++) {
    if (qi < q.length && target[i] === q[qi]) {
      if (last >= 0) gaps += (i - last - 1);
      last = i;
      qi++;
      if (qi === q.length) return Math.max(58, 74 - Math.min(gaps * 2, 16));
    }
  }
  return 0;
}

function fuzzyScoreCourse(query, code, info) {
  const q = String(query || '').trim().toLowerCase();
  if (!q) return 1;
  const codeN = String(code || '').toLowerCase();
  const nameN = String(info?.name || '').toLowerCase();
  const aliases = (info?.aliases || []).map(a => String(a || '').toLowerCase()).filter(Boolean);
  const hay = [code, info?.name, info?.major_label, ...(info?.majors || []), info?.module, info?.direction, info?.topic, ...(info?.aliases || [])]
    .filter(Boolean).join(' ').toLowerCase();
  const best = Math.max(
    subseqScore(q, codeN),
    subseqScore(q, nameN),
    ...aliases.map(a => subseqScore(q, a)),
    0
  );
  if (best >= 58) return best;
  const tokens = q.split(/\s+/).filter(Boolean);
  if (tokens.every(w => hay.includes(w))) return 56;
  if (tokens.every(w => subseqScore(w, nameN) >= 58 || aliases.some(a => subseqScore(w, a) >= 58) || hay.includes(w))) return 50;
  const compact = q.replace(/\s+/g, '');
  if (compact.length >= 2) {
    const chars = [...new Set(compact)];
    if (chars.every(ch => hay.includes(ch))) return 44;
  }
  return 0;
}

function highlightFuzzy(text, query) {
  const s = String(text || '');
  const q = String(query || '').trim().toLowerCase().replace(/\s+/g, '');
  if (!q) return html(s);
  const chars = new Set([...q]);
  return [...s].map(ch => chars.has(ch.toLowerCase()) ? `<mark>${html(ch)}</mark>` : html(ch)).join('');
}

function renderFuzzyCourseHits(query, targetBoxId, selectId, curriculumFilter = '') {
  const box = $(targetBoxId);
  if (!box) return;
  const q = String(query || '').trim();
  if (!q) { box.hidden = true; box.innerHTML = ''; return; }
  const hits = sortedCourseEntries(q, curriculumFilter, '').slice(0, 8);
  const cur = val(selectId);
  if (!hits.length) {
    box.hidden = false;
    box.innerHTML = '<div class="fuzzyItem" style="color:var(--muted);cursor:default">未找到匹配课程，可尝试更短关键词或改选 C00 通用项</div>';
    return;
  }
  box.hidden = false;
  box.innerHTML = hits.map(([k, info]) =>
    `<button type="button" class="fuzzyItem${k === cur ? ' sel' : ''}" data-act="pick-course" data-id="${html(selectId + ':' + k)}">` +
    `<span><b>${highlightFuzzy(k, q)}</b> · ${highlightFuzzy(info.name, q)}</span>` +
    `<small>${html(courseTagShort(info) || info.module || '')}</small></button>`
  ).join('');
}

const pagesMap = {
  catalog: '媒体库大厅',
  upload: '上传作品',
  inbox: '盘内导入认领',
  mine: '我的上传',
  s1: '供给权利分析',
  manage: '巡检与后台',
  help: '帮助说明',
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
  const scored = [];
  for (const [k, info] of entries) {
    if (!courseMatchesCurriculum(info, curriculumFilter) && k !== keepCode) continue;
    const sc = q ? fuzzyScoreCourse(q, k, info) : 1;
    if (sc > 0 || k === keepCode) scored.push([sc, k, info]);
  }
  const modOrder = site.course_modules || [];
  scored.sort(([sa, ka, a], [sb, kb, b]) => {
    if (q && sa !== sb) return sb - sa;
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
  return scored.map(([, k, info]) => [k, info]);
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
  base.push('help');
  return base;
}

function copyTextSafe(text, btnEl = null) {
  const done = () => {
    if (btnEl) {
      const orig = btnEl.dataset.origLabel || btnEl.textContent;
      btnEl.dataset.origLabel = orig;
      btnEl.textContent = '已复制 ✓';
      setTimeout(() => { if (btnEl.isConnected) btnEl.textContent = orig; }, 1600);
    }
  };
  const fallback = () => {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.setAttribute('readonly', '');
    ta.style.cssText = 'position:fixed;left:-9999px;top:-9999px;opacity:0';
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand('copy'); } catch (_) {}
    document.body.removeChild(ta);
    done();
  };
  if (navigator.clipboard && window.isSecureContext) {
    navigator.clipboard.writeText(text).then(done).catch(fallback);
  } else {
    fallback();
  }
}

function buildNamingHelpHtml(inModal = false) {
  const tplRow = (label, formula) =>
    `<div class="tplBox"><div><small style="color:var(--green);font-weight:700">${html(label)}：</small><span class="tplCode">${html(formula)}</span></div>` +
    `<button type="button" class="mini" data-act="copy-tpl" data-id="${html(formula)}">复制公式</button></div>`;
  const cmpRows = rows =>
    '<table class="cmpTbl"><thead><tr><th style="width:74px">状态</th><th>文件名示例</th><th>规范要点与常见问题</th></tr></thead><tbody>' +
    rows.map(([ok, ex, note]) =>
      `<tr class="${ok ? 'ok' : 'bad'}"><td><span class="${ok ? 'badgeOk' : 'badgeBad'}">${ok ? '✅ 规范' : '❌ 避免'}</span></td><td><code>${html(ex)}</code></td><td>${html(note)}</td></tr>`
    ).join('') + '</tbody></table>';

  return (
    '<div class="helpHero">' +
    '<div><h2>智能影像与创意媒体学院 · 文件命名规范与使用帮助</h2>' +
    '<p>统一命名让影像作品与课程附件在跨课备课检索、拉片复用与批量归档时一目了然，同时杜绝学生学号等个人隐私外泄。</p></div>' +
    '<div class="helpDlBar">' +
    '<a href="/static/naming_spec_v1.pdf" download="【学院规范】教学文档与影像作品文件命名规范说明_V1.0.pdf"><button type="button" class="helpDlBtn">📥 下载《文件命名规范说明》(PDF)</button></a>' +
    '<a href="/static/naming_spec_v1.docx" download="【学院规范】教学文档与影像作品文件命名规范说明_V1.0.docx"><button type="button" class="helpDlBtn ghost">📝 下载 Word 可编辑版</button></a>' +
    '</div></div>' +

    '<section class="helpSection"><h3>一、影像作品与配套附件标准命名规范</h3>' +
    '<div class="helpCard"><div class="helpCardTitle">1. 影像作品主文件（视频 / 音频 / 摄影图集）</div>' +
    tplRow('标准公式', '【学年学期】课程代码及简称（或来源）-《作品片名》_导演姓名.扩展名') +
    '<p class="muted" style="margin-bottom:6px">学年学期用全角方括号（如 <code>【2026-2027秋】</code>，经典参考片写上映年份 <code>【1994】</code>）；课程作业写“代码+简称”，展映类写活动简称；团队作业多位主创填在上传页多栏分工中，文件名末尾只写导演或第一主创姓名。</p>' +
    cmpRows([
      [true, '【2018-2019春】C64毕业设计-《海风长街》_林晓.mp4', '学期、课程代码、片名与导演齐全'],
      [true, '【2018-2019秋】十二月影像季-《前方》_王笑然.mp4', '活动展映类清晰标注来源与主创'],
      [true, '【2025-2026秋】C15纪录片创作-《坐标》_张三.mp4', '课程归属清晰，不含行政班级与学号'],
      [false, '林晓.mp4', '仅写学生姓名，缺失学期、课程与片名'],
      [false, 'a08e29837e88d6cc4210f4fc27685c40.mov', '微信或剪辑软件自动导出的哈希乱码'],
      [false, '25广编X班_20250709XXXX_张三_最终版(1).mp4', '暴露学生班级与学号，夹带含混版本尾缀'],
    ]) + '</div>' +
    '<div class="helpCard"><div class="helpCardTitle">2. 配套附件（导演阐述、剧本、分镜、AIGC 提示词单、外挂字幕）</div>' +
    tplRow('标准公式', '《作品片名》_附件类型（_主创或语种）.扩展名') +
    cmpRows([
      [true, '《海风长街》_导演阐述_林晓.pdf', '与主片同名关联，文种用途清晰'],
      [true, '《渡口光影》_AIGC提示词与工作流.md', '便于 AI 创作课程复盘与教学演示'],
      [true, '《海风长街》_中文字幕.srt', '标明字幕语种，播放器自动挂载字幕轨'],
      [false, '阐述定稿(2).docx / 新建文本文档.txt / 1.srt', '脱离主片后无法分辨对应哪部作品'],
    ]) + '</div></section>' +

    '<section class="helpSection"><h3>二、配套教案、制度模板与评建图档通用命名规范</h3>' +
    '<div class="helpCard"><div class="helpCardTitle">3. 课程教学大纲、授课教案、进度表与教学课件</div>' +
    tplRow('标准公式', '【学年或学期】课程代码-课程名称_文档类型（_教师或版本）.扩展名') +
    cmpRows([
      [true, '【2026-2027】C65-影像美学_课程教学大纲.docx', '学年、课程代码（119 门课词典）与文种对应'],
      [true, '【2026-2027秋】C01-新闻采访与写作_授课教案_V1.0.docx', '修订版本采用 _V1.0 / _V2.0 规范区分'],
      [false, '影像美学大纲-改3-最终核对版(1).docx / 第一章课件 - 副本.pptx', '含混修订词与系统自动重复尾缀'],
    ]) + '</div>' +
    '<div class="helpCard"><div class="helpCardTitle">4. 学校与学院制度模板、毕设及期末考核法定附件</div>' +
    tplRow('标准公式', '【届别或年份】附件XX_标准表单或制度名称.扩展名') +
    cmpRows([
      [true, '【2027届】附件02_毕业论文（设计）任务书.docx', '保留官方附件号，1–9 号补零对齐自然排序'],
      [true, '【2026-2027秋】试卷分析表模板.doc', '无附件号的标准考核表册标明适用学期'],
      [false, '某传媒艺术高校本科附件2：毕业论文任务书 - 副本(1).docx', '前缀冗长、未补零且残留拷贝尾缀'],
    ]) + '</div>' +
    '<div class="helpCard"><div class="helpCardTitle">5. 教学评建支撑档案与活动现场图档</div>' +
    tplRow('文书表册公式', '【评建指标号】年份或学年_核心事项与文种.扩展名') +
    tplRow('现场图档公式', '【指标号或年份】YYYYMMDD_活动或会议主题_现场图档_序号.扩展名') +
    cmpRows([
      [true, '【1.2-7】2026年_期中师生座谈会记录.docx', '保留评建指标号，仅用单组方括号前缀'],
      [true, '【6.1-7】20260914_学风建设主题班会_现场图档_01.jpg', '替代微信导出原图乱码，按日期序号排列'],
      [false, '03 扎实推进学风建设——座谈会纪要（最新修改版）.docx / 微信图片_20260914153208.jpg', '孤立流水号、宣传长句或无主题原图名'],
    ]) + '</div></section>' +

    '<section class="helpSection"><h3>三、文件夹（目录）标准命名规范</h3>' +
    '<div class="helpCard"><div class="helpCardTitle">6. 影像归档目录、课程教案目录与评建指标目录</div>' +
    tplRow('影像归档目录', 'archive / 主库名 / 学年学期 / 【作品ID】课程或来源-《片名》_导演') +
    tplRow('课程与教研目录', '课程代码-课程名称（_方案类型_任课教师）') +
    tplRow('评建指标目录', '【指标号】指标或核心业务简称') +
    cmpRows([
      [true, 'archive/学生作品/2018-2019春/【YK-20261229-49C990】C64毕业设计-《海风长街》_林晓', '学期、编号、课程、片名与导演全齐'],
      [true, '【6.1-7】学风建设班会与学生座谈记录 / C22-剧情片创作_项目制教学方案_陈明', '指标号或课程代码前置，结构清爽'],
      [false, '新建文件夹 / 影导1期末考试打印版⚠️ / 2018—2019_春季', '禁用空白新建文件夹、异常表情符号、全角破折号或打印备注'],
    ]) + '</div></section>' +

    '<section class="helpSection"><h3>四、三条硬性红线（全院统一执行）</h3>' +
    '<div class="redlineGrid">' +
    '<div class="redlineCard"><b>1. 学生隐私脱敏红线</b>文件名严禁写入学生学号（10–14 位数字或字母学号）、身份证号、手机号码及具体行政班级编号，主创署名仅保留中文姓名。</div>' +
    '<div class="redlineCard"><b>2. 法定编号与学年保真红线</b>官方附件号（附件01–附件20）、评建指标号（如 1.2-7、7_3）、课程代码（C01–C119）与真实学年届别属于法定检索锚点，严禁删改或跨年套用。</div>' +
    '<div class="redlineCard"><b>3. 版本尾缀与字符规范红线</b>禁用 (1)、副本、拷贝、未命名、最终版、核对修改版；区分修订稿统一用 _V1.0 或 _YYYYMMDD；不使用 / \\ : * ? " &lt; &gt; |，连接符统一用半角 - 与 _。</div>' +
    '</div></section>' +

    '<section class="helpSection"><h3>五、上传容错、格式兼容与课堂拉片速查</h3>' +
    '<div class="helpTipsGrid">' +
    '<div class="helpTipCard"><b>忘了提前改名也能直接上传</b>选定视频后系统会自动清洗文件名中的学号与日期噪声并预填片名；带片头信息或片尾字幕的视频可点击一键识读导演、编剧与指导教师。入库归档及下载时自动输出规范文件名。</div>' +
    '<div class="helpTipCard"><b>40 类格式直传与断点续传</b>单件主文件上限 24 GiB，支持 MP4 / MOV / AVI / MKV / WMV / FLV 等 40 类格式，老旧编码后台自动生成网页兼容高清流并原样保留母本；断网或刷新后 7 天内免重传续传。</div>' +
    '<div class="helpTipCard"><b>产用分离与课堂拉片书签</b>01 区记录作业产出课程，02 区可附加多门跨课拉片适用课程；播放作品时可随时标记「入点/出点」保存为拉片时间点书签，上课时点击胶囊即刻精准跳转。</div>' +
    '<div class="helpTipCard"><b>误传删改与批量入库</b>在「我的上传」可随时修改本人作品标签、团队分工或删除误传作品（进回收站防误删）；几十 GB 历史合集可拷入盘内待认领目录后在「盘内导入认领」一键入库。</div>' +
    '</div>' + (inModal ? '' : '<div style="margin-top:12px" class="actions">' + btn('tab', '立即去上传作品', 'solid', 'upload') + btn('tab', '返回媒体库大厅', 'mini', 'catalog') + '</div>') + '</section>'
  );
}

function renderHelp() {
  $('main').innerHTML =
    '<div class="heading"><div><h1>帮助说明与文件命名规范</h1><p>智能影像与创意媒体学院影像作品与教学文件统一命名标准（V1.0）及媒体库日常操作速查。</p></div></div>' +
    buildNamingHelpHtml(false);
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
    '<div class="over">' + html(site.term) + ' · 本地 NAS 内网版</div>' +
    '<h1>影像作品媒体库</h1>' +
    '<p class="cardDesc">' +
    (site.demo
      ? '本机预览模式：点击下方身份体验六维分类、视频流式拉片播放与盘内导入认领。'
      : (site.qnap_auth
        ? '请直接使用学院此前发放的本地 NAS （SMB）账号密码登录，支持中文账号。'
        : '请使用学院分配的教师账号密码登录访问媒体库。')) +
    '</p>' +
    (site.demo
      ? demoBtns
      : '<form id="loginForm" method="post" class="stack">' +
        '<label class="field">教师账号（原本地 NAS 账号）<input id="uid" name="uid" autocomplete="username" required maxlength="48" placeholder="支持中文姓名或字母账号"></label>' +
        '<label class="field">登录密码<input id="pw" type="password" autocomplete="current-password" required maxlength="128"></label>' +
        '<button type="submit" class="solid">登录进入媒体库</button></form>') +
    '<div style="margin-top:14px;padding-top:12px;border-top:1px solid var(--line);display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">' +
    '<span class="muted">上传前可先查看学院统一命名标准</span>' +
    btn('open-help-modal', '📖 文件命名规范与帮助', 'mini') + '</div>' +
    '</div></div>';
}

async function boot() {
  site = await api('boot');
  $('mode').innerHTML =
    '<span><strong>' + (site.demo ? '本机预览站' : '本地 NAS 内网媒体库') + '</strong>　' +
    (site.demo ? '当前为合成演示数据，用于验收 V2.0 功能与六维元数据标准。' : '支持动态内网地址直连 · 账号直登 · 本院原创与经典影视分账管理') +
    '</span><span class="status">' + html(site.term) + ' / 单件上限 ' + Math.round(site.limit / 1048576) + ' MiB</span>';

  applyWidthMode();
  if (!site.user) {
    renderLogin();
    return;
  }
  $('identity').innerHTML =
    tag(site.user.display_name || site.user.uid) +
    btn('toggle-width', isFullWidth() ? '适中屏宽' : '满屏展开', 'mini widthToggle', '', 'title="切换页面宽度：自适应宽屏 / 100% 满屏铺开"') +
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
  else if (page === 'help') renderHelp();
  window.scrollTo(0, 0);
}

// ---------- 1. 媒体库大厅（Scheme C 左文右幕典藏布局） ----------
function renderHeroStage(list) {
  const box = $('heroStageBox');
  if (!box) return;
  if (!list || !list.length) {
    box.innerHTML =
      '<div class="stageInner vfInner"><div class="stageTop"><span class="recPill"><i class="recDot"></i>典藏展映舞台</span><span class="recPill">等待匹配作品</span></div>' +
      '<div class="stageCenter"><div class="stageTitle"><small>SIMA CURATED ARCHIVE</small><h3>当前筛选下暂无展映片目</h3><p>您可以重置筛选条件查看全部馆藏，或点击左侧按钮上传新作品与课堂授课示例。</p></div></div>' +
      '<div class="stageWaveform"><span class="cueJump">支持 40 类视听格式上传 · 核显自动转码与语音台词索引</span></div></div>';
    return;
  }
  let feat = list.find(x => x.id === heroWorkId);
  if (!feat) feat = list.find(x => (x.transcript_hits || []).length > 0) || list.find(x => x.subtitle_count > 0) || list[0];
  heroWorkId = feat.id;
  const m = feat.media || {};
  const dur = m.seconds ? fmtDuration(m.seconds) : (m.orientation || '1080P');
  const posterUrl = '/api/media/' + encodeURIComponent(feat.id) + '/poster?v=' + encodeURIComponent(feat.updated || '');
  const switchBtns = list.slice(0, 4).map((w, idx) =>
    `<button type="button" class="stageDot${w.id === feat.id ? ' active' : ''}" data-act="pick-hero" data-id="${html(w.id)}" title="切换展映：${html(w.title)}">0${idx + 1}</button>`
  ).join('');
  const firstHit = (feat.transcript_hits || [])[0] || heroCueCache.get(feat.id) || null;
  const cueHtml = firstHit
    ? `<button type="button" class="stageCueBtn" data-act="open-work-at" data-id="${html(feat.id + ':' + firstHit.start_ms)}">` +
      `<span class="cueTime">🎙️ ${fmtDuration(firstHit.start_ms / 1000) || '00:00'}</span>` +
      `<span class="cueTxt">“${html(String(firstHit.text || '').slice(0, 34))}”</span>` +
      `<span class="cueAct">点击跳秒拉片 ↗</span></button>`
    : `<button type="button" class="stageCueBtn" data-act="open-work" data-id="${html(feat.id)}">` +
      `<span class="cueTime">▶ 审片</span>` +
      `<span class="cueTxt">${html(feat.subtitle_count > 0 ? '已挂载 WebVTT 语音字幕轨 · 支持搜台词跳秒拉片' : (feat.note || '点击立即进入高清审片播放与片段打点').slice(0, 36))}</span>` +
      `<span class="cueAct">进入播放 ↗</span></button>`;

  box.innerHTML =
    `<div class="stageBg" style="background-image:url('${posterUrl}')"></div>` +
    '<div class="stageScrim"></div>' +
    '<div class="stageInner vfInner">' +
    `<div class="stageTop"><span class="recPill"><i class="recDot"></i>精选展映 · ${html(feat.pool_label)} · ${html(feat.kind)}</span>` +
    `<span class="recPill mono">${html(feat.id)} · ${html(dur)}</span></div>` +
    '<div class="stageCenter">' +
    `<div class="stageTitle"><small>${html([feat.courseName, feat.term_or_year, feat.creators].filter(Boolean).join(' · ') || '智能影像与创意媒体学院馆藏作品')}</small>` +
    `<h3 data-act="open-work" data-id="${html(feat.id)}">《${html(feat.title)}》</h3>` +
    `<p>${html((feat.note || '').slice(0, 76))}</p></div>` +
    `<button type="button" class="playOrb" data-act="open-work" data-id="${html(feat.id)}" aria-label="播放《${html(feat.title)}》"></button>` +
    '</div>' +
    `<div class="stageBottom"><div class="stageWaveform" id="heroCueStrip">${cueHtml}</div>` +
    (list.length > 1 ? `<div class="stageDots" aria-label="切换展映作品">${switchBtns}</div>` : '') +
    '</div></div>';

  if (!firstHit && feat.subtitle_count > 0 && !heroCueCache.has(feat.id)) {
    const wid = feat.id;
    api('works/' + encodeURIComponent(wid)).then(full => {
      const cues = (full?.transcript || []).filter(c => String(c.text || '').trim().length >= 4);
      const pick = cues.find(c => (c.start_ms || 0) >= 8000) || cues[0] || null;
      heroCueCache.set(wid, pick);
      if (pick && page === 'catalog' && heroWorkId === wid && $('heroCueStrip')) {
        $('heroCueStrip').innerHTML =
          `<button type="button" class="stageCueBtn" data-act="open-work-at" data-id="${html(wid + ':' + pick.start_ms)}">` +
          `<span class="cueTime">🎙️ ${fmtDuration(pick.start_ms / 1000) || '00:00'}</span>` +
          `<span class="cueTxt">“${html(String(pick.text || '').slice(0, 34))}”</span>` +
          `<span class="cueAct">点击跳秒拉片 ↗</span></button>`;
      }
    }).catch(() => {});
  }
}

async function renderCatalog(keepShell = false) {
  const seq = ++reqSeq;
  const params = new URLSearchParams({ scope: 'catalog', channel, ...filters });
  const res = await api('works?' + params.toString());
  if (seq !== reqSeq || page !== 'catalog') return;
  items = res.items;

  const advActiveCount = [filters.ai_level, filters.orientation, filters.tp].filter(Boolean).length;
  const advOpen = showAdvFilters || advActiveCount > 0;

  if (!keepShell || !$('q')) {
    $('main').innerHTML =
      '<section class="heroSplitGrid">' +
      '<div class="heroEditorialCard">' +
      '<div>' +
      '<div class="archKicker"><span class="archIdx">01</span><span class="archKickerTxt">CURATED MEDIA ARCHIVE · 原创与教学参考分账管理</span></div>' +
      '<h1>本院师生影像创作与<br>课堂拉片教学资源库</h1>' +
      '<div class="archHeroActionRow"><span class="archMotto">创意驱动 · 科技赋能 · 叙事致远</span>' + btn('tab', ic('plus') + '快速上传作品', 'solid', 'upload') + '</div>' +
      '<p>面向广播电视编导与智能影像艺术专业，统一沉淀学生结课作业、教师示范作品、AI 创意实验与经典影视教学参考，支持 119 门专业课模糊检索及语音字幕搜台词跳秒拉片。</p>' +
      '</div>' +
      '<div class="heroKpiRow" id="heroKpiRow"></div>' +
      '</div>' +
      '<div class="heroStageCard viewfinder" id="heroStageBox"></div>' +
      '</section>' +
      '<section class="archiveFilterPanel" aria-label="作品检索与课程筛选">' +
      '<div class="filterPrimaryRow">' +
      '<input id="q" type="search" maxlength="100" placeholder="🔍 搜片名、台词字幕（点击秒数直跳拉片）、导演或 AI 工具…" value="' + html(filters.q || '') + '">' +
      '<select data-filter="curriculum" aria-label="培养方案专业与模块">' + curriculumOpts(filters.curriculum || '') + '</select>' +
      '<div class="courseCombo fuzzyWrap">' +
      '<input id="f_course_q" type="search" maxlength="40" placeholder="模糊搜课（影美/剪辑）" value="">' +
      '<select id="f_course" data-filter="course" aria-label="关联课程">' + courseOpts(filters.course || '', '全部专业课程', '', filters.curriculum || '') + '</select>' +
      '<div id="f_course_hits" class="fuzzyList" hidden></div></div>' +
      btn('toggle-adv-filters', '⚙ 高级筛选' + (advActiveCount ? ` (${advActiveCount})` : ''), 'mini' + (advOpen ? ' solid' : ''), '', 'id="advToggleBtn"') +
      btn('clear-filters', '重置', 'mini') +
      '</div>' +
      `<div class="advFilterGrid" id="advFilterRow"${advOpen ? '' : ' hidden'}>` +
      '<select data-filter="ai_level" aria-label="AI参与度">' + opts(site.ai_levels, filters.ai_level || '', '全部 AI 等级') + '</select>' +
      '<select data-filter="orientation" aria-label="画幅方向">' + opts(['横屏', '竖屏', '方画幅'], filters.orientation || '', '全部画幅方向') + '</select>' +
      '<select data-filter="tp" aria-label="教学示范点">' + opts(site.teaching_points, filters.tp || '', '全部教学示范点') + '</select>' +
      '</div>' +
      '<div class="filterChannelRow">' +
      '<div class="channels" id="channels">' +
      site.channels.map(c => btn('channel', html(c.label), 'chan ' + (c.id === channel ? 'active' : ''), c.id)).join('') +
      '</div>' +
      '<div class="statsCompact" id="statsBar"></div>' +
      '</div>' +
      '<div class="tagbar" id="facets"></div>' +
      '</section>' +
      '<div class="archiveSectionHead"><h2>02 / 馆藏作品典藏目录</h2><span>已按「本院原创」与「经典教学参考」独立分账 · 支持 MP4 / MOV / AVI 硬件转码播放</span></div>' +
      '<div id="results"></div>';
  } else {
    document.querySelectorAll('#channels .chan').forEach(el => el.classList.toggle('active', el.dataset.id === channel));
    if ($('advFilterRow')) $('advFilterRow').hidden = !advOpen;
    if ($('advToggleBtn')) {
      $('advToggleBtn').textContent = '⚙ 高级筛选' + (advActiveCount ? ` (${advActiveCount})` : '');
      $('advToggleBtn').classList.toggle('solid', advOpen);
    }
  }

  const st = res.stats || {};
  const courseCount = Object.keys(site.courses || {}).filter(k => k !== 'C00').length || 119;
  const subReadyCount = items.filter(x => (x.subtitle_count || 0) > 0).length;
  if ($('heroKpiRow')) {
    $('heroKpiRow').innerHTML =
      `<div class="kpiCell"><strong>${courseCount}</strong><span>覆盖专业课程</span></div>` +
      `<div class="kpiCell"><strong>${st.original || 0}</strong><span>本院原创（学生 ${st.student || 0}）</span></div>` +
      `<div class="kpiCell"><strong>${(st.classic || 0) + (st.ai_works || 0)}</strong><span>参考 ${st.classic || 0} · AI ${st.ai_works || 0}</span></div>` +
      `<div class="kpiCell accent"><strong>${subReadyCount}</strong><span>台词可搜作品</span></div>`;
  }
  renderHeroStage(items);

  $('statsBar').innerHTML =
    `<span>命中 <b>${items.length}</b> 部</span>` +
    `<span>原创 <b>${st.original || 0}</b> · 参考 <b>${st.classic || 0}</b></span>` +
    (filters.tag ? btn('untag', html(filters.tag) + ic('x'), 'mini') : '');

  $('facets').innerHTML = (res.facets || [])
    .map(([t, n]) => btn('topic', html(t) + ' · ' + n, 'chip ' + (filters.tag === t ? 'active' : ''), t))
    .join('');

  $('results').innerHTML = !items.length
    ? '<div class="empty panel">当前筛选条件下暂无作品。您可以切换频道、清空筛选，或点击上方上传新作品。</div>'
    : '<div class="catalog">' + items.map((x, idx) => renderCard(x, idx)).join('') + '</div>';
}

function renderCard(x, idx = 0) {
  const m = x.media || {};
  const isAi = site.ai_active_levels.includes(x.ai_level);
  const poolCls = x.pool === 'classic' ? 'classic' : x.pool === 'teacher' ? 'teacher' : x.pool === 'teaching_case' ? 'teaching_case' : '';
  const dur = m.seconds ? fmtDuration(m.seconds) : (m.orientation || m.type || '');
  const plateNum = String(idx + 1).padStart(2, '0');
  const plateKind = x.pool === 'classic' ? 'REFERENCE' : 'ARCHIVE';
  const tsHits = (x.transcript_hits || []).slice(0, 2);
  const tsHitsHtml = tsHits.length
    ? '<div class="tsHitsBox">' + tsHits.map(h =>
      `<button type="button" class="tsHitPill" data-act="open-work-at" data-id="${html(x.id + ':' + h.start_ms)}" title="点击跳至该秒数播放">🎙️ ${fmtDuration(h.start_ms / 1000) || '00:00'} “${html(String(h.text || '').slice(0, 24))}”</button>`
    ).join('') + '</div>'
    : '';
  return (
    '<article class="panel card placardCard">' +
    `<div class="placardHead"><span class="plateCode">PLATE ${plateNum} · ${plateKind}</span><span class="plateDur">${html(dur || 'MEDIA')}</span></div>` +
    '<div class="placardFrame">' +
    '<div class="thumbWrap" data-act="open-work" data-id="' + html(x.id) + '">' +
    '<img loading="lazy" src="/api/media/' + encodeURIComponent(x.id) + '/poster?v=' + encodeURIComponent(x.updated) + '" alt="' + html(x.title) + '">' +
    '<div class="thumbBadges"><span class="pill ' + poolCls + '">' + html(x.pool_label) + '</span>' +
    (isAi ? '<span class="pill ai">' + html(x.ai_level.replace(/（.*）/, '')) + '</span>' : '') + '</div>' +
    '</div></div>' +
    '<div class="meta">' +
    '<h2 data-act="open-work" data-id="' + html(x.id) + '">' + html(x.title) + '</h2>' +
    '<div class="placardMeta">' +
    `<div><span>课程 / 学期</span><b>${html([x.courseName, x.term_or_year].filter(Boolean).join(' · ') || '通用课程')}</b></div>` +
    `<div><span>体裁 / 主创</span><b>${html([x.kind, x.creators].filter(Boolean).join(' · ') || x.kind)}</b></div>` +
    '</div>' +
    '<p class="desc">' + html(x.note) + '</p>' +
    tsHitsHtml +
    '<div class="placardFoot">' +
    '<div class="chips">' +
    (x.subtitle_count > 0 ? tag('🎙️ 台词可搜', '') : tag(x.can_download ? '可下载' : '仅播放', x.can_download ? '' : 'warn')) +
    (x.attachments?.length ? tag(x.attachments.length + ' 附件', 'warn') : '') +
    '</div>' +
    btn('open-work', ic('play') + '观看拉片', 'mini solid', x.id) +
    '</div></div></article>'
  );
}

function stopProxyPoll() {
  if (proxyPollTimer) {
    clearInterval(proxyPollTimer);
    proxyPollTimer = null;
  }
}

const TS_SOURCE_META = {
  human: { label: '✓ 人工精校', cls: 'tsSrcHuman' },
  ocr_verified: { label: '画面字幕', cls: 'tsSrcOcr' },
  llm_fused: { label: '音画语义校准', cls: 'tsSrcLlm' },
  soft_sub: { label: '原片软字幕', cls: 'tsSrcSoft' },
  asr_turbo: { label: '语音识别', cls: 'tsSrcAsr' },
  asr: { label: '语音识别', cls: 'tsSrcAsr' },
};
let editingTsSeg = null;

function renderTranscriptLinesHtml(lines, q = '', canEdit = false) {
  const kw = String(q || '').trim().toLowerCase();
  const matched = kw ? lines.filter(l => String(l.text || '').toLowerCase().includes(kw)) : lines;
  if (!matched.length) return '<div class="muted" style="font-size:12px;padding:6px 0">未匹配到包含该关键词的台词。</div>';
  return matched.slice(0, 160).map(l => {
    const srcKey = l.human_verified ? 'human' : (l.source || 'asr');
    const sm = TS_SOURCE_META[srcKey] || TS_SOURCE_META.asr;
    const isEditing = canEdit && editingTsSeg !== null && Number(editingTsSeg) === Number(l.seg_idx);
    if (isEditing) {
      return `<div class="tsLineRow tsEditing">` +
        `<span class="tsTime">▶ ${fmtDuration(l.start_ms / 1000) || '00:00'}</span>` +
        `<input type="text" id="ts_edit_inp" class="tsEditInput" maxlength="240" value="${html(l.text)}">` +
        `<div class="tsEditBtns">` +
        `<button type="button" class="mini solid" data-act="save-ts-line" data-id="${l.seg_idx}">保存锁定</button>` +
        `<button type="button" class="mini" data-act="cancel-ts-line">取消</button>` +
        `</div></div>`;
    }
    return `<div class="tsLineRow">` +
      `<button type="button" class="tsJumpBtn" data-act="seek-clip" data-id="${l.start_ms}:${l.end_ms}" title="点击跳至该秒数播放">` +
      `<span class="tsTime">▶ ${fmtDuration(l.start_ms / 1000) || '00:00'}</span>` +
      `<span class="tsTxt">${html(l.text)}</span></button>` +
      `<span class="tsSrcBadge ${sm.cls}">${sm.label}</span>` +
      (canEdit ? `<button type="button" class="tsEditBtn" data-act="edit-ts-line" data-id="${l.seg_idx}" title="单击原地精校并永久锁定">✎ 精校</button>` : '') +
      `</div>`;
  }).join('');
}

async function openWorkDetail(workId, seekMs = null) {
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
      const waitNote = `<div class="tip" id="proxyStatusBar" style="margin-top:8px">正在后台生成全浏览器兼容播放流（H.264/AAC），原始 ${fmtUpper} 母本完整保留在本地 NAS 盘内，完成后将自动切换高清播放…</div>`;
      if (m.partial_direct_ok) {
        playerHtml = `<div class="playerBox" id="workPlayerBox"><video id="workMediaEl" controls preload="metadata" poster="${posterUrl}"${noDlAttr}><source src="${streamUrl}?raw=1">${tracks}当前浏览器暂不支持直接解码该视频，请等待后台兼容流生成完成。</video></div>${waitNote}`;
      } else {
        playerHtml = `<div class="playerBox" id="workPlayerBox"><img src="${posterUrl}" alt="${html(x.title)}"></div>${waitNote}`;
      }
    } else {
      const srcWithTag = proxyState === 'ready' ? `${streamUrl}?proxy=1` : streamUrl;
      const readyNote = proxyState === 'ready'
        ? `<div class="muted" style="margin-top:6px;font-size:12.5px">已自动启用全浏览器兼容播放流（H.264/AAC） · 本地 NAS 盘内完整保留原始 ${fmtUpper} 原片供无损归档与下载。</div>`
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

  const crewDetailHtml = (() => {
    const parts = [];
    if (x.team_name) parts.push(`<span class="crewBadge"><b>团队</b>${html(x.team_name)}</span>`);
    if (x.team_members && x.team_members.length) {
      x.team_members.forEach(m => {
        if (m && m.name) parts.push(`<span class="crewBadge"><b>${html(m.role || '主创')}</b>${html(m.name)}</span>`);
      });
    }
    if (parts.length) return `<div class="crewBadges">${parts.join('')}</div>`;
    return html(x.creators || '未填');
  })();
  const pairs = [
    ['归属与来源', html(`${x.pool_label}（${x.is_original ? '计入本院原创' : '教学参考·独立分账'}） · ${x.origin_type || ''}`)],
    ['体裁与 AI', html(`${x.kind} ｜ ${x.ai_level}`)],
    ['AI 环节与工具', html((x.ai_stages?.length || x.ai_tools) ? [x.ai_stages?.join('、'), x.ai_tools].filter(Boolean).join(' ｜ ') : '无 / 未登记')],
    ['产出课程与培养方案', html(`${x.course} ${x.courseName}${x.course_majors_label ? '（' + x.course_majors_label + (x.course_module ? ' · ' + x.course_module : '') + '）' : ''} · ${x.term_or_year}`)],
    ...((x.reuse_courses && x.reuse_courses.length) ? [['适用拉片 / 复用课程', html(x.reuse_courses.map(c => `${c} ${site.courses?.[c]?.name || ''}`).join('、'))]] : []),
    ['主创 / 团队分工', crewDetailHtml],
    ['指导 / 推荐', html(x.instructor || x.owner_name)],
    ['技术参数', html(mediaSummary(x))],
    ['开放权限', html(x.access_level)],
    ['归档位置', html(x.folder_rel)],
  ];

  const attHtml = (x.attachments || []).length
    ? '<div class="attList">' + x.attachments.map(a =>
      `<a class="attItem" href="/api/media/${encodeURIComponent(x.id)}/attachment/${encodeURIComponent(a.id)}">${ic('doc')}${html(a.filename)}（${html(a.kind)} · ${fmtSize(a.bytes)}）</a>`
    ).join('') + '</div>'
    : '<span class="muted">暂无配套剧本、提示词或字幕附件</span>';

  const clips = x.clips || [];
  const clipSection = (m.type === '视频' || m.type === '声音')
    ? '<div class="clipBox"><div class="line"><b>课堂拉片时间点书签（点击直达播放）</b><span class="muted" style="font-size:12px">已标 ' + clips.length + ' 处</span></div>' +
      (clips.length
        ? '<div class="clipPills">' + clips.map((cl, idx) =>
          `<span class="clipPill" data-act="seek-clip" data-id="${cl.start_ms}:${cl.end_ms}">▶ ${fmtDuration(cl.start_ms / 1000) || '00:00'}–${fmtDuration(cl.end_ms / 1000) || '00:00'} ${html(cl.label)}${cl.teaching_point ? ' · ' + html(cl.teaching_point) : ''}` +
          (x.can_edit ? `<button type="button" class="clipDel" data-act="del-clip" data-id="${idx}" title="删除书签">×</button>` : '') +
          '</span>'
        ).join('') + '</div>'
        : '<div class="muted" style="font-size:12.5px;margin-top:4px">暂无拉片书签。播放到精彩段落时可一键标记起止时间，方便下次课堂直接跳转。</div>') +
      (x.can_edit
        ? '<div class="clipForm">' +
          '<div class="inline"><input id="cl_start" type="number" min="0" step="0.5" placeholder="入点(秒)" style="width:96px">' + btn('grab-in', '取当前为入点', 'mini') + '</div>' +
          '<div class="inline"><input id="cl_end" type="number" min="0" step="0.5" placeholder="出点(秒)" style="width:96px">' + btn('grab-out', '取当前为出点', 'mini') + '</div>' +
          '<input id="cl_label" class="full" maxlength="80" placeholder="填写该片段课堂示范说明（如：站台与车门平行剪辑节奏）">' +
          '<select id="cl_tp">' + opts(site.teaching_points, '', '关联教学示范点（选填）') + '</select>' +
          '<div class="actions">' + btn('add-clip', '+ 保存拉片书签', 'mini solid', x.id) + '</div>' +
          '</div>'
        : '') +
      '</div>'
    : '';

  editingTsSeg = null;
  const transcriptLines = x.transcript || [];
  const srcCounts = { ocr: 0, llm: 0, human: 0 };
  transcriptLines.forEach(l => {
    if (l.human_verified || l.source === 'human') srcCounts.human++;
    else if (l.source === 'ocr_verified') srcCounts.ocr++;
    else if (l.source === 'llm_fused') srcCounts.llm++;
  });
  const tsSummaryBits = [];
  if (srcCounts.ocr) tsSummaryBits.push(`画面字幕 ${srcCounts.ocr}`);
  if (srcCounts.llm) tsSummaryBits.push(`音画语义校准 ${srcCounts.llm}`);
  if (srcCounts.human) tsSummaryBits.push(`人工精校 ${srcCounts.human}`);
  const transcriptSection = (m.type === '视频' || m.type === '声音')
    ? '<details class="tsPanel"' + (seekMs !== null ? ' open' : '') + '>' +
      `<summary>🎙️ 语音与画面双模态台词轴（共 ${transcriptLines.length} 句${tsSummaryBits.length ? ' · ' + tsSummaryBits.join(' / ') : ''}）</summary>` +
      '<div class="tsPanelBody">' +
      '<div class="tsToolbar">' +
      `<input id="ts_filter_q" type="search" maxlength="60" placeholder="搜本片台词关键词（点击任意一句直接跳转到对应秒数）" value="${html(filters.q || '')}">` +
      (x.can_edit ? btn('queue-asr-work', '🔄 双模态重新校准', 'mini', x.id, 'title="使用 large-v3-turbo 语音 + 画面硬字幕 OCR + 3B 语义修正重跑（已人工精校句永久锁定不覆盖）"') : '') +
      '</div>' +
      (x.can_edit ? '<div class="muted" style="font-size:11.5px">提示：点击任意一句右侧「✎ 精校」即可原地改字保存并永久锁定，后台重扫绝不覆盖人工校对结果。</div>' : '') +
      `<div id="ts_lines_box" class="tsLinesBox">${transcriptLines.length ? renderTranscriptLinesHtml(transcriptLines, filters.q || '', x.can_edit) : '<div class="muted" style="font-size:12.5px;padding:6px 0">暂无台词索引，可点击上方「双模态重新校准」提交后台生成。</div>'}</div>` +
      '</div></details>'
    : '';

  const body =
    `<p class="over">${html(x.id)} · ${html(x.college_name || '智能影像与创意媒体学院')} · ${x.visibility_state === 'hidden' ? '已下架隐藏（保留原件）' : '院内可见'}</p>` +
    `<h3>${html(x.title)}</h3>` +
    playerHtml +
    clipSection +
    transcriptSection +
    (x.reuse_note ? `<div class="reuseCallout"><b>课堂拉片与教学复用提示：</b>${html(x.reuse_note)}</div>` : '') +
    `<p style="margin:8px 0 12px;font-size:14px">${html(x.note)}</p>` +
    '<dl class="details">' + pairs.map(([k, v]) => `<dt>${html(k)}</dt><dd>${v}</dd>`).join('') + '</dl>' +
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
    if (seekMs !== null && Number.isFinite(Number(seekMs)) && Number(seekMs) >= 0) {
      const targetSec = Number(seekMs) / 1000;
      const doSeek = () => {
        try {
          mediaEl.currentTime = targetSec;
          mediaEl.play().catch(() => {});
        } catch (_) {}
      };
      if (mediaEl.readyState >= 1) doSeek();
      else mediaEl.addEventListener('loadedmetadata', doSeek, { once: true });
    }
    mediaEl.addEventListener('error', () => {
      const box = $('workPlayerBox');
      if (!box || box.dataset.errShown) return;
      box.dataset.errShown = '1';
      box.insertAdjacentHTML(
        'afterend',
        '<div class="notice" style="margin-top:8px">当前浏览器解码器暂不支持直接渲染该编码，点击下方按钮即可在本地 NAS 后台生成全浏览器兼容播放流（H.264/AAC，原片保持不变）：' +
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
  uploadReuseCourses = [];

  const poolKeys = Object.keys(site.pools);
  const initPool = (keepUploadCtx && lastUploadCtx?.pool && site.pools[lastUploadCtx.pool]) ? lastUploadCtx.pool : 'student';
  const initCourse = (keepUploadCtx && lastUploadCtx?.course && site.courses?.[lastUploadCtx.course]) ? lastUploadCtx.course : 'C00';
  const initTerm = (keepUploadCtx && lastUploadCtx?.term) ? lastUploadCtx.term : site.term;
  const initInstructor = (keepUploadCtx && lastUploadCtx?.instructor) ? lastUploadCtx.instructor : (site.user.display_name || site.user.uid);
  const recentCodes = getRecentCourses();
  $('main').innerHTML =
    '<div class="heading"><div><h1>上传影像作品 / 课堂授课示例</h1>' +
    '<p>先选作品归属并连带填写产出课程、学期、指导教师与团队；下半区用于补充课堂拉片标签与跨课复用课程（全部选填）。</p></div>' +
    '<div class="actions">' + btn('open-help-modal', '📖 文件命名规范速查', 'mini') + (site.demo ? btn('fill-sample', ic('film') + '载入演示样片', 'mini') : '') + '</div></div>' +
    '<div class="keepCtxBar"><label class="checkPill" style="border:0;background:transparent;padding:0"><input type="checkbox" id="u_keep_ctx" ' + (keepUploadCtx ? 'checked' : '') + '><b>连续上传同课作品/案例</b>（发布后自动保留当前归属主库、产出课程、学期、指导教师与权限）</label><span class="muted">全校多学院底座已就绪 · 当前归属：' + html(site.colleges?.SIMA || '智能影像与创意媒体学院') + '</span></div>' +
    '<div id="pendingBanner"></div>' +
    '<div class="editor"><div id="edit" class="panel">' +
    '<section class="piece"><div class="sectionTitle"><h2><span class="num">01</span>主媒体文件投放与作品归属</h2><span class="muted">先拖入视频自动预填片名，再核对产出课程与学生创作团队</span></div>' +
    '<div class="filebox full heroDrop viewfinder uploadDropHero" id="u_dropzone">' +
    '<div class="vfInner uploadDropInner">' +
    '<div class="uploadDropText"><span class="heroTitle">① 主媒体文件投放舱 *（拖拽或点选视频）</span>' +
    '<div id="u_main_label" class="hint">选文件后自动清洗文件名预填片名；支持 MP4 / MOV / AVI / MKV / WAV / JPG 等 40 类格式（单件上限 24 GiB） · 推荐命名：<code>【学年学期】课程-《片名》_导演.mp4</code>（严禁含学号）</div></div>' +
    '<label class="pickfile heroPick">' + ic('film') + '<span>选择主媒体文件</span>' +
    '<input type="file" id="u_main" accept="' + html((site.main_formats || []).map(e => '.' + e).join(',') + ',video/*,audio/*,image/*') + '"></label>' +
    '</div></div>' +
    '<div class="fields" style="margin-top:16px">' +
    '<label class="field full">② 资源归属主库 *<select id="u_pool">' +
    poolKeys.map(k => `<option value="${k}" ${k === initPool ? 'selected' : ''}>${html(site.pools[k].label)}${k === 'classic' ? '（外部参考·独立分账）' : k === 'teaching_case' ? '（教师自制案例 / 拉片截选）' : ''}</option>`).join('') +
    '</select><span id="pool_hint" class="hint"></span></label>' +
    '<label class="field">③ 作品名称 *<input id="u_title" maxlength="100" placeholder="选文件自动预填，也可手填正式片名（不写学号）"></label>' +
    '<label class="field">④ 内容体裁（与 AI 正交）*<select id="u_kind">' + opts(site.kinds, '', '请选择体裁') + '</select></label>' +
    '<div class="poolCtxBox" id="pool_ctx_box">' +
    '<div class="poolCtxTitle"><span id="ctx_box_heading">学生作品产出信息（连带填写）</span><small id="ctx_box_sub">清晰记录作业产出课程、学期、指导教师与学生创作团队</small></div>' +
    '<div class="field coursePicker fuzzyWrap" id="ctx_course_wrap"><span id="lbl_course">产出课程 *（支持简称/模糊检索）</span>' +
    '<input id="u_course_q" type="search" maxlength="40" autocomplete="off" placeholder="输入简称或任意字模糊搜课（如：影美、新采、剪辑、虚制、C09）">' +
    '<div id="u_course_hits" class="fuzzyList" hidden></div>' +
    (recentCodes.length ? '<div class="recentCourses" id="u_recent_courses"><span>最近常用：</span>' + recentCodes.map(c => btn('pick-course', html(c + ' ' + site.courses[c].name), 'chip', 'u_course:' + c)).join('') + '</div>' : '<div class="recentCourses" id="u_recent_courses"></div>') +
    '<select id="u_course" aria-label="产出课程">' + courseOpts(initCourse, '') + '</select></div>' +
    '<label class="field"><span id="lbl_term">创作学期 *</span><input id="u_term" maxlength="32" value="' + html(initTerm) + '"></label>' +
    '<label class="field"><span id="lbl_instructor">指导教师 *</span><input id="u_instructor" maxlength="80" value="' + html(initInstructor) + '" placeholder="默认当前教师，多位教师用顿号分隔"></label>' +
    '<label class="field"><span id="lbl_team">团队 / 小组名称（选填）</span><input id="u_team" maxlength="120" placeholder="如：第三创作小组、光影工坊；个人创作可留空"></label>' +
    '<div class="crewWrap" id="ctx_crew_wrap">' +
    '<div class="crewHead"><span id="lbl_crew">学生主创分工明细（选填 · 单人填第 1 栏即可，团队按岗分栏或点右侧增加）</span>' +
    '<div class="actions">' +
    btn('toggle-paste-crew', '粘贴名单自动分栏', 'mini', 'u_paste_box') +
    btn('add-crew-row', '+ 增加主创栏', 'mini', 'u_crew_grid') +
    '</div></div>' +
    '<div id="u_paste_box" class="crewPasteBox" hidden>' +
    '<textarea id="u_paste_text" rows="2" placeholder="直接粘贴微信或文档里的演职员表，如：导演：张三&#10;编剧：李四&#10;摄影：王五、赵六"></textarea>' +
    '<div class="actions">' + btn('apply-paste-crew', '解析并填入下方各栏', 'mini solid', 'u_crew_grid') + btn('toggle-paste-crew', '收起', 'mini', 'u_paste_box') + '</div></div>' +
    crewDatalistHtml() +
    '<div class="crewGrid" id="u_crew_grid"></div>' +
    '</div>' +
    '<label class="field full"><span id="lbl_origin">作业来源 / 案例类型</span><select id="u_origin">' + opts(site.pools[initPool].origins) + '</select></label>' +
    '</div>' +
    '<label class="field full">⑤ 一句话简介 / 创作与教学说明 *<textarea id="u_note" rows="2" maxlength="600" placeholder="一句话简述作品题材、拍摄或 AI 制作亮点、课堂可示范的知识点即可"></textarea></label>' +
    '<label class="field">AI 参与等级 *<select id="u_ai">' + opts(site.ai_levels, site.pools[initPool].default_ai) + '</select></label>' +
    '<label class="field">开放与下载权限 *<select id="u_access">' + opts(site.access_levels, (keepUploadCtx && lastUploadCtx?.access) ? lastUploadCtx.access : site.pools[initPool].default_access) + '</select></label>' +
    '<div id="ai_extra" class="full" hidden>' +
    '<label class="field">AI 介入环节<span class="optTag">（选填·多选）</span><div class="checkGrid">' +
    site.ai_stages.map(s => `<label class="checkPill"><input type="checkbox" name="ai_stage" value="${html(s)}">${html(s)}</label>`).join('') +
    '</div></label>' +
    '<label class="field" style="margin-top:10px">所用 AI 模型/工具<span class="optTag">（选填）</span><input id="u_ai_tools" maxlength="120" placeholder="如：可灵 Kling、Sora、Midjourney、Suno"></label>' +
    '<div class="tagbar" style="margin-top:6px">' + site.ai_tool_presets.map(t => btn('add-tool', '+ ' + html(t), 'chip', t)).join('') + '</div>' +
    '</div>' +
    '</div></section>' +
    '<section class="piece"><details class="fold" open><summary>02 课堂拉片与教学复用标签分解<span class="optBadge">全部为非必填项 · 供后续备课检索与拉片使用，不填可直接入库</span></summary>' +
    '<div class="fields">' +
    '<div class="field full fuzzyWrap"><span>适用拉片 / 跨课复用课程标签<span class="optTag">（选填 · 支持模糊搜课多选，方便其他课程备课拉片）</span></span>' +
    '<input id="u_reuse_course_q" type="search" maxlength="40" autocomplete="off" placeholder="模糊搜课并点击添加为拉片适用课程（如：视听语言、剪辑、影美）">' +
    '<div id="u_reuse_course_hits" class="fuzzyList" hidden></div>' +
    '<div id="u_reuse_course_pills" class="reuseCoursePills"></div></div>' +
    '<div class="full"><label class="field">课堂教学示范点<span class="optTag">（选填 · 便于备课拉片快筛）</span></label><div class="checkGrid">' +
    site.teaching_points.map(tp => `<label class="checkPill"><input type="checkbox" name="tp_chk" value="${html(tp)}">${html(tp)}</label>`).join('') +
    '</div></div>' +
    '<label class="field full">检索题材标签<span class="optTag">（选填 · 系统自动推荐，逗号分隔）</span><textarea id="u_tags" rows="2" maxlength="300" placeholder="系统自动推荐，也可手工增删"></textarea></label>' +
    '<label class="field full">课堂拉片时间点与复用备注<span class="optTag">（选填）</span><textarea id="u_reuse" rows="2" maxlength="300" placeholder="例：01:15-02:30 阶梯长镜头适合《导演艺术基础》课堂示范（入库后也可在播放器直接打点）"></textarea></label>' +
    '<label class="field full">系列 / 课程案例组编号<span class="optTag">（选填 · 用于关联正反例/多版本）</span><input id="u_series" maxlength="48" placeholder="如：C09-平行剪辑对比组（留空不影响）"></label>' +
    '<div class="full inline">' +
    '<label class="pickfile" style="margin-left:0"><span>自定义海报封面（选填）</span><input type="file" id="u_poster" accept=".jpg,.jpeg,.png,.webp"></label>' +
    '<label class="pickfile"><span>添加剧本 / 讲义 / AI提示词 / 字幕附件（选填·可多选）</span><input type="file" id="u_att" multiple accept="' + html(Object.keys(site.attachment_formats || {}).map(e => '.' + e).join(',')) + '"></label>' +
    '</div><div id="u_att_list" class="fileList full"></div>' +
    '</div></details></section></div>' +
    '<aside class="panel preview previewPlacard">' +
    '<div class="placardHead"><span class="plateCode">PLATE · LIVE PREVIEW</span><span class="plateDur">实时展签预览</span></div>' +
    art(0) +
    '<div class="info">' +
    '<div class="line"><b>智能分类推荐</b>' + tag('本地规则', 'gray') + '</div>' +
    '<h2 id="p_title">等待选择作品</h2><p class="desc" id="p_sub">自动抽帧生成真实封面，无需外网模型。</p>' +
    '<div id="p_evidence" class="after"></div><hr>' +
    '<div id="report" role="status"></div>' +
    '<progress id="progress" max="100" value="0" hidden></progress>' +
    '<div id="sendbox" class="after">' + btn('do-upload', '上传并直接上架媒体库' + ic('arrow'), 'big solid') + '</div>' +
    '<p class="asideNote">归档后将在本地 NAS 自动保存带后缀原片与脱机 metadata.json 卡片。</p>' +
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
    `<b>已直接绑定本地 NAS 已传文件（免重传）：</b>${html(boundUpload.filename)} · ${fmtSize(boundUpload.size)} ` +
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
      `<div class="line"><b>检测到您账号下有 ${ready.length} 个已 100% 传至本地 NAS 、待补充信息入库的文件（无需在电脑上重选）：</b></div>` +
      '<div class="actions" style="margin-top:8px;flex-wrap:wrap">' +
      ready.map(u => btn('bind-upload-full', `直接载入免重传：${u.filename}（${fmtSize(u.size)}）`, 'mini solid', u.id)).join('') +
      '</div></div>';
  } catch (_) {}
}

function renderReuseCoursePills() {
  const box = $('u_reuse_course_pills');
  if (!box) return;
  box.innerHTML = uploadReuseCourses.map(c =>
    `<span class="clipPill">${html(c)} · ${html(site.courses?.[c]?.name || '')}<button type="button" class="clipDel" data-act="del-reuse-course" data-id="${html(c)}" title="移除">×</button></span>`
  ).join('');
}

function syncPoolDefaults() {
  const pool = val('u_pool');
  const cfg = site.pools[pool];
  if (!cfg) return;
  $('u_origin').innerHTML = opts(cfg.origins);
  $('u_access').value = cfg.default_access;
  $('u_ai').value = cfg.default_ai;
  const ctxMap = {
    student: {
      heading: '学生作品产出信息（连带填写）',
      sub: '清晰记录作业产出课程、学期、指导教师与学生创作团队（下方 02 区可另挂拉片适用课程）',
      course: '产出课程 *（支持简称/模糊检索）',
      showCourse: true,
      term: '创作学期 *',
      termPh: site.term,
      instructor: '指导教师 *',
      team: '团队 / 小组名称（选填）',
      teamPh: '如：第三创作小组、光影工坊；个人创作可留空',
      showCrew: true,
      crewLabel: '学生主创分工明细（选填 · 单人填第 1 栏即可，团队按岗分栏或点右侧增加）',
      crewDefaults: DEFAULT_STUDENT_CREW,
      origin: '作业来源类型',
    },
    teaching_case: {
      heading: '课堂授课示例归属信息（连带填写）',
      sub: '标注授课课程与案例来源；外部影视拉片截选将自动锁定禁下载与外网隔离保护',
      course: '授课课程 *（支持简称/模糊检索）',
      showCourse: true,
      term: '授课学期 / 年份',
      termPh: site.term,
      instructor: '授课 / 上传教师 *',
      team: '案例制作人 / 原片出处（选填）',
      teamPh: '如：本课教师自制 或 原片名/导演',
      showCrew: false,
      origin: '案例来源类型 *',
    },
    teacher: {
      heading: '教师创作主创信息（连带填写）',
      sub: '记录主创教师、创作年份与创作类别',
      course: '关联课程（选填 · 支持模糊检索）',
      showCourse: true,
      term: '创作学期 / 年份',
      termPh: site.term,
      instructor: '主创 / 负责教师 *',
      team: '创作团队 / 工作室名称（选填）',
      teamPh: '如：跨媒介影像工作坊（无团队名可留空）',
      showCrew: true,
      crewLabel: '联合主创 / 师生团队分工（选填 · 可按岗分栏或点击增加）',
      crewDefaults: DEFAULT_TEACHER_CREW,
      origin: '创作类别',
    },
    classic: {
      heading: '经典影视参考信息（独立分账）',
      sub: '经典参考片不计入本院原创；可在下方 02 区标记推荐用于哪些专业课拉片',
      course: '关联课程（经典片无本院产出课程）',
      showCourse: false,
      term: '上映年代（如 1994）',
      termPh: '如：1994',
      instructor: '推荐分享教师',
      team: '原片导演 / 国家与地区',
      teamPh: '如：弗朗西斯·科波拉（美国）',
      showCrew: false,
      origin: '参考片类型',
    },
  };
  const m = ctxMap[pool] || ctxMap.student;
  if ($('ctx_box_heading')) $('ctx_box_heading').textContent = m.heading;
  if ($('ctx_box_sub')) $('ctx_box_sub').textContent = m.sub;
  if ($('lbl_course')) $('lbl_course').textContent = m.course;
  if ($('ctx_course_wrap')) $('ctx_course_wrap').hidden = !m.showCourse;
  if (!m.showCourse && $('u_course')) $('u_course').value = 'C00';
  if ($('lbl_term')) $('lbl_term').textContent = m.term;
  if ($('u_term')) $('u_term').placeholder = m.termPh;
  if ($('lbl_instructor')) $('lbl_instructor').textContent = m.instructor;
  if ($('lbl_team')) $('lbl_team').textContent = m.team;
  if ($('u_team')) $('u_team').placeholder = m.teamPh;
  if ($('ctx_crew_wrap')) {
    $('ctx_crew_wrap').hidden = !m.showCrew;
    if (m.showCrew) {
      if ($('lbl_crew') && m.crewLabel) $('lbl_crew').textContent = m.crewLabel;
      const existing = collectCrewMembers('u_crew_grid');
      if (!existing.length && m.crewDefaults) {
        renderCrewGrid('u_crew_grid', m.crewDefaults.map(r => ({ role: r, name: '' })));
      }
    }
  }
  if ($('lbl_origin')) $('lbl_origin').textContent = m.origin;
  if ($('pool_hint')) {
    $('pool_hint').textContent = pool === 'teaching_case'
      ? '自制示范/实训案例计入本院自建；若在下方选“外部影视拉片截选”，系统将自动锁定禁下载与外网隔离保护。'
      : (pool === 'classic' ? '经典影视分享仅限院内拉片，自动禁下载原片且外网隧道隐藏。' : '');
  }
  syncAiExtra();
}

function syncOriginGuard() {
  if (val('u_pool') === 'teaching_case' && val('u_origin') === site.external_ref_origin) {
    $('u_access').value = '仅限院内在线播放（禁下载原片）';
    $('u_ai').value = '不适用（经典参考片）';
    syncAiExtra();
    if ($('pool_hint')) $('pool_hint').textContent = '已识别为外部影视拉片截选：自动切换为禁下载原片、不计原创且外网自动隐藏保护。';
  }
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
      $('report').textContent = `已命中本地 NAS 盘内 100% 原文件（${fmtSize(boundUpload.size)}），跳过上传直接入库…`;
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

    const teamMembers = collectCrewMembers('u_crew_grid');
    const dirFound = teamMembers.filter(m => m.role.includes('导演')).map(m => m.name).join('、');
    const swFound = teamMembers.filter(m => /编剧|剧本|撰稿/.test(m.role)).map(m => m.name).join('、');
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
      director: dirFound || (val('u_director') ? val('u_director').trim() : ''),
      screenwriter: swFound || (val('u_screenwriter') ? val('u_screenwriter').trim() : ''),
      team_name: val('u_team').trim(),
      team_members: teamMembers,
      creators: val('u_creators') ? val('u_creators').trim() : '',
      instructor: val('u_instructor').trim(),
      reuse_courses: uploadReuseCourses.slice(0, 8),
      series_code: val('u_series').trim(),
      tags,
      teaching_points: tps,
      reuse_note: val('u_reuse').trim(),
    });
    rememberRecentCourse(val('u_course'));
    keepUploadCtx = Boolean($('u_keep_ctx')?.checked);
    if (keepUploadCtx) {
      lastUploadCtx = {
        pool: val('u_pool'),
        course: val('u_course'),
        term: val('u_term').trim(),
        instructor: val('u_instructor').trim(),
        access: val('u_access'),
      };
    }
    uploadProg = null;
    boundUpload = null;
    sendBusy = false;
    if (res.pii_locked) {
      $('alert').textContent = `🛡️ 敏感隐私防火墙已自动保护：${res.pii_summary}，该作品已切换为「仅内部归档留存（目录隐藏）」。`;
    }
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
    '<p>几十 GB 的历史作品或经典影视可直接拷入本地 NAS 受管目录的 <code>import_inbox/</code>，在此一键扫描认领、片头片尾自动识读演职员并入库。</p></div>' +
    '<div class="actions">' +
    btn('open-help-modal', '📖 文件命名规范速查', 'mini') +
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
      `<h3 style="margin-bottom:4px">已传至本地 NAS  · 待补充分类入库（${pendingUploads.length} 个文件）</h3>` +
      '<p class="muted" style="margin-bottom:12px">以下文件已保存在您账号的本地 NAS 暂存区（尚未生成正式作品卡片，因此暂不出现在媒体库大厅）。已传 100% 的文件无需重选本地文件，点击下方按钮即可 1 秒入库。</p>' +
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
    `<div class="tip">已传文件：<b>${html(u.filename)}</b>（${fmtSize(u.size)} · 已 100% 落盘本地 NAS ），确认后直接抽帧归档并上架媒体库。</div>` +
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
    '<div class="heading"><div><h1>事后巡检与系统管理</h1><p>对全库作品进行标签修订、下架隐藏、结构化导出；管理员可实时调整本地 NAS 账号角色与课程词典（免重启）。</p></div>' +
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
    const [res, govRes, asrRes] = await Promise.all([
      api('works?scope=manage'),
      api('admin/governance').catch(() => ({ items: [] })),
      api('admin/asr').catch(() => ({ items: [] })),
    ]);
    const govItems = govRes.items || [];
    const asrItems = asrRes.items || [];
    const asrDone = asrItems.filter(a => a.segments_count > 0).length;
    items = res.items;
    const st = res.stats || {};
    const asrHtml =
      '<div class="panel" style="padding:14px 18px;margin-bottom:16px"><div class="line">' +
      `<div><h3>🎙️ 闲时语音转字幕与台词检索索引（已转写 ${asrDone} / ${asrItems.length} 部）</h3><p class="muted">凌晨 01:00–06:30 低优先级自动为无字幕视频生成 .vtt 字幕与台词时间轴；也可立即手动点单转写，完成后大厅搜台词可直接点击跳秒拉片。</p></div>` +
      btn('queue-asr-all', '全部无字幕视频加入转写队列', 'mini solid') + '</div>' +
      (asrItems.length
        ? asrItems.map(a =>
          `<div class="tableRow"><div><b>${html(a.title)}</b><div class="mono">${html(a.work_id)} · 时长 ${fmtDuration(a.seconds) || '-'}</div></div>` +
          `<div>${a.segments_count > 0 ? tag(`✅ 已索引 ${a.segments_count} 句台词`) : tag(a.status === 'processing' ? '转写中…' : (a.status === 'queued' ? '排队中' : (a.status === 'failed' ? '失败' : '待转写')), a.status === 'failed' ? 'warn' : 'gray')}</div>` +
          `<div class="muted">${a.elapsed_sec ? `耗时 ${a.elapsed_sec}s` : (a.error || '夜间闲时自动队列')}</div>` +
          `<div class="actions">${btn('queue-asr-one', a.segments_count > 0 ? '重新转写' : '立即转写字幕', 'mini', a.work_id)}</div></div>`
        ).join('')
        : '') + '</div>';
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
      asrHtml +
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
      '<label class="field">账号名（本地 NAS 账号或新账号）<input id="au_uid" maxlength="48" placeholder="支持中文姓名或字母数字"></label>' +
      '<label class="field">显示姓名<input id="au_name" maxlength="48"></label>' +
      '<label class="field">角色<select id="au_role"><option value="teacher">认证教师</option><option value="inspector">课程巡检人</option><option value="admin">系统管理员</option></select></label>' +
      '<label class="field">本地密码（选填，留空则沿用本地 NAS 核验）<input id="au_pw" type="password" maxlength="128" placeholder="至少6位"></label>' +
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
  const initCrew = (x.team_members && x.team_members.length)
    ? x.team_members
    : [
      ...(x.director ? [{ role: '导演', name: x.director }] : []),
      ...(x.screenwriter ? [{ role: '编剧', name: x.screenwriter }] : []),
    ];
  const editRows = initCrew.length ? initCrew : DEFAULT_STUDENT_CREW.slice(0, 4).map(r => ({ role: r, name: '' }));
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
    `<label class="field">团队 / 小组名称<input id="e_team" maxlength="120" value="${html(x.team_name || '')}" placeholder="选填"></label>` +
    `<label class="field">指导 / 推荐教师<input id="e_instructor" maxlength="80" value="${html(x.instructor || '')}"></label>` +
    `</div>` +
    `<div class="crewWrap"><div class="crewHead"><span>主创团队分工（选填 · 支持增删多栏）</span><div class="actions">${btn('add-crew-row', '+ 增加主创栏', 'mini', 'e_crew_grid')}</div></div>` +
    `${crewDatalistHtml()}<div class="crewGrid" id="e_crew_grid">${editRows.map(r => renderCrewRowHtml(r.role || '', r.name || '')).join('')}</div></div>` +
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
    '<p style="font-size:13.5px">确认后该作品将立即从媒体库大厅和「我的上传」中移除（同文件可随时重新上传）；原文件将暂移入本地 NAS 媒体库回收站以防误删。</p>' +
    (isAdmin
      ? '<label class="check"><input type="checkbox" id="del_perm"><span>彻底物理删除原片与附件并立即释放本地 NAS 磁盘空间（不进回收站，不可恢复）</span></label>'
      : '') +
    '<div class="actions">' +
    btn('close', '取消', 'mini') +
    btn('confirm-delete', '确认删除作品', 'danger solid', x.id) +
    '</div></div>'
  );
}

// ---------- 事件分发 ----------
async function handleAct(act, id, el = null) {
  if (act === 'close') { stopProxyPoll(); return $('modal').close(); }
  if (act === 'open-help-modal') {
    modal('帮助说明与文件命名规范（V1.0）', buildNamingHelpHtml(true));
    return;
  }
  if (act === 'copy-tpl') {
    copyTextSafe(id, el);
    return;
  }
  if (act === 'add-crew-row') {
    const box = $(id || 'u_crew_grid');
    if (box && box.querySelectorAll('.crewItem').length < 16) {
      const idx = box.querySelectorAll('.crewItem').length;
      const preset = CREW_ROLE_PRESETS[idx] || '主创';
      box.insertAdjacentHTML('beforeend', renderCrewRowHtml(preset, ''));
      box.lastElementChild?.querySelector('.crewName')?.focus();
    }
    return;
  }
  if (act === 'del-crew-row') {
    const row = el?.closest?.('.crewItem');
    if (row) row.remove();
    return;
  }
  if (act === 'toggle-paste-crew') {
    const box = $(id || 'u_paste_box');
    if (box) {
      box.hidden = !box.hidden;
      if (!box.hidden) box.querySelector('textarea')?.focus();
    }
    return;
  }
  if (act === 'apply-paste-crew') {
    const entries = parsePastedCrewText(val('u_paste_text'));
    if (entries.length) {
      applyCrewEntriesToGrid(id || 'u_crew_grid', entries);
      if ($('u_paste_text')) $('u_paste_text').value = '';
      if ($('u_paste_box')) $('u_paste_box').hidden = true;
    }
    return;
  }
  if (act === 'toggle-width') {
    try { localStorage.setItem('medialib_wide_mode', isFullWidth() ? 'auto' : 'full'); } catch (_) {}
    applyWidthMode();
    return;
  }
  if (act === 'trigger-transcode') {
    await api('works/' + encodeURIComponent(id) + '/transcode', { force: false });
    $('alert').textContent = '已提交后台生成全浏览器兼容播放流（H.264/AAC），完成后将自动刷新播放器。';
    return openWorkDetail(id);
  }
  if (act === 'demo-login') { await api('login', { uid: id }); return boot(); }
  if (act === 'logout') { await api('logout', {}); page = 'catalog'; channel = 'all'; filters = {}; return boot(); }
  if (act === 'tab') return gotoPage(id);
  if (act === 'channel') { channel = id; return renderCatalog(true); }
  if (act === 'pick-hero') { heroWorkId = id; renderHeroStage(items); return; }
  if (act === 'toggle-adv-filters') { showAdvFilters = !showAdvFilters; return renderCatalog(true); }
  if (act === 'clear-filters') { filters = {}; channel = 'all'; showAdvFilters = false; return renderCatalog(false); }
  if (act === 'topic' || act === 'untag') { filters.tag = (act === 'untag' || filters.tag === id) ? '' : id; return renderCatalog(true); }
  if (act === 'open-work') return openWorkDetail(id);
  if (act === 'open-work-at') {
    const [wid, sMs] = id.split(':');
    return openWorkDetail(wid, Number(sMs) || 0);
  }
  if (act === 'queue-asr-one' || act === 'queue-asr-all') {
    const r = await api('admin/asr/queue', act === 'queue-asr-one' ? { work_id: id } : {});
    $('alert').textContent = `已将 ${(r.queued || []).length} 部视频加入双模态字幕校准队列（语音+画面OCR+语义修正，人工精校句受保护不覆盖）。`;
    return renderManage();
  }
  if (act === 'queue-asr-work') {
    await api('admin/asr/queue', { work_id: id });
    $('alert').textContent = '已提交本片双模态字幕重校准任务（large-v3-turbo + 画面硬字幕 OCR + 3B 语义修正），后台约 1–2 分钟内完成并自动刷新（已人工精校句将永久保留）。';
    return;
  }
  if (act === 'edit-ts-line') {
    editingTsSeg = Number(id);
    const box = $('ts_lines_box');
    if (box && activeWork?.transcript) {
      box.innerHTML = renderTranscriptLinesHtml(activeWork.transcript, val('ts_filter_q'), activeWork.can_edit);
      $('ts_edit_inp')?.focus();
    }
    return;
  }
  if (act === 'cancel-ts-line') {
    editingTsSeg = null;
    const box = $('ts_lines_box');
    if (box && activeWork?.transcript) {
      box.innerHTML = renderTranscriptLinesHtml(activeWork.transcript, val('ts_filter_q'), activeWork.can_edit);
    }
    return;
  }
  if (act === 'save-ts-line') {
    if (!activeWork) return;
    const segIdx = Number(id);
    const newText = ($('ts_edit_inp')?.value || '').trim();
    if (!newText) throw Error('台词内容不能为空');
    const r = await api('works/' + encodeURIComponent(activeWork.id) + '/transcript', {
      edits: [{ seg_idx: segIdx, text: newText }],
    }, 'PATCH');
    activeWork.transcript = r.transcript || activeWork.transcript;
    heroCueCache.delete(activeWork.id);
    editingTsSeg = null;
    const box = $('ts_lines_box');
    if (box) box.innerHTML = renderTranscriptLinesHtml(activeWork.transcript, val('ts_filter_q'), activeWork.can_edit);
    $('alert').textContent = '✓ 已保存人工精校台词并同步更新 .vtt 字幕轨与大厅搜词索引（已永久锁定，后台重扫不覆盖）。';
    return;
  }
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
    if ($('u_team')) $('u_team').value = '城市记忆课程演示组';
    applyCrewEntriesToGrid('u_crew_grid', [
      { role: '导演', name: '林晓峰' },
      { role: '摄影', name: '陈思远' },
      { role: 'AIGC/视效', name: '周子涵' },
    ]);
    $('u_reuse').value = '00:01—00:03 展示画面节奏与 AI 场景衔接对比';
    manualKind = true;
    refreshSuggest();
    return;
  }
  if (act === 'do-upload') return doUploadWork();
  if (act === 'pause-upload') { paused = true; return; }
  if (act === 'reload-inbox') return renderInbox();
  if (act === 'pick-course') {
    const [selId, code] = id.split(':');
    if (selId === 'u_reuse_course') {
      if (code && code !== 'C00' && !uploadReuseCourses.includes(code) && uploadReuseCourses.length < 8) {
        uploadReuseCourses.push(code);
        renderReuseCoursePills();
      }
      if ($('u_reuse_course_q')) $('u_reuse_course_q').value = '';
      if ($('u_reuse_course_hits')) $('u_reuse_course_hits').hidden = true;
      return;
    }
    if ($(selId)) {
      $(selId).value = code;
      if (selId === 'u_course') {
        rememberRecentCourse(code);
        manualKind = false;
        if ($('u_course_q')) $('u_course_q').value = '';
        if ($('u_course_hits')) $('u_course_hits').hidden = true;
        refreshSuggest();
      } else if (selId === 'f_course') {
        filters.course = code;
        if ($('f_course_q')) $('f_course_q').value = '';
        if ($('f_course_hits')) $('f_course_hits').hidden = true;
        return renderCatalog(true);
      }
    }
    return;
  }
  if (act === 'del-reuse-course') {
    uploadReuseCourses = uploadReuseCourses.filter(c => c !== id);
    renderReuseCoursePills();
    return;
  }
  if (act === 'ocr-local-file') {
    if (!mainFile) throw Error('请先选择本地视频文件');
    $('progress').hidden = false;
    $('report').textContent = '正在上传主文件以识读片头5秒与片尾演职信息（传完后将直接绑定，发布时免重传）…';
    const uid = await uploadSingleFile(mainFile, 'main', (done, total) => {
      $('progress').value = Math.floor((done / total) * 100);
    });
    boundUpload = { id: uid, filename: mainFile.name, size: mainFile.size, suggested_title: cleanTitleFromFilename(mainFile.name) };
    mainFile = null;
    applyBoundUploadUI();
    return handleAct('ocr-bound-upload', uid);
  }
  if (act === 'seek-clip') {
    const [sMs, eMs] = id.split(':').map(Number);
    const el = $('workMediaEl');
    if (el && Number.isFinite(sMs)) {
      el.currentTime = sMs / 1000;
      el.play().catch(() => {});
      if (Number.isFinite(eMs) && eMs > sMs) {
        const stopAt = eMs / 1000;
        const onTime = () => {
          if (el.currentTime >= stopAt) { el.pause(); el.removeEventListener('timeupdate', onTime); }
        };
        el.addEventListener('timeupdate', onTime);
      }
    }
    return;
  }
  if (act === 'grab-in' || act === 'grab-out') {
    const el = $('workMediaEl');
    if (!el) throw Error('当前媒体尚未就绪');
    const sec = Math.round(el.currentTime * 10) / 10;
    $(act === 'grab-in' ? 'cl_start' : 'cl_end').value = sec;
    return;
  }
  if (act === 'add-clip') {
    if (!activeWork) return;
    const s = Math.round(Number(val('cl_start')) * 1000);
    const e = Math.round(Number(val('cl_end')) * 1000);
    const lbl = val('cl_label').trim();
    if (!Number.isFinite(s) || !Number.isFinite(e) || s < 0 || e <= s || !lbl) {
      throw Error('请填写合法的起止秒数（入点 < 出点）及片段说明');
    }
    const next = [...(activeWork.clips || []), { start_ms: s, end_ms: e, label: lbl, teaching_point: val('cl_tp') || '', track: 'picture' }];
    await api('works/' + encodeURIComponent(id) + '/clips', { clips: next });
    return openWorkDetail(id);
  }
  if (act === 'del-clip') {
    if (!activeWork) return;
    const idx = Number(id);
    const next = (activeWork.clips || []).filter((_, i) => i !== idx);
    await api('works/' + encodeURIComponent(activeWork.id) + '/clips', { clips: next });
    return openWorkDetail(activeWork.id);
  }
  if (act === 'ocr-bound-upload') {
    $('report').textContent = '正在识读片头片尾字幕并自动脱敏提取导演、编剧、指导教师…';
    const r = await api('uploads/' + encodeURIComponent(id) + '/extract-credits', {});
    const ex = r.extracted || {};
    if (ex.title && !val('u_title').trim()) $('u_title').value = ex.title;
    if (ex.instructor) $('u_instructor').value = ex.instructor;
    if (ex.team_members && ex.team_members.length) {
      applyCrewEntriesToGrid('u_crew_grid', ex.team_members);
    } else {
      const fb = [];
      if (ex.director) fb.push({ role: '导演', name: ex.director });
      if (ex.screenwriter) fb.push({ role: '编剧', name: ex.screenwriter });
      if (fb.length) applyCrewEntriesToGrid('u_crew_grid', fb);
    }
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
    if (res.pii_locked) {
      $('alert').textContent = `🛡️ 敏感隐私防火墙已自动保护：${res.pii_summary}，该作品已切换为「仅内部归档留存（目录隐藏）」。`;
    }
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
    $('alert').textContent = '已清理该未入库暂存文件并释放本地 NAS 空间。';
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
    if (res.pii_locked) {
      $('alert').textContent = `🛡️ 敏感隐私防火墙已自动保护：${res.pii_summary}，该作品已切换为「仅内部归档留存（目录隐藏）」。`;
    }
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
      ? '已彻底物理删除该作品并释放本地 NAS 磁盘空间。'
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
      '<div class="stack"><div class="notice">清空回收站将彻底删除其中所有已删作品的原片与附件，释放本地 NAS 磁盘空间且不可恢复。</div>' +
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
      team_name: val('e_team').trim(),
      instructor: val('e_instructor').trim(),
      team_members: collectCrewMembers('e_crew_grid'),
      tags,
      reuse_note: val('e_reuse').trim(),
      access_level: val('e_access'),
    }, 'PATCH');
    $('modal').close();
    $('alert').textContent = '已保存分类修订，并同步更新本地 NAS 目录内脱机 metadata.json。';
    return gotoPage(page);
  }
  if (act === 'toggle-hide') {
    const target = items.find(x => x.id === id) || activeWork;
    const nextState = target?.visibility_state === 'hidden' ? 'published' : 'hidden';
    await api('works/' + encodeURIComponent(id), { visibility_state: nextState, reason: '后台巡检调整可见状态' }, 'PATCH');
    if ($('modal').open) $('modal').close();
    $('alert').textContent = nextState === 'hidden' ? '已下架隐藏（本地 NAS 原片与档案完整保留）。' : '已恢复院内上架。';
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
  try { await handleAct(b.dataset.act, b.dataset.id || '', b); }
  catch (err) { tip(err); }
  finally { if (b.isConnected) b.disabled = false; }
});

document.addEventListener('input', e => {
  const t = e.target;
  if (t.id === 'q') {
    filters.q = t.value;
    clearTimeout(queryTimer);
    queryTimer = setTimeout(() => renderCatalog(true).catch(tip), 180);
  } else if (t.id === 'ts_filter_q') {
    const box = $('ts_lines_box');
    if (box && activeWork?.transcript) {
      box.innerHTML = renderTranscriptLinesHtml(activeWork.transcript, t.value, activeWork.can_edit);
    }
  } else if (t.id === 'u_tags') {
    manualTags = true;
  } else if (t.id === 'u_course_q') {
    const cur = val('u_course') || 'C00';
    $('u_course').innerHTML = courseOpts(cur, '', t.value, '');
    renderFuzzyCourseHits(t.value, 'u_course_hits', 'u_course', '');
  } else if (t.id === 'u_reuse_course_q') {
    renderFuzzyCourseHits(t.value, 'u_reuse_course_hits', 'u_reuse_course', '');
  } else if (t.id === 'f_course_q') {
    $('f_course').innerHTML = courseOpts(filters.course || '', '全部专业课程', t.value, filters.curriculum || '');
    renderFuzzyCourseHits(t.value, 'f_course_hits', 'f_course', filters.curriculum || '');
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
  else if (t.id === 'u_origin') { syncOriginGuard(); }
  else if (t.id === 'u_keep_ctx') { keepUploadCtx = Boolean(t.checked); }
  else if (t.id === 'u_ai') { syncAiExtra(); }
  else if (t.id === 'u_kind') { manualKind = true; }
  else if (t.id === 'u_course') { rememberRecentCourse(t.value); manualKind = false; refreshSuggest(); }
  else if (t.id === 'u_main') {
    applySelectedMainFile(t.files[0] || null);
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

function applySelectedMainFile(file) {
  mainFile = file || null;
  if (mainFile) {
    boundUpload = null;
    if ($('u_title') && !val('u_title').trim()) {
      const cleaned = cleanTitleFromFilename(mainFile.name);
      if (cleaned) $('u_title').value = cleaned;
    }
    const isVid = /\.(mp4|mov|m4v|mkv|webm|avi|mpg|mpeg|vob|flv|f4v|wmv|ts|m2ts|mts|rmvb)$/i.test(mainFile.name);
    if ($('u_main_label')) {
      $('u_main_label').innerHTML =
        `<b>已选主文件：</b>${html(mainFile.name)} · ${fmtSize(mainFile.size)} ` +
        (isVid ? btn('ocr-local-file', '先识读片头5秒/片尾预填演职', 'mini solid') : '');
    }
  } else if ($('u_main_label')) {
    $('u_main_label').textContent = '未选择主文件';
  }
  refreshSuggest();
}

document.addEventListener('dragover', e => {
  const dz = e.target.closest?.('#u_dropzone');
  if (!dz) return;
  e.preventDefault();
  dz.classList.add('dragover');
});
document.addEventListener('dragleave', e => {
  const dz = e.target.closest?.('#u_dropzone');
  if (dz && !dz.contains(e.relatedTarget)) dz.classList.remove('dragover');
});
document.addEventListener('drop', e => {
  const dz = e.target.closest?.('#u_dropzone');
  if (!dz) return;
  e.preventDefault();
  dz.classList.remove('dragover');
  const f = e.dataTransfer?.files?.[0];
  if (f) applySelectedMainFile(f);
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

applyWidthMode();
boot().catch(tip);
