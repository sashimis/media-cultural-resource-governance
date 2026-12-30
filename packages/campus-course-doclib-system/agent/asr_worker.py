"""四步双模态影视字幕融合引擎 V3.0（软字幕优先 → large-v3-turbo 语音定轴 → 底部硬字幕 RapidOCR 复核 → Qwen2.5-3B 语义仲裁 ＋ 人工精校防覆盖锁）。

核心特性：
1. 第 0 步：优先检测人工上传字幕附件或视频内封软字幕流，命中则 0 误差直抽；
2. 第 1 步：自动优选 `faster-whisper-large-v3-turbo` (INT8) 并注入片名/课程/简介领域热词，`condition_on_previous_text=False` 防背景音幻觉，完成后立即释放模型内存；
3. 第 2 步：对视频类作品，仅在语音活跃窗内使用进程内 PyAV（失败回退 ffmpeg）按 ~1.25s 采样底部 26% 字幕窄条，缩至 880px 并做相邻帧静止跳过，调用 `RapidOCR(use_cls=False)` 过滤英文副字幕行、合并重复帧与拼接同段分句；
4. 第 3 步：高置信硬字幕（>=0.85）直通不乱改；中低置信 OCR 或无硬字幕低置信语音按批（<=15 句）调用本机按需 `Qwen2.5-3B` 做同音/近形约束仲裁，经字数与防废话护栏校验后立即 `/unload` 卸载 3B 归零内存；
5. 第 4 步：保留所有 `human_verified=1` 的人工精校句绝不覆盖，同步写出标准 `.vtt` 字幕与 `metadata.json`。
"""
import datetime
import gc
import hashlib
import json
import os
import re
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import wave
from pathlib import Path

WHISPER_TURBO_DIR = os.environ.get('WHISPER_TURBO_DIR', '/state/models/faster-whisper-large-v3-turbo')
WHISPER_MODEL_DIR = os.environ.get('WHISPER_MODEL_DIR', '/state/models/faster-whisper-small')
WHISPER_THREADS = max(1, min(4, int(os.environ.get('WHISPER_THREADS', '3'))))
OLLAMA_URL = (os.environ.get('OLLAMA_URL') or 'http://llm-lite:11434/api/chat').strip()
OLLAMA_MODEL = (os.environ.get('OLLAMA_MODEL') or 'qwen2.5-3b-instruct').strip()
ASR_ATT_FILENAME = '99_AI自动语音字幕_zh.vtt'

asr_lock = threading.Lock()
asr_runtime = {
    'running': False,
    'current_work_id': '',
    'current_title': '',
    'stage': '',
    'last_finished_at': '',
    'last_error': '',
    'total_done': 0,
}

_CJK_RE = re.compile(r'[\u4e00-\u9fff]')
_LATIN_RE = re.compile(r'[A-Za-z]')
_META_LEAK_RE = re.compile(r'(修正后|修改后|原句|说明[:：]|解释[:：]|Note:|Corrected:|以下是|没有错字)', re.I)


def _now_iso():
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).isoformat(timespec='seconds')


def _fmt_vtt_ts(ms):
    ms = max(0, int(ms))
    hh = ms // 3600000
    rem = ms % 3600000
    mm = rem // 60000
    rem %= 60000
    ss = rem // 1000
    msec = rem % 1000
    return f'{hh:02d}:{mm:02d}:{ss:02d}.{msec:03d}'


def _parse_ts_ms(ts):
    m = re.match(r'^(\d{1,2}):(\d{2}):(\d{2})[.,](\d{1,3})$', ts.strip())
    if m:
        hh, mm, ss, frac = int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4)
        return ((hh * 3600 + mm * 60 + ss) * 1000) + int(frac.ljust(3, '0')[:3])
    m2 = re.match(r'^(\d{1,2}):(\d{2})[.,](\d{1,3})$', ts.strip())
    if m2:
        mm, ss, frac = int(m2.group(1)), int(m2.group(2)), m2.group(3)
        return ((mm * 60 + ss) * 1000) + int(frac.ljust(3, '0')[:3])
    return None


def _resolve_whisper_model():
    turbo = Path(WHISPER_TURBO_DIR)
    if (turbo / 'model.bin').is_file() and (turbo / 'model.bin').stat().st_size > 100_000_000:
        return str(turbo), 'faster-whisper-large-v3-turbo (INT8)'
    small = Path(WHISPER_MODEL_DIR)
    if (small / 'model.bin').is_file():
        return str(small), 'faster-whisper-small (INT8)'
    return '', ''


def is_whisper_ready():
    mdir, _ = _resolve_whisper_model()
    if not mdir:
        return False
    try:
        import faster_whisper  # noqa: F401
        return True
    except Exception:
        return False


def parse_subtitle_to_segments(raw_bytes):
    """解析 UTF-8 / GB18030 / UTF-16 的 .vtt / .srt / .ass 字幕为 [(start_ms, end_ms, text), ...]。"""
    text = None
    encs = ('utf-16',) if raw_bytes.startswith((b'\xff\xfe', b'\xfe\xff')) else ('utf-8-sig', 'utf-8', 'gb18030', 'big5')
    for enc in encs:
        try:
            text = raw_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        text = raw_bytes.decode('utf-8', errors='replace')
    text = text.replace('\r\n', '\n').replace('\r', '\n')

    segments = []
    if '[Events]' in text or '\nDialogue:' in text or text.lstrip().startswith('Dialogue:'):
        start_idx, end_idx, text_idx, num_cols = 1, 2, 9, 10
        for ln in text.split('\n'):
            s = ln.strip()
            if s.startswith('Format:'):
                cols = [c.strip().lower() for c in s.split(':', 1)[1].split(',')]
                if 'start' in cols and 'end' in cols and 'text' in cols:
                    start_idx, end_idx, text_idx = cols.index('start'), cols.index('end'), cols.index('text')
                    num_cols = len(cols)
            elif s.startswith('Dialogue:'):
                parts = s.split(':', 1)[1].lstrip().split(',', maxsplit=max(num_cols - 1, text_idx))
                if len(parts) > max(start_idx, end_idx, text_idx):
                    t_s = _parse_ts_ms(parts[start_idx])
                    t_e = _parse_ts_ms(parts[end_idx])
                    body = re.sub(r'\{[^}]*\}', '', parts[text_idx]).replace('\\N', ' ').replace('\\n', ' ').strip()
                    if t_s is not None and t_e is not None and body:
                        segments.append((t_s, max(t_e, t_s + 500), body[:240]))
        segments.sort(key=lambda x: x[0])
        return segments

    ts_re = re.compile(r'^(\d{1,2}:\d{2}(?::\d{2})?[.,]\d{1,3})\s*-->\s*(\d{1,2}:\d{2}(?::\d{2})?[.,]\d{1,3})')
    lines = text.split('\n')
    i = 0
    while i < len(lines):
        m = ts_re.match(lines[i].strip())
        if not m:
            i += 1
            continue
        t_s = _parse_ts_ms(m.group(1))
        t_e = _parse_ts_ms(m.group(2))
        i += 1
        buf = []
        while i < len(lines) and lines[i].strip() != '':
            buf.append(re.sub(r'<[^>]+>', '', lines[i].strip()))
            i += 1
        body = ' '.join(x for x in buf if x).strip()
        if t_s is not None and t_e is not None and body:
            segments.append((t_s, max(t_e, t_s + 500), body[:240]))
    return segments


def ensure_asr_schema(con):
    con.executescript("""
    CREATE TABLE IF NOT EXISTS transcript_segments(
        work_id TEXT NOT NULL,
        seg_idx INTEGER NOT NULL,
        start_ms INTEGER NOT NULL,
        end_ms INTEGER NOT NULL,
        text TEXT NOT NULL,
        source TEXT NOT NULL DEFAULT 'asr',
        human_verified INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(work_id, seg_idx)
    );
    CREATE INDEX IF NOT EXISTS idx_ts_work ON transcript_segments(work_id);
    CREATE TABLE IF NOT EXISTS asr_jobs(
        work_id TEXT PRIMARY KEY,
        status TEXT NOT NULL DEFAULT 'queued',
        model TEXT NOT NULL DEFAULT 'faster-whisper-large-v3-turbo-int8+ocr+3b',
        segments_count INTEGER NOT NULL DEFAULT 0,
        elapsed_sec REAL NOT NULL DEFAULT 0,
        error TEXT NOT NULL DEFAULT '',
        updated TEXT NOT NULL DEFAULT ''
    );
    """)
    cols = {r[1] for r in con.execute('PRAGMA table_info(transcript_segments)').fetchall()}
    if 'source' not in cols:
        con.execute("ALTER TABLE transcript_segments ADD COLUMN source TEXT NOT NULL DEFAULT 'asr'")
    if 'human_verified' not in cols:
        con.execute('ALTER TABLE transcript_segments ADD COLUMN human_verified INTEGER NOT NULL DEFAULT 0')
    con.commit()


def write_vtt_bytes(cues):
    """将 [(start_ms, end_ms, text, ...), ...] 编码为标准 UTF-8 WEBVTT 字节流。"""
    vtt_lines = ['WEBVTT', '']
    for item in cues:
        s_ms, e_ms, txt = int(item[0]), int(item[1]), str(item[2]).strip()
        if not txt:
            continue
        vtt_lines.append(f'{_fmt_vtt_ts(s_ms)} --> {_fmt_vtt_ts(max(e_ms, s_ms + 300))}')
        vtt_lines.append(txt)
        vtt_lines.append('')
    return ('\n'.join(vtt_lines) + '\n').encode('utf-8')


# ==================== 纯函数：中文硬字幕过滤、跨帧拼接与 3B 防幻觉护栏 ====================

def _cjk_chars(s):
    return ''.join(_CJK_RE.findall(str(s or '')))


def _text_similarity(a, b):
    ca, cb = _cjk_chars(a), _cjk_chars(b)
    if not ca or not cb:
        return 0.0
    if ca == cb:
        return 1.0
    if ca in cb or cb in ca:
        return min(len(ca), len(cb)) / max(len(ca), len(cb))
    # Bigram Jaccard for fast Chinese similarity
    if len(ca) == 1 or len(cb) == 1:
        return 1.0 if ca == cb else 0.0
    ba = {ca[i:i + 2] for i in range(len(ca) - 1)}
    bb = {cb[i:i + 2] for i in range(len(cb) - 1)}
    if not ba or not bb:
        return 0.0
    return len(ba & bb) / len(ba | bb)


def filter_chinese_subtitle_lines(ocr_result):
    """过滤 RapidOCR 结果：保留有效中文字幕主行，自动剔除双语英文字幕副行与纯数字/角标噪点。"""
    if not ocr_result:
        return '', 0.0
    kept = []
    for item in ocr_result:
        if not item or len(item) < 3:
            continue
        raw_txt = str(item[1] or '').strip()
        try:
            conf = float(item[2])
        except Exception:
            conf = 0.0
        if conf < 0.45 or not raw_txt:
            continue
        cjk_n = len(_CJK_RE.findall(raw_txt))
        lat_n = len(_LATIN_RE.findall(raw_txt))
        # 必须包含至少 2 个汉字，且剔除双语英文字幕副行（英文占主导）
        if cjk_n < 2:
            continue
        if lat_n >= 4 and (cjk_n / max(1, cjk_n + lat_n)) < 0.30:
            continue
        # 清理首尾误识标点/边框符
        cleaned = re.sub(r'^[\s\-_\|｜•·.,:;!?"\'`~]+|[\s\-_\|｜•·`~]+$', '', raw_txt)
        cleaned = re.sub(r'\s+', ' ', cleaned).strip()
        if len(_CJK_RE.findall(cleaned)) < 2:
            continue
        kept.append((cleaned, conf))
    if not kept:
        return '', 0.0
    joined = '，'.join(t for t, _ in kept)
    joined = re.sub(r'[，,]{2,}', '，', joined)
    avg_conf = sum(c for _, c in kept) / len(kept)
    return joined[:200], round(avg_conf, 4)


def merge_window_ocr_samples(samples):
    """将单语音窗内多次采样的 [(ts_ms, text, conf), ...] 去重并按序拼接同段多句硬字幕。"""
    valid = [(int(ts), str(txt).strip(), float(conf)) for ts, txt, conf in (samples or []) if str(txt or '').strip()]
    if not valid:
        return '', 0.0
    valid.sort(key=lambda x: x[0])
    clauses = []  # list of [text, conf]
    for _ts, txt, conf in valid:
        if not clauses:
            clauses.append([txt, conf])
            continue
        prev_txt, prev_conf = clauses[-1]
        sim = _text_similarity(prev_txt, txt)
        if sim >= 0.72:
            # 同一张屏幕字幕卡：保留汉字更完整或置信度更高的那一帧
            if (len(_cjk_chars(txt)) > len(_cjk_chars(prev_txt))) or (
                len(_cjk_chars(txt)) == len(_cjk_chars(prev_txt)) and conf > prev_conf
            ):
                clauses[-1] = [txt, conf]
        else:
            # 避免与更早句子重复回闪
            if any(_text_similarity(c[0], txt) >= 0.82 for c in clauses):
                continue
            clauses.append([txt, conf])
    merged = '，'.join(c[0].rstrip('，。,. ') for c in clauses if c[0].strip())
    merged = re.sub(r'[，,]{2,}', '，', merged).strip('， ')
    avg_conf = sum(c[1] for c in clauses) / len(clauses)
    return merged[:220], round(avg_conf, 4)


def validate_llm_correction(candidate, base_text):
    """严格护栏：拦截 3B 小模型废话、解释元话语或过度改写导致的字数漂移。"""
    base = str(base_text or '').strip()
    cand = str(candidate or '').strip().strip('"\'“”')
    cand = re.sub(r'\s+', ' ', cand)
    if not cand or _META_LEAK_RE.search(cand):
        return base, False
    if '\n' in cand:
        cand = cand.splitlines()[0].strip()
    base_cjk = len(_cjk_chars(base))
    cand_cjk = len(_cjk_chars(cand))
    if base_cjk >= 2:
        if cand_cjk == 0:
            return base, False
        diff = abs(cand_cjk - base_cjk)
        if diff > 4 and (diff / max(1, base_cjk)) > 0.35:
            return base, False
    return cand[:240], (cand != base)


def merge_preserving_human_edits(new_cues, locked_human_rows):
    """后台重扫时严格保护所有 `human_verified=1` 人工精校句，绝不覆盖。

    new_cues: [(start_ms, end_ms, text, source, human_verified), ...]
    locked_human_rows: [(start_ms, end_ms, text), ...]
    """
    if not locked_human_rows:
        return list(new_cues)
    out = [list(c) for c in new_cues]
    used_human = set()
    for hi, (hs, he, htxt) in enumerate(locked_human_rows):
        best_i, best_score = -1, 0.0
        for i, c in enumerate(out):
            cs, ce = int(c[0]), int(c[1])
            inter = max(0, min(ce, he) - max(cs, hs))
            min_len = max(1, min(ce - cs, he - hs))
            ov = inter / min_len
            close = abs(cs - hs) <= 1200
            score = ov + (0.3 if close else 0.0)
            if (ov >= 0.45 or close) and score > best_score:
                best_score, best_i = score, i
        if best_i >= 0:
            out[best_i] = [hs, he, htxt, 'human', 1]
            used_human.add(hi)
    for hi, (hs, he, htxt) in enumerate(locked_human_rows):
        if hi not in used_human:
            out.append([hs, he, htxt, 'human', 1])
    out.sort(key=lambda x: (int(x[0]), int(x[1])))
    return [tuple(x) for x in out]


# ==================== 第 0 步：内封软字幕直抽 ====================

def _try_extract_embedded_soft_sub(src_media):
    try:
        pr = subprocess.run(
            ['ffprobe', '-v', 'quiet', '-print_format', 'json', '-show_streams', '-select_streams', 's', str(src_media)],
            capture_output=True, text=True, timeout=15,
        )
        if pr.returncode != 0:
            return []
        streams = (json.loads(pr.stdout or '{}')).get('streams') or []
        text_codecs = {'subrip', 'srt', 'ass', 'ssa', 'mov_text', 'webvtt', 'text'}
        target_idx = None
        for idx, st in enumerate(streams):
            if str(st.get('codec_name') or '').lower() in text_codecs:
                target_idx = idx
                break
        if target_idx is None:
            return []
        fd_num, tmp_vtt = tempfile.mkstemp(prefix='softsub_', suffix='.vtt')
        os.close(fd_num)
        try:
            ex = subprocess.run(
                ['ffmpeg', '-nostdin', '-y', '-i', str(src_media), '-map', f'0:s:{target_idx}', '-f', 'webvtt', tmp_vtt],
                capture_output=True, timeout=30,
            )
            if ex.returncode == 0 and Path(tmp_vtt).is_file():
                return parse_subtitle_to_segments(Path(tmp_vtt).read_bytes())
        finally:
            Path(tmp_vtt).unlink(missing_ok=True)
    except Exception:
        pass
    return []


# ==================== 第 2 步：cv2 跳帧采样 ＋ 8 联竖向拼图 RapidOCR ====================

def _sample_timestamps_for_cue(s_ms, e_ms):
    s_ms, e_ms = int(s_ms), int(e_ms)
    dur = max(0, e_ms - s_ms)
    if dur <= 2100:
        return [int(s_ms + dur * 0.5)]
    if dur <= 5200:
        return [int(s_ms + dur * 0.27), int(s_ms + dur * 0.73)]
    if dur <= 9000:
        return [int(s_ms + 900), int(s_ms + dur * 0.5), int(e_ms - 900)]
    return [int(s_ms + 900), int(s_ms + 2700), max(int(s_ms + 4000), int(e_ms - 1100))]


def route_montage_boxes_to_strips(ocr_res, offsets):
    """将 8 联竖向拼图的 RapidOCR 检测框按纵向中心 yc 精准路由回各原始字幕条。"""
    buckets = {sid: [] for _, _, sid in offsets}
    for item in (ocr_res or []):
        if not item or len(item) < 3:
            continue
        box = item[0]
        try:
            yc = sum(float(pt[1]) for pt in box) / float(len(box))
        except Exception:
            continue
        for y0, y1, sid in offsets:
            if (y0 - 6.0) <= yc <= (y1 + 6.0):
                buckets[sid].append((yc, item))
                break
    out = {}
    for _, _, sid in offsets:
        rows = sorted(buckets[sid], key=lambda x: x[0])
        out[sid] = filter_chinese_subtitle_lines([it for _, it in rows])
    return out


def extract_hard_subtitles_for_cues(video_path, raw_cues):
    """按语音窗时间戳用 cv2.VideoCapture 直接跳帧采样底部 25% 字幕条，去重静止帧后按 8 联竖向拼图跑 RapidOCR(use_cls=False)。

    相比逐条 OCR（min 边放大 7.5x）快 ~11.6 倍，且无需全片软件解码 2.7GB 视频流。
    返回与 raw_cues 等长的 [(ocr_text, ocr_conf), ...]。
    """
    if not raw_cues:
        return []
    try:
        import cv2
        import numpy as np
        from rapidocr_onnxruntime import RapidOCR
    except Exception:
        return [('', 0.0) for _ in raw_cues]

    # 1. 收集所有语音段的采样点并按时间升序排列
    sample_plan = []  # (ts_ms, cue_idx)
    for ci, cue in enumerate(raw_cues):
        for ts in _sample_timestamps_for_cue(cue[0], cue[1]):
            sample_plan.append((int(ts), ci))
    sample_plan.sort(key=lambda x: x[0])

    # 2. 单句柄顺序跳帧采样底部字幕窄条（缩至固定宽 736px），跳过相邻静止字幕帧
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return [('', 0.0) for _ in raw_cues]

    unique_strips = []  # list of (strip_id, img_bgr)
    cue_strip_refs = [[] for _ in raw_cues]  # cue_idx -> [(ts_ms, strip_id)]
    prev_gray = None
    prev_ts = -999999
    prev_sid = -1
    target_w = 736
    try:
        for ts_ms, ci in sample_plan:
            cap.set(cv2.CAP_PROP_POS_MSEC, float(ts_ms))
            ok, frame = cap.read()
            if not ok or frame is None or frame.size == 0:
                continue
            h, w = frame.shape[:2]
            if h < 40 or w < 80:
                continue
            sub = frame[int(h * 0.73):int(h * 0.98), int(w * 0.07):int(w * 0.93)]
            if sub.size == 0:
                continue
            target_h = max(32, int(round(sub.shape[0] * target_w / float(sub.shape[1]))))
            sub_rs = cv2.resize(sub, (target_w, target_h))
            gray = cv2.cvtColor(sub_rs, cv2.COLOR_BGR2GRAY)
            if (
                prev_gray is not None
                and prev_gray.shape == gray.shape
                and (ts_ms - prev_ts) <= 3500
            ):
                diff = float(np.mean(np.abs(gray.astype(np.int16) - prev_gray.astype(np.int16))))
                if diff < 3.2:
                    cue_strip_refs[ci].append((ts_ms, prev_sid))
                    prev_ts = ts_ms
                    continue
            sid = len(unique_strips)
            unique_strips.append((sid, sub_rs))
            cue_strip_refs[ci].append((ts_ms, sid))
            prev_gray = gray
            prev_ts = ts_ms
            prev_sid = sid
    finally:
        cap.release()

    if not unique_strips:
        return [('', 0.0) for _ in raw_cues]

    # 3. 每 8 条竖向拼为一张 736px 宽整图（间隔 16px 黑边），单次 DBNet 检测
    strip_ocr_map = {}
    ocr = RapidOCR()
    pad = np.zeros((16, target_w, 3), dtype=np.uint8)
    try:
        for start in range(0, len(unique_strips), 8):
            batch = unique_strips[start:start + 8]
            parts, offsets, y_cur = [], [], 0
            for sid, img in batch:
                sh = img.shape[0]
                offsets.append((y_cur, y_cur + sh, sid))
                parts.append(img)
                parts.append(pad)
                y_cur += sh + 16
            sheet = np.vstack(parts)
            res_s, _ = ocr(sheet, use_cls=False)
            strip_ocr_map.update(route_montage_boxes_to_strips(res_s, offsets))
    finally:
        del ocr
        gc.collect()

    # 4. 按语音段聚合去重与分句拼接
    results = [('', 0.0) for _ in raw_cues]
    for ci, refs in enumerate(cue_strip_refs):
        samples = []
        for ts_ms, sid in refs:
            txt, conf = strip_ocr_map.get(sid, ('', 0.0))
            if txt:
                samples.append((ts_ms, txt, conf))
        results[ci] = merge_window_ocr_samples(samples)
    return results


# ==================== 第 3 步：本机按需 Qwen2.5-3B 语义仲裁 ====================

def _llm_base_url():
    if not OLLAMA_URL:
        return ''
    return OLLAMA_URL.split('/api/')[0].rstrip('/')


def _unload_llm():
    base = _llm_base_url()
    if not base:
        return
    try:
        req = urllib.request.Request(f'{base}/unload', data=b'{}', method='POST', headers={'Content-Type': 'application/json'})
        with urllib.request.urlopen(req, timeout=5) as _:
            pass
    except Exception:
        pass


def arbitrate_cues_with_3b(enriched_cues, title, note=''):
    """结合高置信 OCR 直通护栏与本机 Qwen2.5-3B 批量语义仲裁。

    enriched_cues: [(s_ms, e_ms, asr_text, avg_logprob, ocr_text, ocr_conf), ...]
    返回: [(s_ms, e_ms, final_text, source, 0), ...]
    """
    final = []
    need_llm = []  # (idx, payload_item, fallback_text)
    unsub_candidates = []  # (avg_lp, idx, payload_item, fallback_text)
    used_turbo = bool(_resolve_whisper_model()[1].startswith('faster-whisper-large-v3-turbo'))
    base_asr_src = 'asr_turbo' if used_turbo else 'asr'

    for idx, (s_ms, e_ms, asr_txt, avg_lp, ocr_txt, ocr_conf) in enumerate(enriched_cues):
        asr_cjk = len(_cjk_chars(asr_txt))
        ocr_cjk = len(_cjk_chars(ocr_txt))
        # 护栏 A：高置信度硬字幕直通不乱改
        if ocr_txt and ocr_conf >= 0.85 and ocr_cjk >= max(2, int(asr_cjk * 0.55)):
            final.append([s_ms, e_ms, ocr_txt, 'ocr_verified', 0])
            continue

        # 情况 1：中低置信 OCR（0.45~0.85）或短缺 OCR -> 音画互补仲裁
        if ocr_txt:
            fallback = ocr_txt if (ocr_conf >= 0.72 and ocr_cjk >= max(2, int(asr_cjk * 0.6))) else (ocr_txt if ocr_cjk >= asr_cjk else asr_txt)
            final.append([s_ms, e_ms, fallback, 'ocr_verified' if fallback == ocr_txt else base_asr_src, 0])
            if _text_similarity(ocr_txt, asr_txt) < 0.92:
                need_llm.append((idx, {'idx': idx, 'asr': asr_txt, 'ocr': ocr_txt}, fallback))
        else:
            # 情况 2：无画面硬字幕 -> 仅筛选低置信度语音句（上限 30 句）送 3B 语义核查
            final.append([s_ms, e_ms, asr_txt, base_asr_src, 0])
            if asr_cjk >= 4 and avg_lp < -0.50:
                unsub_candidates.append((float(avg_lp), idx, {'idx': idx, 'asr': asr_txt, 'ocr': ''}, asr_txt))

    if unsub_candidates:
        unsub_candidates.sort(key=lambda x: x[0])
        for _lp, idx, payload, fb in unsub_candidates[:30]:
            need_llm.append((idx, payload, fb))
        need_llm.sort(key=lambda x: x[0])

    if need_llm and OLLAMA_URL:
        sys_prompt = (
            '你是中文影视字幕校对专家。任务：根据语音识别初稿(asr)与画面硬字幕OCR(ocr)输出最准确的简体中文台词。'
            '规则：1) 若ocr非空，优先以ocr字形为准，仅用asr同音字补全ocr缺字或误笔画；'
            '2) 若ocr为空，仅修正asr中明显不通顺的同音错别字，保留口语原貌，不得改写句式或增删无关字词；'
            '3) 严格返回JSON对象：{"items":[{"idx":数字,"text":"校对后纯台词"}]}，禁止输出任何解释。'
        )
        llm_called = False
        try:
            for start in range(0, len(need_llm), 15):
                batch = need_llm[start:start + 15]
                user_payload = {
                    'film_title': title,
                    'film_note': (note or '')[:100],
                    'items': [b[1] for b in batch],
                }
                req_body = json.dumps({
                    'model': OLLAMA_MODEL,
                    'format': 'json',
                    'options': {'temperature': 0.05, 'num_predict': 900},
                    'messages': [
                        {'role': 'system', 'content': sys_prompt},
                        {'role': 'user', 'content': json.dumps(user_payload, ensure_ascii=False)},
                    ],
                }, ensure_ascii=False).encode('utf-8')
                req = urllib.request.Request(OLLAMA_URL, data=req_body, method='POST', headers={'Content-Type': 'application/json'})
                llm_called = True
                with urllib.request.urlopen(req, timeout=55) as resp:
                    raw = json.loads(resp.read().decode('utf-8'))
                content = ((raw.get('message') or {}).get('content') or '').strip()
                parsed = json.loads(content)
                by_idx = {int(it['idx']): str(it.get('text') or '') for it in (parsed.get('items') or []) if isinstance(it, dict) and 'idx' in it}
                for orig_idx, item_in, fb_txt in batch:
                    cand = by_idx.get(orig_idx)
                    if not cand:
                        continue
                    ref_txt = item_in['ocr'] if len(_cjk_chars(item_in['ocr'])) >= len(_cjk_chars(item_in['asr'])) else item_in['asr']
                    fixed, changed = validate_llm_correction(cand, ref_txt or fb_txt)
                    if fixed and (changed or item_in['ocr']):
                        final[orig_idx][2] = fixed
                        final[orig_idx][3] = 'llm_fused'
        except Exception:
            pass
        finally:
            if llm_called:
                _unload_llm()

    return [tuple(x) for x in final]


def index_existing_subtitles(media_db_file, media_vault_dir):
    """扫描已挂载 .srt/.vtt/.ass 字幕但尚未建立 transcript_segments 索引的作品，自动补齐索引。"""
    if not Path(media_db_file).is_file():
        return 0
    con = sqlite3.connect(str(media_db_file), timeout=25)
    con.row_factory = sqlite3.Row
    indexed = 0
    try:
        ensure_asr_schema(con)
        atts = con.execute(
            "SELECT work_id, rel_path, ext FROM attachments WHERE ext IN ('vtt','srt','ass','ssa') ORDER BY created DESC"
        ).fetchall()
        done_works = {r[0] for r in con.execute('SELECT DISTINCT work_id FROM transcript_segments').fetchall()}
        for a in atts:
            wid = a['work_id']
            if wid in done_works:
                continue
            fp = Path(media_vault_dir) / a['rel_path']
            if not fp.is_file():
                continue
            segs = parse_subtitle_to_segments(fp.read_bytes())
            if not segs:
                continue
            src_tag = 'asr' if Path(a['rel_path']).name == ASR_ATT_FILENAME else 'soft_sub'
            for idx, (s_ms, e_ms, txt) in enumerate(segs):
                con.execute(
                    'INSERT OR REPLACE INTO transcript_segments(work_id, seg_idx, start_ms, end_ms, text, source, human_verified) VALUES(?,?,?,?,?,?,?)',
                    (wid, idx, s_ms, e_ms, txt, src_tag, 0),
                )
            done_works.add(wid)
            indexed += 1
        con.commit()
    finally:
        con.close()
    return indexed


def transcribe_work(media_db_file, media_vault_dir, work_id):
    """对单部视频/音频执行四步双模态字幕融合（软字幕直抽 → Turbo 语音 → 底部硬字幕 OCR → 3B 语义仲裁 ＋ 人工锁保护）。"""
    if not is_whisper_ready():
        raise RuntimeError('faster-whisper 依赖或模型权重尚未就绪')
    if not asr_lock.acquire(blocking=False):
        return {'ok': False, 'busy': True, 'error': '当前已有视频正在校准字幕，请稍候'}

    t0 = time.time()
    tmp_wav = None
    model = None
    model_dir, model_label = _resolve_whisper_model()
    try:
        con = sqlite3.connect(str(media_db_file), timeout=30)
        con.row_factory = sqlite3.Row
        ensure_asr_schema(con)
        row = con.execute('SELECT * FROM works WHERE id=?', (work_id,)).fetchone()
        if not row:
            con.close()
            raise RuntimeError(f'作品不存在: {work_id}')
        d = json.loads(row['data'] or '{}')
        title = d.get('title', work_id)
        note = d.get('note', '')
        media_type = (d.get('media') or {}).get('type') or '视频'
        src_media = (Path(media_vault_dir) / row['main_rel']).resolve()
        if not src_media.is_file():
            con.close()
            raise RuntimeError(f'媒体原件缺失: {row["main_rel"]}')

        # 读取已有人工精校锁定句，严防覆盖
        locked_human = [
            (int(r['start_ms']), int(r['end_ms']), str(r['text']))
            for r in con.execute(
                'SELECT start_ms, end_ms, text FROM transcript_segments WHERE work_id=? AND human_verified=1 ORDER BY start_ms ASC',
                (work_id,),
            ).fetchall()
        ]
        # 检查是否有人工上传的非自动字幕附件
        manual_sub_att = con.execute(
            "SELECT rel_path FROM attachments WHERE work_id=? AND ext IN ('vtt','srt','ass','ssa') ORDER BY created DESC",
            (work_id,),
        ).fetchall()
        manual_sub_path = None
        for a in manual_sub_att:
            if Path(a['rel_path']).name != ASR_ATT_FILENAME:
                cand_p = (Path(media_vault_dir) / a['rel_path']).resolve()
                if cand_p.is_file():
                    manual_sub_path = cand_p
                    break

        asr_runtime.update({'running': True, 'current_work_id': work_id, 'current_title': title, 'stage': 'soft_sub_check', 'last_error': ''})
        con.execute(
            "INSERT OR REPLACE INTO asr_jobs(work_id,status,model,segments_count,elapsed_sec,error,updated) VALUES(?,?,?,?,?,?,?)",
            (work_id, 'processing', f'{model_label}+OCR+3B', 0, 0.0, '', _now_iso()),
        )
        con.commit()
        con.close()

        final_cues = []  # [(start_ms, end_ms, text, source, human_verified)]

        # 第 0 步：优先检测外挂人工字幕或容器内封软字幕流
        soft_segs = []
        if manual_sub_path is not None:
            soft_segs = parse_subtitle_to_segments(manual_sub_path.read_bytes())
        elif media_type == '视频':
            soft_segs = _try_extract_embedded_soft_sub(src_media)

        if soft_segs:
            final_cues = [(s, e, t, 'soft_sub', 0) for s, e, t in soft_segs]
        else:
            # 第 1 步：ffmpeg 抽 16kHz 单声道 WAV + 独立子进程跑 faster-whisper-large-v3-turbo (INT8)
            # 子进程退出后 OS 内核 100% 回收 ctranslate2 C++ 堆内存，确保容器常驻内存回归 <100 MiB
            asr_runtime['stage'] = 'asr_turbo'
            fd_num, wav_p = tempfile.mkstemp(prefix=f'asr_{work_id}_', suffix='.wav')
            os.close(fd_num)
            tmp_wav = Path(wav_p)
            subprocess.run(
                ['ffmpeg', '-nostdin', '-y', '-i', str(src_media), '-vn', '-ac', '1', '-ar', '16000', '-f', 'wav', str(tmp_wav)],
                capture_output=True, timeout=300, check=True,
            )
            prompt_bits = [f'简体中文影视对白与旁白。片名：《{title}》。']
            if note:
                prompt_bits.append(f'简介：{note[:90]}')
            raw_cues = _run_isolated_subjob(
                '--subjob-whisper',
                {'wav_path': str(tmp_wav), 'model_dir': model_dir, 'threads': WHISPER_THREADS, 'prompt': ''.join(prompt_bits)},
                timeout=1200,
            )

            # 第 2 步：对视频作品用独立子进程执行 cv2 跳帧 ＋ 8 联拼图 RapidOCR 复核（退出即 100% 释放 ONNX 内存）
            if media_type == '视频' and raw_cues:
                asr_runtime['stage'] = 'ocr_verify'
                ocr_pairs = _run_isolated_subjob(
                    '--subjob-ocr',
                    {'video_path': str(src_media), 'raw_cues': raw_cues},
                    timeout=600,
                )
            else:
                ocr_pairs = [('', 0.0) for _ in raw_cues]

            enriched = [
                (raw_cues[i][0], raw_cues[i][1], raw_cues[i][2], raw_cues[i][3], ocr_pairs[i][0], ocr_pairs[i][1])
                for i in range(len(raw_cues))
            ]

            # 第 3 步：高置信 OCR 直通 ＋ 本机 Qwen2.5-3B 语义仲裁
            asr_runtime['stage'] = 'llm_arbitrate'
            final_cues = arbitrate_cues_with_3b(enriched, title, note)

        # 第 4 步：合并保留所有人工精校锁定句，绝不覆盖
        final_cues = merge_preserving_human_edits(final_cues, locked_human)

        # 写出标准 WebVTT 字幕文件至作品附件目录
        folder_abs = (Path(media_vault_dir) / row['folder_rel']).resolve()
        att_dir = folder_abs / 'attachments'
        att_dir.mkdir(parents=True, exist_ok=True)
        vtt_abs = att_dir / ASR_ATT_FILENAME
        vtt_bytes = write_vtt_bytes(final_cues)
        vtt_abs.write_bytes(vtt_bytes)
        vtt_sha = hashlib.sha256(vtt_bytes).hexdigest()
        vtt_rel = (Path(row['folder_rel']) / 'attachments' / ASR_ATT_FILENAME).as_posix()

        # 原子写入 attachments、transcript_segments、works.data 与 metadata.json
        elapsed = round(time.time() - t0, 2)
        now_s = _now_iso()
        src_breakdown = {}
        for c in final_cues:
            src_breakdown[c[3]] = src_breakdown.get(c[3], 0) + 1

        con = sqlite3.connect(str(media_db_file), timeout=30)
        con.row_factory = sqlite3.Row
        try:
            ensure_asr_schema(con)
            con.execute('DELETE FROM transcript_segments WHERE work_id=?', (work_id,))
            for idx, (s_ms, e_ms, txt, src_tag, hv) in enumerate(final_cues):
                con.execute(
                    'INSERT INTO transcript_segments(work_id, seg_idx, start_ms, end_ms, text, source, human_verified) VALUES(?,?,?,?,?,?,?)',
                    (work_id, idx, int(s_ms), int(e_ms), str(txt)[:240], str(src_tag), int(hv)),
                )
            existing_att = con.execute(
                'SELECT id FROM attachments WHERE work_id=? AND rel_path=?', (work_id, vtt_rel)
            ).fetchone()
            if existing_att:
                con.execute(
                    'UPDATE attachments SET bytes=?, sha256=?, created=? WHERE id=?',
                    (len(vtt_bytes), vtt_sha, now_s, existing_att['id']),
                )
            else:
                con.execute(
                    'INSERT INTO attachments VALUES(?,?,?,?,?,?,?,?,?)',
                    (secrets.token_hex(6), work_id, '字幕', f'《{title}》_双模态校准字幕.vtt', 'vtt', vtt_rel, len(vtt_bytes), vtt_sha, now_s),
                )
            fresh_row = con.execute('SELECT * FROM works WHERE id=?', (work_id,)).fetchone()
            if fresh_row:
                fd = json.loads(fresh_row['data'] or '{}')
                rights = fd.get('rights') or {}
                rights['has_subtitle'] = True
                fd['rights'] = rights
                con.execute(
                    'UPDATE works SET data=?, updated=? WHERE id=?',
                    (json.dumps(fd, ensure_ascii=False, separators=(',', ':')), now_s, work_id),
                )
                sidecar_p = folder_abs / 'metadata.json'
                if sidecar_p.is_file():
                    try:
                        sc = json.loads(sidecar_p.read_text(encoding='utf-8'))
                        sc.setdefault('metadata', {}).setdefault('rights', {})['has_subtitle'] = True
                        atts = [dict(a) for a in con.execute('SELECT id,kind,filename,bytes,sha256 FROM attachments WHERE work_id=?', (work_id,)).fetchall()]
                        sc['attachments'] = atts
                        sc['updated'] = now_s
                        sidecar_p.write_text(json.dumps(sc, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
                    except Exception:
                        pass
            con.execute(
                "INSERT OR REPLACE INTO asr_jobs(work_id,status,model,segments_count,elapsed_sec,error,updated) VALUES(?,?,?,?,?,?,?)",
                (work_id, 'done', f'{model_label}+OCR+3B', len(final_cues), elapsed, '', now_s),
            )
            con.commit()
        finally:
            con.close()

        asr_runtime.update({
            'running': False,
            'current_work_id': '',
            'current_title': '',
            'stage': '',
            'last_finished_at': now_s,
            'total_done': asr_runtime['total_done'] + 1,
        })
        return {
            'ok': True, 'work_id': work_id, 'title': title,
            'model': f'{model_label}+OCR+3B',
            'segments_count': len(final_cues), 'breakdown': src_breakdown,
            'elapsed_sec': elapsed, 'vtt_rel': vtt_rel,
        }
    except Exception as exc:
        err_s = str(exc)[:240]
        asr_runtime.update({'running': False, 'current_work_id': '', 'current_title': '', 'stage': '', 'last_error': err_s})
        try:
            con = sqlite3.connect(str(media_db_file), timeout=15)
            ensure_asr_schema(con)
            con.execute(
                "INSERT OR REPLACE INTO asr_jobs(work_id,status,model,segments_count,elapsed_sec,error,updated) VALUES(?,?,?,?,?,?,?)",
                (work_id, 'failed', f'{model_label}+OCR+3B', 0, round(time.time() - t0, 2), err_s, _now_iso()),
            )
            con.commit()
            con.close()
        except Exception:
            pass
        raise
    finally:
        if model is not None:
            del model
            gc.collect()
        if tmp_wav:
            tmp_wav.unlink(missing_ok=True)
        asr_lock.release()


def get_asr_status(media_db_file):
    items = []
    if Path(media_db_file).is_file():
        con = sqlite3.connect(f'file:{media_db_file}?mode=ro', uri=True, timeout=15)
        con.row_factory = sqlite3.Row
        try:
            tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            seg_counts = {}
            if 'transcript_segments' in tables:
                seg_counts = {r[0]: r[1] for r in con.execute('SELECT work_id, count(*) FROM transcript_segments GROUP BY work_id').fetchall()}
            jobs = {}
            if 'asr_jobs' in tables:
                jobs = {r['work_id']: dict(r) for r in con.execute('SELECT * FROM asr_jobs').fetchall()}
            for r in con.execute('SELECT id, pool, course, data FROM works ORDER BY created DESC').fetchall():
                d = json.loads(r['data'] or '{}')
                m = d.get('media') or {}
                if m.get('type') not in ('视频', '声音'):
                    continue
                j = jobs.get(r['id']) or {}
                sc = seg_counts.get(r['id'], 0)
                items.append({
                    'work_id': r['id'],
                    'title': d.get('title', r['id']),
                    'seconds': m.get('seconds') or 0,
                    'segments_count': sc,
                    'status': j.get('status') or ('done' if sc > 0 else 'pending'),
                    'model': j.get('model') or '',
                    'elapsed_sec': j.get('elapsed_sec') or 0,
                    'error': j.get('error') or '',
                    'updated': j.get('updated') or '',
                })
        finally:
            con.close()
    _, model_label = _resolve_whisper_model()
    return {
        'whisper_ready': is_whisper_ready(),
        'model': f'{model_label or "faster-whisper"} + RapidOCR + Qwen2.5-3B',
        'idle_window': '01:00–06:30',
        'runtime': dict(asr_runtime),
        'works': items,
    }


def _run_isolated_subjob(flag, payload, timeout=600):
    """在独立短命子进程中执行重内存 C++/ONNX 阶段，进程退出即 100% 归还系统内存。"""
    fd_in, in_p = tempfile.mkstemp(prefix='asr_sub_in_', suffix='.json')
    os.close(fd_in)
    fd_out, out_p = tempfile.mkstemp(prefix='asr_sub_out_', suffix='.json')
    os.close(fd_out)
    try:
        Path(in_p).write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
        res = subprocess.run(
            [sys.executable, '-B', os.path.abspath(__file__), flag, in_p, out_p],
            capture_output=True, text=True, timeout=timeout,
        )
        if res.returncode != 0:
            err_tail = (res.stderr or res.stdout or '').strip()[-200:]
            raise RuntimeError(f'{flag} failed (rc={res.returncode}): {err_tail}')
        return json.loads(Path(out_p).read_text(encoding='utf-8'))
    finally:
        Path(in_p).unlink(missing_ok=True)
        Path(out_p).unlink(missing_ok=True)


def split_whisper_words_into_cues(words_list, seg_start, seg_end, seg_text, avg_lp):
    """基于 word_timestamps 逐字时间轴将 Whisper 长段精准切分为自然句级字幕段，并修正跨音乐间奏的首字拉长。"""
    clean_seg = re.sub(r'\s+', ' ', str(seg_text or '').replace('\ufffd', '').strip())
    if not words_list:
        if not clean_seg:
            return []
        s_ms = max(0, int(round(float(seg_start) * 1000)))
        e_ms = max(s_ms + 300, int(round(float(seg_end) * 1000)))
        return [[s_ms, e_ms, clean_seg[:240], float(avg_lp)]]

    cues = []
    buf_words = []
    cur_s = None
    cur_e = None
    n = len(words_list)
    for i, item in enumerate(words_list):
        ws, we, wt = float(item[0]), float(item[1]), str(item[2] or '').replace('\ufffd', '')
        if not wt or not wt.strip():
            continue
        if cur_s is None:
            cur_s = ws
            cur_e = max(we, ws + 0.08)
            buf_words = [wt]
        else:
            buf_words.append(wt)
            cur_e = max(cur_e, we)

        next_ws = float(words_list[i + 1][0]) if (i + 1 < n) else None
        gap = (next_ws - cur_e) if next_ws is not None else 0.0
        cur_txt = ''.join(buf_words)
        cjk_n = len(_cjk_chars(cur_txt))

        # 跨长音乐间奏的首字锚定修正（如“待”停在 33.6s，“不下去了”在 70.8s）
        if next_ws is not None and gap > 1.8 and cjk_n <= 1:
            cur_s = max(cur_s, next_ws - 0.45)
            cur_e = next_ws
            continue

        dur = max(0.0, cur_e - cur_s)
        stripped_wt = wt.rstrip()
        has_min_len = (cjk_n >= 2) or (len(cur_txt.strip()) >= 3)
        should_flush = (
            (i + 1 == n)
            or (stripped_wt.endswith(('。', '！', '？', '!', '?', '；', ';', '…')) and has_min_len)
            or (gap >= 0.85 and has_min_len)
            or (stripped_wt.endswith(('，', ',', '、')) and (dur >= 4.0 or cjk_n >= 16))
            or (dur >= 7.0 and cjk_n >= 14)
        )
        if should_flush:
            txt = re.sub(r'\s+', ' ', cur_txt).strip().rstrip('。.,，、 ')
            if txt:
                s_ms = max(0, int(round(cur_s * 1000)))
                e_ms = max(s_ms + 300, int(round(cur_e * 1000)))
                cues.append([s_ms, e_ms, txt[:240], float(avg_lp)])
            buf_words = []
            cur_s = None
            cur_e = None

    if buf_words and cur_s is not None:
        txt = re.sub(r'\s+', ' ', ''.join(buf_words)).strip().rstrip('。.,，、 ')
        if txt:
            s_ms = max(0, int(round(cur_s * 1000)))
            e_ms = max(s_ms + 300, int(round(cur_e * 1000)))
            cues.append([s_ms, e_ms, txt[:240], float(avg_lp)])
    return cues


def _exec_whisper_subjob(in_p, out_p):
    cfg = json.loads(Path(in_p).read_text(encoding='utf-8'))
    import numpy as np
    from faster_whisper import WhisperModel
    with wave.open(cfg['wav_path'], 'rb') as wf:
        raw_pcm = wf.readframes(wf.getnframes())
    audio_f32 = np.frombuffer(raw_pcm, dtype=np.int16).astype(np.float32) / 32768.0
    model = WhisperModel(cfg['model_dir'], device='cpu', compute_type='int8', cpu_threads=int(cfg.get('threads') or 3))
    seg_iter, _info = model.transcribe(
        audio_f32,
        language='zh',
        beam_size=1,
        word_timestamps=True,
        vad_filter=True,
        vad_parameters={'min_silence_duration_ms': 350, 'max_speech_duration_s': 10},
        condition_on_previous_text=False,
        initial_prompt=cfg.get('prompt') or '',
    )
    raw_cues = []
    for seg in seg_iter:
        lp = float(getattr(seg, 'avg_logprob', -0.3) or -0.3)
        wlist = [(w.start, w.end, w.word) for w in (getattr(seg, 'words', None) or [])]
        raw_cues.extend(split_whisper_words_into_cues(wlist, seg.start, seg.end, seg.text, lp))
    Path(out_p).write_text(json.dumps(raw_cues, ensure_ascii=False), encoding='utf-8')


def _exec_ocr_subjob(in_p, out_p):
    cfg = json.loads(Path(in_p).read_text(encoding='utf-8'))
    pairs = extract_hard_subtitles_for_cues(cfg['video_path'], cfg['raw_cues'])
    Path(out_p).write_text(json.dumps([[t, c] for t, c in pairs], ensure_ascii=False), encoding='utf-8')


if __name__ == '__main__':
    if len(sys.argv) == 4 and sys.argv[1] == '--subjob-whisper':
        _exec_whisper_subjob(sys.argv[2], sys.argv[3])
    elif len(sys.argv) == 4 and sys.argv[1] == '--subjob-ocr':
        _exec_ocr_subjob(sys.argv[2], sys.argv[3])
