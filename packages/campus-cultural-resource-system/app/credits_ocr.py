"""三源融合影视片头片尾演职元数据离线识读与隐私脱敏引擎（文件名/容器 + 字幕附件 + PyAV/RapidOCR CPU）。"""
import glob
import json
import os
import re
import sys
import warnings
from pathlib import Path


def _bootstrap_local_ocr_paths():
    """在本地隔离 venv 中自动发现同版本用户 site-packages 里的 rapidocr_onnxruntime。"""
    ver = f'python{sys.version_info.major}.{sys.version_info.minor}'
    candidates = [
        str(Path.home() / '.local' / 'lib' / ver / 'site-packages'),
        f'/opt/anaconda3/lib/{ver}/site-packages',
    ]
    for cand in candidates:
        if os.path.isdir(cand) and cand not in sys.path:
            sys.path.append(cand)


_OCR_SINGLETON = None
_OCR_TRIED = False


def _get_ocr_engine():
    global _OCR_SINGLETON, _OCR_TRIED
    if _OCR_TRIED:
        return _OCR_SINGLETON
    _OCR_TRIED = True
    try:
        from rapidocr_onnxruntime import RapidOCR
        _OCR_SINGLETON = RapidOCR()
        return _OCR_SINGLETON
    except Exception:
        _bootstrap_local_ocr_paths()
        try:
            from rapidocr_onnxruntime import RapidOCR
            _OCR_SINGLETON = RapidOCR()
            return _OCR_SINGLETON
        except Exception:
            _OCR_SINGLETON = None
            return None


PII_PATTERNS = [
    re.compile(r'(?:学号|编号|ID)[：:\s]*[A-Za-z]?\d{7,16}', re.I),
    re.compile(r'(?<![A-Za-z0-9])[A-Za-z]?(?:19|20)\d{2}\d{5,10}(?!\d)'),
    re.compile(r'(?<!\d)1[3-9]\d{9}(?!\d)'),
    re.compile(r'(?<!\d)\d{17}[\dXx](?!\d)'),
    re.compile(r'[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}'),
    re.compile(r'(?:作者班级|班级)[：:\s]*\d{2,4}级?[\u4e00-\u9fffA-Za-z0-9]{2,14}班?'),
]


def sanitize_public_text(text):
    """自动剥离学号、手机号、身份证号、邮箱与具体班级号，返回 (脱敏文本, 脱敏命中次数)。"""
    if not text:
        return '', 0
    s = str(text)
    hits = 0
    for pat in PII_PATTERNS:
        s, n = pat.subn('', s)
        hits += n
    s = re.sub(r'[\s|｜/、，,;；]+', ' ', s).strip(' |｜/、，,;；:-—')
    return s, hits


def _clean_person_names(raw):
    cleaned, n_pii = sanitize_public_text(raw)
    cleaned = re.sub(r'^(?:老师|教师|教授|副教授|讲师)?[：:\s]+', '', cleaned)
    cleaned = re.sub(r'(?:学号|班级|学院|专业|时间|时长|日期|出品|鸣谢).*$', '', cleaned).strip(' ：:|｜/、，,;；.-')
    parts = [p.strip() for p in re.split(r'[、，,/／\s&＆]+', cleaned) if p.strip()]
    valid = []
    for p in parts:
        if len(p) < 2 or len(p) > 20:
            continue
        if re.fullmatch(r'\d+', p):
            continue
        if p in ('无', '暂无', '未知', '老师', '教师', '导演', '编剧', '主创', '作者'):
            continue
        if p not in valid:
            valid.append(p)
    return '、'.join(valid[:6]), n_pii


INLINE_ROLE_PATTERNS = {
    'director': [
        re.compile(r'(?:总?导演|执导|作者姓名|作者|主创|制作人|Director)\s*[：:|/]\s*([^\n|｜;；]{2,36})', re.I),
    ],
    'screenwriter': [
        re.compile(r'(?:编剧|剧本|撰稿|脚本|Screenplay|Writer)\s*[：:|/]\s*([^\n|｜;；]{2,36})', re.I),
    ],
    'cinematographer': [
        re.compile(r'(?:摄影指导|摄影|摄像|掌机|灯光|DP|Cinematography)\s*[：:|/]\s*([^\n|｜;；]{2,36})', re.I),
    ],
    'editor': [
        re.compile(r'(?:后期剪辑|剪辑|后期|调色|Editor)\s*[：:|/]\s*([^\n|｜;；]{2,36})', re.I),
    ],
    'aigc': [
        re.compile(r'(?:AIGC|AI生成|AI制作|视觉特效|特效|VFX)\s*[：:|/]\s*([^\n|｜;；]{2,36})', re.I),
    ],
    'sound': [
        re.compile(r'(?:声音设计|录音|声音|音效|配乐|Sound)\s*[：:|/]\s*([^\n|｜;；]{2,36})', re.I),
    ],
    'producer': [
        re.compile(r'(?:制片人|制片|统筹|Producer)\s*[：:|/]\s*([^\n|｜;；]{2,36})', re.I),
    ],
    'instructor': [
        re.compile(r'(?:指导教师|指导老师|任课教师|授课教师|导师|Instructor|Supervisor)\s*[：:|/]\s*([^\n|｜;；]{2,36})', re.I),
    ],
}

EXACT_LABEL_MAP = {
    '导演': 'director', '总导演': 'director', '作者': 'director', '作者姓名': 'director', '主创': 'director', 'director': 'director',
    '编剧': 'screenwriter', '剧本': 'screenwriter', '撰稿': 'screenwriter', '脚本': 'screenwriter', 'writer': 'screenwriter', 'screenplay': 'screenwriter',
    '摄影': 'cinematographer', '摄像': 'cinematographer', '摄影指导': 'cinematographer', '灯光': 'cinematographer', 'dp': 'cinematographer',
    '剪辑': 'editor', '后期': 'editor', '后期剪辑': 'editor', '调色': 'editor', 'editor': 'editor',
    'aigc': 'aigc', 'ai生成': 'aigc', 'ai制作': 'aigc', '特效': 'aigc', '视觉特效': 'aigc', 'vfx': 'aigc',
    '声音': 'sound', '声音设计': 'sound', '录音': 'sound', '配乐': 'sound', '音效': 'sound', 'sound': 'sound',
    '制片': 'producer', '制片人': 'producer', '统筹': 'producer', 'producer': 'producer',
    '指导老师': 'instructor', '指导教师': 'instructor', '任课教师': 'instructor', '导师': 'instructor', 'instructor': 'instructor',
}

TITLE_PATTERNS = [
    re.compile(r'《([^》]{1,60})》'),
    re.compile(r'(?:作品名称|片名|剧名|题目)[：:\s]+([^\n|｜;；]{2,48})'),
]

KIND_HINTS = [
    ('非虚构纪实', ('纪录片', '纪实', '非虚构', '口述史', '新闻', '采访', '报道', '访谈', '人物志')),
    ('虚构叙事', ('微电影', '剧情', '故事片', '短剧', '微短剧', '喜剧', '悬疑', '改编')),
    ('视听节目与栏目', ('栏目', '节目', '晚会', '音乐电视', 'mv', '播报', '综艺', '宣传片', '广告')),
    ('实验与跨媒介', ('实验', '先锋', '动画', '虚拟制作', 'vr', 'xr', 'aigc', 'ai生成', '交互')),
]


def _parse_text_lines(lines, found, pii_counter):
    for raw in lines:
        line = str(raw or '').strip()
        if not line:
            continue
        _, p_hits = sanitize_public_text(line)
        pii_counter[0] += p_hits
        if not found['title']:
            for tpat in TITLE_PATTERNS:
                m = tpat.search(line)
                if m:
                    cand, n2 = sanitize_public_text(m.group(1))
                    pii_counter[0] += n2
                    if 1 <= len(cand) <= 60:
                        found['title'] = cand
                        break
        for field_key, pats in INLINE_ROLE_PATTERNS.items():
            if found[field_key]:
                continue
            for pat in pats:
                m = pat.search(line)
                if m:
                    names, n3 = _clean_person_names(m.group(1))
                    pii_counter[0] += n3
                    if names:
                        found[field_key] = names
                        break


def _parse_ocr_boxes(ocr_result, found, pii_counter):
    """支持同行键值与双栏空间坐标对齐（左栏角色名 + 同水平高度右栏人名）。"""
    if not ocr_result:
        return
    boxes = []
    texts = []
    for item in ocr_result:
        if not item or len(item) < 3:
            continue
        pts, txt, score = item[0], str(item[1]).strip(), float(item[2])
        if score < 0.50 or not txt:
            continue
        texts.append(txt)
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        boxes.append({
            'text': txt,
            'x1': min(xs), 'x2': max(xs),
            'y1': min(ys), 'y2': max(ys),
            'cx': (min(xs) + max(xs)) / 2.0,
            'cy': (min(ys) + max(ys)) / 2.0,
            'h': max(max(ys) - min(ys), 10.0),
        })

    _parse_text_lines(texts, found, pii_counter)

    # 双栏坐标对齐
    for b in boxes:
        norm_label = re.sub(r'[\s：:|｜/]+', '', b['text']).lower()
        target_field = EXACT_LABEL_MAP.get(norm_label)
        if not target_field or found[target_field]:
            continue
        best_right = None
        best_dx = 1e9
        for cand in boxes:
            if cand is b:
                continue
            dx = cand['x1'] - b['x2']
            dy = abs(cand['cy'] - b['cy'])
            if -8 <= dx <= 380 and dy <= max(b['h'], cand['h']) * 0.9:
                if dx < best_dx:
                    best_dx = dx
                    best_right = cand
        if best_right:
            names, n_pii = _clean_person_names(best_right['text'])
            pii_counter[0] += n_pii
            if names:
                found[target_field] = names


def _frame_text_score(pil_img):
    """极速 64x36 边缘对比度评分，用于在长片片尾自动锁定高文字密度帧。"""
    small = pil_img.convert('L').resize((64, 36))
    px = list(small.getdata())
    if not px:
        return 0.0, 0
    edge_sum = 0
    for y in range(36):
        row = y * 64
        for x in range(63):
            edge_sum += abs(px[row + x] - px[row + x + 1])
    mean_lum = sum(px) / len(px)
    # 排除纯黑屏与纯白屏
    if mean_lum < 1.5 or mean_lum > 253.5:
        return 0.0, 0
    avg_hash = int(sum(1 << (i % 32) for i, v in enumerate(px[::4]) if v > mean_lum))
    return edge_sum / (63 * 36), avg_hash


def _extract_keyframes(video_path):
    """抽取片头 0-10s 与片尾自适应高文字密度关键帧。"""
    import av
    frames = []
    meta_lines = []
    with av.open(str(video_path), mode='r', timeout=30) as container:
        for k in ('title', 'artist', 'author', 'director', 'composer', 'comment', 'description'):
            v = (container.metadata or {}).get(k)
            if v:
                meta_lines.append(f'{k}:{v}')
        v_streams = [s for s in container.streams.video if not (int(getattr(s, 'disposition', 0) or 0) & 0x0400)]
        if not v_streams:
            return frames, meta_lines
        st = v_streams[0]
        dur = (
            float(container.duration / av.time_base)
            if container.duration and container.duration > 0
            else (float(st.duration * st.time_base) if st.duration and st.time_base and st.duration > 0 else 0.0)
        )
        def grab_at(ts_sec):
            try:
                container.seek(int(max(0.0, ts_sec) * av.time_base), any_frame=False, backward=True)
                for fr in container.decode(st):
                    im = fr.to_image()
                    im.thumbnail((1280, 720))
                    return im
            except Exception:
                return None
            return None

        # 1) 片头 5 秒核心窗口 + 10 秒延伸（即使极短片也至少抽取 0.0s 首帧）
        head_ts = [t for t in (0.8, 2.2, 3.8, 5.2, 8.0) if t < dur] or [0.0]
        seen_hashes = set()
        for t in head_ts:
            im = grab_at(t)
            if im is None:
                continue
            sc, fh = _frame_text_score(im)
            if sc > 0.15 and fh not in seen_hashes:
                seen_hashes.add(fh)
                frames.append((f'片头 {t:04.1f}s', im))

        # 2) 片尾自适应窗口（短片取最后 28%，长片最多扫描倒数 120s 的 12 个采样点选前 5 帧）
        if dur >= 12.0:
            tail_span = min(120.0, max(12.0, dur * 0.28))
            tail_start = max(8.5, dur - tail_span)
            step = max(2.0, (dur - 0.8 - tail_start) / 10.0)
            cands = []
            t = tail_start
            while t <= dur - 0.6 and len(cands) < 12:
                im = grab_at(t)
                if im is not None:
                    sc, fh = _frame_text_score(im)
                    if sc > 0.15 and fh not in seen_hashes:
                        seen_hashes.add(fh)
                        cands.append((sc, t, im))
                t += step
            cands.sort(key=lambda x: x[0], reverse=True)
            for _, ts_val, im in sorted(cands[:5], key=lambda x: x[1]):
                mm, ss = divmod(int(ts_val), 60)
                frames.append((f'片尾 {mm:02d}:{ss:02d}', im))

    return frames, meta_lines


def extract_media_credits(file_path, filename='', attachment_paths=None, enable_ocr=True):
    """三源融合提取片名、导演、编剧、指导教师、体裁与标签，并自动剥离学号等隐私。"""
    fpath = Path(file_path)
    orig_name = filename or fpath.name
    stem = orig_name.rsplit('.', 1)[0] if '.' in orig_name else orig_name
    ext = orig_name.rsplit('.', 1)[-1].lower() if '.' in orig_name else ''

    found = {
        'title': '', 'director': '', 'screenwriter': '', 'instructor': '',
        'cinematographer': '', 'editor': '', 'aigc': '', 'sound': '', 'producer': '',
    }
    pii_counter = [0]
    evidence = []

    # 源 1：文件名与父目录线索
    _parse_text_lines([stem, fpath.parent.name], found, pii_counter)
    if found['title']:
        evidence.append('文件名解析')

    # 源 2：配套字幕/文档附件首尾文本
    for ap in (attachment_paths or []):
        ap_p = Path(ap)
        if not ap_p.is_file() or ap_p.suffix.lower() not in ('.srt', '.ass', '.ssa', '.vtt', '.txt', '.md'):
            continue
        try:
            raw = ap_p.read_bytes()[:262144]
            txt = None
            for enc in ('utf-8-sig', 'utf-8', 'gb18030'):
                try:
                    txt = raw.decode(enc)
                    break
                except UnicodeDecodeError:
                    continue
            if txt:
                lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
                _parse_text_lines(lines[:40] + lines[-40:], found, pii_counter)
                evidence.append(f'附件文本({ap_p.name})')
        except Exception:
            continue

    # 源 3：容器元数据 + 片头/片尾关键帧 CPU RapidOCR
    ocr_used = False
    ocr_text_bag = [stem]
    video_exts = {
        'mp4', 'mov', 'm4v', 'mkv', 'webm', 'avi', 'mpg', 'mpeg', 'vob',
        'flv', 'f4v', 'wmv', 'asf', 'mts', 'm2ts', 'ts', '3gp', 'rmvb', 'rm', 'dv', 'mxf', 'ogv',
    }
    if fpath.is_file() and (ext in video_exts or not ext):
        try:
            frames, meta_lines = _extract_keyframes(fpath)
            if meta_lines:
                _parse_text_lines(meta_lines, found, pii_counter)
                ocr_text_bag.extend(meta_lines)
            if enable_ocr and frames:
                ocr = _get_ocr_engine()
                if ocr is not None:
                    import numpy as np
                    ocr_used = True
                    for label, im in frames:
                        arr = np.array(im.convert('RGB'))
                        res, _ = ocr(arr)
                        if not res:
                            continue
                        before = dict(found)
                        _parse_ocr_boxes(res, found, pii_counter)
                        ocr_text_bag.extend(str(x[1]) for x in res if x and len(x) >= 2)
                        if found != before:
                            evidence.append(f'{label} 字幕识读')
                        if found['title'] and found['director'] and found['screenwriter'] and found['instructor']:
                            break
        except Exception:
            pass

    if not found['title']:
        clean_stem, n_s = sanitize_public_text(stem)
        pii_counter[0] += n_s
        found['title'] = clean_stem[:80] or '未命名作品'

    joined_bag = ' '.join(ocr_text_bag).lower()
    suggested_kind = ''
    for k_name, kws in KIND_HINTS:
        if any(w in joined_bag for w in kws):
            suggested_kind = k_name
            break

    role_labels = [
        ('director', '导演'),
        ('screenwriter', '编剧'),
        ('cinematographer', '摄影'),
        ('editor', '剪辑'),
        ('aigc', 'AIGC/视效'),
        ('sound', '声音'),
        ('producer', '制片'),
    ]
    team_members = [{'role': lbl, 'name': found[k]} for k, lbl in role_labels if found.get(k)]
    creator_parts = [f"{m['role']}：{m['name']}" for m in team_members]
    creators = ' ｜ '.join(creator_parts)

    hit_fields = sum(1 for k in ('director', 'screenwriter', 'instructor', 'cinematographer', 'editor') if found[k])
    confidence = 'high' if hit_fields >= 2 else ('medium' if hit_fields == 1 else 'low')

    return {
        'title': found['title'],
        'director': found['director'],
        'screenwriter': found['screenwriter'],
        'instructor': found['instructor'],
        'team_members': team_members,
        'creators': creators,
        'suggested_kind': suggested_kind,
        'redacted_pii_count': pii_counter[0],
        'ocr_used': ocr_used,
        'confidence': confidence,
        'evidence': list(dict.fromkeys(evidence)),
    }


if __name__ == '__main__':
    warnings.filterwarnings('ignore', category=DeprecationWarning)
    if len(sys.argv) < 2:
        raise SystemExit('用法：python3 -B credits_ocr.py <媒体路径> [原始文件名]')
    vp = sys.argv[1]
    fn = sys.argv[2] if len(sys.argv) > 2 else ''
    print(json.dumps(extract_media_credits(vp, fn, enable_ocr=True), ensure_ascii=False))
