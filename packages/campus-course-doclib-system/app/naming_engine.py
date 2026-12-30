"""轻量规范命名与语义索引提取引擎（法定编号强保护 + 多源要素补齐 + 可选本地/远端 Ollama 精修）。"""
import datetime
import json
import os
import re
import urllib.request
from pathlib import Path

from doc_indexer import classify_document, match_course_code

DIRTY_COPY_RE = re.compile(r'(?:\s*[\(（]\d+[\)）]|\s*[-_—]?\s*(?:副本|copy|拷贝|复件|备份))+$', re.I)
VAGUE_VER_RE = re.compile(r'[-_—\s]*(?:最新补充版|核对修改版|最终修改版|最终版|终稿|定稿|修改版|最新版|未命名|新建)', re.I)
HASH_STEM_RE = re.compile(r'^(?:[0-9a-fA-F]{12,}|[0-9a-fA-F]{8}-[0-9a-fA-F-]{12,}|IMG_\d+|DSC_?\d+|mmexport\d+|微信图片_\d+[_\d]*)$', re.I)
WECHAT_DATE_RE = re.compile(r'微信图片_(20\d{6})\d*')
EVAL_CODE_RE = re.compile(r'(?:【(\d+[_-]\d+(?:模板|模版)?)】|(?<![0-9a-zA-Z])(\d+\.\d+(?:[-.]\d+)?)(?![0-9a-zA-Z]))')
ATTACH_RE = re.compile(r'附件\s*(\d{1,2})\s*[：:._\-—\s]*')
LEAD_SEQ_RE = re.compile(r'^\s*(?:0?\d{1,2})[\s._、\-—]+')
YEAR_SPAN_RE = re.compile(r'(20\d{2})\s*[-—–]\s*(20\d{2})')
COHORT_RE = re.compile(r'(20\d{2}届)')
YEAR_SINGLE_RE = re.compile(r'(20\d{2})\s*(?:年|级|春|秋)?')
SAFE_FILE_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')

DOC_TYPE_HINTS = [
    ('教学大纲', '课程教学大纲'),
    ('授课教案', '授课教案'),
    ('教案', '授课教案'),
    ('任务书', '任务书模板'),
    ('开题报告', '开题报告'),
    ('答辩资格', '答辩资格审查表'),
    ('评分标准', '评分标准'),
    ('撰写规范', '撰写规范模板'),
    ('工作进程', '工作进程表'),
    ('试卷分析', '试卷分析表'),
    ('考试安排', '考试安排表'),
    ('教学计划', '教学计划表'),
    ('教学实施', '教学实施情况表'),
    ('查课', '查课听课记录'),
    ('听课', '听课记录与分析'),
    ('班会', '学风班会记录'),
    ('座谈会', '师生座谈会记录'),
    ('质量年报', '质量年度报告'),
    ('就业质量', '就业质量报告'),
    ('职业规划', '职业规划指导材料'),
    ('实验教学', '实验实训材料'),
    ('实验室', '实验室管理制度'),
    ('教学沙龙', '教学沙龙与教研记录'),
    ('工作坊', '教学工作坊材料'),
    ('培养方案', '人才培养方案'),
    ('管理办法', '管理办法'),
    ('汇总表', '汇总统计表'),
    ('统计表', '汇总统计表'),
    ('一览表', '一览表'),
]


def _extract_year_tag(filename, rel_path, extracted_text, mtime_ns):
    for src in (filename, rel_path, (extracted_text or '')[:350]):
        m = COHORT_RE.search(src or '')
        if m:
            return m.group(1)
        m2 = YEAR_SPAN_RE.search(src or '')
        if m2:
            return f'{m2.group(1)}-{m2.group(2)}'
    m_wc = WECHAT_DATE_RE.search(filename or '')
    if m_wc:
        return m_wc.group(1)
    for src in (filename, rel_path, (extracted_text or '')[:300]):
        m3 = YEAR_SINGLE_RE.search(src or '')
        if m3:
            yr = int(m3.group(1))
            if 2015 <= yr <= 2030:
                return f'{yr}年'
    try:
        ns = int(mtime_ns or 0)
        if ns > 1_000_000_000_000_000:
            tz = datetime.timezone(datetime.timedelta(hours=8))
            return datetime.datetime.fromtimestamp(ns / 1e9, tz=tz).strftime('%Y年')
    except Exception:
        pass
    return ''


def _extract_eval_code(filename, rel_path):
    for src in (filename, rel_path):
        matches = list(EVAL_CODE_RE.finditer(src or ''))
        for m in reversed(matches):
            code = (m.group(1) or m.group(2) or '').replace('模板', '').replace('模版', '').strip('_-')
            if code and not code.startswith('202') and len(code) <= 8:
                return code
    return ''


def _extract_doc_type(filename, rel_path, extracted_text, ext):
    if ext in ('.jpg', '.jpeg', '.png', '.webp', '.gif'):
        return '现场图档'
    hay = f'{filename} {rel_path} {(extracted_text or "")[:240]}'
    for kw, label in DOC_TYPE_HINTS:
        if kw in hay:
            return label
    if ext in ('.pptx', '.ppt'):
        return '教学课件'
    if ext in ('.xlsx', '.xls', '.csv'):
        return '统计数据表'
    return ''


def _clean_core_stem(stem):
    s = (stem or '').strip()
    s = DIRTY_COPY_RE.sub('', s).strip()
    s = DIRTY_COPY_RE.sub('', s).strip()
    s = VAGUE_VER_RE.sub('', s).strip()
    s = re.sub(r'（已完成至\d+）|\(已完成至\d+\)', '', s)
    s = re.sub(r'\s+', ' ', s).strip(' _-—·')
    return s


def _parent_topic(rel_path):
    parts = [p for p in (rel_path or '').split('/') if p]
    if len(parts) < 2:
        return ''
    parent = parts[-2]
    parent = re.sub(r'^\d+\.\d+(?:[-.]\d+)?\s*', '', parent)
    parent = re.sub(r'^【[^】]+】', '', parent)
    return parent.strip()[:28]


def _build_keywords(year_tag, eval_code, attach_no, course_code, course_name, doc_type, category, parent_topic):
    kws = []
    for item in (year_tag, eval_code, f'附件{attach_no}' if attach_no else '', course_code if course_code != 'C00' else '', course_name, doc_type, category, parent_topic):
        val = str(item or '').strip()
        if val and val not in kws:
            kws.append(val)
    return kws[:10]


def propose_name_and_tags(filename, rel_path='', ext='', extracted_text='', mtime_ns=0, courses_map=None, source_key='college'):
    """规则 + 结构化正文提炼规范名称与语义索引词，同时标记是否建议交由大模型精修。"""
    courses_map = courses_map or {}
    ext = (ext or Path(filename).suffix).lower()
    raw_stem = Path(filename).stem
    reasons = []

    has_copy = bool(DIRTY_COPY_RE.search(raw_stem))
    has_vague = bool(VAGUE_VER_RE.search(raw_stem))
    is_hash = bool(HASH_STEM_RE.match(raw_stem.strip()))
    has_lead_seq = bool(LEAD_SEQ_RE.match(raw_stem)) and not re.match(r'^\d+\.\d+', raw_stem)

    if has_copy:
        reasons.append('去除重复拷贝后缀')
    if has_vague:
        reasons.append('清洗含混版本词')
    if is_hash:
        reasons.append('替换无意义哈希/微信导出名')
    if has_lead_seq:
        reasons.append('去除孤立流水序号')

    eval_code = _extract_eval_code(filename, rel_path)
    m_att = ATTACH_RE.search(raw_stem)
    attach_no = f'{int(m_att.group(1)):02d}' if m_att else ''
    year_tag = _extract_year_tag(filename, rel_path, extracted_text, mtime_ns)
    course_code = match_course_code(filename, rel_path, extracted_text, courses_map)
    course_name = (courses_map.get(course_code) or {}).get('name', '') if course_code != 'C00' else ''
    category, access_tier, _ = classify_document(source_key, rel_path, filename, ext, extracted_text)
    doc_type = _extract_doc_type(filename, rel_path, extracted_text, ext)
    parent_topic = _parent_topic(rel_path)

    cleaned = _clean_core_stem(raw_stem)
    if has_lead_seq:
        cleaned = LEAD_SEQ_RE.sub('', cleaned).strip()

    # 若原名本身是纯哈希/微信图片，用目录主题 + 日期 + 原短码重构
    if is_hash:
        m_wc = WECHAT_DATE_RE.search(raw_stem)
        date_s = m_wc.group(1) if m_wc else (year_tag or '日期未标')
        tail_id = raw_stem[-4:]
        base_topic = parent_topic or category
        prefix = f'【{eval_code}】{date_s}_' if eval_code else f'【{date_s}】'
        proposed_title = f'{prefix}{base_topic}_{doc_type or "图档"}_{tail_id}'
        confidence = 'high'
        reasons.append('按父目录主题与日期重构规范名')
    elif attach_no:
        # 保护学校官方附件号
        body_part = ATTACH_RE.sub('', cleaned).strip('：:《》 _-')
        org_pat = os.environ.get('ORG_PREFIX_REGEX', r'^(?:某传媒艺术高校|本校)(?:本科)?')
        body_part = re.sub(org_pat, '', body_part).strip()
        yr_pre = f'【{year_tag}】' if year_tag and year_tag not in body_part else ''
        proposed_title = f'{yr_pre}附件{attach_no}_{body_part or cleaned}'
        confidence = 'high'
        reasons.append(f'保留官方附件{attach_no}编号并补齐届别/年份')
    else:
        # 去掉核心名中已重复的前缀代码
        core = re.sub(r'^【[^】]{1,14}】\s*', '', cleaned).strip(' _-：:')
        if not core and extracted_text:
            first_ln = next((ln.strip() for ln in extracted_text.split('\n') if len(ln.strip()) >= 4), '')
            core = first_ln[:36]
            if core:
                reasons.append('从文档首段提取标题')

        parts = []
        if eval_code:
            parts.append(f'【{eval_code}】')
            if year_tag and year_tag[:4] not in core:
                parts.append(f'{year_tag}_')
                reasons.append(f'补齐{year_tag}标识')
        elif year_tag and year_tag[:4] not in core:
            parts.append(f'【{year_tag}】')
            reasons.append(f'补齐{year_tag}标识')
        if course_code != 'C00' and course_name and course_name not in core:
            parts.append(f'{course_code}-{course_name}_')
            reasons.append(f'补齐关联课程{course_code}')
        body_s = core or cleaned or doc_type or category or '教学文档'
        if doc_type and doc_type not in body_s and len(body_s) <= 22 and not body_s.endswith(('表', '书', '单', '稿', '案', '报', '件', '法', '录')):
            body_s = f'{body_s}_{doc_type}'
        proposed_title = ''.join(parts) + body_s
        # 判断是否需要大模型进一步语义精修（长口语句、含多余括号/备注、或无明显结构）
        needs_llm = (
            len(core) >= 24
            or '，' in core
            or '、' in core
            or has_lead_seq
            or has_vague
            or (not eval_code and not attach_no and course_code == 'C00' and len(core) >= 16)
        )
        confidence = 'needs_llm' if needs_llm else 'high'

    proposed_title = SAFE_FILE_RE.sub('_', proposed_title).strip('._ ')[:96] or raw_stem
    already_clean = (proposed_title == raw_stem and not reasons)
    if not reasons:
        reasons.append('已符合基础规范，仅补充结构化检索标签')

    keywords = _build_keywords(year_tag, eval_code, attach_no, course_code, course_name, doc_type, category, parent_topic)
    return {
        'already_clean': already_clean,
        'proposed_title': proposed_title,
        'proposed_filename': f'{proposed_title}{ext}',
        'category': category,
        'access_tier': access_tier,
        'course_code': course_code,
        'course_name': course_name,
        'keywords': keywords,
        'keywords_str': ' '.join(keywords),
        'confidence': confidence,
        'reason': '；'.join(dict.fromkeys(reasons))[:120],
    }


def refine_batch_with_ollama(items, ollama_url='http://127.0.0.1:11434/api/chat', model='qwen4:35b-a3b-dflash2-nvfp4', timeout=40):
    """调用本地/局域网 Ollama 模型批量精修疑难文件名，返回 {idx: (title, reason)}。"""
    if not items:
        return {}
    sys_prompt = (
        '你是高校学院文档档案规范命名智能体。将输入的原始文件名结合所在目录、已有规则前缀与正文首段提炼为简洁、专业、统一的中文标题（不含扩展名）。\n'
        '硬性规则：\n'
        '1. 必须保留评建指标号（如【1.2-4】【4.2.1】【7_3】）或官方附件号（如附件02），严禁删改数字编号；\n'
        '2. 必须保留真实年份/学年/届别（如【2025-2026】【2027届】【2026春】），绝不编造不存在的年份；\n'
        '3. 去除无意义的流水号（如01/02）、重复尾巴(1)/副本、口语化长句（如“扎实推进…”），压缩至14-36字以内；\n'
        '4. 严格输出JSON：{"items":[{"idx":0,"title":"规范标题","reason":"一句话提炼依据"}]}。'
    )
    payload = {
        'model': model,
        'think': False,
        'stream': False,
        'format': 'json',
        'options': {'temperature': 0.1, 'num_predict': min(2400, 130 * len(items) + 120)},
        'messages': [
            {'role': 'system', 'content': sys_prompt},
            {'role': 'user', 'content': json.dumps(items, ensure_ascii=False)},
        ],
    }
    req = urllib.request.Request(
        ollama_url,
        data=json.dumps(payload).encode('utf-8'),
        headers={'Content-Type': 'application/json'},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        res = json.loads(resp.read().decode('utf-8'))
    content = (res.get('message') or {}).get('content') or ''
    parsed = json.loads(content)
    out = {}
    for it in (parsed.get('items') or []):
        idx = it.get('idx')
        title = SAFE_FILE_RE.sub('_', str(it.get('title') or '').strip()).strip('._ ')[:96]
        reason = str(it.get('reason') or '本机大模型语义精修').strip()[:120]
        if isinstance(idx, int) and len(title) >= 4:
            out[idx] = (title, reason)
    return out


# ==================== 影像作品规范命名与散落视频 PII 脱敏 ====================

MEDIA_EXTS = {'.mp4', '.mov', '.avi', '.mkv', '.wmv', '.flv', '.m4v', '.mpg', '.mpeg', '.mts'}
PII_VID_CLASS_RE = re.compile(r'(?:^|\s)\d{2,4}级?[\u4e00-\u9fff]{2,12}\d{0,2}班\s*')
PII_VID_STUID_RE = re.compile(r'(?<![0-9a-zA-Z])[A-Za-z]?(?:19|20)\d{2}\d{6,12}(?![0-9])')
PII_VID_PHONE_RE = re.compile(r'(?<!\d)1[3-9]\d{9}(?!\d)')


def clean_double_brackets(title):
    """将【7_3】【2024-2025】规整为单前缀【7_3】2024-2025_，使标题更清爽。"""
    s = re.sub(r'^【([^】]+)】\s*【([^】]+)】\s*', r'【\1】\2_', str(title or '').strip())
    return re.sub(r'_{2,}', '_', s).strip('_ ')


def normalize_term_short(term):
    t = str(term or '').strip().replace('—', '-').replace('–', '-')
    t = re.sub(r'\s*秋季$', '秋', t)
    t = re.sub(r'\s*春季$', '春', t)
    t = re.sub(r'\s+', '', t)
    return t or '未分学期'


def build_media_standard_name(work_id, pool, term_or_year, course_code, origin_type, title, director, ext, courses_map=None):
    """生成影像库统一标准归档文件名、学期目录与作品包目录：archive/<主库>/<2018-2019春>/【作品ID】课程或来源-《片名》_导演/。"""
    courses_map = courses_map or {}
    ext = (ext or '.mp4').lower()
    if not ext.startswith('.'):
        ext = '.' + ext
    t_short = normalize_term_short(term_or_year)
    clean_title = SAFE_FILE_RE.sub('_', str(title or '未命名作品').strip('《》 ')).strip('._ ')[:44] or '未命名作品'
    clean_dir = SAFE_FILE_RE.sub('_', str(director or '').split('、')[0].strip()).strip('._ ')[:16]

    cc = (course_code or 'C00').upper()
    if cc != 'C00' and cc in courses_map:
        cname = str(courses_map[cc].get('name') or '').split('（')[0].strip()[:10]
        src_tag = f'{cc}{cname}'
    elif origin_type:
        src_tag = SAFE_FILE_RE.sub('', str(origin_type).strip())[:10]
    elif pool == 'classic':
        src_tag = '经典参考'
    elif pool == 'teacher':
        src_tag = '教师创作'
    else:
        src_tag = '学生作品'

    dir_part = f'_{clean_dir}' if clean_dir else ''
    core_label = f'{src_tag}-《{clean_title}》{dir_part}'
    std_stem = SAFE_FILE_RE.sub('_', f'【{t_short}】{core_label}').strip('._ ')[:96]
    folder_name = SAFE_FILE_RE.sub('_', f'【{work_id}】{core_label}').strip('._ ')[:72]
    return {
        'std_stem': std_stem,
        'std_filename': f'{std_stem}{ext}',
        'std_term_dir': SAFE_FILE_RE.sub('_', t_short).strip('._ ')[:20] or '未分学期',
        'std_folder_name': folder_name,
    }


# ==================== 文件夹（目录）名称规范治理引擎 ====================

FOLDER_NOISE_NOTES_RE = re.compile(
    r'(?:（(?:正反打|两张图片为一页\s*正反打|交教务|发学院参考|修改版|最终版\d*|提供文件为[^）]{2,30}|教务处[^）]{0,20}|二级学院|截至[\d.]+)）'
    r'|\((?:教务处[^)]{0,20}|二级学院|正反打|交教务|发学院参考|修改版)\)'
    r'|\s*[-—–]\s*交给教务版本'
    r'|打印版)',
    re.I,
)
FOLDER_EMOJI_RE = re.compile(r'[\u2600-\u27bf\ufe0f]+')
FOLDER_TRAILING_PUNCT_RE = re.compile(r'[\s;；,，。、\-—–_]+$')
_COLLECTORS = '|'.join(re.escape(x.strip()) for x in os.environ.get('COLLECTOR_NAMES', '张敏,李华').split(',') if x.strip())
FOLDER_COLLECTOR_RE = re.compile(rf'[-—–_]\s*(?:{_COLLECTORS})\s*$')
FOLDER_INDICATOR_RE = re.compile(r'^(?:【(\d+[_.-]\d+(?:[_.-]\d+)?)】|(\d+\.\d+(?:[-.]\d+)?))\s*[-—–_：:\s]*(.*)$')
FOLDER_ISOLATED_NUM_RE = re.compile(r'^(\d{1,2})\.\s*(.+)$')
FOLDER_STU_SEQ_CLASS_RE = re.compile(
    r'^(?:序号\s*\d+\s+)?(\d{2,4})级?\s*(广电|广编|电编|智影|广播电视编导|专转本)[^0-9\s]{0,8}?(\d{1,2})班\s+([\u4e00-\u9fff]{2,5})$'
)
FOLDER_STU_NAME_CLASS_RE = re.compile(
    r'^([\u4e00-\u9fff]{2,5})\s+(\d{2,4})级?\s*(广电|广编|电编|智影|广播电视编导|专转本)[^0-9\s]{0,8}?(\d{1,2})班$'
)

EXACT_FOLDER_OVERRIDES = {
    '智能影像与创意媒体学院评建任务支撑材料': ('评建任务支撑材料', '精简重复学院前缀'),
    '智能影像与创意媒体学院教育质量监测数据填报': ('教育质量监测数据填报', '精简重复学院前缀'),
    '智能影像与创意媒体学院教师成果汇总（截至26.11）': ('【2026年11月】学院教师成果汇总', '规范截止日期为标准前缀'),
    '2027届某传媒艺术高校本科毕业论文（设计）工作相关附件': ('【2027届】本科毕业论文（设计）工作附件', '去除冗余校名并规范届别前缀'),
    '某传媒艺术高校期末考核附件26.7.3': ('【2026年】期末考核工作规范与附件', '去除冗余校名并规范日期后缀'),
    '学院文件汇总（2026年初至9月10日）': ('【2026年】学院文件汇总_01-09月', '规范时间区间写法'),
    '学院文件汇总（2026年初至9月）': ('【2026年】学院文件汇总_01-09月', '规范时间区间写法'),
    '20206创字头文件（至9月10日）': ('【2026年】创字头文件汇总', '修正年份笔误 20206→2026'),
    '2026广字头文件': ('【2026年】广字头文件汇总', '统一公文汇编目录格式'),
    '12.“Al+”课程、网络课程建设材料': ('AI+课程与网络课程建设材料', '修正 Al+→AI+ 拼写并去除孤立序号'),
    '影导1期末考试打印版⚠️': ('影视导演1_期末考试卷', '去除警告表情符号与打印版尾缀'),
    '12.11观看照片': ('12月11日_观看活动照片', '规范月日格式避免误作指标号'),
    '已替换': ('历史归档备份_已替换旧版', '将含混目录还原为规范归档名'),
    '7-3': ('【7_3】本科教学计划支撑表', '规范指标目录名'),
    '（发学院参考）相关联基础数据表': ('相关联基础数据表（学院参考）', '移除临时分发前缀'),
    '【20261102】智能影像与创意媒体学院科研底账材料包v1.0(1)': ('【20261102】学院科研底账材料包_V1.0', '去除 (1) 拷贝后缀并统一版本号'),
    '26上入党积极分子登记表（正反打）': ('【2026上半年】入党积极分子登记表', '规范半年标识并去除打印备注'),
    '26下入党积极分子登记表（正反打）': ('【2026下半年】入党积极分子登记表', '规范半年标识并去除打印备注'),
    '课程+AI模块定位与阐述5.6': ('课程+AI模块定位与阐述', '去除非标准尾部日期 5.6'),
    '新教师培训2026.8.25': ('【20260825】新教师培训材料', '规范日期前缀'),
    '广播电视导论26-27（最终版1201）': ('【2026-2027】广播电视导论_期末考核材料', '去除最终版尾缀并规范学年'),
    '公开课听课纪录表-网络视听传播系': ('网络视听传播系_公开课听课记录表', '修正纪录→记录并统一系部前置'),
}


def _norm_major_short(raw):
    if '智影' in raw:
        return '智影'
    if '专转本' in raw:
        return '广编专转本'
    return '广编'


def _match_course_for_folder(text, courses_map):
    if not courses_map:
        return '', ''
    clean = re.sub(r'[《》\s]', '', text)
    best = ('', '', 0)
    for code, info in courses_map.items():
        if code == 'C00':
            continue
        cname = str(info.get('name') or '').strip()
        base_name = cname.split('（')[0].strip()
        for cand in [cname, base_name] + [str(a).strip() for a in (info.get('aliases') or []) if len(str(a).strip()) >= 4]:
            if not cand or len(cand) < 3:
                continue
            if cand == clean or cand in clean:
                if len(cand) > best[2]:
                    best = (code, base_name or cname, len(cand))
    return best[0], best[1]


def _normalize_term_phrases(text):
    """将目录名中多种不统一学期写法归一为 2025-2026秋 / 2025-2026春 / 2026-2027秋。"""
    s = text
    s = re.sub(r'20(\d{2})\s*[-—–]\s*20(\d{2})\s*(?:学年)?(?:第一学期|一学期|秋季学期|上|-1)(?:（[^）]*）)?', r'20\1-20\2秋', s)
    s = re.sub(r'20(\d{2})\s*[-—–]\s*20(\d{2})\s*(?:学年)?(?:第二学期|二学期|春季学期|下|-2)(?:（[^）]*）)?', r'20\1-20\2春', s)
    s = re.sub(r'(?<!\d)(\d{2})\s*[-—–]\s*(\d{2})\s*(?:学年)?(?:第一学期|一学期|秋季学期|上|-1)', r'20\1-20\2秋', s)
    s = re.sub(r'(?<!\d)(\d{2})\s*[-—–]\s*(\d{2})\s*(?:学年)?(?:第二学期|二学期|春季学期|下|-2)', r'20\1-20\2春', s)
    s = re.sub(r'2026年秋季学期(?:（[^）]*）)?', '2026-2027秋', s)
    s = re.sub(r'2026年春季学期(?:（[^）]*）)?', '2025-2026春', s)
    s = re.sub(r'(?<!20)(?<![0-9])(2[0-7])级', r'20\1级', s)
    return s


def propose_folder_segment(seg, parent_segs=(), courses_map=None):
    """将单个原始目录名节点规整为标准文件夹名，返回 {proposed_name, reason, confidence, changed}。"""
    raw = str(seg or '').strip()
    if not raw:
        return {'proposed_name': raw, 'reason': '', 'confidence': 'high', 'changed': False}

    # 0. Exact overrides for known typos / special folders
    if raw in EXACT_FOLDER_OVERRIDES:
        prop, rsn = EXACT_FOLDER_OVERRIDES[raw]
        return {'proposed_name': prop, 'reason': rsn, 'confidence': 'high', 'changed': prop != raw}

    if raw == '新建文件夹':
        parent = str(parent_segs[-1] if parent_segs else '').strip()
        if '听课' in parent:
            return {'proposed_name': '前两周听课现场图档与记录', 'reason': '结合父目录语境还原空白新建文件夹', 'confidence': 'high', 'changed': True}
        p_clean = re.sub(r'^【[^】]+】', '', parent)[:14] or '教学档案'
        return {'proposed_name': f'{p_clean}_补充材料与图档', 'reason': '结合父目录语境还原空白新建文件夹', 'confidence': 'high', 'changed': True}

    reasons = []
    s = raw

    # Student class/name folders in controlled L8/L9 archives
    m_sc = FOLDER_STU_SEQ_CLASS_RE.match(s)
    if m_sc:
        yr = m_sc.group(1) if len(m_sc.group(1)) == 4 else f'20{m_sc.group(1)}'
        maj = _norm_major_short(m_sc.group(2))
        cls_n = f'{int(m_sc.group(3)):02d}'
        prop = f'{yr}级{maj}{cls_n}班_{m_sc.group(4)}'
        return {'proposed_name': prop, 'reason': '统一学生班级与姓名排序格式（去乱序序号）', 'confidence': 'high', 'changed': prop != raw}

    m_nc = FOLDER_STU_NAME_CLASS_RE.match(s)
    if m_nc:
        yr = m_nc.group(2) if len(m_nc.group(2)) == 4 else f'20{m_nc.group(2)}'
        maj = _norm_major_short(m_nc.group(3))
        cls_n = f'{int(m_nc.group(4)):02d}'
        prop = f'{yr}级{maj}{cls_n}班_{m_nc.group(1)}'
        return {'proposed_name': prop, 'reason': '统一学生班级前置与姓名格式', 'confidence': 'high', 'changed': prop != raw}

    # 1. Typos, emojis, copy tails, trailing punctuation, printing/flow notes
    if 'Al+' in s:
        s = s.replace('Al+', 'AI+')
        reasons.append('修正 Al+→AI+ 拼写')
    if '党建设工作关材料' in s:
        s = s.replace('党建设工作关材料', '党建工作相关材料')
        reasons.append('修正笔误')
    if '纪录表' in s:
        s = s.replace('纪录表', '记录表')
        reasons.append('统一为记录表')

    s2 = FOLDER_EMOJI_RE.sub('', s)
    if s2 != s:
        s = s2
        reasons.append('去除异常符号')

    s2 = DIRTY_COPY_RE.sub('', s).strip()
    if s2 != s:
        s = s2
        reasons.append('去除拷贝副本尾缀')

    s2 = FOLDER_NOISE_NOTES_RE.sub('', s).strip()
    if s2 != s:
        s = s2
        reasons.append('去除打印/流转临时备注')

    s2 = FOLDER_TRAILING_PUNCT_RE.sub('', s).strip()
    if s2 != s:
        s = s2
        reasons.append('去除末尾异常标点')

    # Strip collector names on official evaluation folders
    if FOLDER_COLLECTOR_RE.search(s):
        s = FOLDER_COLLECTOR_RE.sub('', s).strip()
        reasons.append('去除行政收集经办人后缀')

    # Normalize spaces & stray plus signs
    s = re.sub(r'\s+', ' ', s).strip()
    if '+' in s and not re.search(r'(?:AI|3|课程)\+', s, re.I) and '党政联席' not in s and '满意度' not in s:
        s = s.replace('+', '_')
        reasons.append('规范连接符')

    # 2. Check evaluation indicator prefix (e.g. 6.1, 4.2.1, 6.1-7, 【8_7】)
    ind_code = ''
    m_ind = FOLDER_INDICATOR_RE.match(s)
    if m_ind:
        cand_ind = (m_ind.group(1) or m_ind.group(2) or '').strip()
        rest = (m_ind.group(3) or '').strip(' -—–_：:')
        if cand_ind and not cand_ind.startswith('202') and rest:
            ind_code = cand_ind
            s = rest
            if not raw.startswith(f'【{ind_code}】'):
                reasons.append(f'统一指标前缀【{ind_code}】')
    else:
        # Check isolated checklist number like "6.学校领导..." or "11.青年教师..."
        m_iso = FOLDER_ISOLATED_NUM_RE.match(s)
        if m_iso and len(m_iso.group(2).strip()) >= 4:
            s = m_iso.group(2).strip()
            reasons.append('去除孤立清单序号')
        elif re.match(r'^(0\d)\s+(.+)$', s):
            m_b = re.match(r'^(0\d)\s+(.+)$', s)
            s = f'{m_b.group(1)}_{m_b.group(2).strip()}'
            reasons.append('统一子桶下划线分隔')

    # 3. Normalize academic year / semester / grade phrases
    s_term = _normalize_term_phrases(s)
    if s_term != s:
        s = s_term
        reasons.append('统一学年学期/年级格式')

    # 4. Standardize teacher project-based course scheme or survey folders
    m_proj = re.match(r'^《([^》]+)》\s*(项目制教学方案|项目制改革任务书)\s*[-—–_]\s*([\u4e00-\u9fff]{2,4})$', s)
    if m_proj:
        cname_raw, doc_kind, teacher = m_proj.group(1).strip(), m_proj.group(2), m_proj.group(3)
        cc, _ = _match_course_for_folder(cname_raw, courses_map)
        prefix_c = f'{cc}-' if cc else ''
        prop = f'{prefix_c}{cname_raw}_{doc_kind}_{teacher}'
        reasons.append('统一课程项目制方案目录格式')
        return {'proposed_name': prop, 'reason': '；'.join(dict.fromkeys(reasons)), 'confidence': 'high', 'changed': prop != raw}

    # Exact course folder matching (e.g. "新闻采访与写作", "纪录片创作", "《媒介批评》")
    if not ind_code and len(s) <= 22 and not re.search(r'^\d{4}', s) and not re.search(r'班|奖学金|助学金|第[一二三四五六七八九十]章|第[一二三四五六七八]学期', s):
        cc, std_cname = _match_course_for_folder(s, courses_map)
        stripped_s = re.sub(r'[《》]', '', s).strip()
        if cc and (stripped_s == std_cname or stripped_s in (std_cname + '基础', std_cname.replace('基础', ''))):
            prop = f'{cc}-{std_cname}'
            if prop != raw:
                reasons.append(f'自动挂接课程代码{cc}')
                return {'proposed_name': prop, 'reason': '；'.join(dict.fromkeys(reasons)), 'confidence': 'high', 'changed': True}

    # 5. Reassemble with indicator / term single-bracket prefix
    if ind_code:
        # If s starts with 202X-202Y秋/春, separate cleanly with underscore
        s = re.sub(r'^(20\d{2}-20\d{2}[春秋])\s*', r'\1_', s)
        prop = f'【{ind_code}】{s}'
    else:
        m_lead_term = re.match(r'^(20\d{2}-20\d{2}[春秋])\s*[-_ ]*(.+)$', s)
        if m_lead_term:
            prop = f'【{m_lead_term.group(1)}】{m_lead_term.group(2).strip()}'
        else:
            prop = s

    prop = SAFE_FILE_RE.sub('_', prop).strip('._ ')[:64] or raw
    prop = clean_double_brackets(prop)
    needs_llm = (len(prop) >= 24) or ('、' in prop and len(prop) >= 18) or ('等材料' in prop and len(prop) >= 18)
    changed = (prop != raw)
    if not reasons and changed:
        reasons.append('规范目录结构与格式')
    return {
        'proposed_name': prop,
        'reason': '；'.join(dict.fromkeys(reasons))[:120] if reasons else '已符合基础目录规范',
        'confidence': 'needs_llm' if needs_llm else 'high',
        'changed': changed,
    }


def refine_folders_with_ollama(items, ollama_url='http://127.0.0.1:11434/api/chat', model='qwen4:35b-a3b-dflash2-nvfp4', timeout=45):
    """调用本机 Ollama 模型批量精修偏长或口语化文件夹名，返回 {idx: (name, reason)}。"""
    if not items:
        return {}
    sys_prompt = (
        '你是高校学院档案目录规范治理智能体。将输入的冗长或口语化文件夹名精炼为简洁、规范的中文目录名。\n'
        '硬性规则：\n'
        '1. 必须原样保留开头【指标号】（如【6.1-7】【5.2-6】【1.2-4】）或【学年学期】（如【2026-2027秋】），严禁改动数字编号；\n'
        '2. 去除“本学年”“相关”“等方面的材料”“原始材料汇总”等冗余套话，保留核心业务主题，控制在 8-22 字以内；\n'
        '3. 严禁编造年份或课程号，严禁使用 / \\ : * ? " < > | ；\n'
        '4. 严格输出JSON：{"items":[{"idx":0,"name":"精炼目录名","reason":"一句话依据"}]}。'
    )
    payload = {
        'model': model,
        'think': False,
        'stream': False,
        'format': 'json',
        'options': {'temperature': 0.1, 'num_predict': min(2200, 110 * len(items) + 120)},
        'messages': [
            {'role': 'system', 'content': sys_prompt},
            {'role': 'user', 'content': json.dumps(items, ensure_ascii=False)},
        ],
    }
    req = urllib.request.Request(
        ollama_url,
        data=json.dumps(payload).encode('utf-8'),
        headers={'Content-Type': 'application/json'},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        res = json.loads(resp.read().decode('utf-8'))
    content = (res.get('message') or {}).get('content') or ''
    parsed = json.loads(content)
    out = {}
    for it in (parsed.get('items') or []):
        idx = it.get('idx')
        name = SAFE_FILE_RE.sub('_', str(it.get('name') or '').strip()).strip('._ ')[:48]
        name = clean_double_brackets(name)
        reason = str(it.get('reason') or '本机大模型精炼目录名').strip()[:100]
        if isinstance(idx, int) and len(name) >= 3:
            out[idx] = (name, reason)
    return out


def build_folder_governance_map(rel_paths, courses_map=None, llm_overrides=None):
    """基于全部文档 rel_path 构建全层级目录治理表（orig_dir -> governance record）。"""
    llm_overrides = llm_overrides or {}
    from collections import Counter

    dir_counts = Counter()
    for rp in rel_paths:
        parts = [p for p in str(rp or '').split('/') if p]
        if len(parts) < 2:
            continue
        dirs = parts[:-1]
        for d in range(2, len(dirs) + 1):
            dir_counts['/'.join(dirs[:d])] += 1

    # Top-down compute standardized segment & full proposed_dir
    seg_cache = {}
    records = {}
    for orig_dir in sorted(dir_counts.keys(), key=lambda x: (x.count('/'), x)):
        parts = orig_dir.split('/')
        sk = parts[0]
        orig_name = parts[-1]
        parent_orig = '/'.join(parts[:-1])
        parent_std = records[parent_orig]['proposed_dir'] if parent_orig in records else sk
        parent_segs = tuple(parts[1:-1])

        cache_key = (orig_name, parent_segs[-1] if parent_segs else '')
        if orig_dir in llm_overrides:
            prop_name, rsn = llm_overrides[orig_dir]
            method = 'llm'
            conf = 'high'
        elif orig_name in llm_overrides:
            prop_name, rsn = llm_overrides[orig_name]
            method = 'llm'
            conf = 'high'
        else:
            if cache_key not in seg_cache:
                seg_cache[cache_key] = propose_folder_segment(orig_name, parent_segs, courses_map)
            info = seg_cache[cache_key]
            prop_name = info['proposed_name']
            rsn = info['reason']
            method = 'rule'
            conf = info['confidence']

        proposed_dir = f'{parent_std}/{prop_name}'
        records[orig_dir] = {
            'orig_dir': orig_dir,
            'source_key': sk,
            'level': len(parts) - 1,
            'orig_name': orig_name,
            'proposed_name': prop_name,
            'proposed_dir': proposed_dir,
            'doc_count': dir_counts[orig_dir],
            'confidence': conf,
            'method': method,
            'reason': rsn,
            'changed': (prop_name != orig_name) or (proposed_dir != orig_dir),
        }
    return records


def parse_scattered_video_name(filename, rel_path=''):
    """解析共享盘散落历史视频名，自动剥离学号/班级/手机号 PII 并提炼片名与导演。"""
    p = Path(filename)
    ext = p.suffix.lower() or '.mp4'
    stem = p.stem
    pii_hits = 0

    m_yr = re.search(r'(20\d{2})', stem)
    yr_tag = f'{m_yr.group(1)}-{int(m_yr.group(1)) + 1}' if m_yr else '历年归档'
    if not m_yr:
        m_cls = re.search(r'(?:^|\s)(2[0-7])[\u4e00-\u9fff]{2,10}\d*班', stem)
        if m_cls:
            y = 2000 + int(m_cls.group(1))
            yr_tag = f'{y}-{y + 1}'

    cleaned, n1 = PII_VID_CLASS_RE.subn(' ', stem)
    cleaned, n2 = PII_VID_STUID_RE.subn(' ', cleaned)
    cleaned, n3 = PII_VID_PHONE_RE.subn(' ', cleaned)
    pii_hits = n1 + n2 + n3
    cleaned = re.sub(r'\s+', ' ', cleaned).strip()

    # 提取片名与导演
    title = ''
    director = ''
    m_book = re.search(r'《([^》]{1,40})》', cleaned)
    if m_book:
        title = m_book.group(1).strip()
        rest = re.sub(r'《[^》]+》', '', cleaned).strip(' _-—')
        tokens = [t for t in re.split(r'[\s_\-—]+', rest) if 2 <= len(t) <= 4 and re.fullmatch(r'[\u4e00-\u9fff]+', t)]
        if tokens:
            director = tokens[0]
    else:
        tokens = [t for t in re.split(r'[\s_\-—]+', cleaned) if t]
        if len(tokens) >= 2 and 2 <= len(tokens[0]) <= 4 and re.fullmatch(r'[\u4e00-\u9fff]+', tokens[0]):
            director = tokens[0]
            title = ''.join(tokens[1:])[:36]
        else:
            title = cleaned[:36] or stem[:36]

    kind = '非虚构纪实' if '非虚构' in rel_path or '纪录' in rel_path else ('虚构叙事' if '虚构' in rel_path or '剧情' in rel_path else '学生作品')
    dir_part = f'_{director}' if director else ''
    std_filename = f'【{yr_tag}】{kind}-《{SAFE_FILE_RE.sub("_", title)}》{dir_part}{ext}'
    return {
        'orig_filename': filename,
        'rel_path': rel_path,
        'title': title,
        'director': director,
        'kind': kind,
        'pii_stripped': pii_hits,
        'std_filename': std_filename,
    }
