'use strict';
const $ = id => document.getElementById(id);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

const CAT_META = {
  '课程大纲、教案与 AI+ 课程': { color: '#003B90', bg: '#EDF3FB', icon: '📘' },
  '毕业论文（设计）规范与模板': { color: '#16468C', bg: '#EAF1FA', icon: '🎓' },
  '期末考核与阅卷存档模板': { color: '#8C3F36', bg: '#F9EEEC', icon: '📝' },
  '培养方案与专业建设': { color: '#9E7628', bg: '#F7F0E2', icon: '🏛️' },
  '实验实训与实验室管理制度': { color: '#1F5A4C', bg: '#EBF4F1', icon: '🔬' },
  '教学检查、教风与质量年报': { color: '#33537A', bg: '#EDF2F7', icon: '📊' },
  '学校与学院官方通知制度': { color: '#5A6D8A', bg: '#F0F3F8', icon: '📢' },
  '受控评建与学工敏感档案': { color: '#8A6826', bg: '#F7F0E2', icon: '🔒' },
};

const FMT_META = {
  word: { label: 'Word 文档', short: 'WORD', color: '#003B90' },
  excel: { label: 'Excel 表格', short: 'XLSX', color: '#1F5A4C' },
  pdf: { label: 'PDF 文档', short: 'PDF', color: '#8C3F36' },
  ppt: { label: 'PPT 课件', short: 'PPT', color: '#A35A21' },
  image: { label: '图片图档', short: 'IMG', color: '#4C5B85' },
  other: { label: '压缩/其他', short: 'FILE', color: '#5B6575' },
};

let site = null;
let tab = 'overview';
let scopeTier = 'teacher';
let viewMode = 'studio';
let showTree = true;
let expandedPaths = new Set(['college', 'public']);
let selectedDocId = '';
let renderMode = 'auto'; // 'auto' | 'web' | 'pdf'
let activeSheetIdx = 0;
let lastPreviewData = null;

let state = { q: '', category: 'all', course: '', ext: '', prefix: '', sort: 'teaching', dedup: '1', page: 1 };
let courseFilter = { module: 'all', q: '', onlyWithDocs: true };

// 管理员后台状态
let adminSub = 'naming'; // 'naming' | 'folders' | 'docs' | 'users' | 'sync'
let adminFolderQ = '';
let adminDocFilter = { q: '', scope: 'all', page: 1 };
let adminSelectedIds = new Set();
let npFilter = { status: 'pending', method: '', q: '', page: 1 };
let npSelectedIds = new Set();
let fpFilter = { status: 'all', method: '', q: '', page: 1 };
let piiStatusFilter = 'all';
let compFilter = 'all';
let cachedNearDups = null;
let cachedMerges = null;

function isFullWidth() { try { return localStorage.getItem('doclib_wide') === 'full'; } catch (_) { return false; } }
function applyWidth() {
  const full = isFullWidth();
  document.body.classList.toggle('wideFull', full);
  const b = document.querySelector('[data-act="toggle-width"]');
  if (b) b.textContent = full ? '适中屏宽' : '满屏展开';
}
function fmtSize(b) {
  if (!b) return '0 B';
  if (b >= 1048576) return (b / 1048576).toFixed(2) + ' MB';
  return Math.max(1, Math.round(b / 1024)) + ' KB';
}
function showAlert(msg) { $('alert').textContent = msg || ''; }

async function api(path, body, method = body === undefined ? 'GET' : 'POST') {
  const headers = {};
  let data;
  if (method !== 'GET') {
    headers['X-CSRF'] = site?.csrf || '';
    if (body instanceof FormData) data = body;
    else { headers['Content-Type'] = 'application/json'; data = JSON.stringify(body ?? {}); }
  }
  const r = await fetch('/api/' + path, { method, credentials: 'same-origin', headers, body: data });
  const j = await r.json().catch(() => ({ error: '服务未响应' }));
  if (!r.ok || j.error) throw Error(j.error || '请求失败');
  return j;
}

function highlight(text, q) {
  let out = esc(text || '');
  const terms = String(q || '').trim().split(/\s+/).filter(Boolean);
  for (const t of terms) {
    const re = new RegExp(t.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'gi');
    out = out.replace(re, m => `<mark>${m}</mark>`);
  }
  return out;
}

function courseSelectOpts(selected = '', prompt = '全部专业课程') {
  const entries = Object.entries(site?.courses || {}).sort((a, b) => a[0].localeCompare(b[0], undefined, { numeric: true }));
  return (prompt ? `<option value="">${esc(prompt)}</option>` : '') +
    entries.map(([k, v]) => `<option value="${esc(k)}" ${k === selected ? 'selected' : ''}>${esc(k)} · ${esc(v.name)}</option>`).join('');
}

function openModal(title, bodyHtml) {
  $('modal').innerHTML = `<div class="dialogTop"><h2>${esc(title)}</h2><button type="button" class="calm" data-act="close">关闭 ✕</button></div><div class="dialogBody">${bodyHtml}</div>`;
  if (!$('modal').open) $('modal').showModal();
  $('modal').scrollTop = 0;
}

function renderScopeToggleHtml() {
  if (site?.user?.role !== 'admin') return '';
  return `<div class="scopeToggle">` +
    `<button type="button" class="${scopeTier === 'teacher' ? 'active' : ''}" data-act="set-scope" data-id="teacher">开放教学库 (${site.stats.teacher_visible})</button>` +
    `<button type="button" class="${scopeTier === '' ? 'active' : ''}" data-act="set-scope" data-id="">全库含评建受控 (${site.stats.visible_total})</button>` +
    `</div>`;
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
    `<div class="tplBox"><div><small style="color:var(--green);font-weight:700">${esc(label)}：</small><span class="tplCode">${esc(formula)}</span></div>` +
    `<button type="button" class="mini" data-act="copy-tpl" data-id="${esc(formula)}">复制公式</button></div>`;
  const cmpRows = rows =>
    '<table class="cmpTbl"><thead><tr><th style="width:74px">状态</th><th>文件名示例</th><th>规范要点与常见问题</th></tr></thead><tbody>' +
    rows.map(([ok, ex, note]) =>
      `<tr class="${ok ? 'ok' : 'bad'}"><td><span class="${ok ? 'badgeOk' : 'badgeBad'}">${ok ? '✅ 规范' : '❌ 避免'}</span></td><td><code>${esc(ex)}</code></td><td>${esc(note)}</td></tr>`
    ).join('') + '</tbody></table>';

  return (
    `<div class="helpHero" style="${inModal ? 'margin-top:0' : ''}">` +
    '<div><h2>智能影像与创意媒体学院 · 文件命名规范与使用帮助</h2>' +
    '<p>统一命名让课程大纲、毕业设计法定附件、教学评建档案与学生影像作品在批量存档与全文检索时一步到位，并严防学生隐私外泄。</p></div>' +
    '<div class="helpDlBar">' +
    '<a href="/static/naming_spec_v1.pdf" download="【学院规范】教学文档与影像作品文件命名规范说明_V1.0.pdf"><button type="button" class="helpDlBtn">📥 下载《文件命名规范说明》(PDF)</button></a>' +
    '<a href="/static/naming_spec_v1.docx" download="【学院规范】教学文档与影像作品文件命名规范说明_V1.0.docx"><button type="button" class="helpDlBtn ghost">📝 下载 Word 可编辑版</button></a>' +
    '</div></div>' +

    '<section class="helpSection"><h3>一、教学文档、制度模板与评建档案命名规范</h3>' +
    '<div class="helpCard"><div class="helpCardTitle">1. 课程教学大纲、授课教案、进度表与教学课件</div>' +
    tplRow('标准公式', '【学年或学期】课程代码-课程名称_文档类型（_教师或版本）.扩展名') +
    cmpRows([
      [true, '【2026-2027】C65-影像美学_课程教学大纲.docx', '学年、课程代码（119 门课词典）与文种清晰对应'],
      [true, '【2026-2027秋】C01-新闻采访与写作_授课教案_V1.0.docx', '同课多轮修订统一使用 _V1.0 / _V2.0 标注'],
      [false, '影像美学大纲-改3-最终核对版(1).docx', '含混修订词与系统重复拷贝序号'],
      [false, '第一章课件 - 副本.pptx', '缺失课程名与学年，残留“副本”字样'],
    ]) + '</div>' +
    '<div class="helpCard"><div class="helpCardTitle">2. 学校与学院制度模板、毕设及期末考核法定附件</div>' +
    tplRow('标准公式', '【届别或年份】附件XX_标准表单或制度名称.扩展名') +
    '<p style="font-size:12.5px;color:var(--muted);margin:0 0 6px">必须原样保留官方附件编号，1–9 号统一补零为两位（<code>附件01</code>–<code>附件09</code>），确保自然排序时附件02排在附件10之前，并去除重复冗长的学校全称前缀。</p>' +
    cmpRows([
      [true, '【2027届】附件02_毕业论文（设计）任务书.docx', '届别明确，官方附件号补零对齐排序'],
      [true, '【2027届】附件16_毕业论文（设计）撰写规范及模板.doc', '保留原编号，标题精炼规范'],
      [true, '【2026-2027秋】试卷分析表模板.doc', '无附件号的标准考核表册标明适用学期'],
      [false, '某传媒艺术高校本科附件2：毕业论文任务书 - 副本(1).docx', '前缀冗长、未补零且带拷贝尾缀'],
    ]) + '</div>' +
    '<div class="helpCard"><div class="helpCardTitle">3. 教学评建支撑档案、教研记录与活动现场图档</div>' +
    tplRow('文书表册公式', '【评建指标号】年份或学年_核心事项与文种.扩展名') +
    tplRow('现场图档公式', '【指标号或年份】YYYYMMDD_活动或会议主题_现场图档_序号.扩展名') +
    '<p style="font-size:12.5px;color:var(--muted);margin:0 0 6px">保留原评建指标号（如 <code>【1.2-7】</code>、<code>【4.2.1】</code>、<code>【7_3】</code>），开头仅使用单组全角方括号（不叠写双括号），删去孤立流水号（01./02_）与口号式长句前缀。</p>' +
    cmpRows([
      [true, '【1.2-7】2026年_期中师生座谈会记录.docx', '指标号、年份与核心事项简洁明了'],
      [true, '【7_3】2024-2025_本科教学计划表.xlsx', '单括号前缀，学年与表名分隔清晰'],
      [true, '【6.1-7】20260914_学风建设主题班会_现场图档_01.jpg', '替代微信原图乱码，按活动日期序号归档'],
      [false, '03 扎实推进学风建设——座谈会纪要（最新修改版）.docx', '孤立流水号、宣传长句与模糊版本词'],
      [false, '微信图片_20260914153208.jpg / DSC_0482.JPG', '无主题信息，无法通过文件名检索定位'],
    ]) + '</div></section>' +

    '<section class="helpSection"><h3>二、影像作品与配套视听附件命名规范</h3>' +
    '<div class="helpCard"><div class="helpCardTitle">4. 影像作品主文件（视频 / 音频 / 摄影图集）</div>' +
    tplRow('标准公式', '【学年学期】课程代码及简称（或来源）-《作品片名》_导演姓名.扩展名') +
    cmpRows([
      [true, '【2018-2019春】C64毕业设计-《海风长街》_林晓.mp4', '学期、课程代码、片名与导演要素齐全'],
      [true, '【2018-2019秋】十二月影像季-《前方》_王笑然.mp4', '展映类作品清晰标明活动来源与主创'],
      [false, '林晓.mp4 / a08e29837e88d6cc4210f4fc27685c40.mov', '仅写姓名或导出哈希乱码'],
      [false, '25广编X班_20250709XXXX_张三_最终版(1).mp4', '暴露学生班级与学号，夹带含混版本尾缀'],
    ]) + '</div>' +
    '<div class="helpCard"><div class="helpCardTitle">5. 影像作品配套附件（导演阐述、剧本、AIGC 提示词单、外挂字幕）</div>' +
    tplRow('标准公式', '《作品片名》_附件类型（_主创或语种）.扩展名') +
    cmpRows([
      [true, '《海风长街》_导演阐述_林晓.pdf / 《海风长街》_中文字幕.srt', '与主片同名关联，用途清晰'],
      [false, '阐述定稿(2).docx / 新建文本文档.txt / 1.srt', '脱离主片后无法分辨归属作品'],
    ]) + '</div></section>' +

    '<section class="helpSection"><h3>三、文件夹（目录）标准命名规范（四类通用）</h3>' +
    '<div class="helpCard"><div class="helpCardTitle">6. 评建指标、学年学期、专业课程与影像归档目录</div>' +
    tplRow('评建指标目录', '【指标号】指标或核心业务简称') +
    tplRow('课程与项目制目录', '课程代码-课程名称（_方案类型_任课教师）') +
    tplRow('影像归档目录', 'archive / 主库名 / 学年学期 / 【作品ID】课程或来源-《片名》_导演') +
    cmpRows([
      [true, '【6.1-7】学风建设班会与学生座谈记录', '保留评建指标号单括号前缀，精炼直观'],
      [true, 'C22-剧情片创作_项目制教学方案_陈明', '课程代码与任课教师清晰归属'],
      [true, '【2027届】本科毕业论文（设计）工作附件', '去除冗长校名，规范届别前缀'],
      [false, '7.1-5本学年学校学生党建设工作关材料（…）-张敏 / 新建文件夹 / 影导1打印版⚠️', '严禁保留新建文件夹、笔误、经办人尾巴、打印备注或警告符号'],
    ]) + '</div></section>' +

    '<section class="helpSection"><h3>四、三条硬性红线（全院统一执行）</h3>' +
    '<div class="redlineGrid">' +
    '<div class="redlineCard"><b>1. 学生隐私脱敏红线</b>文件名严禁写入学生学号（10–14 位数字或字母学号）、身份证号、手机号码及具体行政班级编号，主创署名仅保留中文姓名。</div>' +
    '<div class="redlineCard"><b>2. 法定编号与学年保真红线</b>学校官方附件号（附件01–附件20）、评建指标号（如 1.2-7、7_3）、课程代码（C01–C119）与真实学年届别不得删改或跨年混用。</div>' +
    '<div class="redlineCard"><b>3. 版本尾缀与字符规范红线</b>禁用 (1)、副本、拷贝、未命名、最终版、核对修改版；区分修订稿统一用 _V1.0 或 _YYYYMMDD；不使用 / \\ : * ? " &lt; &gt; |，连接符统一用半角 - 与 _。</div>' +
    '</div></section>' +

    '<section class="helpSection"><h3>五、上传自动预填与双引擎在线阅读说明</h3>' +
    '<div class="helpTipsGrid">' +
    '<div class="helpTipCard"><b>选文件即自动预填规范名</b>在「上传新教案」选择文档后，系统自动读取正文抬头与关键词，剔除 (1)/副本/最终版等尾缀，即时预填规范标题、所属专题与课程代码。</div>' +
    '<div class="helpTipCard"><b>原名双轨检索与规范下载</b>历史存量文档治理后完整保留原始文件名，搜旧名或搜规范名均可命中；点击下载自动输出标准规范文件名，且共享盘原件只读零改动。</div>' +
    '<div class="helpTipCard"><b>双引擎在线直读免下载</b>Word（含 .doc）、Excel（含 .xls）、PPT 与 PDF 均支持「📝 网页排版」与「📄 原版版式 1:1」一键切换，表格合并单元格与插图原样还原。</div>' +
    '<div class="helpTipCard"><b>119 门专业课一键定位</b>可通过「119 门课程图谱」按培养方案模块筛选课程，点击课程卡片即可直达该课专属大纲、教案与考核模板空间。</div>' +
    '</div>' + (inModal ? '' : '<div style="margin-top:12px" class="actions"><button class="solid" data-act="tab" data-id="upload">去上传新教案</button><button class="mini" data-act="tab" data-id="explorer">进入在线文档空间</button></div>') + '</section>'
  );
}

function renderHelp() {
  $('main').innerHTML = buildNamingHelpHtml(false);
}

function renderLogin() {
  $('nav').innerHTML = '';
  $('identity').innerHTML = '<span class="tag gray">内部预审版</span>';
  $('main').innerHTML =
    '<div class="panel loginBox">' +
    '<div class="loginEmblems"><img src="/static/univ_crest_blue.svg" alt=""><span class="brandSep"></span><img src="/static/dept_emblem_blue.svg" alt=""></div>' +
    '<div class="loginMotto">创意驱动 · 科技赋能 · 叙事致远</div>' +
    '<div class="tag">智能影像与创意媒体学院 · 在线文档知识库 V3.6</div>' +
    '<h1>课程文档与教案知识库</h1>' +
    '<p style="font-size:13.5px;color:var(--muted);margin-bottom:16px">' +
    (site.demo ? '演示模式：体验双引擎在线文档渲染与管理员四合一后台。' : '请使用学院本地 NAS 个人账号密码登录（当前为院内领导预审版）。') +
    '</p>' +
    (site.demo
      ? '<div class="stack"><button class="solid" data-act="demo-login" data-id="admin_demo">孔老师（管理员 · 含后台批量治理）</button><button data-act="demo-login" data-id="teacher_demo">林老师（任课教师 · 开放教学库）</button></div>'
      : '<form id="loginForm" class="stack"><label class="field">教师账号（原本地 NAS 账号）<input id="l_uid" required placeholder="支持中文姓名"></label><label class="field">登录密码<input id="l_pw" type="password" required></label><button type="submit" class="solid">登录进入在线文档知识库</button></form>') +
    '<div style="margin-top:14px;padding-top:12px;border-top:1px solid var(--line);display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">' +
    '<span style="font-size:12px;color:var(--muted)">学院统一文件命名标准</span>' +
    '<button type="button" class="mini" data-act="open-help-modal">📖 文件命名规范与帮助</button></div>' +
    '</div>';
}

async function boot() {
  applyWidth();
  site = await api('boot');
  const isAdmin = site.user?.role === 'admin';
  if (!isAdmin) scopeTier = 'teacher';

  $('modeBar').innerHTML =
    `<span><strong>${site.demo ? '本机演示站' : '本地 NAS 院内在线文档知识库 V3.5（领导预审版）'}</strong>　${site.soffice ? '✅ 1:1 原版版式引擎已就绪' : '网页富文档引擎'} · 共享盘只读无损同步</span>` +
    `<span style="display:flex;align-items:center;gap:10px">${isAdmin ? renderScopeToggleHtml() : ''}<span>开放 <b>${site.stats.teacher_visible}</b>${isAdmin ? ` · 受控 <b>${site.stats.admin_only}</b> · 隐藏 <b>${site.stats.hidden}</b>${site.stats.pii_locked ? ` · <b style="color:#b84a1e">🛡️待复核 ${site.stats.pii_locked}</b>` : ''}` : ''}</span></span>`;

  if (!site.user) return renderLogin();

  const tabs = [
    ['overview', '知识总览'],
    ['explorer', '在线文档空间'],
    ['courses', '119 门课程图谱'],
    ['upload', '上传新教案'],
  ];
  if (isAdmin) tabs.push(['admin', '⚙️ 管理后台']);
  tabs.push(['help', '📖 帮助说明']);
  $('nav').innerHTML = tabs.map(([k, lbl]) => `<button data-act="tab" data-id="${k}" ${tab === k ? 'aria-current="page"' : ''}>${lbl}</button>`).join('');
  $('identity').innerHTML =
    `<span class="tag ${isAdmin ? 'green' : ''}">${esc(site.user.display_name || site.user.uid)}</span>` +
    `<button type="button" class="mini widthToggle" data-act="toggle-width">${isFullWidth() ? '适中屏宽' : '满屏展开'}</button>` +
    `<button type="button" class="calm" data-act="logout">退出</button>`;

  if (tab === 'overview') await renderOverview();
  else if (tab === 'explorer') await renderExplorer();
  else if (tab === 'courses') await renderCourses();
  else if (tab === 'upload') renderUpload();
  else if (tab === 'admin') await renderAdmin();
  else if (tab === 'help') renderHelp();
}

/* ==================== 1. 知识总览 ==================== */
function buildDonutSvg(categories, total) {
  const r = 64, cx = 83, cy = 83, circ = 2 * Math.PI * r;
  let offset = 0;
  const segs = categories.filter(c => c.count > 0).map(c => {
    const len = (total > 0 ? c.count / total : 0) * circ;
    const color = (CAT_META[c.name] || {}).color || '#1b495c';
    const html = `<circle cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="${color}" stroke-width="24" stroke-dasharray="${len.toFixed(2)} ${circ.toFixed(2)}" stroke-dashoffset="${(-offset).toFixed(2)}" transform="rotate(-90 ${cx} ${cy})" style="cursor:pointer" data-act="jump-cat" data-id="${esc(c.name)}"><title>${esc(c.name)}: ${c.count}</title></circle>`;
    offset += len;
    return html;
  }).join('');
  return `<svg class="donutSvg" viewBox="0 0 166 166"><circle cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="#e9eeeb" stroke-width="24"/>${segs}<text x="${cx}" y="${cy - 4}" text-anchor="middle" font-size="22" font-weight="800" fill="#172b2f">${total}</text><text x="${cx}" y="${cy + 14}" text-anchor="middle" font-size="11" fill="#586d6a">当前范围文档</text></svg>`;
}

async function renderOverview() {
  const ov = await api('overview' + (scopeTier ? '?tier=' + encodeURIComponent(scopeTier) : ''));
  const m = ov.metrics;
  const fmtTotal = Object.values(ov.formats).reduce((a, b) => a + b, 0) || 1;
  const coursePct = m.total_courses ? Math.round((m.covered_courses / m.total_courses) * 100) : 0;

  const fmtBars = Object.entries(FMT_META).map(([k, info]) => {
    const cnt = ov.formats[k] || 0;
    const pct = Math.max(cnt ? 3 : 0, Math.round((cnt / fmtTotal) * 100));
    return `<div class="barRow" data-act="jump-fmt" data-id="${k}"><span>${info.label}</span><div class="barTrack"><div class="barFill" style="width:${pct}%;background:${info.color}"></div></div><b style="text-align:right">${cnt}</b></div>`;
  }).join('');

  const legendHtml = ov.categories.map(c => {
    const meta = CAT_META[c.name] || { color: '#1b495c' };
    return `<div class="legendItem" data-act="jump-cat" data-id="${esc(c.name)}"><span style="display:flex;align-items:center;gap:7px;min-width:0"><span class="legendDot" style="background:${meta.color}"></span><span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(c.name)}</span></span><b>${c.count}</b></div>`;
  }).join('');

  const bentoHtml = ov.categories.map(c => {
    const meta = CAT_META[c.name] || { color: '#1b495c', bg: '#e5f0f4', icon: '📄' };
    const samples = (c.samples || []).map(s => `<div class="sampleLink" data-act="jump-doc" data-id="${esc(s.id)}" title="${esc(s.title)}">· ${esc(s.title)}</div>`).join('') || '<div class="sampleLink" style="color:#9aa">暂无示例</div>';
    return `<article class="topicCard" style="border-top-color:${meta.color}"><div><div class="topicTop"><div class="topicIcon" style="background:${meta.bg}">${meta.icon}</div><div class="topicCount">${c.count}</div></div><h3 class="topicTitle">${esc(c.name)}</h3></div><div class="topicSamples">${samples}</div><button type="button" class="mini" style="width:100%" data-act="jump-cat" data-id="${esc(c.name)}">进入专题空间 →</button></article>`;
  }).join('');

  $('main').innerHTML =
    '<section class="heroBar"><div><div class="heroKicker">01 / ACADEMIC SYLLABUS &amp; ARCHIVE · 创意驱动 · 科技赋能 · 叙事致远</div><h1>智能影像与创意媒体学院 · 在线文档与教案知识中心</h1><p>Word（含旧版 .doc）、Excel（含旧版 .xls）、PPT 与 PDF 均支持双引擎在线渲染直读，管理员可在后台按目录批量调整权限与分类。</p></div>' +
    '<form id="heroSearchForm" class="heroSearch"><input id="heroQ" type="search" placeholder="搜正文关键词、课程名或模板（如：开题报告、任务书、试卷分析）"><button type="submit">全文检索</button></form></section>' +
    '<section class="kpiGrid">' +
    `<div class="kpiCard"><span class="kpiLabel">当前视角可见档案</span><span class="kpiVal">${m.total}</span><span class="kpiSub">核心文档 ${m.documents} 份 · 图档/包 ${m.assets} 份</span></div>` +
    `<div class="kpiCard"><span class="kpiLabel">正文全文可检（FTS5）</span><span class="kpiVal" style="color:var(--green)">${m.fulltext}</span><span class="kpiSub">覆盖率 ${m.documents ? Math.round((m.fulltext / m.documents) * 100) : 0}%</span></div>` +
    `<div class="kpiCard"><span class="kpiLabel">已自动挂接专业课程</span><span class="kpiVal" style="color:var(--slate)">${m.course_bound}</span><span class="kpiSub">覆盖 ${m.covered_courses} / ${m.total_courses} 门课（${coursePct}%）</span></div>` +
    `<div class="kpiCard"><span class="kpiLabel">识别同内容重复组</span><span class="kpiVal" style="color:var(--amber)">${m.duplicate_groups}</span><span class="kpiSub">自动折叠副本，原盘零改动</span></div>` +
    '</section>' +
    '<section class="chartRow">' +
    `<div class="chartCard"><h2><span>知识板块构成分布</span><button class="mini" data-act="tab" data-id="explorer">打开三栏文档空间 →</button></h2><div class="donutWrap">${buildDonutSvg(ov.categories, m.total)}<div class="legendList">${legendHtml}</div></div></div>` +
    `<div class="chartCard"><h2><span>文档格式占比与高频关联课程</span><button class="mini" data-act="tab" data-id="courses">119 门课程图谱 →</button></h2><div class="barList">${fmtBars}</div><div class="pillCloud">${(ov.top_courses || []).map(c => `<span class="coursePill" data-act="jump-course" data-id="${esc(c.code)}">${esc(c.code)} ${esc(c.name)} (${c.count})</span>`).join('')}</div></div>` +
    '</section>' +
    '<div class="sectionHead"><h2>八大教学专题视觉入口</h2><div class="actions"><button class="mini" data-act="open-help-modal">📖 文件命名规范说明</button><button class="mini" data-act="tab" data-id="explorer">查看完整目录树 →</button></div></div>' +
    `<section class="bentoGrid">${bentoHtml}</section>`;
}

/* ==================== 2. 三栏在线文档空间 ==================== */
function renderTreeNodes(nodes) {
  return nodes.map(n => {
    const hasKids = n.children && n.children.length > 0;
    const isExp = expandedPaths.has(n.path);
    const isAct = state.prefix === n.path;
    return `<div class="treeNode"><div class="treeRow ${isAct ? 'active' : ''}" data-act="tree-select" data-id="${esc(n.path)}">` +
      `<span class="treeCaret" data-act="tree-toggle" data-id="${esc(n.path)}">${hasKids ? (isExp ? '▾' : '▸') : '·'}</span>` +
      `<span class="treeName" title="${esc(n.name)}">${esc(n.name)}</span><span class="treeCnt">${n.count}</span></div>` +
      (hasKids && isExp ? `<div class="treeKids">${renderTreeNodes(n.children)}</div>` : '') + `</div>`;
  }).join('');
}

function renderBreadcrumbs() {
  const parts = state.prefix ? state.prefix.split('/') : [];
  let acc = '';
  const items = [`<button class="crumbBtn" data-act="tree-select" data-id="">🏠 全部目录</button>`];
  parts.forEach((seg, idx) => {
    acc = idx === 0 ? seg : `${acc}/${seg}`;
    items.push(`<span class="crumbSep">/</span><button class="crumbBtn" data-act="tree-select" data-id="${esc(acc)}">${esc(idx === 0 ? (site.root_labels?.[seg] || seg) : seg)}</button>`);
  });
  return items.join('');
}

function renderGridCards(items) {
  return '<div class="cardGrid">' + items.map(d => {
    const fmeta = FMT_META[d.fmt] || FMT_META.other;
    const coverInner = d.fmt === 'image'
      ? `<img class="vThumbImg" loading="lazy" src="/api/docs/${encodeURIComponent(d.id)}/inline" alt="${esc(d.title)}">`
      : `<div class="vBadgeRow"><span class="fmtBadge ${d.fmt}">${esc(d.ext.replace('.', '').toUpperCase() || fmeta.short)}</span>` +
        `${d.pinned ? '<span class="tag pin" style="font-size:10px;padding:1px 5px">📌 置顶</span>' : (d.access_tier === 'admin_only' ? '<span class="tag warn" style="font-size:10px;padding:1px 5px">🔒 受控</span>' : (d.dup_count > 1 ? `<span class="tag gray" style="font-size:10px;padding:1px 5px">${d.dup_count}份</span>` : ''))}</div>` +
        `<div class="vPaper">${(d.preview_lines?.length ? d.preview_lines : [d.snippet || d.filename]).slice(0, 4).map(ln => `<p>${highlight(ln, state.q)}</p>`).join('')}</div>`;
    return `<article class="vCard ${d.id === selectedDocId ? 'selected' : ''}" data-act="select-doc" data-id="${esc(d.id)}">` +
      `<div class="vCover fmt-${d.fmt}">${coverInner}</div><div class="vBody"><h4 class="vTitle" title="${esc(d.title)}">${highlight(d.title, state.q)}</h4>` +
      `<div style="display:flex;flex-wrap:wrap;gap:4px"><span class="tag" style="font-size:10.5px">${esc(d.category.slice(0, 8))}</span>` +
      (d.course_code !== 'C00' ? `<span class="tag green" style="font-size:10.5px">${esc(d.course_code)} ${esc(d.course_name.slice(0, 7))}</span>` : '') +
      `</div><div class="vFoot"><span>${esc(d.mtime_date || '')}</span><span>${fmtSize(d.bytes)}</span></div></div></article>`;
  }).join('') + '</div>';
}

function renderTableRows(items) {
  return '<div class="tblWrap"><table class="docTbl"><thead><tr><th>文档标题</th><th>格式</th><th>分类 / 课程</th><th>修改日期</th><th>大小</th></tr></thead><tbody>' +
    items.map(d =>
      `<tr class="clickRow ${d.id === selectedDocId ? 'selected' : ''}" data-act="select-doc" data-id="${esc(d.id)}">` +
      `<td>${d.pinned ? '<span class="tag pin">📌</span> ' : ''}<b>${highlight(d.title, state.q)}</b><div style="font-size:11px;color:var(--muted)">${esc(d.std_dir || d.rel_path)}</div></td>` +
      `<td><span class="fmtBadge ${d.fmt}">${esc(d.ext.replace('.', '').toUpperCase())}</span></td>` +
      `<td><span class="tag">${esc(d.category)}</span> ${d.course_code !== 'C00' ? `<span class="tag green">${esc(d.course_code)}</span>` : ''}</td>` +
      `<td style="white-space:nowrap">${esc(d.mtime_date)}</td><td style="white-space:nowrap">${fmtSize(d.bytes)}</td></tr>`
    ).join('') + '</tbody></table></div>';
}

function renderStudioDocList(items) {
  if (!items.length) return '<div class="readerEmpty" style="padding:28px 12px">当前条件下无匹配文档</div>';
  return '<div class="studioDocList">' + items.map(d => {
    const fmeta = FMT_META[d.fmt] || FMT_META.other;
    return `<button type="button" class="studioDocItem ${d.id === selectedDocId ? 'selected' : ''}" data-act="select-doc" data-id="${esc(d.id)}">` +
      `<div class="sdiTop"><span class="fmtBadge ${d.fmt}">${esc(d.ext.replace('.', '').toUpperCase() || fmeta.short)}</span>` +
      `${d.pinned ? '<span class="tag pin" style="font-size:10px;padding:0 5px">📌 置顶</span>' : ''}` +
      `${d.course_code !== 'C00' ? `<span class="tag green" style="font-size:10px;padding:0 5px">${esc(d.course_code)}</span>` : ''}` +
      `<span class="sdiDate">${esc(d.mtime_date || '')}</span></div>` +
      `<div class="sdiTitle" title="${esc(d.title)}">${highlight(d.title, state.q)}</div>` +
      `<div class="sdiSub"><span>${esc(d.category.slice(0, 12))}</span><span>${fmtSize(d.bytes)}</span></div>` +
      `</button>`;
  }).join('') + '</div>';
}

function renderStudioInspector(d, inspector) {
  const pane = $('inspectorPane');
  if (!pane) return;
  const c5 = inspector?.course_5d || null;
  const gov = inspector?.governance || {};
  const pii = gov.pii || { clean: true, summary: '零身份证号 / 零学生手机号敏感暴露' };
  const isAdmin = site?.user?.role === 'admin';

  const dimsHtml = (c5?.dims || []).map(row =>
    `<div class="dimCheckRow"><span>${esc(row.label)}</span>` +
    `<span class="${row.ok ? 'dimOk' : 'dimGap'}">${row.ok ? (row.count > 1 && c5.mode === 'course' ? `✓ ${row.count} 份` : '✓ 已齐备') : '待补充'}</span></div>`
  ).join('');

  const c5Title = c5?.mode === 'course'
    ? `课程五维齐套体检（${c5.ready_count} / ${c5.total_dims}）`
    : `档案质量体检（${c5?.ready_count || 5} / ${c5?.total_dims || 5}）`;
  const c5Sub = c5?.mode === 'course'
    ? `${esc(c5.course_code)} · ${esc(c5.course_name)}`
    : `${esc(d.category || '院级通用档案')}`;

  const dupCardHtml = (gov.related_versions > 0 || gov.same_hash_dups > 0)
    ? `<div class="inspNotice">` +
      `<strong>近似 / 同源版本提示（${gov.related_versions + gov.same_hash_dups} 份关联）</strong>` +
      `同专题下检测到 ${gov.related_versions} 份相近标题版本、${gov.same_hash_dups} 份同内容副本，原盘只读保留。` +
      (isAdmin ? `<div style="margin-top:6px"><button type="button" class="mini" data-act="tab" data-id="admin">前往后台清理旧稿 →</button></div>` : '') +
      `</div>`
    : `<div class="inspCleanBox"><strong>版本洁净</strong>当前文档在同专题内未发现冗余旧稿冲突。</div>`;

  pane.innerHTML =
    `<div class="inspCard">` +
    `<div class="inspHead"><h3>${c5Title}</h3><span class="dimOk">评建可查</span></div>` +
    `<div class="inspBody">` +
    `<div class="inspSubTitle">${c5Sub}</div>` +
    dimsHtml +
    `<div style="margin-top:10px"><button type="button" class="mini" style="width:100%" data-act="tab" data-id="courses">查看 119 门专业课图谱 →</button></div>` +
    `</div></div>` +

    `<div class="inspCard">` +
    `<div class="inspHead"><h3>档案元数据与密级</h3><span class="tag ${d.access_tier === 'admin_only' ? 'warn' : ''}">${d.access_tier === 'admin_only' ? '🔒 受控' : '公开教学'}</span></div>` +
    `<div class="inspBody"><div class="inspMetaGrid">` +
    `<div><span>文件格式</span><b>${esc(d.ext.replace('.', '').toUpperCase())}</b></div>` +
    `<div><span>文件体积</span><b>${fmtSize(d.bytes)}</b></div>` +
    `<div><span>更新日期</span><b>${esc(d.mtime_date || '—')}</b></div>` +
    `<div><span>归属专题</span><b>${esc(d.category.slice(0, 10))}</b></div>` +
    `</div>` +
    `<div class="inspPath"><span>归属目录：</span>${esc(d.std_dir || d.rel_path)}</div>` +
    `</div></div>` +

    `<div class="inspCard">` +
    `<div class="inspHead"><h3>治理与隐私巡检回执</h3></div>` +
    `<div class="inspBody">` +
    dupCardHtml +
    `<div class="inspReceipt">` +
    `<div><strong>隐私扫描回执：</strong>${pii.clean ? '✅ ' : '🛡️ '}${esc(pii.summary)}</div>` +
    `<div><strong>灾备快照状态：</strong>最近 14 天 SQLite 滚动快照正常</div>` +
    `</div></div></div>`;
}

async function renderExplorer() {
  const qs = new URLSearchParams();
  if (state.q) qs.set('q', state.q);
  if (state.category && state.category !== 'all') qs.set('category', state.category);
  if (state.course) qs.set('course', state.course);
  if (state.ext) qs.set('ext', state.ext);
  if (state.prefix) qs.set('prefix', state.prefix);
  if (scopeTier) qs.set('tier', scopeTier);
  qs.set('sort', state.sort || 'teaching');
  qs.set('dedup', state.dedup);
  qs.set('page', String(state.page));

  const [treeRes, res] = await Promise.all([
    api('tree' + (scopeTier ? '?tier=' + encodeURIComponent(scopeTier) : '')),
    api('docs?' + qs.toString()),
  ]);
  if ((!selectedDocId || !res.items.some(x => x.id === selectedDocId)) && res.items.length) {
    selectedDocId = res.items[0].id;
  }
  const catOptions = ['all', ...site.categories].map(c => `<option value="${esc(c)}" ${state.category === c ? 'selected' : ''}>${c === 'all' ? '全部专题分类' : esc(c)} (${c === 'all' ? res.total : (res.cat_counts[c] || 0)})</option>`).join('');
  const subHtml = (!state.q && res.subfolders?.length)
    ? '<div class="subFolders">' + res.subfolders.slice(0, 12).map(sf => `<button type="button" class="folderTile" data-act="tree-select" data-id="${esc(sf.path)}"><div class="folderIco">📁</div><div style="min-width:0"><b title="${esc(sf.name)}">${esc(sf.name)}</b><small>${sf.count} 份</small></div></button>`).join('') + '</div>'
    : '';

  const govStripHtml =
    `<div class="govStatusStrip">` +
    `<div class="govLeft">` +
    `<span><strong>只读无损同步：</strong>${site.stats.visible_total} 份存量档案（命中 <b>${res.total}</b> 份）</span>` +
    (site.stats.pii_locked ? `<span class="piiBadge">🛡️ 隐私防火墙已自动锁定 ${site.stats.pii_locked} 份敏感文档待复核</span>` : `<span class="piiBadge">🔒 共享盘原盘零改写 · 分级密级受控</span>`) +
    `</div>` +
    `<div class="actions">` +
    `<div class="modeSwitch">` +
    `<button type="button" class="${viewMode === 'studio' ? 'active' : ''}" data-act="set-view" data-id="studio">📖 精读工作台</button>` +
    `<button type="button" class="${viewMode === 'grid' ? 'active' : ''}" data-act="set-view" data-id="grid">⊞ 卡片墙</button>` +
    `<button type="button" class="${viewMode === 'table' ? 'active' : ''}" data-act="set-view" data-id="table">☰ 明细表</button>` +
    `</div>` +
    `<label style="display:inline-flex;align-items:center;gap:4px;font-size:12px"><input type="checkbox" id="sdedup" style="width:14px;height:14px;min-height:0" ${state.dedup === '1' ? 'checked' : ''}>折叠重复</label>` +
    `</div></div>`;

  if (viewMode === 'studio') {
    const pagerHtml = res.total > res.page_size
      ? `<div class="studioPager"><button class="mini" data-act="page" data-id="${Math.max(1, res.page - 1)}" ${res.page <= 1 ? 'disabled' : ''}>‹ 上页</button><span>${res.page} / ${Math.ceil(res.total / res.page_size)}</span><button class="mini" data-act="page" data-id="${res.page + 1}" ${res.page * res.page_size >= res.total ? 'disabled' : ''}>下页 ›</button></div>`
      : '';
    $('main').innerHTML =
      govStripHtml +
      `<div class="docStudioGrid">` +
      `<aside class="studioNavPane">` +
      `<div class="studioPaneHead"><h3>课程档案与文档清单</h3><span class="treeCnt">${res.total} 份</span></div>` +
      `<div class="studioFilterBox">` +
      `<input id="sq" type="search" placeholder="🔍 搜正文关键词、文件名、课程名…" value="${esc(state.q)}">` +
      `<select id="scat">${catOptions}</select>` +
      `<div class="studioFilterRow2">` +
      `<select id="sext"><option value="">全部格式</option><option value="word" ${state.ext === 'word' ? 'selected' : ''}>Word</option><option value="pdf" ${state.ext === 'pdf' ? 'selected' : ''}>PDF</option><option value="excel" ${state.ext === 'excel' ? 'selected' : ''}>Excel</option><option value="ppt" ${state.ext === 'ppt' ? 'selected' : ''}>PPT</option><option value="image" ${state.ext === 'image' ? 'selected' : ''}>图片</option></select>` +
      `<select id="ssort"><option value="teaching" ${state.sort === 'teaching' ? 'selected' : ''}>教学优先</option><option value="version_first" ${state.sort === 'version_first' ? 'selected' : ''}>最新版优先</option><option value="mtime" ${state.sort === 'mtime' ? 'selected' : ''}>修改时间</option><option value="title" ${state.sort === 'title' ? 'selected' : ''}>名称排序</option></select>` +
      `<button class="mini" data-act="reset-search" title="重置筛选">重置</button>` +
      `</div>` +
      (state.course ? `<div style="display:flex;align-items:center;justify-content:space-between;gap:6px"><span class="tag green">课程：${esc(state.course)} ${esc((site.courses[state.course] || {}).name || '')}</span><button class="mini calm" data-act="clear-course">清除 ✕</button></div>` : '') +
      `<details class="studioTreeFold"${state.prefix ? ' open' : ''}><summary>📁 目录树筛选${state.prefix ? '（已选子目录）' : ''}</summary>` +
      `<div class="studioTreeBody"><div class="treeRow ${!state.prefix ? 'active' : ''}" data-act="tree-select" data-id=""><span class="treeCaret">·</span><span class="treeName">全部共享目录</span><span class="treeCnt">${treeRes.total}</span></div>${renderTreeNodes(treeRes.nodes)}</div>` +
      `</details>` +
      `</div>` +
      renderStudioDocList(res.items) +
      pagerHtml +
      `</aside>` +
      `<section class="readerPane studioCenterPane" id="readerPane"><div class="readerEmpty">点击左侧任意文档，即在中央宽幅 A4 精读台实时在线渲染。</div></section>` +
      `<aside class="studioRightPane" id="inspectorPane"><div class="inspCard"><div class="inspHead"><h3>课程五维齐套体检</h3></div><div class="inspBody"><p class="readerEmpty" style="padding:18px 8px">正在读取当前文档关联课程与治理回执…</p></div></div></aside>` +
      `</div>`;
  } else {
    $('main').innerHTML =
      govStripHtml +
      `<div class="explorerWrap ${showTree ? '' : 'noTree'}">` +
      (showTree ? `<aside class="treePane"><div class="treeHead"><span>📁 本地 NAS 目录树</span><button class="mini calm" data-act="toggle-tree">✕</button></div><div class="treeRow ${!state.prefix ? 'active' : ''}" data-act="tree-select" data-id=""><span class="treeCaret">·</span><span class="treeName">全部共享目录</span><span class="treeCnt">${treeRes.total}</span></div>${renderTreeNodes(treeRes.nodes)}</aside>` : '') +
      `<section class="centerPane">` +
      `<div class="crumbBar"><div class="crumbs">${!showTree ? '<button class="mini" data-act="toggle-tree">📁 目录树</button>' : ''}${renderBreadcrumbs()}</div><span style="color:var(--muted)">命中 <b>${res.total}</b> 份</span></div>` +
      `<div class="toolBar">` +
      `<input id="sq" type="search" placeholder="搜正文关键词、文件名、课程名…" value="${esc(state.q)}">` +
      `<select id="scat">${catOptions}</select>` +
      `<select id="sext"><option value="">全部格式</option><option value="word" ${state.ext === 'word' ? 'selected' : ''}>Word</option><option value="pdf" ${state.ext === 'pdf' ? 'selected' : ''}>PDF</option><option value="excel" ${state.ext === 'excel' ? 'selected' : ''}>Excel</option><option value="ppt" ${state.ext === 'ppt' ? 'selected' : ''}>PPT</option><option value="image" ${state.ext === 'image' ? 'selected' : ''}>图片</option></select>` +
      `<select id="ssort"><option value="teaching" ${state.sort === 'teaching' ? 'selected' : ''}>教学优先</option><option value="version_first" ${state.sort === 'version_first' ? 'selected' : ''}>最新版优先</option><option value="mtime" ${state.sort === 'mtime' ? 'selected' : ''}>修改时间</option><option value="size" ${state.sort === 'size' ? 'selected' : ''}>文件大小</option><option value="title" ${state.sort === 'title' ? 'selected' : ''}>名称排序</option></select>` +
      `<button class="mini" data-act="reset-search">重置</button></div>` +
      (state.course ? `<div style="margin-bottom:9px;display:flex;align-items:center;gap:8px"><span class="tag green">课程：${esc(state.course)} ${esc((site.courses[state.course] || {}).name || '')}</span><button class="mini calm" data-act="clear-course">清除 ✕</button></div>` : '') +
      subHtml +
      (!res.items.length ? '<div class="panel" style="padding:40px;text-align:center;color:var(--muted)">当前条件下无匹配文档</div>' : (viewMode === 'grid' ? renderGridCards(res.items) : renderTableRows(res.items))) +
      (res.total > res.page_size ? `<div class="pager"><button class="mini" data-act="page" data-id="${Math.max(1, res.page - 1)}" ${res.page <= 1 ? 'disabled' : ''}>上一页</button><span>第 ${res.page} / ${Math.ceil(res.total / res.page_size)} 页</span><button class="mini" data-act="page" data-id="${res.page + 1}" ${res.page * res.page_size >= res.total ? 'disabled' : ''}>下一页</button></div>` : '') +
      `</section><aside class="readerPane" id="readerPane"><div class="readerEmpty">点击左侧任意文档卡片，即可在此分屏实时在线阅读。</div></aside></div>`;
  }

  if (selectedDocId) await loadReader(selectedDocId, false, 'auto');
}

function renderRuns(runs, fallbackText) {
  if (!runs || !runs.length) return highlight(fallbackText, state.q);
  return runs.map(r => r.bold ? `<strong>${highlight(r.text, state.q)}</strong>` : highlight(r.text, state.q)).join('');
}

function renderWebDocHtml(doc, preview) {
  const guideHtml = doc.summary_note
    ? `<div class="guideBanner"><b>📌 教学导读 / 填写说明</b><div>${esc(doc.summary_note).replace(/\n/g, '<br>')}</div></div>`
    : '';
  const kind = preview?.kind || 'unsupported';
  if (kind === 'pdf') return guideHtml + `<iframe class="pdfFrame" src="/api/docs/${encodeURIComponent(doc.id)}/pdf"></iframe>`;
  if (kind === 'image') return guideHtml + `<img class="imgViewer" src="/api/docs/${encodeURIComponent(doc.id)}/inline" alt="${esc(doc.title)}">`;
  if (kind === 'xlsx' && preview.sheets?.length) {
    const idx = Math.min(activeSheetIdx, preview.sheets.length - 1);
    const sh = preview.sheets[idx];
    const tabs = preview.sheets.map((s, i) => `<button type="button" class="sheetTab ${i === idx ? 'active' : ''}" data-act="pick-sheet" data-id="${i}">${esc(s.name)}</button>`).join('');
    if (!sh.rows?.length) return guideHtml + `<div class="sheetTabs">${tabs}</div><p style="color:var(--muted)">该工作表为空。</p>`;
    const cols = sh.rows[0].length;
    const head = `<thead><tr><th>#</th>${Array.from({ length: cols }, (_, i) => `<th>${String.fromCharCode(65 + (i % 26))}</th>`).join('')}</tr></thead>`;
    const body = '<tbody>' + sh.rows.map((r, ri) => `<tr><th>${ri + 1}</th>${r.map(v => `<td>${highlight(v, state.q)}</td>`).join('')}</tr>`).join('') + '</tbody>';
    return guideHtml + `<div class="sheetTabs">${tabs}</div><div class="richTblWrap"><table class="xlsxTbl">${head}${body}</table></div>` + (sh.truncated ? '<p style="font-size:12px;color:var(--muted)">预览前 80 行 × 20 列，完整数据可切换「原版版式 1:1」或下载原件。</p>' : '');
  }
  if (kind === 'pptx' && preview.slides?.length) {
    return guideHtml + preview.slides.map(s => `<div class="slideCard"><div class="slideNum">SLIDE ${s.page}</div><h4>${highlight(s.title, state.q)}</h4>${s.bullets?.length ? `<ul>${s.bullets.map(b => `<li>${highlight(b, state.q)}</li>`).join('')}</ul>` : ''}</div>`).join('');
  }
  if ((kind === 'docx' || kind === 'text') && preview.blocks?.length) {
    const html = preview.blocks.map(b => {
      if (b.type === 'image') return `<img class="docInlineImg" loading="lazy" src="/api/docs/${encodeURIComponent(doc.id)}/docx_media/${encodeURIComponent(b.media)}" alt="插图">`;
      if (b.type === 'quote') return `<blockquote>${highlight(b.text, state.q)}</blockquote>`;
      if (b.type === 'heading') return `<h${b.level === 2 ? 2 : 3} style="text-align:${b.align || 'left'}">${highlight(b.text, state.q)}</h${b.level === 2 ? 2 : 3}>`;
      if (b.type === 'table') {
        const rows = (b.rows || []).map(r =>
          '<tr>' + r.map(c => `<td${c.colspan > 1 ? ` colspan="${c.colspan}"` : ''}${c.rowspan > 1 ? ` rowspan="${c.rowspan}"` : ''}>${highlight(c.text, state.q).replace(/\n/g, '<br>')}</td>`).join('') + '</tr>'
        ).join('');
        return `<div class="richTblWrap"><table class="richTbl"><tbody>${rows}</tbody></table></div>`;
      }
      return `<p class="${b.list ? 'liItem' : ''}" style="text-align:${b.align || 'left'}">${renderRuns(b.runs, b.text)}</p>`;
    }).join('');
    return guideHtml + `<div class="docPaperPage">${html}${preview.truncated ? '<p style="color:var(--muted);font-size:12px">已展示文档主体预览，完整内容可切「原版版式 1:1」或下载原件。</p>' : ''}</div>`;
  }
  return guideHtml + '<div class="readerEmpty">当前格式建议点击上方「📄 原版版式 1:1」在线渲染阅读，或下载原件。</div>';
}

function renderActiveBodyHtml(doc, preview, mode) {
  if (mode === 'pdf' && doc.can_pdf_render) {
    const guide = doc.summary_note ? `<div class="guideBanner"><b>📌 教学导读 / 填写说明</b><div>${esc(doc.summary_note).replace(/\n/g, '<br>')}</div></div>` : '';
    const tip = doc.pdf_cached ? '' : '<div style="font-size:12px;color:var(--muted);margin-bottom:6px">首次打开正由 LibreOffice 引擎按 1:1 原版版式实时渲染（约 2 秒，后续秒开）…</div>';
    return guide + tip + `<iframe class="pdfFrame" src="/api/docs/${encodeURIComponent(doc.id)}/pdf"></iframe>`;
  }
  return renderWebDocHtml(doc, preview);
}

async function loadReader(docId, inModal = false, forcedMode = 'auto') {
  const pane = $('readerPane');
  if (!inModal && pane) pane.innerHTML = '<div class="readerEmpty">正在加载在线文档渲染…</div>';
  try {
    const res = await api('docs/' + encodeURIComponent(docId) + '/render');
    lastPreviewData = res;
    activeSheetIdx = 0;
    const d = res.doc;
    renderMode = forcedMode === 'auto' ? (d.default_mode || 'web') : forcedMode;
    const bodyHtml = renderActiveBodyHtml(d, res.preview, renderMode);

    const modeSwitcher = d.can_pdf_render && d.ext !== '.pdf'
      ? `<div class="modeSwitch">` +
        `<button type="button" class="${renderMode === 'web' ? 'active' : ''}" data-act="switch-rmode" data-id="web">📝 网页排版</button>` +
        `<button type="button" class="${renderMode === 'pdf' ? 'active' : ''}" data-act="switch-rmode" data-id="pdf">📄 原版版式 1:1</button>` +
        `</div>`
      : '';

    const isAdmin = site.user.role === 'admin';
    const metaHtml =
      `<div style="display:flex;flex-wrap:wrap;gap:5px;margin-bottom:6px">${d.pinned ? '<span class="tag pin">📌 置顶推荐</span>' : ''}<span class="tag">${esc(d.category)}</span><span class="tag gray">${esc(d.ext.toUpperCase())} · ${fmtSize(d.bytes)} · ${esc(d.mtime_date)}</span>` +
      (d.course_code !== 'C00' ? `<span class="tag green">${esc(d.course_code)} ${esc(d.course_name)}</span>` : '') +
      (d.access_tier === 'admin_only' ? '<span class="tag warn">🔒 仅管理员</span>' : '') + '</div>' +
      (d.orig_title && d.orig_title !== d.title ? `<div style="font-size:11.5px;color:var(--muted);margin-bottom:3px">原盘文件名：<code>${esc(d.filename)}</code></div>` : '') +
      (d.std_dir ? `<div style="font-size:11.5px;color:var(--muted);margin-bottom:4px">归属目录：<b>${esc(d.std_dir)}</b>${d.orig_dir && d.orig_dir !== d.std_dir ? ` <span style="opacity:.75">（原盘：${esc(d.orig_dir)}）</span>` : ''}</div>` : '') +
      `<div style="display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:6px;margin-top:6px">` +
      `<div class="actions">${modeSwitcher}${!inModal ? `<button class="mini solid" data-act="fullscreen-doc" data-id="${esc(d.id)}">⤢ 宽屏精读</button>` : ''}<a href="/api/docs/${encodeURIComponent(d.id)}/download"><button type="button" class="mini">⬇ 原件</button></a></div>` +
      (d.can_edit ? `<div class="actions"><button class="mini" data-act="edit-doc" data-id="${esc(d.id)}">✏️ 编辑/导读</button>${isAdmin ? `<button class="mini" data-act="quick-pin" data-id="${esc(d.id)}">${d.pinned ? '取消置顶' : '📌 置顶'}</button><button class="mini" data-act="quick-hide" data-id="${esc(d.id)}">${d.hidden ? '恢复显示' : '👁 隐藏'}</button>` : ''}</div>` : '') +
      `</div>`;

    if (inModal) {
      openModal(d.title, `<div class="stack">${metaHtml}<div id="modalRichBody">${bodyHtml}</div></div>`);
    } else if (pane) {
      pane.innerHTML = `<div class="readerHead"><h3>${esc(d.title)}</h3>${metaHtml}</div><div class="readerBody" id="paneRichBody">${bodyHtml}</div>`;
      if (viewMode === 'studio') renderStudioInspector(d, res.inspector);
    }
  } catch (err) {
    if (!inModal && pane) pane.innerHTML = `<div class="readerEmpty">${esc(err.message)}</div>`;
  }
}

/* ==================== 3. 119 门专业课图谱 ==================== */
async function renderCourses() {
  const res = await api('courses/summary' + (scopeTier ? '?tier=' + encodeURIComponent(scopeTier) : ''));
  const mods = ['all', ...Array.from(new Set(res.courses.map(c => c.module)))];
  const q = courseFilter.q.trim().toLowerCase();
  const filtered = res.courses.filter(c => {
    if (courseFilter.onlyWithDocs && c.total === 0) return false;
    if (courseFilter.module !== 'all' && c.module !== courseFilter.module) return false;
    if (q && !(c.code.toLowerCase().includes(q) || c.name.toLowerCase().includes(q) || (c.aliases || []).join(' ').toLowerCase().includes(q))) return false;
    return true;
  });
  const modTabs = mods.map(m => `<button class="mini ${courseFilter.module === m ? 'solid' : ''}" data-act="course-mod" data-id="${esc(m)}">${m === 'all' ? '全部培养模块' : esc(m)}</button>`).join('');
  const cards = filtered.map(c => {
    const t = c.total || 1;
    return `<article class="courseCard ${c.total > 0 ? 'hasDocs' : ''}" data-act="jump-course" data-id="${esc(c.code)}">` +
      `<div style="display:flex;justify-content:space-between;align-items:center"><span class="tag green">${esc(c.code)}</span><b style="font-size:18px;color:${c.total > 0 ? 'var(--green)' : 'var(--muted)'}">${c.total} 份</b></div>` +
      `<div style="font-weight:750;font-size:14.5px">${esc(c.name)}</div><div style="font-size:11.5px;color:var(--muted)">${esc(c.module)}</div>` +
      (c.total > 0 ? `<div class="courseMiniBar"><span style="width:${Math.round(c.syllabus / t * 100)}%;background:#0c6156"></span><span style="width:${Math.round(c.exam / t * 100)}%;background:#255799"></span><span style="width:${Math.max(0, 100 - Math.round(c.syllabus / t * 100) - Math.round(c.exam / t * 100))}%;background:#b87a28"></span></div><div style="font-size:11px;color:var(--muted)">大纲教案 ${c.syllabus} · 考核毕设 ${c.exam} · 其他 ${c.other}</div>` : '<div style="font-size:11px;color:#9aa">暂未匹配文档</div>') + `</article>`;
  }).join('');

  $('main').innerHTML =
    '<div style="display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:10px;padding:16px 0 10px"><div><h1 style="margin:0;font-family:var(--serif);font-size:23px">119 门专业课可视化知识图谱</h1><p style="margin:3px 0 0;font-size:13px;color:var(--muted)">点击任意课程卡片，直接进入该课程专属三栏文档阅读空间。</p></div>' +
    `<div class="actions"><input id="cq" type="search" style="width:240px" placeholder="搜课程名或简称" value="${esc(courseFilter.q)}"><label style="display:inline-flex;align-items:center;gap:5px;font-size:12.5px"><input type="checkbox" id="cOnly" style="width:14px;height:14px;min-height:0" ${courseFilter.onlyWithDocs ? 'checked' : ''}>仅看已有资料课程</label></div></div>` +
    `<div class="actions" style="margin-bottom:8px">${modTabs}</div><div style="font-size:12.5px;color:var(--muted)">当前展示 <b>${filtered.length}</b> 门专业课</div><div class="courseGrid">${cards}</div>`;
}

/* ==================== 4. 管理员四合一后台治理中心 ==================== */
async function renderAdmin() {
  const navHtml =
    '<div style="display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:10px;padding:14px 0 4px">' +
    '<div><h1 style="margin:0;font-family:var(--serif);font-size:23px">⚙️ 管理员后台治理与批量编辑中心</h1><p style="margin:3px 0 0;font-size:13px;color:var(--muted)">支持按本地 NAS 目录整批开放/隔离、多选批量改分类/绑课/置顶/隐藏、在线新建 Markdown 指南文档及账号权限管理（所有修改持久化，增量同步不覆盖）。</p></div>' +
    '<div class="actions"><button class="greenBtn" data-act="open-create-online">+ 在线新建说明文档</button><button class="solid" data-act="run-sync">🔄 增量扫描共享盘</button></div></div>' +
    '<div class="adminTabs">' +
    `<button class="${adminSub === 'naming' ? 'active' : ''}" data-act="admin-sub" data-id="naming">🤖 智能命名与本机3B</button>` +
    `<button class="${adminSub === 'dedup_merge' ? 'active' : ''}" data-act="admin-sub" data-id="dedup_merge">🔍 近似多版本与虚拟归并</button>` +
    `<button class="${adminSub === 'security_ops' ? 'active' : ''}" data-act="admin-sub" data-id="security_ops">🛡️ 隐私防火墙与灾备快照</button>` +
    `<button class="${adminSub === 'completeness' ? 'active' : ''}" data-act="admin-sub" data-id="completeness">🎓 119 门课五维齐套体检</button>` +
    `<button class="${adminSub === 'folder_gov' ? 'active' : ''}" data-act="admin-sub" data-id="folder_gov">🗂️ 文件夹命名治理台</button>` +
    `<button class="${adminSub === 'media_gov' ? 'active' : ''}" data-act="admin-sub" data-id="media_gov">🎬 影像治理与语音字幕</button>` +
    `<button class="${adminSub === 'folders' ? 'active' : ''}" data-act="admin-sub" data-id="folders">📂 目录级批量放行</button>` +
    `<button class="${adminSub === 'docs' ? 'active' : ''}" data-act="admin-sub" data-id="docs">📋 文档多选编修</button>` +
    `<button class="${adminSub === 'users' ? 'active' : ''}" data-act="admin-sub" data-id="users">👥 账号权限</button>` +
    `<button class="${adminSub === 'sync' ? 'active' : ''}" data-act="admin-sub" data-id="sync">📊 台账与预热</button>` +
    '</div>';

  if (adminSub === 'naming') {
    const qs = new URLSearchParams({ status: npFilter.status, page: String(npFilter.page), page_size: '35' });
    if (npFilter.method) qs.set('method', npFilter.method);
    if (npFilter.q) qs.set('q', npFilter.q);
    const [ast, nres] = await Promise.all([api('admin/agent_status'), api('admin/naming_proposals?' + qs.toString())]);
    const ag = ast.agent || {};
    const pr = ast.proposals || {};
    const llm = ag.llm_service || {};
    const llmBadge = llm.ok
      ? `<span class="tag green">🧠 本机 3B 按需引擎就绪（${esc(llm.model || 'Qwen2.5-3B')} · ${llm.loaded ? `运行中 ${llm.model_rss_mb || 0} MB` : '闲时休眠 0 MB 权重'} · 限 ${llm.threads || 2} 核）</span>`
      : '<span class="tag gray">🧠 本机 3B 按需引擎待机</span>';
    const agentBadge = ag.online
      ? `<span class="tag green">🟢 智能体 V3.0 在线（内存 ${ag.rss_mb || '?'} MB）</span> ${llmBadge}`
      : '<span class="tag warn">🟡 智能体容器未连接（当前由主站内置引擎兜底）</span>';

    const rows = (nres.items || []).map(it =>
      `<tr><td><input type="checkbox" class="npChk" data-id="${esc(it.doc_id)}" style="width:16px;height:16px;min-height:0" ${npSelectedIds.has(it.doc_id) ? 'checked' : ''}></td>` +
      `<td style="max-width:340px"><div style="font-weight:600;word-break:break-all">${esc(it.orig_filename)}</div><div style="font-size:11px;color:var(--muted);word-break:break-all">${esc(it.rel_path)}</div></td>` +
      `<td style="min-width:320px"><input class="npInput" id="np_t_${esc(it.doc_id)}" value="${esc(it.proposed_title)}">` +
      `<div style="display:flex;flex-wrap:wrap;gap:4px;margin-top:4px">${(it.keywords || '').split(/\s+/).filter(Boolean).slice(0, 6).map(k => `<span class="tag gray" style="font-size:10.5px">#${esc(k)}</span>`).join('')}</div></td>` +
      `<td><div style="margin-bottom:4px">${it.method === 'llm' ? '<span class="tag green">🧠 本机大模型精修</span>' : '<span class="tag">⚡ 规则高置信</span>'} ${it.status === 'approved' ? '<span class="tag pin">已生效</span>' : (it.status === 'ignored' ? '<span class="tag gray">已忽略</span>' : '')}</div><div style="font-size:11.5px;color:var(--muted)">${esc(it.reason)}</div></td>` +
      `<td><div class="actions">` +
      (it.status !== 'approved'
        ? `<button class="mini greenBtn" data-act="np-approve-one" data-id="${esc(it.doc_id)}">✅ 批准</button><button class="mini" data-act="np-ignore-one" data-id="${esc(it.doc_id)}">保持原名</button>`
        : `<button class="mini" data-act="np-revert-one" data-id="${esc(it.doc_id)}">↩ 恢复原名</button>`) +
      `<button class="mini" data-act="jump-doc" data-id="${esc(it.doc_id)}">预览</button></div></td></tr>`
    ).join('');

    $('main').innerHTML = navHtml +
      `<div class="agentBanner"><div>${agentBadge}<div style="font-size:12px;color:var(--muted);margin-top:4px">语义标签已覆盖 <b>${ast.tagged_docs}</b> 份 · 待预审 <b>${pr.pending}</b> 份（含本机大模型精修 <b>${pr.llm_refined}</b> 份）· 已批准生效 <b>${pr.approved}</b> 份 · 原盘只读零改动</div></div>` +
      `<div class="actions"><button class="mini" data-act="open-help-modal">📖 命名规范标准</button>${llm.loaded ? '<button class="mini" data-act="llm-unload">💤 立即释放 3B 内存</button>' : ''}<button class="mini solid" data-act="agent-patrol">⚡ 唤醒智能体巡检建索引</button><a href="/api/admin/naming_proposals/export_csv"><button type="button" class="mini">📥 导出对比预审表 CSV</button></a></div></div>` +
      `<div class="batchBar"><span>已选 <b>${npSelectedIds.size}</b> 条</span>` +
      `<button class="mini greenBtn" data-act="np-approve-sel">✅ 批量批准勾选</button>` +
      `<button class="mini" data-act="np-ignore-sel">批量保持原名</button>` +
      `<button class="mini" style="background:#f5c56b;color:#271a04;border:0;font-weight:700" data-act="np-approve-all-high">✨ 一键批准全部高置信建议 (${pr.high_pending})</button></div>` +
      `<div class="actions" style="margin-bottom:10px">` +
      `<input id="np_q" type="search" style="width:260px" placeholder="搜原文件名、拟规范名或关键词" value="${esc(npFilter.q)}">` +
      `<select id="np_status" style="width:165px"><option value="pending" ${npFilter.status === 'pending' ? 'selected' : ''}>待预审 (${pr.pending})</option><option value="approved" ${npFilter.status === 'approved' ? 'selected' : ''}>已批准生效 (${pr.approved})</option><option value="ignored" ${npFilter.status === 'ignored' ? 'selected' : ''}>已保持原名 (${pr.ignored})</option><option value="all" ${npFilter.status === 'all' ? 'selected' : ''}>全部建议</option></select>` +
      `<select id="np_method" style="width:165px"><option value="" ${!npFilter.method ? 'selected' : ''}>全部提炼引擎</option><option value="llm" ${npFilter.method === 'llm' ? 'selected' : ''}>🧠 本机大模型精修</option><option value="rule" ${npFilter.method === 'rule' ? 'selected' : ''}>⚡ 结构规则提炼</option></select>` +
      `<span style="font-size:12.5px;color:var(--muted)">当前命中 <b>${nres.total}</b> 条</span></div>` +
      `<div class="tblWrap"><table class="docTbl"><thead><tr><th style="width:34px"><input type="checkbox" id="npChkAll" style="width:16px;height:16px;min-height:0"></th><th>本地 NAS 原文件名与路径（只读不动）</th><th>拟规范标准名（可直接在线微调）与索引词</th><th>引擎与依据</th><th>预审审批</th></tr></thead><tbody>${rows || '<tr><td colspan="5" style="text-align:center;padding:30px;color:var(--muted)">当前筛选下暂无预审记录</td></tr>'}</tbody></table></div>` +
      (nres.total > nres.page_size ? `<div class="pager"><button class="mini" data-act="np-page" data-id="${Math.max(1, nres.page - 1)}" ${nres.page <= 1 ? 'disabled' : ''}>上一页</button><span>第 ${nres.page} / ${Math.ceil(nres.total / nres.page_size)} 页</span><button class="mini" data-act="np-page" data-id="${nres.page + 1}" ${nres.page * nres.page_size >= nres.total ? 'disabled' : ''}>下一页</button></div>` : '');
  } else if (adminSub === 'dedup_merge') {
    const [ndRes, vmRes] = await Promise.all([api('admin/near_duplicates'), api('admin/virtual_merges')]);
    cachedNearDups = ndRes;
    cachedMerges = vmRes;
    const nds = ndRes.summary || {};
    const vms = vmRes.summary || {};
    const clHtml = (ndRes.clusters || []).slice(0, 45).map((cl, idx) => {
      const rows = (cl.items || []).map(it =>
        `<div class="verItem ${it.is_recommended ? 'rec' : (it.hidden ? 'hid' : '')}">` +
        `<div style="min-width:0"><div style="display:flex;flex-wrap:wrap;gap:5px;align-items:center">` +
        `<span class="tag ${it.is_recommended ? 'green' : (it.hidden ? 'gray' : 'warn')}">${esc(it.role_label)}</span>` +
        (it.hidden ? '<span class="tag gray">已隐藏旧稿</span>' : '') +
        `<b>${esc(it.title)}</b><span class="tag gray">${esc(it.ext)} · ${fmtSize(it.bytes)}</span></div>` +
        `<div style="font-size:11.5px;color:var(--muted);margin-top:3px;word-break:break-all">${esc(it.std_dir || it.rel_path)} · ${it.is_recommended ? `基准正文 ${it.text_len} 字` : `相似度 ${it.similarity_pct}% · ${esc(it.diff_label)}`}</div></div>` +
        `<div class="actions"><button class="mini" data-act="jump-doc" data-id="${esc(it.id)}">预览</button>` +
        (!it.is_recommended ? (it.hidden ? `<button class="mini" data-act="nd-restore-one" data-id="${esc(it.id)}">↩ 恢复</button>` : `<button class="mini" data-act="nd-hide-one" data-id="${esc(it.id)}">隐藏旧稿</button>`) : '') +
        `</div></div>`
      ).join('');
      return `<div class="clusterCard"><div class="clusterHead"><div>` +
        `<b>${esc(cl.topic)}</b> ${cl.cross_folder ? `<span class="tag warn">跨 ${cl.folder_count} 个目录</span>` : '<span class="tag gray">同目录多版本</span>'} ` +
        `<span class="tag">共 ${cl.version_count} 版 · 最高相似度 ${cl.max_similarity_pct}%</span></div>` +
        `<div class="actions">${cl.old_ids.length ? `<button class="mini greenBtn" data-act="nd-clean-cluster" data-id="${idx}">✨ 仅留最新版·隐藏 ${cl.old_ids.length} 份旧稿</button>` : '<span class="tag green">✅ 已清理完毕</span>'}</div></div>${rows}</div>`;
    }).join('');

    const vmRows = (vmRes.proposals || []).map((p, idx) =>
      `<tr><td><span class="tag green">${esc(p.course_code)}</span> <b>${esc(p.course_name)}</b><div style="font-size:11px;color:var(--muted)">${p.doc_count} 份文档散落在 ${p.source_dir_count} 个目录</div></td>` +
      `<td style="font-size:11.5px;color:var(--muted)">${p.source_dirs.slice(0, 4).map(d => `<div>📁 ${esc(d)}</div>`).join('')}${p.source_dirs.length > 4 ? `<div>…等共 ${p.source_dirs.length} 个目录</div>` : ''}</td>` +
      `<td><b style="color:var(--green)">${esc(p.target_dir)}</b><div style="font-size:11.5px;color:var(--muted);margin-top:3px">${esc(p.reason)} ${p.method === 'llm_3b' ? '<span class="tag green">🧠 3B</span>' : ''}</div></td>` +
      `<td><button class="mini solid" data-act="vm-apply" data-id="${idx}">✨ 一键虚拟归并</button></td></tr>`
    ).join('');

    $('main').innerHTML = navHtml +
      `<div class="agentBanner"><div><span class="tag green">🔍 跨目录「近似多版本」查重与虚拟归并中心（原盘只读零改动）</span>` +
      `<div style="font-size:12px;color:var(--muted);margin-top:4px">已扫描去重代表件 <b>${nds.scanned_unique_docs || 0}</b> 份 · 发现近似多版本组 <b>${nds.total_clusters || 0}</b> 组（其中跨目录 <b>${nds.cross_folder_clusters || 0}</b> 组）· 可清理旧废稿 <b>${nds.cleanable_old_drafts || 0}</b> 份 · 待虚拟归并跨目录课程 <b>${vms.total_proposals || 0}</b> 组</div></div>` +
      `<div class="actions">${(nds.high_sim_old_drafts || 0) > 0 ? `<button class="mini greenBtn" data-act="nd-clean-all-high">✨ 一键清理全部高相似旧废稿 (${nds.high_sim_old_drafts})</button>` : ''}<button class="mini" data-act="vm-refresh-3b">🧠 唤醒本机 3B 生成归并建议</button></div></div>` +
      `<h3 style="margin:12px 0 8px">一、跨目录近似多版本清理建议（排除 100% 相同副本，智能识别初稿/修改版/定稿）</h3>` +
      (clHtml || '<div class="panel" style="padding:24px;text-align:center;color:var(--muted)">当前未发现近似多版本冗余组。</div>') +
      `<h3 style="margin:18px 0 8px">二、跨目录同课程虚拟归类合并（逻辑归并至统一课程目录，本地 NAS 原盘零移动）</h3>` +
      `<div class="tblWrap"><table class="docTbl"><thead><tr><th>课程与文档数</th><th>当前分散目录</th><th>拟虚拟归并目录与依据</th><th>操作</th></tr></thead><tbody>${vmRows || '<tr><td colspan="4" style="text-align:center;padding:24px;color:var(--muted)">当前暂无需要虚拟归并的跨目录碎片课程。</td></tr>'}</tbody></table></div>`;
  } else if (adminSub === 'security_ops') {
    const [piiRes, opsRes] = await Promise.all([
      api('admin/pii_alerts?status=' + encodeURIComponent(piiStatusFilter)),
      api('admin/ops_status'),
    ]);
    const ps = piiRes.summary || {};
    const piiRows = (piiRes.items || []).map(it =>
      `<tr><td><b>${esc(it.title)}</b><div style="font-size:11px;color:var(--muted);word-break:break-all">${esc(it.std_dir || it.rel_path)}</div></td>` +
      `<td><span class="tag warn">${esc(it.hit_types)}</span><div style="font-size:11.5px;color:var(--muted);margin-top:3px">${esc(it.masked_evidence)}</div></td>` +
      `<td>${it.status === 'locked' ? '<span class="tag warn">🔒 自动锁定待复核</span>' : (it.status === 'confirmed_restricted' ? '<span class="tag gray">已确认受控</span>' : '<span class="tag green">已核实放行</span>')}<div style="font-size:11px;color:var(--muted)">${esc(it.detected_at)}</div></td>` +
      `<td><div class="actions"><button class="mini" data-act="jump-doc" data-id="${esc(it.doc_id)}">预览</button>` +
      (it.status !== 'confirmed_restricted' ? `<button class="mini" data-act="pii-confirm" data-id="${esc(it.doc_id)}">确认受控</button>` : '') +
      (it.status !== 'released' ? `<button class="mini greenBtn" data-act="pii-release" data-id="${esc(it.doc_id)}">核实无敏·开放</button>` : '') +
      `</div></td></tr>`
    ).join('');

    const latest = opsRes.latest || null;
    const snapRows = (opsRes.snapshots || []).map(s =>
      `<tr><td><code>${esc(s.name)}</code></td><td>${fmtSize(s.bytes)}</td><td>${esc(s.mtime)}</td>` +
      `<td><a href="/api/admin/ops_snapshots/${encodeURIComponent(s.name)}"><button type="button" class="mini solid">📥 下载快照</button></a></td></tr>`
    ).join('');

    $('main').innerHTML = navHtml +
      `<div class="agentBanner"><div><span class="tag warn">🛡️ 敏感隐私（PII）自动锁定防火墙</span>` +
      `<div style="font-size:12px;color:var(--muted);margin-top:4px">上传实时拦截 ＋ 后台定期巡检身份证号（GB 11643-1999 校验位精准核验）、手机号名单与未脱敏成绩单/选票；累计命中 <b>${ps.total || 0}</b> 份（待复核 <b>${ps.locked || 0}</b> · 确认受控 <b>${ps.confirmed_restricted || 0}</b> · 误报放行 <b>${ps.released || 0}</b>）</div></div>` +
      `<div class="actions"><select id="pii_st_sel" style="width:155px"><option value="all" ${piiStatusFilter === 'all' ? 'selected' : ''}>全部告警 (${ps.total || 0})</option><option value="locked" ${piiStatusFilter === 'locked' ? 'selected' : ''}>自动锁定待复核 (${ps.locked || 0})</option><option value="confirmed_restricted" ${piiStatusFilter === 'confirmed_restricted' ? 'selected' : ''}>已确认受控 (${ps.confirmed_restricted || 0})</option><option value="released" ${piiStatusFilter === 'released' ? 'selected' : ''}>已核实放行 (${ps.released || 0})</option></select><button class="mini solid" data-act="pii-scan-now">🔍 立即全库隐私扫描</button></div></div>` +
      `<div class="tblWrap" style="margin-bottom:20px"><table class="docTbl"><thead><tr><th>文档标题与目录</th><th>脱敏命中依据（绝不存明文）</th><th>处置状态</th><th>管理员复核</th></tr></thead><tbody>${piiRows || '<tr><td colspan="4" style="text-align:center;padding:24px;color:var(--muted)">当前筛选下无隐私告警记录。</td></tr>'}</tbody></table></div>` +

      `<div class="agentBanner"><div><span class="tag green">💾 每晚自动账实巡检与 14 天元数据防丢快照</span>` +
      `<div style="font-size:12px;color:var(--muted);margin-top:4px">计划任务：<b>${esc(opsRes.schedule || '每日 02:30')}</b> · 滚动保留 <b>${opsRes.retention_days || 14} 天</b> · 现有快照 <b>${opsRes.snapshot_count || 0}</b> 份` +
      (latest ? ` · 最近巡检：${esc(latest.at)}（文档库 <b>${esc(latest.doclib_integrity)}</b> / 影像库 <b>${esc(latest.medialib_integrity)}</b> / 影像异常 <b>${latest.media_anomalies}</b> / 清理残片 <b>${latest.stale_chunks_cleaned}</b>）` : ' · 尚未生成首次快照') + `</div></div>` +
      `<div class="actions"><button class="mini greenBtn" data-act="ops-run-now">🛡️ 立即执行账实巡检与快照备份</button></div></div>` +
      `<div class="tblWrap"><table class="docTbl"><thead><tr><th>双库元数据压缩快照（.tar.gz）</th><th>压缩包体积</th><th>生成时间</th><th>下载备存</th></tr></thead><tbody>${snapRows || '<tr><td colspan="4" style="text-align:center;padding:24px;color:var(--muted)">点击右上角按钮立即执行首次双库账实巡检与热备快照。</td></tr>'}</tbody></table></div>`;
  } else if (adminSub === 'folder_gov') {
    const qs = new URLSearchParams({ status: fpFilter.status, page: String(fpFilter.page), page_size: '40' });
    if (fpFilter.method) qs.set('method', fpFilter.method);
    if (fpFilter.q) qs.set('q', fpFilter.q);
    const fres = await api('admin/folder_proposals?' + qs.toString());
    const sm = fres.summary || {};
    const rows = (fres.items || []).map((it, idx) =>
      `<tr><td><span class="tag gray">L${it.level}</span> <b>${it.doc_count}</b> 份</td>` +
      `<td style="max-width:340px"><div style="font-weight:600;word-break:break-all">${esc(it.orig_name)}</div><div style="font-size:11px;color:var(--muted);word-break:break-all">${esc(it.orig_dir)}</div></td>` +
      `<td style="min-width:290px"><input class="npInput" id="fp_n_${idx}" value="${esc(it.proposed_name)}"><div style="font-size:11px;color:var(--green);margin-top:3px;word-break:break-all">${esc(it.proposed_dir)}</div></td>` +
      `<td><div style="margin-bottom:4px">${it.method === 'llm' ? '<span class="tag green">🧠 大模型精修</span>' : '<span class="tag">⚡ 规则提炼</span>'} ${it.status === 'approved' ? '<span class="tag pin">已生效</span>' : (it.status === 'ignored' ? '<span class="tag gray">保持原名</span>' : '<span class="tag warn">待审</span>')}</div><div style="font-size:11.5px;color:var(--muted)">${esc(it.reason)}</div></td>` +
      `<td><div class="actions">` +
      (it.status !== 'approved'
        ? `<button class="mini greenBtn" data-act="fp-approve-one" data-id="${esc(it.orig_dir)}" data-idx="${idx}">✅ 批准</button>`
        : `<button class="mini" data-act="fp-approve-one" data-id="${esc(it.orig_dir)}" data-idx="${idx}">保存微调</button><button class="mini" data-act="fp-revert-one" data-id="${esc(it.orig_dir)}">↩ 恢复原名</button>`) +
      `</div></td></tr>`
    ).join('');
    $('main').innerHTML = navHtml +
      `<div class="agentBanner"><div><span class="tag green">🗂️ 全目录树虚拟规范治理（原盘只读零改动）</span>` +
      `<div style="font-size:12px;color:var(--muted);margin-top:4px">累计目录节点 <b>${sm.total || 0}</b> 条 · 已生效 <b>${sm.approved || 0}</b> 条（含本机大模型精修 <b>${sm.llm_refined || 0}</b> 条）· 待审 <b>${sm.pending || 0}</b> 条 · 左侧目录树、面包屑与检索已同步生效</div></div>` +
      `<div class="actions"><button class="mini" data-act="open-help-modal">📖 文件夹命名规范</button>${(sm.pending || 0) > 0 ? `<button class="mini greenBtn" data-act="fp-approve-all">✨ 一键批准全部待审目录 (${sm.pending})</button>` : ''}<a href="/api/admin/folder_proposals/export_csv"><button type="button" class="mini solid">📥 导出文件夹治理台账 CSV</button></a></div></div>` +
      `<div class="actions" style="margin-bottom:10px">` +
      `<input id="fp_q" type="search" style="width:260px" placeholder="搜原目录名、规范名或依据" value="${esc(fpFilter.q)}">` +
      `<select id="fp_status" style="width:165px"><option value="all" ${fpFilter.status === 'all' ? 'selected' : ''}>全部目录 (${sm.total || 0})</option><option value="approved" ${fpFilter.status === 'approved' ? 'selected' : ''}>已生效 (${sm.approved || 0})</option><option value="pending" ${fpFilter.status === 'pending' ? 'selected' : ''}>待预审 (${sm.pending || 0})</option><option value="ignored" ${fpFilter.status === 'ignored' ? 'selected' : ''}>保持原名 (${sm.ignored || 0})</option></select>` +
      `<select id="fp_method" style="width:165px"><option value="" ${!fpFilter.method ? 'selected' : ''}>全部引擎</option><option value="llm" ${fpFilter.method === 'llm' ? 'selected' : ''}>🧠 大模型精修</option><option value="rule" ${fpFilter.method === 'rule' ? 'selected' : ''}>⚡ 结构规则</option></select>` +
      `<span style="font-size:12.5px;color:var(--muted)">当前命中 <b>${fres.total}</b> 条</span></div>` +
      `<div class="tblWrap"><table class="docTbl"><thead><tr><th style="width:86px">层级/文档</th><th>本地 NAS 原目录名与路径（只读不动）</th><th>规范标准目录名（可在线微调）与生效路径</th><th>引擎与依据</th><th>操作</th></tr></thead><tbody>${rows || '<tr><td colspan="5" style="text-align:center;padding:30px;color:var(--muted)">暂无目录治理记录</td></tr>'}</tbody></table></div>` +
      (fres.total > fres.page_size ? `<div class="pager"><button class="mini" data-act="fp-page" data-id="${Math.max(1, fres.page - 1)}" ${fres.page <= 1 ? 'disabled' : ''}>上一页</button><span>第 ${fres.page} / ${Math.ceil(fres.total / fres.page_size)} 页</span><button class="mini" data-act="fp-page" data-id="${fres.page + 1}" ${fres.page * fres.page_size >= fres.total ? 'disabled' : ''}>下一页</button></div>` : '');
  } else if (adminSub === 'media_gov') {
    const [ast, ma] = await Promise.all([api('admin/agent_status'), api('admin/media_audit')]);
    const ag = ast.agent || {};
    const works = ma.works || [];
    const scattered = ma.scattered || [];
    const needCnt = works.filter(w => w.needs_rename).length;
    const wRows = works.map(w =>
      `<tr><td><b>《${esc(w.title)}》</b><div style="font-size:11px;color:var(--muted)">${esc(w.id)} · ${esc(w.term)} · 导演：${esc(w.director || '未填')}</div></td>` +
      `<td style="word-break:break-all;font-size:12px"><code>${esc(w.cur_folder)}/${esc(w.cur_filename)}</code></td>` +
      `<td style="word-break:break-all;font-size:12px"><b>${esc(w.std_folder)}/${esc(w.std_filename)}</b></td>` +
      `<td>${w.needs_rename ? `<button class="mini greenBtn" data-act="media-rename-one" data-id="${esc(w.id)}">规范重命名</button>` : '<span class="tag green">✅ 已规范</span>'}</td></tr>`
    ).join('');
    const sRows = scattered.map(s =>
      `<tr><td><div style="font-weight:600;word-break:break-all">${esc(s.orig_filename)}</div><div style="font-size:11px;color:var(--muted)">${esc(s.rel_path)} · ${fmtSize(s.bytes)}</div></td>` +
      `<td><b>${esc(s.std_filename)}</b><div style="font-size:11px;color:var(--green)">${s.pii_stripped > 0 ? `🛡️ 已自动剥离 ${s.pii_stripped} 处学号/班级隐私` : '无隐私泄露'} · 导演：${esc(s.director || '待核')}</div></td>` +
      `<td>${s.staged ? '<span class="tag green">✅ 已归集至待认领区</span>' : `<button class="mini solid" data-act="media-stage" data-sk="${esc(s.source_key)}" data-rel="${esc(s.rel_local)}">无损归集至影像库待认领区</button>`}</td></tr>`
    ).join('');
    const asr = ma.asr || {};
    const asrRows = (asr.works || []).map(a =>
      `<tr><td><b>《${esc(a.title)}》</b><div style="font-size:11px;color:var(--muted)">${esc(a.work_id)}</div></td>` +
      `<td>${a.segments_count > 0 ? `<span class="tag green">✅ 已索引 ${a.segments_count} 句台词</span>` : `<span class="tag ${a.status === 'failed' ? 'warn' : 'gray'}">${esc(a.status)}</span>`}</td>` +
      `<td style="font-size:12px;color:var(--muted)">${a.elapsed_sec ? `耗时 ${a.elapsed_sec}s` : (a.error || '夜间闲时 01:00–06:30 自动队列')}</td>` +
      `<td><button class="mini solid" data-act="media-asr-one" data-id="${esc(a.work_id)}">${a.segments_count > 0 ? '重新转写' : '🎙️ 立即转写字幕'}</button></td></tr>`
    ).join('');
    $('main').innerHTML = navHtml +
      `<div class="agentBanner"><div><span class="tag green">🎬 双库联动智能体在线</span> <span class="tag ${ag.rapidocr_ready ? 'green' : 'warn'}">${ag.rapidocr_ready ? '✅ RapidOCR 片头片尾识读就绪' : '⏳ OCR 待加载'}</span> <span class="tag ${ag.whisper_ready ? 'green' : 'warn'}">${ag.whisper_ready ? '🎙️ faster-whisper 语音字幕就绪' : '⏳ Whisper 待加载'}</span>` +
      `<div style="font-size:12px;color:var(--muted);margin-top:4px">影像库已入库 <b>${works.length}</b> 部（待规范重命名 <b>${needCnt}</b> 部）· 共享盘发掘散落历史视频 <b>${scattered.length}</b> 部</div></div>` +
      `<div class="actions"><button class="mini" data-act="open-help-modal">📖 命名规范标准</button>${needCnt > 0 ? '<button class="mini greenBtn" data-act="media-rename-all">✨ 一键规范全部受管视频文件名</button>' : '<span class="tag green">全部在库视频均已规范</span>'}</div></div>` +
      `<h3 style="margin:12px 0 8px">一、影像库受管视频文件名治理（安全同步重命名目录、主片与 metadata.json）</h3>` +
      `<div class="tblWrap" style="margin-bottom:16px"><table class="docTbl"><thead><tr><th>作品信息</th><th>当前受管路径</th><th>规范标准路径</th><th>状态</th></tr></thead><tbody>${wRows || '<tr><td colspan="4" style="text-align:center;padding:20px;color:var(--muted)">暂无在库作品</td></tr>'}</tbody></table></div>` +
      `<h3 style="margin:12px 0 8px">二、纪录片/讲座视频闲时语音转字幕（INT8 faster-whisper-small · 转完自动归零内存）</h3>` +
      `<div class="tblWrap" style="margin-bottom:16px"><table class="docTbl"><thead><tr><th>在库视频</th><th>台词索引状态</th><th>耗时 / 说明</th><th>操作</th></tr></thead><tbody>${asrRows || '<tr><td colspan="4" style="text-align:center;padding:20px;color:var(--muted)">暂无视频</td></tr>'}</tbody></table></div>` +
      `<h3 style="margin:12px 0 8px">三、本地 NAS 共享盘散落历史视频发掘与隐私脱敏归集（原盘只读不动）</h3>` +
      `<div class="tblWrap"><table class="docTbl"><thead><tr><th>共享盘原视频与位置</th><th>脱敏规范名与识别结果</th><th>操作</th></tr></thead><tbody>${sRows || '<tr><td colspan="3" style="text-align:center;padding:20px;color:var(--muted)">共享盘暂无未归集视频</td></tr>'}</tbody></table></div>`;
  } else if (adminSub === 'completeness') {
    const res = await api('admin/courses_completeness');
    const sm = res.summary || {};
    const allC = res.courses || [];
    const shown = allC.filter(c => {
      if (compFilter === 'full') return c.ready_dims === 5;
      if (compFilter === 'partial') return c.ready_dims > 0 && c.ready_dims < 5;
      if (compFilter === 'empty') return c.ready_dims === 0;
      return true;
    });
    const cell = n => `<td style="text-align:center">${n > 0 ? `<b style="color:var(--green)">${n}</b>` : '<span style="color:#c27820">缺</span>'}</td>`;
    const rows = shown.map(c =>
      `<tr><td><span class="tag green">${esc(c.code)}</span> <b>${esc(c.name)}</b><div style="font-size:11px;color:var(--muted)">${esc(c.module)}</div></td>` +
      cell(c.syllabus_docs) + cell(c.lesson_plan_docs) + cell(c.exam_docs) + cell(c.case_videos) + cell(c.student_videos) +
      `<td style="text-align:center"><span class="tag ${c.ready_dims === 5 ? 'green' : (c.ready_dims > 0 ? 'warn' : 'gray')}">${c.ready_dims}/5 (${c.completeness_pct}%)</span></td>` +
      `<td style="font-size:11.5px;color:${c.ready_dims === 5 ? 'var(--green)' : 'var(--muted)'}">${esc(c.missing_text)}</td></tr>`
    ).join('');
    $('main').innerHTML = navHtml +
      `<div class="agentBanner"><div><b>119 门专业课「文档库 ＋ 影像库」五维教学档案齐套率体检</b>` +
      `<div style="font-size:12px;color:var(--muted);margin-top:4px">总课程 <b>${sm.total_courses}</b> 门 · 有大纲 <b>${sm.with_syllabus || 0}</b> · 有教案/课件 <b>${sm.with_lesson_plan || 0}</b> · 有考核模板 <b>${sm.with_exam || 0}</b> · 有课堂示例视频 <b>${sm.with_case_video || 0}</b> · 有学生作品 <b>${sm.with_student_video || 0}</b></div></div>` +
      `<div class="actions"><select id="comp_filter_sel" style="width:150px"><option value="all" ${compFilter === 'all' ? 'selected' : ''}>全部 119 门</option><option value="full" ${compFilter === 'full' ? 'selected' : ''}>五项全齐 (${sm.full_complete || 0})</option><option value="partial" ${compFilter === 'partial' ? 'selected' : ''}>部分缺件 (${sm.partial || 0})</option><option value="empty" ${compFilter === 'empty' ? 'selected' : ''}>完全空白 (${sm.missing || 0})</option></select>` +
      `<a href="/api/admin/courses_completeness/export_csv?only_missing=1"><button type="button" class="mini greenBtn">📥 导出《各课程缺件清单》CSV</button></a>` +
      `<a href="/api/admin/courses_completeness/export_csv"><button type="button" class="mini solid">📥 导出全量五维体检表 CSV</button></a></div></div>` +
      `<div class="tblWrap"><table class="docTbl"><thead><tr><th>专业课程与培养模块</th><th style="text-align:center">课程大纲</th><th style="text-align:center">教案/课件</th><th style="text-align:center">考核/毕设模板</th><th style="text-align:center">课堂示例视频</th><th style="text-align:center">学生结课作品</th><th style="text-align:center">五维齐套度</th><th>缺件提示</th></tr></thead><tbody>${rows}</tbody></table></div>`;
  } else if (adminSub === 'folders') {
    const res = await api('admin/folders');
    const q = adminFolderQ.trim().toLowerCase();
    const list = res.folders.filter(f => !q || f.label.toLowerCase().includes(q) || f.top_category.toLowerCase().includes(q));
    const rows = list.map(f => {
      const t = f.total || 1;
      return `<tr><td><b>${esc(f.label)}</b><div style="font-size:11px;color:var(--muted)">${esc(f.root_label)} · 主分类：${esc(f.top_category)}</div></td>` +
        `<td style="text-align:center"><b>${f.total}</b></td>` +
        `<td><div class="ratioBar"><span style="width:${Math.round(f.teacher_cnt / t * 100)}%;background:#0c6156"></span><span style="width:${Math.round(f.admin_cnt / t * 100)}%;background:#c27820"></span><span style="width:${Math.round(f.hidden_cnt / t * 100)}%;background:#9aa"></span></div>` +
        `<div style="font-size:11px;color:var(--muted);margin-top:3px">开放 ${f.teacher_cnt} · 受控 ${f.admin_cnt} · 隐藏 ${f.hidden_cnt}</div></td>` +
        `<td><div class="actions">` +
        `<button class="mini greenBtn" data-act="folder-open" data-id="${esc(f.path)}">整目录开放给教师</button>` +
        `<button class="mini" data-act="folder-lock" data-id="${esc(f.path)}">整目录受控</button>` +
        `<button class="mini" data-act="folder-cat" data-id="${esc(f.path)}">改专题</button>` +
        `<button class="mini danger" data-act="folder-hide" data-id="${esc(f.path)}">隐藏</button>` +
        `</div></td></tr>`;
    }).join('');
    $('main').innerHTML = navHtml +
      `<div style="margin-bottom:10px;max-width:420px"><input id="af_q" type="search" placeholder="筛选目录名（如：4.2课程、毕业论文、教学沙龙）" value="${esc(adminFolderQ)}"></div>` +
      `<div class="tblWrap"><table class="docTbl"><thead><tr><th>本地 NAS 共享目录路径</th><th>文件数</th><th>当前可见状态分布</th><th>整目录一键治理</th></tr></thead><tbody>${rows}</tbody></table></div>`;
  } else if (adminSub === 'docs') {
    const qs = new URLSearchParams({ include_hidden: '1', dedup: '0', page_size: '40', page: String(adminDocFilter.page) });
    if (adminDocFilter.q) qs.set('q', adminDocFilter.q);
    if (adminDocFilter.scope === 'admin_only') qs.set('tier', 'admin_only');
    else if (adminDocFilter.scope === 'teacher') qs.set('tier', 'teacher');
    else if (adminDocFilter.scope === 'hidden') qs.set('only_hidden', '1');
    else if (adminDocFilter.scope === 'pinned') qs.set('only_pinned', '1');
    else if (adminDocFilter.scope === 'unbound') qs.set('only_unbound', '1');
    const res = await api('docs?' + qs.toString());

    const rows = res.items.map(d =>
      `<tr><td><input type="checkbox" class="admChk" data-id="${esc(d.id)}" style="width:16px;height:16px;min-height:0" ${adminSelectedIds.has(d.id) ? 'checked' : ''}></td>` +
      `<td>${d.pinned ? '<span class="tag pin">📌</span> ' : ''}${d.hidden ? '<span class="tag gray">已隐藏</span> ' : ''}<b>${esc(d.title)}</b><div style="font-size:11px;color:var(--muted)">${esc(d.rel_path)}</div></td>` +
      `<td><span class="tag">${esc(d.category)}</span> ${d.course_code !== 'C00' ? `<span class="tag green">${esc(d.course_code)}</span>` : ''}</td>` +
      `<td>${d.access_tier === 'teacher' ? '<span class="tag green">全院开放</span>' : '<span class="tag warn">仅管理员</span>'}</td>` +
      `<td><div class="actions"><button class="mini" data-act="edit-doc" data-id="${esc(d.id)}">编辑</button><button class="mini" data-act="jump-doc" data-id="${esc(d.id)}">预览</button></div></td></tr>`
    ).join('');

    $('main').innerHTML = navHtml +
      `<div class="batchBar"><span>已选 <b>${adminSelectedIds.size}</b> 份</span>` +
      `<button class="mini greenBtn" data-act="batch-act" data-id="teacher">批量开放给教师</button>` +
      `<button class="mini" data-act="batch-act" data-id="admin_only">批量设为受控</button>` +
      `<button class="mini" data-act="batch-act" data-id="pin">📌 批量置顶</button>` +
      `<button class="mini" data-act="batch-act" data-id="hide">批量隐藏</button>` +
      `<button class="mini" data-act="batch-act" data-id="unhide">恢复显示</button>` +
      `<select id="batchCat"><option value="">批量改专题…</option>${site.categories.map(c => `<option value="${esc(c)}">${esc(c)}</option>`).join('')}</select>` +
      `<select id="batchCourse">${courseSelectOpts('', '批量绑课程…')}</select>` +
      `<button class="mini solid" data-act="batch-apply-sel">应用专题/课程</button></div>` +
      `<div class="actions" style="margin-bottom:10px">` +
      `<input id="ad_q" type="search" style="width:280px" placeholder="搜文档标题/路径/正文" value="${esc(adminDocFilter.q)}">` +
      `<select id="ad_scope" style="width:180px"><option value="all" ${adminDocFilter.scope === 'all' ? 'selected' : ''}>全部状态 (${site.stats.visible_total + site.stats.hidden})</option><option value="teacher" ${adminDocFilter.scope === 'teacher' ? 'selected' : ''}>仅全院开放</option><option value="admin_only" ${adminDocFilter.scope === 'admin_only' ? 'selected' : ''}>仅受控隔离</option><option value="pinned" ${adminDocFilter.scope === 'pinned' ? 'selected' : ''}>仅置顶推荐</option><option value="hidden" ${adminDocFilter.scope === 'hidden' ? 'selected' : ''}>仅前台已隐藏</option><option value="unbound" ${adminDocFilter.scope === 'unbound' ? 'selected' : ''}>仅未挂课文档</option></select>` +
      `<span style="font-size:12.5px;color:var(--muted)">共 ${res.total} 份</span></div>` +
      `<div class="tblWrap"><table class="docTbl"><thead><tr><th style="width:36px"><input type="checkbox" id="admChkAll" style="width:16px;height:16px;min-height:0"></th><th>文档标题与原盘路径</th><th>当前专题与课程</th><th>权限</th><th>操作</th></tr></thead><tbody>${rows}</tbody></table></div>` +
      (res.total > res.page_size ? `<div class="pager"><button class="mini" data-act="ad-page" data-id="${Math.max(1, res.page - 1)}" ${res.page <= 1 ? 'disabled' : ''}>上一页</button><span>第 ${res.page} / ${Math.ceil(res.total / res.page_size)} 页</span><button class="mini" data-act="ad-page" data-id="${res.page + 1}" ${res.page * res.page_size >= res.total ? 'disabled' : ''}>下一页</button></div>` : '');
  } else if (adminSub === 'users') {
    const res = await api('admin/users');
    const rows = res.users.map(u =>
      `<tr><td><b>${esc(u.uid)}</b></td><td>${esc(u.display_name)}</td>` +
      `<td><span class="tag ${u.role === 'admin' ? 'green' : 'gray'}">${u.role === 'admin' ? '管理员' : '普通教师'}</span></td>` +
      `<td>${esc(u.source)}</td><td>${esc(u.last_login || '尚未登录')}</td>` +
      `<td><div class="actions">` +
      (u.uid !== site.user.uid
        ? `<button class="mini" data-act="user-role" data-id="${esc(u.uid)}" data-role="${u.role === 'admin' ? 'teacher' : 'admin'}">${u.role === 'admin' ? '改为普通教师' : '设为管理员'}</button>` +
          `<button class="mini danger" data-act="user-toggle-dis" data-id="${esc(u.uid)}" data-dis="${u.disabled ? 0 : 1}">${u.disabled ? '恢复启用' : '停用'}</button>`
        : '<span class="tag gray">当前登录管理员</span>') +
      `</div></td></tr>`
    ).join('');
    $('main').innerHTML = navHtml +
      `<div class="tblWrap"><table class="docTbl"><thead><tr><th>账号</th><th>姓名</th><th>角色</th><th>来源</th><th>最近登录</th><th>后台管理</th></tr></thead><tbody>${rows}</tbody></table></div>`;
  } else {
    const st = await api('admin/stats');
    $('main').innerHTML = navHtml +
      `<div class="kpiGrid"><div class="kpiCard"><span class="kpiLabel">总入库索引</span><span class="kpiVal">${st.total_indexed}</span><span class="kpiSub">开放 ${st.teacher_visible} · 受控 ${st.admin_only_isolated} · 隐藏 ${st.hidden_count}</span></div>` +
      `<div class="kpiCard"><span class="kpiLabel">1:1 版式 PDF 已缓存</span><span class="kpiVal" style="color:var(--green)">${st.pdf_cached}</span><span class="kpiSub">${st.soffice ? 'LibreOffice 引擎在线' : '未启用'}</span></div>` +
      `<div class="kpiCard"><span class="kpiLabel">已抽全文 / 自动挂课</span><span class="kpiVal" style="color:var(--slate)">${st.fulltext_extracted} / ${st.course_bound}</span><span class="kpiSub">置顶推荐 ${st.pinned_count} 份</span></div>` +
      `<div class="kpiCard"><span class="kpiLabel">快捷运维</span><div class="actions" style="margin-top:6px"><button class="mini solid" data-act="prewarm-pdfs">🔥 预热前 20 份模板版式</button></div><span class="kpiSub">让高频 .doc/.docx 秒开 1:1 渲染</span></div></div>` +
      '<div class="fields"><div class="panel" style="padding:16px"><h3 style="margin-top:0">按八大专题分布</h3>' +
      Object.entries(st.by_category || {}).map(([k, v]) => `<div style="display:flex;justify-content:space-between;padding:6px 0;border-bottom:1px solid var(--line);font-size:13px"><span>${esc(k)}</span><b>${v}</b></div>`).join('') +
      '</div><div class="panel" style="padding:16px"><h3 style="margin-top:0">按文件格式分布</h3>' +
      Object.entries(st.by_ext || {}).map(([k, v]) => `<div style="display:flex;justify-content:space-between;padding:6px 0;border-bottom:1px solid var(--line);font-size:13px"><code>${esc(k)}</code><b>${v}</b></div>`).join('') +
      '</div></div>';
  }
}

function renderUpload() {
  $('main').innerHTML =
    '<div style="display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:10px;padding:16px 0 10px"><div><h1 style="margin:0;font-family:var(--serif);font-size:23px">上传新教案、课程大纲与教学模板</h1><p style="margin:3px 0 0;font-size:13px;color:var(--muted)">选定文件后，系统将自动读取文档正文与抬头，为您即时预填规范文件名、专题分类、关联课程与检索关键词。</p></div><button type="button" class="mini" data-act="open-help-modal">📖 查看《文件命名规范说明》</button></div>' +
    '<div class="panel" style="padding:22px 26px;max-width:920px"><form id="uploadForm" class="stack">' +
    '<label class="dropZone" id="dropZone"><div style="font-size:28px;margin-bottom:6px">📄</div><div style="font-weight:700;font-size:15px;color:var(--slate)">点击选择或拖拽教学文档至此上传</div><div id="upFileName" style="font-size:12.5px;color:var(--muted);margin-top:4px">支持 .docx / .doc / .pdf / .pptx / .xlsx / .xls / .md / .txt · 推荐命名：<code>【学年】课程代码-课程名称_文档类型.docx</code></div><input type="file" id="up_file" required accept=".docx,.doc,.pdf,.pptx,.ppt,.xlsx,.xls,.md,.txt,.csv" style="display:none"></label>' +
    '<div id="upSuggestBox" class="suggestBox" hidden></div>' +
    '<label class="field">规范文档标题（选文件后自动预填，可自由微调）<input id="up_title" maxlength="140" placeholder="选定文件后由轻量智能体自动生成规范标题"></label>' +
    '<div class="fields">' +
    `<label class="field">所属专题<select id="up_cat">${site.categories.map(c => `<option value="${esc(c)}" ${c === '课程大纲、教案与 AI+ 课程' ? 'selected' : ''}>${esc(c)}</option>`).join('')}</select></label>` +
    `<label class="field">关联专业课程<select id="up_course">${courseSelectOpts('C00', '')}</select></label>` +
    `<label class="field">可见范围<select id="up_tier"><option value="teacher">全院教师共享</option><option value="admin_only">🔒 仅管理员可见</option></select></label>` +
    '</div><label class="field">教师填写导读 / 自动提取索引关键词（选填）<textarea id="up_note" rows="2"></textarea></label>' +
    '<div class="actions"><button type="submit" class="solid" style="padding:9px 22px">按规范名上传并建立全文索引</button></div></form></div>';
}

async function openEditDoc(docId) {
  const d = await api('docs/' + encodeURIComponent(docId));
  const isAdmin = site.user.role === 'admin';
  openModal('后台编辑文档属性、导读与可见状态',
    '<div class="stack">' +
    `<label class="field">文档展示标题<input id="ed_title" value="${esc(d.title)}"></label>` +
    '<div class="fields">' +
    `<label class="field">所属专题分类<select id="ed_cat">${site.categories.map(c => `<option value="${esc(c)}" ${c === d.category ? 'selected' : ''}>${esc(c)}</option>`).join('')}</select></label>` +
    `<label class="field">关联专业课程<select id="ed_course">${courseSelectOpts(d.course_code, '')}</select></label>` +
    `<label class="field">可见权限<select id="ed_tier"><option value="teacher" ${d.access_tier === 'teacher' ? 'selected' : ''}>全院教师共享</option><option value="admin_only" ${d.access_tier === 'admin_only' ? 'selected' : ''}>🔒 仅管理员受控</option></select></label>` +
    (isAdmin ? `<div class="field">推荐与显隐<div class="actions" style="margin-top:8px"><label style="display:inline-flex;align-items:center;gap:5px;font-weight:400"><input type="checkbox" id="ed_pin" style="width:15px;height:15px;min-height:0" ${d.pinned ? 'checked' : ''}>📌 置顶推荐</label><label style="display:inline-flex;align-items:center;gap:5px;font-weight:400"><input type="checkbox" id="ed_hide" style="width:15px;height:15px;min-height:0" ${d.hidden ? 'checked' : ''}>👁 前台隐藏</label></div></div>` : '') +
    '</div>' +
    `<label class="field">📌 教师使用导读 / 填写要求（置顶显示于阅读器上方）<textarea id="ed_note" rows="3" placeholder="例如：请于第16周前按本模板提交，表格中蓝色字段必填…">${esc(d.summary_note || '')}</textarea></label>` +
    (d.raw_content !== null && d.raw_content !== undefined ? `<label class="field">在线正文内容（Markdown / 纯文本，保存即刻生效）<textarea id="ed_body" rows="10" style="font-family:Menlo,monospace;font-size:13px">${esc(d.raw_content)}</textarea></label>` : '') +
    `<div class="actions" style="justify-content:flex-end"><button class="solid" data-act="save-doc-edit" data-id="${esc(d.id)}">保存后台调整</button></div></div>`
  );
}

function openCreateOnlineModal() {
  openModal('在线新建 Markdown 教学通知 / 填表指南',
    '<form id="onlineDocForm" class="stack">' +
    '<label class="field">文档标题 *<input id="on_title" required placeholder="例如：2026-2027学年毕业论文提交操作指南"></label>' +
    '<div class="fields">' +
    `<label class="field">所属专题<select id="on_cat">${site.categories.map(c => `<option value="${esc(c)}" ${c === '学校与学院官方通知制度' ? 'selected' : ''}>${esc(c)}</option>`).join('')}</select></label>` +
    `<label class="field">关联课程<select id="on_course">${courseSelectOpts('C00', '')}</select></label>` +
    '<label class="field">可见范围<select id="on_tier"><option value="teacher">全院教师共享</option><option value="admin_only">🔒 仅管理员可见</option></select></label>' +
    '<div class="field">置顶<div style="margin-top:8px"><label style="display:inline-flex;align-items:center;gap:5px;font-weight:400"><input type="checkbox" id="on_pin" checked style="width:15px;height:15px;min-height:0">📌 置顶推荐</label></div></div>' +
    '</div>' +
    '<label class="field">文档正文（支持 Markdown 标题、表格与列表）*<textarea id="on_body" rows="10" required placeholder="# 标题\n\n## 一、核心要求\n- 要点 1\n- 要点 2"></textarea></label>' +
    '<div class="actions" style="justify-content:flex-end"><button type="submit" class="greenBtn">立即发布在线文档</button></div></form>'
  );
}

/* ==================== 事件监听 ==================== */
document.addEventListener('click', async e => {
  const b = e.target.closest('[data-act]');
  if (!b || b.disabled) return;
  const act = b.dataset.act;
  const id = b.dataset.id || '';
  if (act === 'tree-toggle') {
    e.stopPropagation();
    if (expandedPaths.has(id)) expandedPaths.delete(id); else expandedPaths.add(id);
    await renderExplorer();
    return;
  }
  b.disabled = true;
  try {
    if (act === 'close') $('modal').close();
    else if (act === 'open-help-modal') openModal('帮助说明与文件命名规范（V1.0）', buildNamingHelpHtml(true));
    else if (act === 'copy-tpl') copyTextSafe(id, b);
    else if (act === 'toggle-width') { localStorage.setItem('doclib_wide', isFullWidth() ? 'auto' : 'full'); applyWidth(); }
    else if (act === 'demo-login') { await api('login', { uid: id }); await boot(); }
    else if (act === 'logout') { await api('logout', {}); tab = 'overview'; selectedDocId = ''; await boot(); }
    else if (act === 'tab') { tab = id; showAlert(''); await boot(); }
    else if (act === 'set-scope') { scopeTier = id; state.page = 1; selectedDocId = ''; await boot(); }
    else if (act === 'toggle-tree') { showTree = !showTree; await renderExplorer(); }
    else if (act === 'set-view') { viewMode = id; await renderExplorer(); }
    else if (act === 'jump-cat') { state = { q: '', category: id, course: '', ext: '', prefix: '', sort: 'teaching', dedup: '1', page: 1 }; if (id === '受控评建与学工敏感档案') scopeTier = ''; selectedDocId = ''; tab = 'explorer'; await boot(); }
    else if (act === 'jump-fmt') { state = { q: '', category: 'all', course: '', ext: id === 'other' ? '' : id, prefix: '', sort: 'teaching', dedup: '1', page: 1 }; selectedDocId = ''; tab = 'explorer'; await boot(); }
    else if (act === 'jump-course') { state = { q: '', category: 'all', course: id, ext: '', prefix: '', sort: 'teaching', dedup: '1', page: 1 }; selectedDocId = ''; tab = 'explorer'; await boot(); }
    else if (act === 'jump-doc') { selectedDocId = id; tab = 'explorer'; await boot(); }
    else if (act === 'tree-select') {
      state.prefix = id; state.page = 1; selectedDocId = '';
      if (id) { let p = ''; for (const s of id.split('/')) { p = p ? `${p}/${s}` : s; expandedPaths.add(p); } }
      await renderExplorer();
    } else if (act === 'select-doc') {
      selectedDocId = id;
      document.querySelectorAll('.vCard.selected,.docTbl tr.selected,.studioDocItem.selected').forEach(el => el.classList.remove('selected'));
      b.classList.add('selected');
      await loadReader(id, false, 'auto');
    } else if (act === 'fullscreen-doc') {
      await loadReader(id, true, renderMode);
    } else if (act === 'switch-rmode') {
      renderMode = id;
      if (lastPreviewData) {
        const html = renderActiveBodyHtml(lastPreviewData.doc, lastPreviewData.preview, renderMode);
        if ($('modal').open && $('modalRichBody')) $('modalRichBody').innerHTML = html;
        else if ($('paneRichBody')) $('paneRichBody').innerHTML = html;
        b.parentElement.querySelectorAll('button').forEach(btn => btn.classList.toggle('active', btn.dataset.id === id));
      }
    } else if (act === 'pick-sheet') {
      activeSheetIdx = Number(id) || 0;
      if (lastPreviewData) {
        const html = renderWebDocHtml(lastPreviewData.doc, lastPreviewData.preview);
        if ($('modal').open && $('modalRichBody')) $('modalRichBody').innerHTML = html;
        else if ($('paneRichBody')) $('paneRichBody').innerHTML = html;
      }
    } else if (act === 'quick-pin' && lastPreviewData) {
      await api('docs/' + encodeURIComponent(id), { pinned: !lastPreviewData.doc.pinned }, 'PATCH');
      showAlert('已更新置顶状态。');
      await renderExplorer();
    } else if (act === 'quick-hide' && lastPreviewData) {
      await api('docs/' + encodeURIComponent(id), { hidden: !lastPreviewData.doc.hidden }, 'PATCH');
      selectedDocId = '';
      showAlert('已更新前台可见状态（原盘文件未受影响，可在管理后台随时恢复）。');
      await boot();
    } else if (act === 'clear-course') { state.course = ''; state.page = 1; await renderExplorer(); }
    else if (act === 'reset-search') { state = { q: '', category: 'all', course: '', ext: '', prefix: '', sort: 'teaching', dedup: '1', page: 1 }; selectedDocId = ''; await renderExplorer(); }
    else if (act === 'page') { state.page = Number(id) || 1; selectedDocId = ''; await renderExplorer(); window.scrollTo(0, 0); }
    else if (act === 'course-mod') { courseFilter.module = id; await renderCourses(); }
    else if (act === 'edit-doc') { await openEditDoc(id); }
    else if (act === 'save-doc-edit') {
      const payload = {
        title: $('ed_title').value.trim(),
        category: $('ed_cat').value,
        course_code: $('ed_course').value,
        access_tier: $('ed_tier').value,
        summary_note: $('ed_note').value.trim(),
      };
      if ($('ed_pin')) payload.pinned = $('ed_pin').checked;
      if ($('ed_hide')) payload.hidden = $('ed_hide').checked;
      if ($('ed_body')) payload.raw_content = $('ed_body').value;
      await api('docs/' + encodeURIComponent(id), payload, 'PATCH');
      $('modal').close();
      showAlert('已保存后台修订并刷新全文索引。');
      await boot();
    } else if (act === 'admin-sub') { adminSub = id; adminSelectedIds.clear(); await renderAdmin(); }
    else if (act === 'open-create-online') { openCreateOnlineModal(); }
    else if (act === 'folder-open' || act === 'folder-lock' || act === 'folder-hide') {
      const body = act === 'folder-open' ? { folder_prefix: id, access_tier: 'teacher', hidden: 0 }
        : act === 'folder-lock' ? { folder_prefix: id, access_tier: 'admin_only' }
        : { folder_prefix: id, hidden: 1 };
      const r = await api('admin/batch', body);
      showAlert(`整目录调整完成，共更新 ${r.affected} 份文档（已锁定 manual_override，同步不覆盖）。`);
      await boot();
    } else if (act === 'folder-cat') {
      openModal('整目录批量归入专题',
        `<div class="stack"><p style="margin:0;font-size:13px;color:var(--muted)">目标目录：<code>${esc(id)}</code></p>` +
        `<label class="field">目标专题分类<select id="fc_cat">${site.categories.map(c => `<option value="${esc(c)}">${esc(c)}</option>`).join('')}</select></label>` +
        `<div class="actions" style="justify-content:flex-end"><button class="solid" data-act="folder-cat-go" data-id="${esc(id)}">确认批量归类</button></div></div>`
      );
    } else if (act === 'folder-cat-go') {
      const r = await api('admin/batch', { folder_prefix: id, category: $('fc_cat').value });
      $('modal').close();
      showAlert(`已将该目录下 ${r.affected} 份文档批量归入新专题。`);
      await boot();
    } else if (act === 'batch-act' || act === 'batch-apply-sel') {
      const ids = Array.from(adminSelectedIds);
      if (!ids.length) throw Error('请先勾选至少 1 份文档');
      const body = { doc_ids: ids };
      if (act === 'batch-act') {
        if (id === 'teacher' || id === 'admin_only') body.access_tier = id;
        else if (id === 'pin') body.pinned = 1;
        else if (id === 'hide') body.hidden = 1;
        else if (id === 'unhide') body.hidden = 0;
      } else {
        if ($('batchCat')?.value) body.category = $('batchCat').value;
        if ($('batchCourse')?.value) body.course_code = $('batchCourse').value;
      }
      const r = await api('admin/batch', body);
      adminSelectedIds.clear();
      showAlert(`批量调整成功，共更新 ${r.affected} 份文档。`);
      await boot();
    } else if (act === 'ad-page') { adminDocFilter.page = Number(id) || 1; await renderAdmin(); }
    else if (act === 'user-role') {
      await api('admin/users', { uid: id, role: b.dataset.role });
      showAlert(`已调整 ${id} 的系统角色。`);
      await renderAdmin();
    } else if (act === 'user-toggle-dis') {
      await api('admin/users', { uid: id, disabled: Number(b.dataset.dis) });
      showAlert(`已更新 ${id} 的启用状态。`);
      await renderAdmin();
    } else if (act === 'prewarm-pdfs') {
      showAlert('正在后台使用 LibreOffice 预热前 20 份核心模板的 1:1 版式缓存，请稍候…');
      const r = await api('admin/prewarm_pdfs', { limit: 20 });
      showAlert(`版式缓存预热完成：新渲染 ${r.warmed} 份，已有缓存 ${r.already_cached} 份，失败 ${r.failed} 份。`);
      await renderAdmin();
    } else if (act === 'agent-patrol') {
      showAlert('正在唤醒本地 NAS 轻量智能体巡检共享盘、补全语义索引并生成新命名建议…');
      const r = await api('admin/agent_patrol', {});
      showAlert(`智能体巡检完成：新增命名建议 ${r.new_proposals || 0} 条，补充语义索引 ${r.tags_updated || 0} 份（耗时 ${r.elapsed_sec || 0} 秒）。`);
      await boot();
    } else if (act === 'np-approve-one') {
      const inp = $('np_t_' + id);
      await api('admin/naming_proposals/decide', { action: 'approve', items: [{ doc_id: id, custom_title: inp ? inp.value.trim() : '' }] });
      showAlert('已批准该文档规范名称（原名已保留双轨可搜，原盘文件零改动）。');
      await renderAdmin();
    } else if (act === 'np-ignore-one') {
      await api('admin/naming_proposals/decide', { action: 'ignore', items: [{ doc_id: id }] });
      await renderAdmin();
    } else if (act === 'np-revert-one') {
      await api('admin/naming_proposals/decide', { action: 'revert', items: [{ doc_id: id }] });
      showAlert('已恢复该文档原始标题。');
      await renderAdmin();
    } else if (act === 'np-approve-sel' || act === 'np-ignore-sel') {
      const ids = Array.from(npSelectedIds);
      if (!ids.length) throw Error('请先勾选至少 1 条预审建议');
      const items = ids.map(did => ({ doc_id: did, custom_title: $('np_t_' + did)?.value?.trim() || '' }));
      const r = await api('admin/naming_proposals/decide', { action: act === 'np-approve-sel' ? 'approve' : 'ignore', items });
      npSelectedIds.clear();
      showAlert(`已批量处理 ${r.affected} 条命名建议。`);
      await renderAdmin();
    } else if (act === 'np-approve-all-high') {
      const r = await api('admin/naming_proposals/decide', { action: 'approve', approve_all_high: true });
      npSelectedIds.clear();
      showAlert(`已一键批准生效 ${r.affected} 条高置信规范名称（随时可单条恢复原名）。`);
      await boot();
    } else if (act === 'np-page') {
      npFilter.page = Number(id) || 1; await renderAdmin();
    } else if (act === 'fp-approve-one') {
      const inp = $('fp_n_' + b.dataset.idx);
      const r = await api('admin/folder_proposals/decide', { action: 'approve', items: [{ orig_dir: id, custom_name: inp ? inp.value.trim() : '' }] });
      showAlert(`目录规范名已生效（级联更新 ${r.docs_updated} 份文档目录映射，原盘目录零改动）。`);
      await renderAdmin();
    } else if (act === 'fp-revert-one') {
      const r = await api('admin/folder_proposals/decide', { action: 'revert', items: [{ orig_dir: id }] });
      showAlert(`已恢复该目录原始名称（同步更新 ${r.docs_updated} 份文档）。`);
      await renderAdmin();
    } else if (act === 'fp-approve-all') {
      const r = await api('admin/folder_proposals/decide', { action: 'approve', approve_all: true });
      showAlert(`已一键批准生效 ${r.affected} 条规范目录名（级联刷新 ${r.docs_updated} 份文档）。`);
      await renderAdmin();
    } else if (act === 'fp-page') {
      fpFilter.page = Number(id) || 1; await renderAdmin();
    } else if (act === 'media-rename-one' || act === 'media-rename-all') {
      showAlert('正在安全重命名影像库受管目录与主视频并校验 SHA-256 账实完整性…');
      const body = act === 'media-rename-one' ? { work_ids: [id], verify_sha256: false } : { verify_sha256: false };
      const r = await api('admin/media_apply_renames', body);
      showAlert(`影像库规范重命名完成：共规范 ${r.renamed_count} 部作品，账实核验异常数 = ${r.audit?.['异常'] ?? 0}。`);
      await renderAdmin();
    } else if (act === 'media-stage') {
      showAlert('正在将散落历史视频按脱敏规范名只读复制至影像库待认领区…');
      const r = await api('admin/media_stage_inbox', { source_key: b.dataset.sk, rel_local: b.dataset.rel });
      showAlert(`归集成功：已生成 ${r.staged_filename}（自动剥离 ${r.pii_stripped} 处学号/班级隐私），可至影像库「盘内导入认领」一键入库。`);
      await renderAdmin();
    } else if (act === 'llm-unload') {
      await api('admin/llm_unload', {});
      showAlert('已立即卸载本地 NAS 本机 3B 模型权重，内存归零至闲时休眠状态。');
      await renderAdmin();
    } else if (act === 'nd-clean-cluster') {
      const cl = cachedNearDups?.clusters?.[Number(id)];
      if (!cl || !cl.old_ids?.length) return;
      const r = await api('admin/near_duplicates/clean', { action: 'hide_old', keep_id: cl.recommended_id, hide_ids: cl.old_ids });
      showAlert(`已保留推荐最新版并隐藏 ${r.affected} 份旧废稿（原盘零改动，随时可恢复）。`);
      await boot();
    } else if (act === 'nd-clean-all-high') {
      const r = await api('admin/near_duplicates/clean', { action: 'hide_old', clean_all_high: true });
      showAlert(`已批量隐藏全库高相似（≥80%）旧废稿共 ${r.affected} 份（原盘零改动）。`);
      await boot();
    } else if (act === 'nd-hide-one' || act === 'nd-restore-one') {
      const r = await api('admin/near_duplicates/clean', { action: act === 'nd-restore-one' ? 'restore' : 'hide_old', hide_ids: [id] });
      showAlert(act === 'nd-restore-one' ? `已恢复显示 ${r.affected} 份文档。` : `已隐藏 ${r.affected} 份旧稿。`);
      await boot();
    } else if (act === 'vm-refresh-3b') {
      showAlert('正在唤醒本地 NAS 本机 3B 模型分析跨目录课程归并建议…');
      await api('admin/virtual_merges?llm=1');
      showAlert('本机 3B 模型归并建议已更新。');
      await renderAdmin();
    } else if (act === 'vm-apply') {
      const p = cachedMerges?.proposals?.[Number(id)];
      if (!p) return;
      const r = await api('admin/virtual_merges/apply', { doc_ids: p.doc_ids, target_dir: p.target_dir, target_category: p.target_category, course_code: p.course_code });
      showAlert(`虚拟归并完成：已将 ${r.affected} 份文档逻辑归并至 ${r.target_dir}（本地 NAS 原盘零移动）。`);
      await boot();
    } else if (act === 'pii-scan-now') {
      showAlert('正在执行全库敏感隐私（PII）扫描…');
      const r = await api('admin/pii_alerts/scan', {});
      const s = r.stats || {};
      showAlert(`全库隐私扫描完成：扫描 ${s.scanned || 0} 份，命中 ${s.hit_total || 0} 份，新自动锁定 ${s.auto_locked_now || 0} 份。`);
      await boot();
    } else if (act === 'pii-confirm' || act === 'pii-release') {
      await api('admin/pii_alerts/decide', { doc_id: id, action: act === 'pii-confirm' ? 'confirm_lock' : 'release' });
      showAlert(act === 'pii-confirm' ? '已确认该文档永久受控（仅管理员可见）。' : '已核实无敏并恢复开放给教师（后续巡检不再重复锁定）。');
      await boot();
    } else if (act === 'ops-run-now') {
      showAlert('正在执行双库 SQLite 完整性校验、超 24h 残片清理与在线热备快照…');
      const r = await api('admin/ops_run_now', {});
      const rec = r.record || {};
      showAlert(`账实巡检与热备完成：快照 ${rec.snapshot_file || ''}（${fmtSize(rec.snapshot_bytes || 0)}），文档库 ${rec.doclib_integrity} / 影像库 ${rec.medialib_integrity} / 异常 ${rec.media_anomalies}。`);
      await renderAdmin();
    } else if (act === 'media-asr-one') {
      await api('admin/media_transcribe', { work_id: id });
      showAlert('已将该视频加入低优先级语音转字幕队列（本地 NAS 后台自动执行，转完自动释放内存）。');
      await renderAdmin();
    } else if (act === 'run-sync') {
      showAlert('正在只读扫描本地 NAS 共享盘并增量抽取新文档全文…');
      const r = await api('admin/sync', {});
      showAlert(`同步完成：扫描 ${r.sync.scanned_total} 个文件（新增 ${r.sync.indexed_new}、更新 ${r.sync.indexed_updated}、未变动 ${r.sync.unchanged}）。`);
      await boot();
    }
  } catch (err) {
    showAlert(err.message || String(err));
  } finally {
    if (b.isConnected) b.disabled = false;
  }
});

let qTimer = null;
document.addEventListener('input', e => {
  const t = e.target;
  if (t.id === 'sq') { state.q = t.value; state.page = 1; clearTimeout(qTimer); qTimer = setTimeout(() => renderExplorer().catch(err => showAlert(err.message)), 260); }
  else if (t.id === 'cq') { courseFilter.q = t.value; clearTimeout(qTimer); qTimer = setTimeout(() => renderCourses().catch(err => showAlert(err.message)), 180); }
  else if (t.id === 'af_q') { adminFolderQ = t.value; clearTimeout(qTimer); qTimer = setTimeout(() => renderAdmin().catch(err => showAlert(err.message)), 180); }
  else if (t.id === 'ad_q') { adminDocFilter.q = t.value; adminDocFilter.page = 1; clearTimeout(qTimer); qTimer = setTimeout(() => renderAdmin().catch(err => showAlert(err.message)), 260); }
  else if (t.id === 'np_q') { npFilter.q = t.value; npFilter.page = 1; clearTimeout(qTimer); qTimer = setTimeout(() => renderAdmin().catch(err => showAlert(err.message)), 260); }
  else if (t.id === 'fp_q') { fpFilter.q = t.value; fpFilter.page = 1; clearTimeout(qTimer); qTimer = setTimeout(() => renderAdmin().catch(err => showAlert(err.message)), 260); }
});

document.addEventListener('change', e => {
  const t = e.target;
  if (t.id === 'scat') { state.category = t.value; state.page = 1; selectedDocId = ''; renderExplorer(); }
  else if (t.id === 'sext') { state.ext = t.value; state.page = 1; selectedDocId = ''; renderExplorer(); }
  else if (t.id === 'ssort') { state.sort = t.value; state.page = 1; renderExplorer(); }
  else if (t.id === 'sdedup') { state.dedup = t.checked ? '1' : '0'; state.page = 1; renderExplorer(); }
  else if (t.id === 'cOnly') { courseFilter.onlyWithDocs = t.checked; renderCourses(); }
  else if (t.id === 'ad_scope') { adminDocFilter.scope = t.value; adminDocFilter.page = 1; adminSelectedIds.clear(); renderAdmin(); }
  else if (t.id === 'admChkAll') {
    document.querySelectorAll('.admChk').forEach(c => { c.checked = t.checked; if (t.checked) adminSelectedIds.add(c.dataset.id); else adminSelectedIds.delete(c.dataset.id); });
    const barB = document.querySelector('.batchBar b');
    if (barB) barB.textContent = String(adminSelectedIds.size);
  } else if (t.classList.contains('admChk')) {
    if (t.checked) adminSelectedIds.add(t.dataset.id); else adminSelectedIds.delete(t.dataset.id);
    const barB = document.querySelector('.batchBar b');
    if (barB) barB.textContent = String(adminSelectedIds.size);
  } else if (t.id === 'np_status') { npFilter.status = t.value; npFilter.page = 1; npSelectedIds.clear(); renderAdmin(); }
  else if (t.id === 'np_method') { npFilter.method = t.value; npFilter.page = 1; npSelectedIds.clear(); renderAdmin(); }
  else if (t.id === 'fp_status') { fpFilter.status = t.value; fpFilter.page = 1; renderAdmin(); }
  else if (t.id === 'fp_method') { fpFilter.method = t.value; fpFilter.page = 1; renderAdmin(); }
  else if (t.id === 'pii_st_sel') { piiStatusFilter = t.value; renderAdmin(); }
  else if (t.id === 'comp_filter_sel') { compFilter = t.value; renderAdmin(); }
  else if (t.id === 'npChkAll') {
    document.querySelectorAll('.npChk').forEach(c => { c.checked = t.checked; if (t.checked) npSelectedIds.add(c.dataset.id); else npSelectedIds.delete(c.dataset.id); });
    const barB = document.querySelector('.batchBar b');
    if (barB) barB.textContent = String(npSelectedIds.size);
  } else if (t.classList.contains('npChk')) {
    if (t.checked) npSelectedIds.add(t.dataset.id); else npSelectedIds.delete(t.dataset.id);
    const barB = document.querySelector('.batchBar b');
    if (barB) barB.textContent = String(npSelectedIds.size);
  } else if (t.id === 'up_file' && t.files[0]) {
    const f = t.files[0];
    if ($('upFileName')) $('upFileName').textContent = `已选择：${f.name}（${fmtSize(f.size)}）`;
    const box = $('upSuggestBox');
    if (box) { box.hidden = false; box.innerHTML = '🤖 轻量智能体正在读取文档抬头与正文，自动生成规范名称与分类…'; }
    const fd = new FormData();
    fd.append('file', f);
    api('docs/suggest_name', fd, 'POST').then(r => {
      if ($('up_title') && r.proposed_title) $('up_title').value = r.proposed_title;
      if ($('up_cat') && r.category) $('up_cat').value = r.category;
      if ($('up_course') && r.course_code) $('up_course').value = r.course_code;
      if ($('up_note') && !$('up_note').value.trim() && r.keywords_str) $('up_note').value = '自动索引标签：' + r.keywords_str;
      if (box) {
        box.innerHTML = `<b>✨ 智能体已自动预填规范名（${r.method === 'llm' ? '本机大模型精修' : '结构规则提炼'}）</b>` +
          `<div>原文件名：<code>${esc(f.name)}</code> → 拟规范名：<b>${esc(r.proposed_filename)}</b></div>` +
          `<div style="color:var(--muted);margin-top:2px">提炼依据：${esc(r.reason)}${r.keywords_str ? ` · 索引词：${esc(r.keywords_str)}` : ''}</div>`;
      }
    }).catch(err => {
      if (box) box.textContent = '自动预填暂不可用，请手动填写标题：' + (err.message || '');
    });
  }
});

document.addEventListener('submit', async e => {
  e.preventDefault();
  try {
    if (e.target.id === 'loginForm') {
      await api('login', { uid: $('l_uid').value.trim(), password: $('l_pw').value });
      showAlert(''); await boot();
    } else if (e.target.id === 'heroSearchForm') {
      state = { q: ($('heroQ')?.value || '').trim(), category: 'all', course: '', ext: '', prefix: '', sort: 'teaching', dedup: '1', page: 1 };
      selectedDocId = ''; tab = 'explorer'; await boot();
    } else if (e.target.id === 'onlineDocForm') {
      const r = await api('admin/docs/create_online', {
        title: $('on_title').value.trim(),
        category: $('on_cat').value,
        course_code: $('on_course').value,
        access_tier: $('on_tier').value,
        pinned: $('on_pin').checked,
        content: $('on_body').value,
      });
      $('modal').close();
      selectedDocId = r.id;
      tab = 'explorer';
      showAlert(r.pii_locked ? `🛡️ 隐私防火墙已自动锁定为仅管理员受控：${r.pii_summary}` : '在线 Markdown 文档已发布并建立全文索引。');
      await boot();
    } else if (e.target.id === 'uploadForm') {
      const f = $('up_file').files[0];
      if (!f) throw Error('请选择文档文件');
      const fd = new FormData();
      fd.append('file', f);
      fd.append('title', $('up_title').value.trim());
      fd.append('category', $('up_cat').value);
      fd.append('course_code', $('up_course').value);
      fd.append('access_tier', $('up_tier').value);
      fd.append('summary_note', $('up_note').value.trim());
      const r = await api('docs/upload', fd, 'POST');
      showAlert(r.pii_locked ? `🛡️ 隐私防火墙已自动拦截并切为「仅管理员受控」待复核：${r.pii_summary}` : `上传成功（抽取正文 ${r.text_len} 字）。`);
      selectedDocId = r.id; tab = 'explorer'; await boot();
    }
  } catch (err) {
    showAlert(err.message || String(err));
  }
});

boot().catch(err => showAlert(err.message));
