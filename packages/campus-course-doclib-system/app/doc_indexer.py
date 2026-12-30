"""智能影像与创意媒体学院 · 课程文档与教案知识库 V1.0 — 无损只读扫描、多格式全文抽取、119门课自动挂接与敏感档案防火墙。"""
import datetime
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter
from pathlib import Path

DOC_EXTS = {
    '.docx', '.doc', '.pdf', '.xlsx', '.xls', '.pptx', '.ppt',
    '.md', '.txt', '.csv', '.et', '.wps', '.rtf',
}
ASSET_EXTS = {'.jpg', '.jpeg', '.png', '.webp', '.zip', '.rar', '.7z'}
SKIP_EXTS = {'.mp4', '.mov', '.avi', '.mkv', '.wmv', '.flv', '.rmvb', '.mp3', '.wav', '.m4a', '.ds_store'}

CATEGORIES = [
    '培养方案与专业建设',
    '课程大纲、教案与 AI+ 课程',
    '毕业论文（设计）规范与模板',
    '期末考核与阅卷存档模板',
    '实验实训与实验室管理制度',
    '教学检查、教风与质量年报',
    '学校与学院官方通知制度',
    '受控评建与学工敏感档案',
]

SENSITIVE_RE = re.compile(
    r'成绩单|成绩一览|奖学金|助学金|民主测评|党员民主|考勤|出勤|进修名册|名册|'
    r'身份证|工资|薪酬|合同|处分|心理|家庭困难|科研底账|满意度调查结果|'
    r'评教|原始记录|学生发表学术论文情况-证明材料|班会|组织生活会|党风建设|'
    r'就业情况统计|毕业生就业|访企拓岗情况统计|获奖情况统计|经费使用',
    re.I,
)


def now_iso():
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).isoformat(timespec='seconds')


def sha256_file(path, limit_bytes=64 * 1024 * 1024):
    h = hashlib.sha256()
    sz = Path(path).stat().st_size
    with Path(path).open('rb') as f:
        if sz <= limit_bytes:
            while True:
                b = f.read(262144)
                if not b:
                    break
                h.update(b)
        else:
            # 超大压缩包采用头尾+长度采样指纹，避免拖慢扫描
            h.update(str(sz).encode())
            h.update(f.read(2 * 1024 * 1024))
            f.seek(max(0, sz - 2 * 1024 * 1024))
            h.update(f.read(2 * 1024 * 1024))
    return h.hexdigest()


def _clean_text(s, max_chars=24000):
    if not s:
        return ''
    s = s.replace('\r\n', '\n').replace('\r', '\n')
    s = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]', ' ', s)
    lines = [re.sub(r'[ \t]+', ' ', ln).strip() for ln in s.split('\n')]
    lines = [ln for ln in lines if ln]
    return '\n'.join(lines)[:max_chars]


def _extract_docx(path):
    texts = []
    with zipfile.ZipFile(path, 'r') as zf:
        targets = [n for n in zf.namelist() if n in ('word/document.xml', 'word/header1.xml') or re.match(r'^word/document\d*\.xml$', n)]
        for name in targets:
            root = ET.fromstring(zf.read(name))
            for p in root.iter():
                if p.tag.endswith('}p'):
                    chunks = [t.text for t in p.iter() if t.tag.endswith('}t') and t.text]
                    if chunks:
                        texts.append(''.join(chunks))
    return _clean_text('\n'.join(texts))


def _extract_xlsx(path):
    texts = []
    with zipfile.ZipFile(path, 'r') as zf:
        names = set(zf.namelist())
        if 'xl/workbook.xml' in names:
            wb = ET.fromstring(zf.read('xl/workbook.xml'))
            sheets = [el.attrib.get('name', '') for el in wb.iter() if el.tag.endswith('}sheet') and el.attrib.get('name')]
            if sheets:
                texts.append('工作表：' + '、'.join(sheets[:20]))
        if 'xl/sharedStrings.xml' in names:
            ss = ET.fromstring(zf.read('xl/sharedStrings.xml'))
            vals = []
            for si in ss.iter():
                if si.tag.endswith('}si'):
                    parts = [t.text for t in si.iter() if t.tag.endswith('}t') and t.text]
                    if parts:
                        vals.append(''.join(parts).strip())
                    if len(vals) >= 800:
                        break
            if vals:
                texts.append(' | '.join(v for v in vals if v))
    return _clean_text('\n'.join(texts))


def _extract_pptx(path):
    texts = []
    with zipfile.ZipFile(path, 'r') as zf:
        slides = sorted(n for n in zf.namelist() if re.match(r'^ppt/slides/slide\d+\.xml$', n))
        for sn in slides[:60]:
            root = ET.fromstring(zf.read(sn))
            parts = [t.text.strip() for t in root.iter() if t.tag.endswith('}t') and t.text and t.text.strip()]
            if parts:
                texts.append(' '.join(parts))
    return _clean_text('\n'.join(texts))


def _extract_pdf(path):
    bin_p = shutil.which('pdftotext')
    if not bin_p:
        return ''
    try:
        res = subprocess.run(
            [bin_p, '-l', '30', '-nopgbrk', '-q', str(path), '-'],
            capture_output=True,
            timeout=15,
        )
        if res.returncode == 0 and res.stdout:
            return _clean_text(res.stdout.decode('utf-8', errors='replace'))
    except Exception:
        pass
    return ''


def _extract_doc(path):
    for cmd in (
        [shutil.which('antiword'), '-m', 'UTF-8.txt', str(path)],
        [shutil.which('catdoc'), '-d', 'utf-8', '-w', str(path)],
    ):
        if not cmd[0]:
            continue
        try:
            res = subprocess.run(cmd, capture_output=True, timeout=12)
            if res.returncode == 0 and res.stdout:
                txt = _clean_text(res.stdout.decode('utf-8', errors='replace'))
                if len(txt) >= 12:
                    return txt
        except Exception:
            continue
    return ''


def _extract_plain(path):
    raw = Path(path).read_bytes()[:512 * 1024]
    for enc in ('utf-8-sig', 'utf-8', 'gb18030', 'big5'):
        try:
            return _clean_text(raw.decode(enc))
        except UnicodeDecodeError:
            continue
    return _clean_text(raw.decode('utf-8', errors='replace'))


def extract_document_text(path, ext):
    ext = ext.lower()
    try:
        if ext == '.docx':
            return _extract_docx(path)
        if ext == '.xlsx':
            return _extract_xlsx(path)
        if ext == '.pptx':
            return _extract_pptx(path)
        if ext == '.pdf':
            return _extract_pdf(path)
        if ext == '.doc':
            return _extract_doc(path)
        if ext in ('.txt', '.md', '.csv'):
            return _extract_plain(path)
    except Exception:
        return ''
    return ''


def classify_document(source_key, rel_path, filename, ext, extracted_text=''):
    """返回 (category, access_tier, doc_group)。严格执行隐私防火墙。"""
    full = f'{rel_path} {filename}'
    is_asset = ext in ASSET_EXTS
    is_sens = bool(SENSITIVE_RE.search(full))

    if is_sens or is_asset:
        return '受控评建与学工敏感档案', 'admin_only', 'asset' if is_asset else 'document'

    if '毕业论文' in full or '4.2.4' in full:
        return '毕业论文（设计）规范与模板', 'teacher', 'document'
    if '期末考核' in full or '阅卷规范' in full or '考场记录' in full or '课程考核审批' in full or '考试存档' in full:
        return '期末考核与阅卷存档模板', 'teacher', 'document'
    if '4.1专业建设' in full or '培养方案' in full or '培养计划' in full or '微专业' in full or '十五五事业发展规划' in full:
        return '培养方案与专业建设', 'teacher', 'document'
    if '4.2.1' in full or '课程+AI' in full or 'AI+课程' in full or 'AI+项目制' in full or '集体备课' in full or '课程建设规划' in full or '课程大纲' in full or '教案' in full:
        return '课程大纲、教案与 AI+ 课程', 'teacher', 'document'
    if '3.1教学基本设施' in full or '4.3实践教学' in full or '4.2.2' in full or '4.2.3' in full or '实验室' in full or '实习' in full or '实训' in full:
        return '实验实训与实验室管理制度', 'teacher', 'document'
    if '学院及学校官方通知文件' in full or '学院文件汇总' in full or '通知' in full:
        return '学校与学院官方通知制度', 'teacher', 'document'
    if '2.2教育教学水平' in full or '2.3培养培训' in full or '5.2质量监控' in full or '7.4校内外评价' in full or '教风' in full or '教学检查' in full or '听课' in full:
        # 质量监控与教风制度/总结类文件对教师开放，但原始测评/个别反馈仍受控
        if any(k in full for k in ('指引', '制度', '规定', '总结', '方案', '培训', '年报', '十不准')):
            return '教学检查、教风与质量年报', 'teacher', 'document'
        return '受控评建与学工敏感档案', 'admin_only', 'document'
    if '教育质量监测数据填报' in full:
        if '模版' in full or '模板' in full:
            return '学校与学院官方通知制度', 'teacher', 'document'
        return '受控评建与学工敏感档案', 'admin_only', 'document'
    if '4.2课程与教学' in full:
        return '课程大纲、教案与 AI+ 课程', 'teacher', 'document'
    return '受控评建与学工敏感档案', 'admin_only', 'document'


def match_course_code(filename, rel_path, extracted_text, courses_map):
    """按课程代码、精确课名或别名匹配学院 119 门专业课。"""
    if not courses_map:
        return 'C00'
    hay_title = f'{filename} {rel_path}'.lower()
    hay_head = f'{filename} {rel_path} {extracted_text[:600]}'.lower()

    # 1. 优先匹配显式课程代码（如 C65 / C09）
    m_code = re.search(r'(?<![a-z0-9])(c\d{2,3})(?![a-z0-9])', hay_title, re.I)
    if m_code and m_code.group(1).upper() in courses_map:
        return m_code.group(1).upper()

    # 2. 按完整课程名称长度降序匹配（避免短名误伤）
    best_code = 'C00'
    best_len = 0
    for code, info in courses_map.items():
        if code == 'C00':
            continue
        cname = str(info.get('name') or '').strip()
        if len(cname) >= 3 and cname.lower() in hay_title and len(cname) > best_len:
            best_code = code
            best_len = len(cname)
    if best_code != 'C00':
        return best_code

    for code, info in courses_map.items():
        if code == 'C00':
            continue
        cname = str(info.get('name') or '').strip()
        if len(cname) >= 4 and cname.lower() in hay_head and len(cname) > best_len:
            best_code = code
            best_len = len(cname)
    return best_code


def init_schema(con):
    con.executescript("""
    CREATE TABLE IF NOT EXISTS users(
      uid TEXT PRIMARY KEY,
      display_name TEXT NOT NULL,
      role TEXT NOT NULL,
      source TEXT NOT NULL,
      pw_hash TEXT NOT NULL DEFAULT '',
      disabled INTEGER NOT NULL DEFAULT 0,
      created TEXT NOT NULL,
      last_login TEXT NOT NULL DEFAULT ''
    );
    CREATE TABLE IF NOT EXISTS docs(
      id TEXT PRIMARY KEY,
      source_key TEXT NOT NULL,
      rel_path TEXT NOT NULL UNIQUE,
      filename TEXT NOT NULL,
      title TEXT NOT NULL,
      ext TEXT NOT NULL,
      doc_group TEXT NOT NULL DEFAULT 'document',
      category TEXT NOT NULL,
      course_code TEXT NOT NULL DEFAULT 'C00',
      access_tier TEXT NOT NULL DEFAULT 'admin_only',
      owner TEXT NOT NULL DEFAULT 'system',
      owner_name TEXT NOT NULL DEFAULT '学院共享盘',
      summary_note TEXT NOT NULL DEFAULT '',
      bytes INTEGER NOT NULL DEFAULT 0,
      mtime_ns INTEGER NOT NULL DEFAULT 0,
      sha256 TEXT NOT NULL DEFAULT '',
      text_len INTEGER NOT NULL DEFAULT 0,
      extracted_text TEXT NOT NULL DEFAULT '',
      manual_override INTEGER NOT NULL DEFAULT 0,
      created TEXT NOT NULL,
      updated TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_docs_cat ON docs(category);
    CREATE INDEX IF NOT EXISTS idx_docs_tier ON docs(access_tier);
    CREATE INDEX IF NOT EXISTS idx_docs_sha ON docs(sha256);
    CREATE INDEX IF NOT EXISTS idx_docs_course ON docs(course_code);
    CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts USING fts5(
      doc_id UNINDEXED,
      title,
      category,
      course_code,
      course_name,
      rel_path,
      summary_note,
      extracted_text,
      tokenize = 'unicode61'
    );
    """)


def upsert_fts(con, doc_id, title, category, course_code, course_name, rel_path, summary_note, extracted_text):
    con.execute('DELETE FROM docs_fts WHERE doc_id=?', (doc_id,))
    con.execute(
        'INSERT INTO docs_fts(doc_id,title,category,course_code,course_name,rel_path,summary_note,extracted_text) VALUES(?,?,?,?,?,?,?,?)',
        (doc_id, title, category, course_code, course_name, rel_path, summary_note, extracted_text),
    )


def scan_sources(con, source_roots, courses_map):
    """无损只读增量扫描所有共享目录，返回完整分母统计报告。"""
    existing = {}
    for r in con.execute('SELECT id, source_key, rel_path, bytes, mtime_ns, manual_override, category, course_code, access_tier, summary_note FROM docs WHERE source_key != ?', ('upload',)):
        existing[r['rel_path']] = dict(r)

    seen_rel = set()
    stats = {
        'scanned_total': 0,
        'skipped_media_or_other': 0,
        'indexed_new': 0,
        'indexed_updated': 0,
        'unchanged': 0,
        'removed_missing': 0,
        'text_extracted_count': 0,
    }
    now_s = now_iso()

    for source_key, root_dir in source_roots.items():
        root_p = Path(root_dir)
        if not root_p.is_dir():
            continue
        for dp, dns, fns in os.walk(root_p):
            dns[:] = [d for d in sorted(dns) if not d.startswith('.') and not d.startswith('@')]
            for fn in sorted(fns):
                if fn.startswith('.') or fn.startswith('~$') or fn in ('Thumbs.db', 'desktop.ini'):
                    continue
                fp = Path(dp) / fn
                ext = fp.suffix.lower()
                stats['scanned_total'] += 1
                if ext in SKIP_EXTS or (ext not in DOC_EXTS and ext not in ASSET_EXTS):
                    stats['skipped_media_or_other'] += 1
                    continue
                try:
                    st = fp.stat()
                except OSError:
                    continue
                rel_local = os.path.relpath(fp, root_p).replace('\\', '/')
                rel_key = f'{source_key}/{rel_local}'
                seen_rel.add(rel_key)

                prev = existing.get(rel_key)
                if prev and prev['bytes'] == st.st_size and prev['mtime_ns'] == st.st_mtime_ns:
                    stats['unchanged'] += 1
                    continue

                title = Path(fn).stem[:140]
                extracted = extract_document_text(fp, ext) if ext in DOC_EXTS else ''
                if extracted:
                    stats['text_extracted_count'] += 1
                sha = sha256_file(fp)
                cat, tier, doc_group = classify_document(source_key, rel_local, fn, ext, extracted)
                ccode = match_course_code(fn, rel_local, extracted, courses_map)

                if prev:
                    doc_id = prev['id']
                    if prev['manual_override']:
                        cat = prev['category']
                        tier = prev['access_tier']
                        ccode = prev['course_code']
                    snote = prev['summary_note']
                    con.execute(
                        """UPDATE docs SET filename=?,title=?,ext=?,doc_group=?,category=?,course_code=?,
                           access_tier=?,bytes=?,mtime_ns=?,sha256=?,text_len=?,extracted_text=?,updated=?
                           WHERE id=?""",
                        (fn, title, ext, doc_group, cat, ccode, tier, st.st_size, st.st_mtime_ns, sha, len(extracted), extracted, now_s, doc_id),
                    )
                    stats['indexed_updated'] += 1
                else:
                    doc_id = 'DOC-' + hashlib.sha1(rel_key.encode('utf-8')).hexdigest()[:12].upper()
                    snote = ''
                    con.execute(
                        """INSERT INTO docs(id,source_key,rel_path,filename,title,ext,doc_group,category,course_code,
                           access_tier,owner,owner_name,summary_note,bytes,mtime_ns,sha256,text_len,extracted_text,
                           manual_override,created,updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (doc_id, source_key, rel_key, fn, title, ext, doc_group, cat, ccode, tier, 'system', '学院共享盘', snote, st.st_size, st.st_mtime_ns, sha, len(extracted), extracted, 0, now_s, now_s),
                    )
                    stats['indexed_new'] += 1
                cname = (courses_map.get(ccode) or {}).get('name', '')
                upsert_fts(con, doc_id, title, cat, ccode, cname, rel_key, snote, extracted)

    for old_rel, prev in existing.items():
        if old_rel not in seen_rel:
            con.execute('DELETE FROM docs WHERE id=?', (prev['id'],))
            con.execute('DELETE FROM docs_fts WHERE doc_id=?', (prev['id'],))
            stats['removed_missing'] += 1

    con.commit()
    return stats
