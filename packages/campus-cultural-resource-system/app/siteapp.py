"""智能影像与创意媒体学院影像作品媒体库 V2.0 · 单容器内网媒体知识库后端。

核心能力：
- 自适应校内动态 DHCP IP 与主机名访问（RFC 1918 私网门禁 + 动态同源 CSRF）
- 本地 NAS 本机账号实时核验（支持中文账号）+ 网页端账号/角色/课程管理（零重启生效）
- 六维正交分面元数据 + 原创成果与经典影视分账统计
- HTTP Range 206 流媒体拉片播放 + SRT 自动转 WebVTT 字幕 + 自动抽帧封面 + 1主片多附件
- 无全局锁分块上传 + 跨刷新断点续传 + 规范可读目录归档 + 盘内大文件一键扫描认领
"""
from collections import defaultdict, deque
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote, urlsplit
import csv
import datetime
import gzip
import hashlib
import hmac
import html as std_html
import io
import ipaddress
import json
import logging
import mimetypes
import os
import queue
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import threading
import time

from flask import Flask, Response, abort, g, jsonify, render_template, request, send_file, session
from werkzeug.exceptions import HTTPException
from werkzeug.security import check_password_hash, generate_password_hash

from catalog import (
    ACCESS_LEVELS,
    ACCESS_TO_CODE,
    AI_ACTIVE_LEVELS,
    AI_LEVELS,
    AI_STAGES,
    AI_TO_CODE,
    AI_TOOL_PRESETS,
    ATTACHMENT_FORMATS,
    BASE_COURSES,
    CHANNELS,
    COLLEGES,
    COURSE_MODULES,
    EXTERNAL_REF_ORIGIN,
    KIND_TO_CODE,
    KINDS,
    LABELS,
    MAIN_FORMATS,
    MAJORS,
    POOLS,
    TEACHING_POINTS,
    channel_match,
    clean_title_from_filename,
    fuzzy_search_courses,
    is_external_reference,
    is_original_work,
    matches,
    normalize_access,
    normalize_ai_level,
    normalize_kind,
    safe_segment,
    suggest,
)
from montage_lab import create_montage_lab_blueprint
from people import ROLE_LABELS, ROLES, check_seed_accounts, parse_csv_accounts
from pii_firewall import scan_text_for_pii
from qnap_auth import normalize_uid, valid_uid, verify_qnap_login
from rights_engine import (
    ALLOWED_SCOPES,
    EVIDENCE_STATES,
    PURPOSES,
    build_controlled_export,
    evaluate_supply,
    export_controlled_csv,
    normalize_rights,
    summarize_supply,
    today_iso,
    validate_batch_csv,
)

BASE = Path(__file__).resolve().parent
MB = 1024 ** 2
BLOCK = 4 * MB
ATTACH_LIMIT = 256 * MB
MAX_ATTACHMENTS = 8
STALE_UPLOAD_SECONDS = 7 * 24 * 3600

MIME_OVERRIDES = {
    'mp4': 'video/mp4',
    'm4v': 'video/mp4',
    'mov': 'video/mp4',
    'mkv': 'video/x-matroska',
    'webm': 'video/webm',
    'avi': 'video/x-msvideo',
    'mpg': 'video/mpeg',
    'mpeg': 'video/mpeg',
    'vob': 'video/mpeg',
    'flv': 'video/x-flv',
    'f4v': 'video/mp4',
    'wmv': 'video/x-ms-wmv',
    'asf': 'video/x-ms-asf',
    'mts': 'video/mp2t',
    'm2ts': 'video/mp2t',
    'ts': 'video/mp2t',
    '3gp': 'video/3gpp',
    'rmvb': 'application/vnd.rn-realmedia-vbr',
    'rm': 'application/vnd.rn-realmedia',
    'dv': 'video/x-dv',
    'mxf': 'application/mxf',
    'ogv': 'video/ogg',
    'mp3': 'audio/mpeg',
    'wav': 'audio/wav',
    'aac': 'audio/aac',
    'flac': 'audio/flac',
    'm4a': 'audio/mp4',
    'ogg': 'audio/ogg',
    'opus': 'audio/opus',
    'wma': 'audio/x-ms-wma',
    'aiff': 'audio/aiff',
    'aif': 'audio/aiff',
    'jpg': 'image/jpeg',
    'jpeg': 'image/jpeg',
    'png': 'image/png',
    'webp': 'image/webp',
    'gif': 'image/gif',
    'bmp': 'image/bmp',
    'tif': 'image/tiff',
    'tiff': 'image/tiff',
    'pdf': 'application/pdf',
    'vtt': 'text/vtt; charset=utf-8',
    'srt': 'text/plain; charset=utf-8',
    'ass': 'text/plain; charset=utf-8',
    'ssa': 'text/plain; charset=utf-8',
    'txt': 'text/plain; charset=utf-8',
    'md': 'text/markdown; charset=utf-8',
    'json': 'application/json; charset=utf-8',
}


def stamp():
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).isoformat(timespec='seconds')


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(',', ':'))


def token(n=16):
    return secrets.token_hex(n)


def require(ok, msg='操作超出当前权限', code=403):
    if not ok:
        abort(code, description=msg)


def field(payload, key, max_len, optional=False, default=''):
    val = payload.get(key, default)
    if val is None:
        val = default
    require(
        isinstance(val, str)
        and len(val) <= max_len
        and (optional or val.strip())
        and not re.search(r'[\x00-\x08\x0b-\x1f\x7f]', val.replace('\r', '')),
        f'请检查所填信息与长度：{key}',
        400,
    )
    return val.strip()


def str_list(payload, key, allowed=None, max_items=16, max_len=32):
    raw = payload.get(key, [])
    if raw is None:
        raw = []
    require(isinstance(raw, list) and len(raw) <= max_items, f'列表项过多：{key}', 400)
    out = []
    for item in raw:
        require(
            isinstance(item, str)
            and 1 <= len(item.strip()) <= max_len
            and all(ch.isprintable() for ch in item),
            f'列表项内容无效：{key}',
            400,
        )
        s = item.strip()
        if allowed is not None:
            require(s in allowed, f'选项不在受控词表内：{s}', 400)
        if s not in out:
            out.append(s)
    return out


def body_obj():
    p = request.get_json(silent=True)
    require(isinstance(p, dict), '需要有效的请求数据', 400)
    return p


OVERLAY_VPN_NET = ipaddress.ip_network('100.64.0.0/10')


def is_private_client(addr):
    if not addr:
        return False
    ip_str = addr.split('%')[0]
    try:
        ip = ipaddress.ip_address(ip_str)
        mapped = getattr(ip, 'ipv4_mapped', None)
        if mapped:
            ip = mapped
        return bool(ip.is_private or ip.is_loopback or ip.is_link_local or ip in OVERLAY_VPN_NET)
    except ValueError:
        return False


def parse_trusted_networks(raw_spec):
    nets = []
    for part in re.split(r'[,;\s]+', str(raw_spec or '')):
        p = part.strip()
        if not p:
            continue
        try:
            nets.append(ipaddress.ip_network(p, strict=False))
        except ValueError:
            continue
    return nets


def ip_in_networks(addr, nets):
    if not addr or not nets:
        return False
    try:
        ip = ipaddress.ip_address(addr.split('%')[0])
        if getattr(ip, 'ipv4_mapped', None):
            ip = ip.ipv4_mapped
        return any(ip in net for net in nets)
    except ValueError:
        return False


def run_credits_ocr_subproc(path, orig_filename='', attachment_paths=None):
    cmd = [sys.executable, '-B', str(BASE / 'credits_ocr.py'), str(path), str(orig_filename or '')]
    sub_env = {
        'PATH': os.environ.get('PATH', ''),
        'PYTHONUTF8': '1',
        'TMPDIR': os.environ.get('TMPDIR', '/tmp'),
    }
    for env_key in ('PYTHONPATH', 'LD_LIBRARY_PATH', 'DYLD_LIBRARY_PATH', 'HOME'):
        if os.environ.get(env_key):
            sub_env[env_key] = os.environ[env_key]
    try:
        res = subprocess.run(cmd, capture_output=True, timeout=90, env=sub_env, check=True)
        lines = [ln.strip() for ln in res.stdout.decode('utf-8', errors='replace').splitlines() if ln.strip().startswith('{')]
        return json.loads(lines[-1] if lines else res.stdout)
    except Exception as exc:
        logging.getLogger(__name__).warning('credits_ocr_subproc failed: %s', type(exc).__name__)
        return {
            'title': '',
            'director': '',
            'screenwriter': '',
            'instructor': '',
            'creators': '',
            'suggested_kind': '',
            'redacted_pii_count': 0,
            'ocr_used': False,
            'confidence': 'low',
            'evidence': [],
        }


def digest_file(path):
    with Path(path).open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def probe_media(path, ext, poster_dest=None):
    cmd = [sys.executable, '-B', str(BASE / 'probe.py'), str(path), ext]
    if poster_dest:
        cmd.append(str(poster_dest))
    sub_env = {
        'PATH': os.environ.get('PATH', ''),
        'PYTHONUTF8': '1',
        'TMPDIR': os.environ.get('TMPDIR', '/tmp'),
    }
    for env_key in ('PYTHONPATH', 'LD_LIBRARY_PATH', 'DYLD_LIBRARY_PATH'):
        if os.environ.get(env_key):
            sub_env[env_key] = os.environ[env_key]
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            timeout=120,
            env=sub_env,
            check=True,
        )
        return json.loads(result.stdout)
    except subprocess.CalledProcessError as exc:
        err_tail = (exc.stderr or b'').decode('utf-8', errors='replace').strip()[-300:]
        logging.getLogger(__name__).warning('probe_media failed (rc=%s, ext=%s): %s', exc.returncode, ext, err_tail)
        abort(422, description='无法确认媒体格式、时长或尺寸，请检查文件是否损坏。')
    except (ValueError, subprocess.SubprocessError, OSError) as exc:
        logging.getLogger(__name__).warning('probe_media error (ext=%s): %s', ext, type(exc).__name__)
        abort(422, description='无法确认媒体格式、时长或尺寸，请检查文件是否损坏。')


def _ass_time_to_vtt(ts):
    m = re.match(r'^(\d+):(\d{2}):(\d{2})[.,](\d{1,3})$', ts.strip())
    if not m:
        return None
    hh, mm, ss, frac = int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4)
    ms = int(frac.ljust(3, '0')[:3])
    return f'{hh:02d}:{mm:02d}:{ss:02d}.{ms:03d}'


def srt_to_vtt(raw_bytes):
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
    if text.lstrip().startswith('WEBVTT'):
        return text

    # 兼容 .ass / .ssa 字幕转 WebVTT
    if '[Events]' in text or '\nDialogue:' in text or text.lstrip().startswith('Dialogue:'):
        start_idx, end_idx, text_idx, num_cols = 1, 2, 9, 10
        cues = []
        for raw_line in text.split('\n'):
            line = raw_line.strip()
            if line.startswith('Format:'):
                cols = [c.strip().lower() for c in line.split(':', 1)[1].split(',')]
                if 'start' in cols and 'end' in cols and 'text' in cols:
                    start_idx, end_idx, text_idx = cols.index('start'), cols.index('end'), cols.index('text')
                    num_cols = len(cols)
            elif line.startswith('Dialogue:'):
                body = line.split(':', 1)[1].lstrip()
                parts = body.split(',', maxsplit=max(num_cols - 1, text_idx))
                if len(parts) > max(start_idx, end_idx, text_idx):
                    t_s = _ass_time_to_vtt(parts[start_idx])
                    t_e = _ass_time_to_vtt(parts[end_idx])
                    txt = re.sub(r'\{[^}]*\}', '', parts[text_idx])
                    txt = txt.replace('\\N', '\n').replace('\\n', '\n').replace('\\h', ' ').strip()
                    if t_s and t_e and txt:
                        cues.append((t_s, t_e, txt))
        cues.sort(key=lambda x: x[0])
        out_lines = ['WEBVTT', '']
        for t_s, t_e, txt in cues:
            out_lines.append(f'{t_s} --> {t_e}')
            out_lines.append(txt)
            out_lines.append('')
        return '\n'.join(out_lines) + '\n'

    lines = ['WEBVTT', '']
    ts_re = re.compile(r'^(\d{1,2}:\d{2}:\d{2}),(\d{3})\s*-->\s*(\d{1,2}:\d{2}:\d{2}),(\d{3})(.*)$')
    for line in text.split('\n'):
        m = ts_re.match(line.strip())
        if m:
            lines.append(f'{m.group(1)}.{m.group(2)} --> {m.group(3)}.{m.group(4)}{m.group(5)}')
        else:
            lines.append(line)
    return '\n'.join(lines) + '\n'


def _parse_cue_ts_ms(ts):
    m = re.match(r'^(\d{1,2}):(\d{2}):(\d{2})[.,](\d{1,3})$', ts.strip())
    if m:
        return ((int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))) * 1000) + int(m.group(4).ljust(3, '0')[:3])
    m2 = re.match(r'^(\d{1,2}):(\d{2})[.,](\d{1,3})$', ts.strip())
    if m2:
        return ((int(m2.group(1)) * 60 + int(m2.group(2))) * 1000) + int(m2.group(3).ljust(3, '0')[:3])
    return None


def parse_subtitle_cues(raw_bytes):
    """将 .vtt/.srt/.ass 字幕字节解析为 [(start_ms, end_ms, text), ...] 供台词搜索与跳秒。"""
    vtt_text = srt_to_vtt(raw_bytes)
    ts_re = re.compile(r'^(\d{1,2}:\d{2}(?::\d{2})?\.\d{1,3})\s*-->\s*(\d{1,2}:\d{2}(?::\d{2})?\.\d{1,3})')
    lines = vtt_text.split('\n')
    cues = []
    i = 0
    while i < len(lines):
        m = ts_re.match(lines[i].strip())
        if not m:
            i += 1
            continue
        t_s = _parse_cue_ts_ms(m.group(1))
        t_e = _parse_cue_ts_ms(m.group(2))
        i += 1
        buf = []
        while i < len(lines) and lines[i].strip() != '':
            buf.append(re.sub(r'<[^>]+>', '', lines[i].strip()))
            i += 1
        body = ' '.join(x for x in buf if x).strip()
        if t_s is not None and t_e is not None and body:
            cues.append((t_s, max(t_e, t_s + 300), body[:240]))
    return cues


def _extract_attachment_text_for_pii(fpath, ext):
    ext = (ext or '').lower().lstrip('.')
    try:
        if ext in ('txt', 'md', 'srt', 'vtt', 'ass', 'ssa', 'json'):
            return Path(fpath).read_bytes()[:131072].decode('utf-8', errors='ignore')
        if ext == 'docx':
            import zipfile
            with zipfile.ZipFile(fpath, 'r') as zf:
                xml = zf.read('word/document.xml').decode('utf-8', errors='ignore')
            return re.sub(r'<[^>]+>', ' ', xml)[:65536]
    except Exception:
        return ''
    return ''


def safe_resolve_under(root, rel_path):
    root_res = Path(root).resolve()
    target = (root_res / rel_path).resolve()
    require(target == root_res or root_res in target.parents, '非法文件路径', 400)
    return target


def csv_escape_cell(val):
    s = str(val if val is not None else '').replace('\r', ' ').replace('\n', ' ').replace('\t', ' ')
    s = re.sub(r'[\x00-\x1f\x7f]', ' ', s)
    if re.match(r'^[\s\u200b]*[=+\-@＝＋－＠]', s):
        s = "'" + s
    return s


def create(settings):
    mode = settings.get('mode', 'lan')
    if mode not in ('demo', 'lan', 'https'):
        raise ValueError('INTAKE_MODE 仅支持 demo、lan 或 https')
    demo = mode == 'demo'
    fixed_origin = (settings.get('origin') or '').strip()
    if mode == 'https':
        addr = urlsplit(fixed_origin)
        if addr.scheme != 'https' or not addr.hostname or addr.path:
            raise ValueError('https 模式需指定完整 SITE_ORIGIN')

    dbhome = Path(settings['state']).resolve()
    store = Path(settings['vault']).resolve()
    if dbhome == store or dbhome in store.parents or store in dbhome.parents or any(
        x == BASE or BASE in x.parents for x in (dbhome, store)
    ):
        raise ValueError('配置、状态库、媒体存储和程序目录必须分开')

    term = (settings.get('term') or '2026—2027 秋季').strip()
    if not (1 <= len(term) <= 32):
        raise ValueError('学期配置无效')

    limit_bytes = int(settings.get('limit', 12288)) * MB
    quota_bytes = int(settings.get('quota', 204800)) * MB
    if not (0 < limit_bytes <= quota_bytes):
        raise ValueError('配额设置无效')

    qnap_auth_url = (settings.get('qnap_auth_url') or '').strip()
    qnap_verify_tls = str(settings.get('qnap_verify_tls', '0')).lower() in ('1', 'true', 'yes')
    admin_users = {normalize_uid(x) for x in re.split(r'[,;\s]+', settings.get('admin_users') or '') if x.strip()}
    allow_all_ip = bool(settings.get('allow_all_ip', False))
    trusted_proxies = parse_trusted_networks(settings.get('trusted_proxies', '127.0.0.1,::1,172.16.0.0/12,100.64.0.0/10'))
    allow_external_tunnel = str(settings.get('allow_external_tunnel', '1')).lower() in ('1', 'true', 'yes')
    external_classic_policy = (settings.get('external_classic_policy') or 'hide').strip().lower()
    auto_governance = str(settings.get('auto_governance', '1')).lower() in ('1', 'true', 'yes')

    for d in (dbhome, store):
        d.mkdir(mode=0o755 if not demo else 0o700, parents=True, exist_ok=True)
        if demo:
            if any(d.iterdir()) and not (d / 'DEMO_ONLY').is_file():
                raise ValueError('演示模式不可复用外部非空数据目录')
            (d / 'DEMO_ONLY').touch()
        else:
            if (d / 'DEMO_ONLY').exists():
                raise ValueError('生产/局域网模式不可复用演示目录')

    incoming = store / 'incoming'
    archive = store / 'archive'
    inbox = store / 'import_inbox'
    trash = store / 'trash'
    backups_dir = store / '_db_backups'
    for d in (incoming, archive, inbox, trash, backups_dir):
        if d.is_symlink():
            raise ValueError(f'拒绝符号链接目录：{d}')
        d.mkdir(parents=True, exist_ok=True)

    dbfile = dbhome / 'medialib.sqlite'
    meta_lock = threading.RLock()
    meta_cond = threading.Condition(meta_lock)
    upload_locks = defaultdict(threading.Lock)
    busy_keys = set()
    attempts = defaultdict(deque)
    ip_attempts = defaultdict(deque)
    fake_pw = generate_password_hash(token())
    qnap_verifier = settings.get('qnap_verifier') or verify_qnap_login
    last_backup_day = ['']

    def open_db():
        con = sqlite3.connect(str(dbfile), timeout=20, isolation_level=None)
        con.row_factory = sqlite3.Row
        con.execute('PRAGMA foreign_keys=ON')
        con.execute('PRAGMA synchronous=NORMAL')
        return con

    c = open_db()
    c.executescript("""
    PRAGMA journal_mode=WAL;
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
    CREATE TABLE IF NOT EXISTS custom_courses(
        code TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        topic TEXT NOT NULL DEFAULT '',
        kind TEXT NOT NULL DEFAULT '',
        active INTEGER NOT NULL DEFAULT 1
    );
    CREATE TABLE IF NOT EXISTS uploads(
        id TEXT PRIMARY KEY,
        owner TEXT NOT NULL,
        filename TEXT NOT NULL,
        ext TEXT NOT NULL,
        role_kind TEXT NOT NULL DEFAULT 'main',
        size INTEGER NOT NULL,
        offset INTEGER NOT NULL,
        fingerprint TEXT NOT NULL DEFAULT '',
        mtime INTEGER NOT NULL,
        info TEXT NOT NULL DEFAULT '{}',
        hash TEXT,
        used_work TEXT
    );
    CREATE TABLE IF NOT EXISTS works(
        id TEXT PRIMARY KEY,
        owner TEXT NOT NULL,
        owner_name TEXT NOT NULL,
        pool TEXT NOT NULL,
        kind TEXT NOT NULL,
        ai_level TEXT NOT NULL,
        course TEXT NOT NULL,
        term_or_year TEXT NOT NULL,
        access_level TEXT NOT NULL,
        visibility_state TEXT NOT NULL DEFAULT 'published',
        folder_rel TEXT NOT NULL,
        main_rel TEXT NOT NULL,
        poster_rel TEXT NOT NULL DEFAULT '',
        data TEXT NOT NULL,
        sha256 TEXT NOT NULL,
        bytes INTEGER NOT NULL,
        created TEXT NOT NULL,
        updated TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS attachments(
        id TEXT PRIMARY KEY,
        work_id TEXT NOT NULL REFERENCES works(id) ON DELETE CASCADE,
        kind TEXT NOT NULL,
        filename TEXT NOT NULL,
        ext TEXT NOT NULL,
        rel_path TEXT NOT NULL,
        bytes INTEGER NOT NULL,
        sha256 TEXT NOT NULL,
        created TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS events(
        seq INTEGER PRIMARY KEY,
        work_id TEXT NOT NULL,
        at TEXT NOT NULL,
        actor TEXT NOT NULL,
        action TEXT NOT NULL,
        detail TEXT NOT NULL DEFAULT ''
    );
    CREATE TABLE IF NOT EXISTS trashed_works(
        id TEXT PRIMARY KEY,
        title TEXT NOT NULL,
        owner TEXT NOT NULL,
        owner_name TEXT NOT NULL,
        pool TEXT NOT NULL,
        course TEXT NOT NULL,
        bytes INTEGER NOT NULL,
        trash_rel TEXT NOT NULL,
        snapshot TEXT NOT NULL,
        deleted_by TEXT NOT NULL,
        deleted_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS import_batches(
        batch_id TEXT PRIMARY KEY,
        actor TEXT NOT NULL,
        created TEXT NOT NULL,
        total_rows INTEGER NOT NULL,
        imported_count INTEGER NOT NULL,
        skipped_dup INTEGER NOT NULL,
        status TEXT NOT NULL DEFAULT 'active',
        summary TEXT NOT NULL DEFAULT '{}'
    );
    CREATE TABLE IF NOT EXISTS revoked_resources(
        resource_id TEXT PRIMARY KEY,
        batch_id TEXT NOT NULL DEFAULT '',
        revoked_at TEXT NOT NULL,
        actor TEXT NOT NULL,
        reason TEXT NOT NULL DEFAULT ''
    );
    CREATE TABLE IF NOT EXISTS governance_suggestions(
        work_id TEXT PRIMARY KEY,
        at TEXT NOT NULL,
        proposed TEXT NOT NULL,
        evidence TEXT NOT NULL DEFAULT '[]',
        status TEXT NOT NULL DEFAULT 'pending'
    );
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
    CREATE TABLE IF NOT EXISTS asr_jobs(
        work_id TEXT PRIMARY KEY,
        status TEXT NOT NULL DEFAULT 'queued',
        model TEXT NOT NULL DEFAULT 'faster-whisper-small-int8',
        segments_count INTEGER NOT NULL DEFAULT 0,
        elapsed_sec REAL NOT NULL DEFAULT 0,
        error TEXT NOT NULL DEFAULT '',
        updated TEXT NOT NULL DEFAULT ''
    );
    CREATE INDEX IF NOT EXISTS idx_works_pool ON works(pool, visibility_state);
    CREATE INDEX IF NOT EXISTS idx_works_sha ON works(sha256);
    CREATE INDEX IF NOT EXISTS idx_uploads_owner ON uploads(owner, fingerprint);
    CREATE INDEX IF NOT EXISTS idx_att_work ON attachments(work_id);
    CREATE INDEX IF NOT EXISTS idx_ts_work ON transcript_segments(work_id);
    """)

    # 平滑升级既有 SQLite 中的 custom_courses 表结构（兼容 V2.0 旧库零破坏）
    cc_cols = {r['name'] for r in c.execute('PRAGMA table_info(custom_courses)').fetchall()}
    if 'majors' not in cc_cols:
        c.execute('ALTER TABLE custom_courses ADD COLUMN majors TEXT NOT NULL DEFAULT \'["广播电视编导","智能影像艺术"]\'')
    if 'module' not in cc_cols:
        c.execute("ALTER TABLE custom_courses ADD COLUMN module TEXT NOT NULL DEFAULT '在线新增与拓展课程'")
    if 'nature' not in cc_cols:
        c.execute("ALTER TABLE custom_courses ADD COLUMN nature TEXT NOT NULL DEFAULT '专业选修'")
    if 'college_code' not in cc_cols:
        c.execute("ALTER TABLE custom_courses ADD COLUMN college_code TEXT NOT NULL DEFAULT 'SIMA'")
    w_cols = {r['name'] for r in c.execute('PRAGMA table_info(works)').fetchall()}
    if 'college_code' not in w_cols:
        c.execute("ALTER TABLE works ADD COLUMN college_code TEXT NOT NULL DEFAULT 'SIMA'")
    u_cols = {r['name'] for r in c.execute('PRAGMA table_info(users)').fetchall()}
    if 'college_code' not in u_cols:
        c.execute("ALTER TABLE users ADD COLUMN college_code TEXT NOT NULL DEFAULT 'SIMA'")
    ts_cols = {r['name'] for r in c.execute('PRAGMA table_info(transcript_segments)').fetchall()}
    if 'source' not in ts_cols:
        c.execute("ALTER TABLE transcript_segments ADD COLUMN source TEXT NOT NULL DEFAULT 'asr'")
    if 'human_verified' not in ts_cols:
        c.execute('ALTER TABLE transcript_segments ADD COLUMN human_verified INTEGER NOT NULL DEFAULT 0')

    # 初始化种子账号（演示模式或本地配置文件）
    if demo:
        now_s = stamp()
        for uid, name, role in [
            ('teacher_demo', '林老师（任课教师）', 'teacher'),
            ('inspector_demo', '陈老师（课程巡检人）', 'inspector'),
            ('admin_demo', '徐老师（管理员）', 'admin'),
        ]:
            c.execute(
                'INSERT OR IGNORE INTO users(uid,display_name,role,source,pw_hash,disabled,created) VALUES(?,?,?,?,?,?,?)',
                (uid, name, role, 'demo', '', 0, now_s),
            )
    else:
        acc_path = settings.get('accounts')
        if acc_path and Path(acc_path).is_file():
            seeds = check_seed_accounts(json.loads(Path(acc_path).read_text(encoding='utf-8')))
            now_s = stamp()
            for uid, info in seeds.items():
                c.execute(
                    """INSERT INTO users(uid,display_name,role,source,pw_hash,disabled,created)
                       VALUES(?,?,?,?,?,?,?)
                       ON CONFLICT(uid) DO UPDATE SET
                       display_name=excluded.display_name,
                       role=excluded.role,
                       pw_hash=CASE WHEN excluded.pw_hash<>'' THEN excluded.pw_hash ELSE users.pw_hash END,
                       disabled=excluded.disabled""",
                    (uid, info['display_name'], info['role'], 'local', info['pw'], int(info['disabled']), now_s),
                )
    c.close()

    def db():
        if 'conn' not in g:
            g.conn = open_db()
        return g.conn

    def one(q, *a):
        return db().execute(q, a).fetchone()

    def all_rows(q, *a):
        return db().execute(q, a).fetchall()

    @contextmanager
    def tx():
        con = db()
        con.execute('BEGIN IMMEDIATE')
        try:
            yield con
            con.commit()
        except BaseException:
            con.rollback()
            raise

    @contextmanager
    def reserve(key):
        with meta_lock:
            require(key not in busy_keys, '该条目正在处理中，请稍候', 409)
            busy_keys.add(key)
        try:
            yield
        finally:
            with meta_lock:
                busy_keys.discard(key)
                meta_cond.notify_all()

    @contextmanager
    def reserve_wait(key, timeout=30.0):
        deadline = time.monotonic() + timeout
        with meta_cond:
            while key in busy_keys:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    raise TimeoutError(f'等待资源锁超时：{key}')
                meta_cond.wait(timeout=min(rem, 0.5))
            busy_keys.add(key)
        try:
            yield
        finally:
            with meta_cond:
                busy_keys.discard(key)
                meta_cond.notify_all()

    def maybe_backup_sqlite(force=False):
        day = today_iso().replace('-', '')
        if not force and last_backup_day[0] == day:
            return
        with meta_lock:
            if not force and last_backup_day[0] == day:
                return
            dst = backups_dir / f'medialib_{day}.sqlite'
            tmp_dst = backups_dir / f'.medialib_{day}.tmp'
            try:
                src_con = sqlite3.connect(str(dbfile), timeout=15)
                dst_con = sqlite3.connect(str(tmp_dst), timeout=15)
                try:
                    src_con.backup(dst_con)
                finally:
                    dst_con.close()
                    src_con.close()
                os.replace(tmp_dst, dst)
                last_backup_day[0] = day
                existing_bks = sorted(backups_dir.glob('medialib_*.sqlite'))
                for old_bk in existing_bks[:-7]:
                    old_bk.unlink(missing_ok=True)
            except Exception as exc:
                tmp_dst.unlink(missing_ok=True)
                logging.getLogger(__name__).warning('sqlite hot backup failed: %s', exc)

    def prune_memory_maps():
        now_m = time.monotonic()
        with meta_lock:
            if len(attempts) > 512:
                stale_k = [k for k, q in attempts.items() if not q or q[-1] < now_m - 120]
                for k in stale_k:
                    attempts.pop(k, None)
            if len(ip_attempts) > 512:
                stale_ip = [k for k, q in ip_attempts.items() if not q or q[-1] < now_m - 120]
                for k in stale_ip:
                    ip_attempts.pop(k, None)
            if len(upload_locks) > 512:
                stale_ul = [k for k, lk in list(upload_locks.items()) if not lk.locked()]
                for k in stale_ul[:256]:
                    upload_locks.pop(k, None)

    def get_courses():
        merged = {k: dict(v) for k, v in BASE_COURSES.items()}
        for idx, r in enumerate(all_rows('SELECT code,name,topic,kind,majors,module,nature FROM custom_courses WHERE active=1 ORDER BY code'), start=1):
            try:
                maj_list = json.loads(r['majors']) if r['majors'] else list(MAJORS)
                if not isinstance(maj_list, list) or not maj_list:
                    maj_list = list(MAJORS)
            except Exception:
                maj_list = list(MAJORS)
            maj_label = '双专业共享' if len(maj_list) >= 2 else maj_list[0]
            merged[r['code']] = {
                'name': r['name'],
                'majors': maj_list,
                'major_label': maj_label,
                'module': r['module'] or '在线新增与拓展课程',
                'direction': '',
                'nature': r['nature'] or '专业选修',
                'semester': '',
                'credits': '',
                'hours': '',
                'is_core': False,
                'topic': r['topic'],
                'kind': r['kind'],
                'aliases': [],
                'order': 1000 + idx,
            }
        return merged

    def write_sidecar(work_row, data_dict, atts, courses_map=None):
        folder = safe_resolve_under(store, work_row['folder_rel'])
        folder.mkdir(parents=True, exist_ok=True)
        cmap = courses_map or get_courses()
        cinfo = cmap.get(work_row['course'], BASE_COURSES['C00'])
        origin_t = data_dict.get('origin_type', '')
        col_code = work_row['college_code'] if 'college_code' in work_row.keys() else 'SIMA'
        card = {
            'schema_version': '2.5',
            'id': work_row['id'],
            'college_code': col_code,
            'college_name': COLLEGES.get(col_code, col_code),
            'owner': work_row['owner'],
            'owner_name': work_row['owner_name'],
            'pool': work_row['pool'],
            'pool_label': POOLS[work_row['pool']]['label'],
            'is_original': is_original_work(work_row['pool'], origin_t),
            'is_external_reference': is_external_reference(work_row['pool'], origin_t),
            'kind': work_row['kind'],
            'kind_code': KIND_TO_CODE.get(work_row['kind'], ''),
            'ai_level': work_row['ai_level'],
            'ai_code': AI_TO_CODE.get(work_row['ai_level'], ''),
            'course': work_row['course'],
            'course_name': cinfo.get('name', ''),
            'course_majors': cinfo.get('majors', []),
            'course_majors_label': cinfo.get('major_label', ''),
            'course_module': cinfo.get('module', ''),
            'course_nature': cinfo.get('nature', ''),
            'term_or_year': work_row['term_or_year'],
            'access_level': work_row['access_level'],
            'access_code': ACCESS_TO_CODE.get(work_row['access_level'], ''),
            'series_code': data_dict.get('series_code', ''),
            'visibility_state': work_row['visibility_state'],
            'sha256': work_row['sha256'],
            'bytes': work_row['bytes'],
            'main_file': Path(work_row['main_rel']).name,
            'poster_file': Path(work_row['poster_rel']).name if work_row['poster_rel'] else '',
            'created': work_row['created'],
            'updated': work_row['updated'],
            'metadata': data_dict,
            'attachments': [
                {'id': a['id'], 'kind': a['kind'], 'filename': a['filename'], 'bytes': a['bytes'], 'sha256': a['sha256']}
                for a in atts
            ],
        }
        tmp = folder / 'metadata.json.tmp'
        tmp.write_text(json.dumps(card, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        os.replace(tmp, folder / 'metadata.json')

    def _row_is_ext_ref(row):
        if row['pool'] == 'classic':
            return True
        if row['pool'] == 'teaching_case':
            try:
                ot = json.loads(row['data']).get('origin_type', '')
            except Exception:
                ot = ''
            return is_external_reference(row['pool'], ot)
        return False

    def log_event(con, work_id, action, detail=''):
        actor = g.uid if hasattr(g, 'uid') and g.uid else 'system'
        con.execute(
            'INSERT INTO events(work_id,at,actor,action,detail) VALUES(?,?,?,?,?)',
            (work_id, stamp(), actor, action, detail[:240]),
        )

    def can_view_work(row, user):
        if not user:
            return False
        if getattr(g, 'is_external', False) and _row_is_ext_ref(row) and external_classic_policy == 'hide':
            return False
        if user['role'] in ('admin', 'campus_admin', 'inspector') or row['owner'] == user['uid']:
            return True
        return row['visibility_state'] == 'published' and row['access_level'] != '仅内部归档留存（目录隐藏）'

    def can_download_main(row, user):
        if not can_view_work(row, user):
            return False
        if getattr(g, 'is_external', False) and _row_is_ext_ref(row):
            return False
        if user['role'] in ('admin', 'campus_admin') or row['owner'] == user['uid']:
            return True
        if _row_is_ext_ref(row):
            return False
        return row['access_level'] == '院内在线播放+允许教师下载'

    def can_delete_work(row, user):
        if not user:
            return False
        return user['role'] == 'admin' or row['owner'] == user['uid']

    def prune_empty_parents(path_obj, stop_root):
        cur = path_obj.parent
        stop_res = stop_root.resolve()
        while cur.resolve() != stop_res and stop_res in cur.resolve().parents:
            try:
                cur.rmdir()
            except OSError:
                break
            cur = cur.parent

    def hydrate_work(row, courses_map, include_log=False, preloaded_atts=None):
        d = json.loads(row['data'])
        media_obj = d.get('media') or {}
        try:
            folder_abs = safe_resolve_under(store, row['folder_rel'])
            if (folder_abs / 'play_proxy.mp4').is_file():
                media_obj['proxy_state'] = 'ready'
                media_obj['proxy_file'] = 'play_proxy.mp4'
            elif (folder_abs / 'play_proxy.m4a').is_file():
                media_obj['proxy_state'] = 'ready'
                media_obj['proxy_file'] = 'play_proxy.m4a'
            elif (folder_abs / 'web_preview.jpg').is_file():
                media_obj['web_preview'] = 'web_preview.jpg'
        except Exception:
            pass
        d['media'] = media_obj
        atts = (
            list(preloaded_atts)
            if preloaded_atts is not None
            else [
                dict(a)
                for a in all_rows(
                    'SELECT id,kind,filename,ext,bytes,created FROM attachments WHERE work_id=? ORDER BY created,id',
                    row['id'],
                )
            ]
        )
        pool_info = POOLS.get(row['pool'], POOLS['student'])
        course_info = courses_map.get(row['course'], BASE_COURSES['C00'])
        origin_t = d.get('origin_type', '')
        col_code = row['college_code'] if 'college_code' in row.keys() else 'SIMA'
        out = {
            **d,
            'id': row['id'],
            'college_code': col_code,
            'college_name': COLLEGES.get(col_code, col_code),
            'owner': row['owner'],
            'owner_name': row['owner_name'],
            'pool': row['pool'],
            'pool_label': pool_info['label'],
            'is_original': is_original_work(row['pool'], origin_t),
            'is_external_reference': is_external_reference(row['pool'], origin_t),
            'kind': row['kind'],
            'kind_code': KIND_TO_CODE.get(row['kind'], ''),
            'ai_level': row['ai_level'],
            'ai_code': AI_TO_CODE.get(row['ai_level'], ''),
            'course': row['course'],
            'courseName': course_info['name'],
            'course_majors': course_info.get('majors', []),
            'course_majors_label': course_info.get('major_label', ''),
            'course_module': course_info.get('module', ''),
            'course_nature': course_info.get('nature', ''),
            'course_aliases': course_info.get('aliases', []),
            'term_or_year': row['term_or_year'],
            'access_level': row['access_level'],
            'access_code': ACCESS_TO_CODE.get(row['access_level'], ''),
            'series_code': d.get('series_code', ''),
            'team_name': d.get('team_name', ''),
            'team_members': d.get('team_members') if isinstance(d.get('team_members'), list) else [],
            'reuse_courses': d.get('reuse_courses') if isinstance(d.get('reuse_courses'), list) else [],
            'reuse_course_names': [
                courses_map[c]['name'] for c in (d.get('reuse_courses') if isinstance(d.get('reuse_courses'), list) else [])
                if c in courses_map
            ],
            'clips': d.get('clips') if isinstance(d.get('clips'), list) else [],
            'visibility_state': row['visibility_state'],
            'folder_rel': row['folder_rel'],
            'has_poster': bool(row['poster_rel']),
            'bytes': row['bytes'],
            'sha256': row['sha256'],
            'created': row['created'],
            'updated': row['updated'],
            'attachments': atts,
            'can_download': can_download_main(row, g.user) if hasattr(g, 'user') and g.user else False,
            'can_edit': bool(
                hasattr(g, 'user')
                and g.user
                and (g.user['role'] in ('admin', 'inspector') or row['owner'] == g.user['uid'])
            ),
            'can_delete': can_delete_work(row, g.user) if hasattr(g, 'user') and g.user else False,
        }
        if include_log:
            out['log'] = [
                dict(e)
                for e in all_rows('SELECT at,actor,action,detail FROM events WHERE work_id=? ORDER BY seq DESC LIMIT 30', row['id'])
            ]
        return out

    def check_space(needed):
        require(shutil.disk_usage(store).free >= needed + 256 * MB, '本地 NAS 可用存储空间不足，暂不接收新文件', 507)

    def check_quota(needed):
        cutoff = int(time.time()) - STALE_UPLOAD_SECONDS
        used_uploads = one(
            'SELECT coalesce(sum(size),0) n FROM uploads WHERE used_work IS NULL AND mtime >= ?',
            cutoff,
        )['n']
        used_works = one('SELECT coalesce(sum(bytes),0) n FROM works')['n']
        used_atts = one('SELECT coalesce(sum(bytes),0) n FROM attachments')['n']
        used_trash = one('SELECT coalesce(sum(bytes),0) n FROM trashed_works')['n']
        used_proxies = 0
        for r in all_rows('SELECT data FROM works'):
            try:
                used_proxies += int(((json.loads(r['data']) or {}).get('media') or {}).get('proxy_bytes') or 0)
            except Exception:
                pass
        require(
            used_uploads + used_works + used_atts + used_trash + used_proxies + needed <= quota_bytes,
            '媒体库配额已满，请联系管理员调整或清空回收站/超时分块',
            507,
        )

    def parse_work_metadata(p, courses_map, filename_markers=None, media=None, fallback_pool='student'):
        pool = field(p, 'pool', 24, optional=True, default=fallback_pool)
        require(pool in POOLS, '资源主库无效', 400)
        title = field(p, 'title', 100)
        note = field(p, 'note', 600)
        kind = normalize_kind(field(p, 'kind', 24))
        require(kind in KINDS, '作品体裁无效', 400)
        origin_type = field(p, 'origin_type', 48, optional=True, default=POOLS[pool]['origins'][0])
        is_ext_ref = is_external_reference(pool, origin_type)
        ai_level = normalize_ai_level(field(p, 'ai_level', 32))
        require(ai_level in AI_LEVELS, 'AI 参与等级无效', 400)
        default_acc = '仅限院内在线播放（禁下载原片）' if is_ext_ref else POOLS[pool]['default_access']
        access_level = normalize_access(field(p, 'access_level', 36, optional=True, default=default_acc))
        require(access_level in ACCESS_LEVELS, '开放权限级别无效', 400)
        if is_ext_ref and access_level == '院内在线播放+允许教师下载':
            access_level = '仅限院内在线播放（禁下载原片）'

        college_code = field(p, 'college_code', 24, optional=True, default='').upper()
        if not college_code:
            u_col = (g.user.get('college_code') if hasattr(g, 'user') and isinstance(g.user, dict) else '') or 'SIMA'
            college_code = u_col
        if college_code not in COLLEGES:
            college_code = 'SIMA'
        series_code = field(p, 'series_code', 48, optional=True, default='')

        course = field(p, 'course', 16, optional=True, default='C00').upper()
        if course not in courses_map:
            course = 'C00'
        term_or_year = field(p, 'term_or_year', 32, optional=True, default=term)
        director = field(p, 'director', 80, optional=True, default='')
        screenwriter = field(p, 'screenwriter', 80, optional=True, default='')
        team_name = field(p, 'team_name', 120, optional=True, default='')
        raw_tm = p.get('team_members')
        team_members = []
        if isinstance(raw_tm, list):
            seen_tm = set()
            for item in raw_tm[:16]:
                if not isinstance(item, dict):
                    continue
                r_txt = re.sub(r'[\x00-\x1f\x7f]', '', str(item.get('role') or '主创')).strip()[:24] or '主创'
                n_txt = re.sub(r'[\x00-\x1f\x7f]', '', str(item.get('name') or '')).strip()[:80]
                if not n_txt:
                    continue
                pair = (r_txt, n_txt)
                if pair not in seen_tm:
                    seen_tm.add(pair)
                    team_members.append({'role': r_txt, 'name': n_txt})
        if team_members:
            if not director:
                d_names = [m['name'] for m in team_members if '导演' in m['role']]
                if d_names:
                    director = '、'.join(dict.fromkeys(d_names))[:80]
            if not screenwriter:
                s_names = [m['name'] for m in team_members if any(k in m['role'] for k in ('编剧', '剧本', '撰稿'))]
                if s_names:
                    screenwriter = '、'.join(dict.fromkeys(s_names))[:80]
        if director and not any('导演' in m['role'] and director in m['name'] for m in team_members) and len(team_members) < 16:
            if not any('导演' in m['role'] for m in team_members):
                team_members.insert(0, {'role': '导演', 'name': director})
        if screenwriter and not any(any(k in m['role'] for k in ('编剧', '剧本', '撰稿')) for m in team_members) and len(team_members) < 16:
            team_members.append({'role': '编剧', 'name': screenwriter})
        creators = field(p, 'creators', 400, optional=True, default='')
        if team_members or (not creators and (team_name or director or screenwriter)):
            c_parts = []
            if team_name:
                c_parts.append(team_name)
            if team_members:
                for m in team_members:
                    seg = f"{m['role']}：{m['name']}"
                    if seg not in c_parts:
                        c_parts.append(seg)
            else:
                if director and director not in team_name:
                    c_parts.append(f'导演：{director}')
                if screenwriter and screenwriter not in team_name:
                    c_parts.append(f'编剧：{screenwriter}')
            if c_parts:
                creators = ' ｜ '.join(c_parts)[:400]
        raw_rc = p.get('reuse_courses')
        reuse_courses = []
        if isinstance(raw_rc, list):
            for rc in raw_rc[:8]:
                code_u = str(rc or '').strip().upper()
                if code_u and code_u != 'C00' and code_u in courses_map and code_u not in reuse_courses:
                    reuse_courses.append(code_u)
        instructor = field(p, 'instructor', 80, optional=True, default=g.user['display_name'] if g.user else '')
        reuse_note = field(p, 'reuse_note', 300, optional=True, default='')
        rights_raw = p.get('rights') if isinstance(p.get('rights'), dict) else {}
        if p.get('version_code') and 'version_code' not in rights_raw:
            rights_raw = {**rights_raw, 'version_code': p.get('version_code')}
        if p.get('resource_code') and 'resource_code' not in rights_raw:
            rights_raw = {**rights_raw, 'resource_code': p.get('resource_code')}
        rights_norm = normalize_rights(rights_raw, pool=pool, access_level=access_level, origin_type=origin_type)

        ai_stages = str_list(p, 'ai_stages', allowed=AI_STAGES, max_items=10, max_len=36) if ai_level in AI_ACTIVE_LEVELS else []
        ai_tools = field(p, 'ai_tools', 120, optional=True, default='') if ai_level in AI_ACTIVE_LEVELS else ''
        teaching_points = str_list(p, 'teaching_points', allowed=TEACHING_POINTS, max_items=13, max_len=36)
        tags = str_list(p, 'tags', allowed=None, max_items=16, max_len=24)

        clips_out = []
        raw_clips = p.get('clips')
        if isinstance(raw_clips, list):
            for idx, c_item in enumerate(raw_clips[:24], 1):
                if not isinstance(c_item, dict):
                    continue
                try:
                    s_ms = int(c_item.get('start_ms', -1))
                    e_ms = int(c_item.get('end_ms', -1))
                except (TypeError, ValueError):
                    continue
                lbl = str(c_item.get('label') or '').strip()[:80]
                if 0 <= s_ms < e_ms and lbl:
                    clips_out.append({
                        'clip_id': str(c_item.get('clip_id') or f'CL{idx:02d}')[:24],
                        'start_ms': s_ms,
                        'end_ms': e_ms,
                        'label': lbl,
                        'teaching_point': str(c_item.get('teaching_point') or '')[:40],
                        'track': c_item.get('track') if c_item.get('track') in ('picture', 'sound', 'subtitle') else 'picture',
                    })

        auto = suggest(course, title, note, '', courses=courses_map)
        for m in (filename_markers or []):
            auto['evidence'].setdefault(m, []).append('文件名')
        if media and media.get('type'):
            auto['evidence'].setdefault(media['type'], []).append('格式核验')
        if not tags:
            tags = list(auto['evidence'].keys())[:8]

        return {
            'pool': pool,
            'kind': kind,
            'ai_level': ai_level,
            'course': course,
            'term_or_year': term_or_year,
            'access_level': access_level,
            'college_code': college_code,
            'data': {
                'title': title,
                'note': note,
                'origin_type': origin_type,
                'director': director,
                'screenwriter': screenwriter,
                'team_name': team_name,
                'team_members': team_members,
                'creators': creators,
                'instructor': instructor,
                'reuse_courses': reuse_courses,
                'series_code': series_code,
                'clips': clips_out,
                'ai_stages': ai_stages,
                'ai_tools': ai_tools,
                'tags': tags,
                'teaching_points': teaching_points,
                'reuse_note': reuse_note,
                'rights': rights_norm,
                'batch_id': field(p, 'batch_id', 48, optional=True, default=''),
                'governance_state': field(p, 'governance_state', 24, optional=True, default='manual'),
                'source': auto['evidence'],
                'rule': auto['rule'],
                'media': media or {},
            },
        }

    def move_or_link(src_path, dst_path):
        dst_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.replace(src_path, dst_path)
        except OSError:
            shutil.copy2(src_path, dst_path)
            src_path.unlink(missing_ok=True)

    # ---------- 后台单线程兼容播放流（H.264/AAC）生成队列 ----------
    proxy_queue = queue.Queue()
    proxy_queued_ids = set()
    proxy_lock = threading.Lock()

    def _update_work_json_bg(work_id, mutate_fn):
        with reserve_wait('work/' + work_id, timeout=30.0):
            con = sqlite3.connect(dbfile, timeout=30)
            con.row_factory = sqlite3.Row
            try:
                row = con.execute('SELECT * FROM works WHERE id=?', (work_id,)).fetchone()
                if not row:
                    return
                d = json.loads(row['data'])
                changed = mutate_fn(d, con, row)
                if not changed:
                    return
                now_s = stamp()
                con.execute('UPDATE works SET data=?,updated=? WHERE id=?', (encode(d), now_s, work_id))
                con.commit()
                fresh = con.execute('SELECT * FROM works WHERE id=?', (work_id,)).fetchone()
                atts = [dict(a) for a in con.execute('SELECT * FROM attachments WHERE work_id=?', (work_id,)).fetchall()]
                cmap = {k: dict(v) for k, v in BASE_COURSES.items()}
                for r in con.execute('SELECT code,name,topic,kind,majors,module,nature FROM custom_courses WHERE active=1'):
                    try:
                        ml = json.loads(r['majors']) if r['majors'] else list(MAJORS)
                    except Exception:
                        ml = list(MAJORS)
                    cmap[r['code']] = {
                        'name': r['name'],
                        'majors': ml,
                        'major_label': '双专业共享' if len(ml) >= 2 else ml[0],
                        'module': r['module'] or '在线新增与拓展课程',
                        'nature': r['nature'] or '专业选修',
                    }
                write_sidecar(fresh, d, atts, courses_map=cmap)
            except Exception as exc:
                logging.getLogger(__name__).warning('update_work_json_bg failed (%s): %s', work_id, exc)
            finally:
                con.close()

    def _update_proxy_meta_bg(work_id, updates):
        def _mut(d, _con, _row):
            m = d.get('media') or {}
            m.update(updates)
            d['media'] = m
            return True
        _update_work_json_bg(work_id, _mut)

    # ---------- 后台保守静默片头片尾演职治理队列（只补空白、绝不覆盖人工已填项） ----------
    gov_queue = queue.Queue()
    gov_queued_ids = set()

    def enqueue_governance(work_id):
        if not auto_governance:
            return False
        with proxy_lock:
            if work_id in gov_queued_ids:
                return False
            gov_queued_ids.add(work_id)
        gov_queue.put(work_id)
        return True

    def _apply_conservative_governance(work_id, extracted):
        def _mut(d, con, _row):
            if not extracted or not any(extracted.get(k) for k in ('director', 'screenwriter', 'instructor')):
                return False
            changed = False
            conflicts = {}
            for fk in ('director', 'screenwriter', 'instructor'):
                cand = (extracted.get(fk) or '').strip()
                if not cand:
                    continue
                cur = (d.get(fk) or '').strip()
                if not cur:
                    d[fk] = cand
                    changed = True
                elif cur != cand:
                    conflicts[fk] = {'current': cur, 'suggested': cand}
            if changed:
                if not (d.get('creators') or '').strip():
                    cp = []
                    if d.get('director'):
                        cp.append(f"导演：{d['director']}")
                    if d.get('screenwriter'):
                        cp.append(f"编剧：{d['screenwriter']}")
                    if cp:
                        d['creators'] = ' ｜ '.join(cp)
                d['governance_state'] = 'auto_filled'
                d['governance_evidence'] = extracted.get('evidence') or []
            if conflicts:
                con.execute(
                    'INSERT OR REPLACE INTO governance_suggestions(work_id,at,proposed,evidence,status) VALUES(?,?,?,?,?)',
                    (work_id, stamp(), encode(conflicts), encode(extracted.get('evidence') or []), 'pending'),
                )
                con.commit()
            return changed
        _update_work_json_bg(work_id, _mut)

    def _governance_worker():
        while True:
            work_id = gov_queue.get()
            try:
                con = sqlite3.connect(dbfile, timeout=30)
                con.row_factory = sqlite3.Row
                try:
                    row = con.execute('SELECT id, main_rel, data FROM works WHERE id=?', (work_id,)).fetchone()
                finally:
                    con.close()
                if not row:
                    continue
                d = json.loads(row['data'] or '{}')
                if (d.get('media') or {}).get('type') != '视频':
                    continue
                src_abs = safe_resolve_under(store, row['main_rel'])
                if not src_abs.is_file():
                    continue
                extracted = run_credits_ocr_subproc(src_abs, src_abs.name)
                _apply_conservative_governance(work_id, extracted)
            except Exception as exc:
                logging.getLogger(__name__).warning('governance_worker failed (%s): %s', work_id, exc)
            finally:
                with proxy_lock:
                    gov_queued_ids.discard(work_id)
                gov_queue.task_done()

    threading.Thread(target=_governance_worker, name='medialib-gov-worker', daemon=True).start()

    def enqueue_proxy(work_id, proxy_kind='video'):
        with proxy_lock:
            if work_id in proxy_queued_ids:
                return False
            proxy_queued_ids.add(work_id)
        proxy_queue.put((work_id, proxy_kind or 'video'))
        return True

    def _transcode_worker():
        sub_env = {
            'PATH': os.environ.get('PATH', ''),
            'PYTHONUTF8': '1',
            'TMPDIR': os.environ.get('TMPDIR', '/tmp'),
        }
        for env_key in ('PYTHONPATH', 'LD_LIBRARY_PATH', 'DYLD_LIBRARY_PATH'):
            if os.environ.get(env_key):
                sub_env[env_key] = os.environ[env_key]
        while True:
            work_id, proxy_kind = proxy_queue.get()
            try:
                con = sqlite3.connect(dbfile, timeout=30)
                con.row_factory = sqlite3.Row
                try:
                    row = con.execute('SELECT id, folder_rel, main_rel FROM works WHERE id=?', (work_id,)).fetchone()
                finally:
                    con.close()
                if not row:
                    continue
                src_abs = safe_resolve_under(store, row['main_rel'])
                folder_abs = safe_resolve_under(store, row['folder_rel'])
                if not src_abs.is_file():
                    continue
                proxy_name = 'play_proxy.m4a' if proxy_kind == 'audio' else 'play_proxy.mp4'
                dst_abs = folder_abs / proxy_name
                _update_proxy_meta_bg(work_id, {'proxy_state': 'processing'})
                cmd = [sys.executable, '-B', str(BASE / 'transcode.py'), str(src_abs), str(dst_abs), proxy_kind]
                res = subprocess.run(cmd, capture_output=True, timeout=7200, env=sub_env, check=True)
                info = json.loads(res.stdout)
                _update_proxy_meta_bg(work_id, {
                    'proxy_state': 'ready',
                    'proxy_file': proxy_name,
                    'proxy_bytes': int(info.get('bytes') or dst_abs.stat().st_size),
                    'proxy_mode': info.get('mode', ''),
                    'proxy_drift_ms': info.get('proxy_drift_ms'),
                })
            except Exception as exc:
                err_txt = ''
                if isinstance(exc, subprocess.CalledProcessError):
                    err_txt = (exc.stderr or b'').decode('utf-8', errors='replace').strip()[-240:]
                logging.getLogger(__name__).warning('transcode_worker failed (%s): %s %s', work_id, type(exc).__name__, err_txt)
                _update_proxy_meta_bg(work_id, {'proxy_state': 'failed'})
            finally:
                with proxy_lock:
                    proxy_queued_ids.discard(work_id)
                proxy_queue.task_done()

    threading.Thread(target=_transcode_worker, name='medialib-proxy-worker', daemon=True).start()

    # 启动时自动补跑未完成兼容流任务
    try:
        _boot_con = sqlite3.connect(dbfile, timeout=15)
        _boot_con.row_factory = sqlite3.Row
        for _r in _boot_con.execute('SELECT id, folder_rel, data FROM works'):
            _m = (json.loads(_r['data']) or {}).get('media') or {}
            if _m.get('needs_proxy') and _m.get('proxy_state') in ('pending', 'processing', None, ''):
                _pkind = _m.get('proxy_kind') or ('audio' if _m.get('type') == '声音' else 'video')
                _pname = 'play_proxy.m4a' if _pkind == 'audio' else 'play_proxy.mp4'
                if not (store / _r['folder_rel'] / _pname).is_file():
                    enqueue_proxy(_r['id'], _pkind)
        _boot_con.close()
    except Exception:
        pass

    maybe_backup_sqlite(force=True)

    secret_file = dbhome / '.session_secret'
    if secret_file.is_file():
        session_secret = secret_file.read_bytes()
    else:
        session_secret = secrets.token_bytes(32)
        try:
            secret_file.write_bytes(session_secret)
            os.chmod(secret_file, 0o600)
        except OSError:
            pass

    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=session_secret,
        MAX_CONTENT_LENGTH=ATTACH_LIMIT + 1024 * 1024,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE='Lax',
        SESSION_COOKIE_NAME='medialib_session',
        PERMANENT_SESSION_LIFETIME=30 * 24 * 3600,
        SESSION_REFRESH_EACH_REQUEST=True,
    )

    @app.teardown_appcontext
    def cleanup(ex):
        if 'conn' in g:
            g.conn.close()

    @app.before_request
    def pre():
        remote = request.remote_addr or ''
        client_ip = remote
        is_external = False
        via_trusted_proxy = False
        is_https = (mode == 'https')

        if ip_in_networks(remote, trusted_proxies):
            funnel_hdr = request.headers.get('Tailscale-Funnel-Request', '').strip()
            cf_ip = request.headers.get('CF-Connecting-IP', '').strip()
            xff = request.headers.get('X-Forwarded-For', '').strip()
            xfp = request.headers.get('X-Forwarded-Proto', '').strip().lower()
            if xfp == 'https' or funnel_hdr:
                is_https = True
            if cf_ip:
                client_ip = cf_ip
                is_external = True
                via_trusted_proxy = True
            elif xff:
                hops = [h.strip() for h in xff.split(',') if h.strip()]
                chosen = ''
                for h in reversed(hops):
                    if not ip_in_networks(h, trusted_proxies):
                        chosen = h
                        break
                client_ip = chosen or (hops[0] if hops else remote)
                if funnel_hdr or not is_private_client(client_ip):
                    is_external = True
                    via_trusted_proxy = True
            elif funnel_hdr:
                is_external = True
                via_trusted_proxy = True
        else:
            is_external = not is_private_client(remote)

        g.client_ip = client_ip
        g.is_external = is_external
        g.is_https = is_https

        if demo:
            require(is_private_client(remote), '演示模式仅允许本机访问', 403)
        elif not allow_all_ip:
            if is_external:
                require(allow_external_tunnel and via_trusted_proxy, '当前仅允许校园内网或受控隧道访问', 403)
            else:
                require(is_private_client(client_ip), '仅允许校园内网访问', 403)

        if mode == 'https':
            expected = urlsplit(fixed_origin).netloc.lower()
            require(request.host.lower() == expected, '站点地址不匹配', 403)

        if request.path.startswith('/static/') or request.path == '/health':
            return

        if request.method not in ('GET', 'HEAD', 'OPTIONS'):
            req_origin = request.headers.get('Origin') or request.headers.get('Referer') or ''
            if req_origin:
                require(urlsplit(req_origin).netloc.lower() == request.host.lower(), '跨站请求已拦截', 403)
            require(
                bool(session.get('csrf'))
                and hmac.compare_digest(request.headers.get('X-CSRF', '').encode(), session['csrf'].encode()),
                '页面会话已过期，请刷新重试',
                403,
            )

        g.uid = session.get('uid')
        g.user = None
        if g.uid:
            row = one('SELECT uid,display_name,role,source,disabled FROM users WHERE uid=?', g.uid)
            if row and not row['disabled']:
                g.user = dict(row)
            else:
                session.clear()
                g.uid = None

        if request.path.startswith('/api/') and request.endpoint not in ('boot', 'login'):
            require(g.user is not None, '请先登录教师账号', 401)

    @app.after_request
    def add_headers(resp):
        resp.headers.setdefault('X-Content-Type-Options', 'nosniff')
        resp.headers.setdefault('X-Frame-Options', 'DENY')
        resp.headers.setdefault('Referrer-Policy', 'same-origin')
        resp.headers.setdefault(
            'Content-Security-Policy',
            "default-src 'self'; connect-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; media-src 'self' blob:; base-uri 'none'; frame-ancestors 'none'; object-src 'none'",
        )
        if request.path.startswith('/static/'):
            if request.args.get('v'):
                resp.headers['Cache-Control'] = 'public, max-age=604800'
            else:
                resp.headers['Cache-Control'] = 'no-cache, must-revalidate'
        elif not request.path.startswith('/api/media/'):
            resp.headers.setdefault('Cache-Control', 'no-store')
        if (
            resp.status_code == 200
            and not resp.direct_passthrough
            and 'Content-Encoding' not in resp.headers
            and 'gzip' in (request.headers.get('Accept-Encoding') or '').lower()
            and not request.path.startswith('/api/media/')
        ):
            ct = (resp.content_type or '').lower()
            if ct.startswith(('text/', 'application/json', 'application/javascript', 'image/svg')):
                raw_data = resp.get_data()
                if len(raw_data) >= 1024:
                    gz_data = gzip.compress(raw_data, compresslevel=6)
                    resp.set_data(gz_data)
                    resp.headers['Content-Encoding'] = 'gzip'
                    resp.headers['Content-Length'] = str(len(gz_data))
                    resp.headers['Vary'] = 'Accept-Encoding'
        if getattr(g, 'is_https', False) and 'Set-Cookie' in resp.headers:
            cookies = resp.headers.getlist('Set-Cookie')
            resp.headers.poplist('Set-Cookie')
            for ck in cookies:
                if '; Secure' not in ck:
                    ck += '; Secure'
                resp.headers.add('Set-Cookie', ck)
        return resp

    @app.errorhandler(HTTPException)
    def handle_http_error(e):
        msg = e.description if isinstance(e.description, str) and not e.description.isascii() else '请求不符合要求'
        return jsonify(error=msg), e.code

    @app.errorhandler(Exception)
    def handle_unexpected(e):
        app.logger.error('Unexpected error: %s', type(e).__name__)
        return jsonify(error='服务暂不可用，请保留原文件并联系管理员。'), 503

    @app.get('/')
    def index():
        return render_template('index.html')

    @app.get('/health')
    def health():
        return jsonify(ok=bool(one('SELECT 1')), version='2.6', mode=mode)

    @app.get('/api/ping')
    def ping():
        return jsonify(ok=True, uid=g.uid, ts=stamp(), session_days=30)

    @app.get('/api/boot')
    def boot():
        session.setdefault('csrf', token())
        data = {
            'version': '2.6',
            'mode': mode,
            'demo': demo,
            'qnap_auth': bool(qnap_auth_url),
            'is_external': bool(getattr(g, 'is_external', False)),
            'external_classic_hidden': bool(getattr(g, 'is_external', False) and external_classic_policy == 'hide'),
            'csrf': session['csrf'],
            'user': g.user,
            'term': term,
            'limit': limit_bytes,
            'attach_limit': ATTACH_LIMIT,
            'block': BLOCK,
        }
        if g.user:
            data.update(
                courses=get_courses(),
                course_modules=COURSE_MODULES,
                majors=MAJORS,
                pools=POOLS,
                kinds=KINDS,
                ai_levels=AI_LEVELS,
                ai_active_levels=sorted(AI_ACTIVE_LEVELS),
                ai_stages=AI_STAGES,
                ai_tool_presets=AI_TOOL_PRESETS,
                teaching_points=TEACHING_POINTS,
                access_levels=ACCESS_LEVELS,
                channels=CHANNELS,
                main_formats=list(MAIN_FORMATS),
                attachment_formats=list(ATTACHMENT_FORMATS),
                role_labels=ROLE_LABELS,
                colleges=COLLEGES,
                external_ref_origin=EXTERNAL_REF_ORIGIN,
                research_lab_enabled=True,
            )
        return jsonify(data)

    @app.get('/api/courses/search')
    def search_courses_api():
        q = request.args.get('q', '').strip()
        curr = request.args.get('curriculum', '').strip()
        col = request.args.get('college', '').strip().upper()
        lim = min(max(int(request.args.get('limit') or 25), 1), 120)
        res = fuzzy_search_courses(q, courses=get_courses(), curriculum=curr, college=col, limit=lim)
        return jsonify(items=res, total=len(res))

    @app.post('/api/login')
    def login():
        p = body_obj()
        uid = normalize_uid(field(p, 'uid', 48))
        require(valid_uid(uid), '账号格式无效', 400)

        if demo:
            row = one('SELECT * FROM users WHERE uid=? AND disabled=0', uid)
            require(row is not None, '请选择可用的演示身份', 401)
            with tx() as con:
                con.execute('UPDATE users SET last_login=? WHERE uid=?', (stamp(), uid))
            session.clear()
            session.permanent = True
            session.update(uid=uid, csrf=token())
            return jsonify(ok=True)

        pw = field(p, 'password', 128)
        client_ip = getattr(g, 'client_ip', request.remote_addr or '')
        rate_key = f'{client_ip}:{uid}'
        prune_memory_maps()
        with meta_lock:
            now_m = time.monotonic()
            q = attempts[rate_key]
            while q and q[0] < now_m - 90:
                q.popleft()
            require(len(q) < 8, '登录尝试过多，请 90 秒后重试', 429)
            q.append(now_m)
            iq = ip_attempts[client_ip]
            while iq and iq[0] < now_m - 90:
                iq.popleft()
            ip_limit = 16 if getattr(g, 'is_external', False) else 32
            require(len(iq) < ip_limit, '当前来源登录尝试过于频繁，请稍后重试', 429)
            iq.append(now_m)

        local_row = one('SELECT * FROM users WHERE uid=?', uid)
        if local_row and local_row['disabled']:
            abort(403, description='该账号已被管理员停用，请联系学院管理员')

        authed = False
        auth_source = 'local'
        qnap_is_admin = False
        qnap_name = uid

        # 1) 本地账号密码优先核验（若已设置本地密码哈希，则严格以本地密码为准，不回退放行旧外部密码）
        has_local_pw = bool(local_row and local_row['pw_hash'])
        if has_local_pw:
            if check_password_hash(local_row['pw_hash'], pw):
                authed = True
                auth_source = local_row['source']

        # 2) 未设置本地密码且已配置本地 NAS 实时认证时，调用本机 QNAP authLogin.cgi
        if not authed and not has_local_pw and qnap_auth_url:
            res = qnap_verifier(qnap_auth_url, uid, pw, verify_tls=qnap_verify_tls)
            if res.get('ok'):
                authed = True
                auth_source = 'qnap'
                qnap_is_admin = bool(res.get('is_admin'))
                qnap_name = res.get('display_name') or uid
            elif not res.get('reachable') and not (local_row and local_row['pw_hash']):
                abort(503, description='本地 NAS 本机账号认证暂不可达，请稍后重试或联系管理员')
        elif not authed:
            check_password_hash(fake_pw, pw)

        require(authed, '账号或密码错误，请核对原有本地 NAS 账号密码', 401)
        with meta_lock:
            attempts[rate_key].clear()

        now_s = stamp()
        with tx() as con:
            if local_row is None:
                init_role = 'admin' if (qnap_is_admin or uid in admin_users) else 'teacher'
                con.execute(
                    'INSERT INTO users(uid,display_name,role,source,pw_hash,disabled,created,last_login) VALUES(?,?,?,?,?,?,?,?)',
                    (uid, qnap_name, init_role, auth_source, '', 0, now_s, now_s),
                )
            else:
                new_role = 'admin' if (uid in admin_users and local_row['role'] != 'admin') else local_row['role']
                con.execute('UPDATE users SET role=?,last_login=? WHERE uid=?', (new_role, now_s, uid))

        session.clear()
        session.permanent = True
        session.update(uid=uid, csrf=token())
        return jsonify(ok=True)

    @app.post('/api/logout')
    def logout():
        session.clear()
        return jsonify(ok=True)

    @app.post('/api/suggest')
    def advice():
        p = body_obj()
        course = field(p, 'course', 12, optional=True, default='C00').upper()
        return jsonify(
            suggest(
                course,
                field(p, 'title', 100, True),
                field(p, 'note', 600, True),
                field(p, 'filename', 255, True),
                courses=get_courses(),
            )
        )

    def owned_upload(key):
        u = one('SELECT * FROM uploads WHERE id=? AND owner=?', key, g.uid)
        require(u is not None, '上传会话不存在或已过期', 404)
        return u

    @app.get('/api/uploads')
    def list_my_uploads():
        cutoff = int(time.time()) - STALE_UPLOAD_SECONDS
        rows = all_rows(
            "SELECT id,filename,ext,role_kind,size,offset,mtime FROM uploads WHERE owner=? AND used_work IS NULL AND role_kind='main' AND mtime>=? ORDER BY mtime DESC",
            g.uid,
            cutoff,
        )
        courses_map = get_courses()
        tz8 = datetime.timezone(datetime.timedelta(hours=8))
        out = []
        for r in rows:
            fp = incoming / r['id']
            if not fp.is_file():
                continue
            actual_off = min(int(r['offset'] or 0), fp.stat().st_size)
            size = int(r['size'] or 0)
            stem = r['filename'].rsplit('.', 1)[0] if '.' in r['filename'] else r['filename']
            hint = suggest('C00', stem, '', r['filename'], courses=courses_map)
            out.append({
                'id': r['id'],
                'filename': r['filename'],
                'ext': r['ext'],
                'type': MAIN_FORMATS.get(r['ext'], '媒体'),
                'size': size,
                'offset': actual_off,
                'complete': bool(size > 0 and actual_off == size),
                'updated_at': datetime.datetime.fromtimestamp(int(r['mtime']), tz=tz8).strftime('%Y-%m-%d %H:%M'),
                'suggested_title': stem[:80],
                'suggested_kind': hint['suggested_kind'],
                'suggested_tags': list(hint['evidence'].keys())[:8],
            })
        return jsonify(items=out)

    @app.post('/api/uploads')
    def start_upload():
        p = body_obj()
        filename = field(p, 'filename', 255)
        require('/' not in filename and '\\' not in filename and '.' in filename and filename.rsplit('.', 1)[0].strip(), '文件名无效', 400)
        ext = filename.rsplit('.', 1)[-1].lower()
        role_kind = field(p, 'role_kind', 16, optional=True, default='main')
        require(role_kind in ('main', 'attachment', 'poster'), '上传用途无效', 400)
        if role_kind == 'main':
            require(ext in MAIN_FORMATS, '主媒体格式暂不支持', 415)
            max_sz = limit_bytes
        elif role_kind == 'poster':
            require(ext in ('jpg', 'jpeg', 'png', 'webp'), '封面仅支持 JPG/PNG/WebP', 415)
            max_sz = 20 * MB
        else:
            require(ext in ATTACHMENT_FORMATS, '附件格式暂不支持', 415)
            max_sz = ATTACH_LIMIT

        size = p.get('bytes')
        require(type(size) is int and 0 < size <= max_sz, '文件为空或超过单件上限', 413)
        fp = field(p, 'fingerprint', 160, optional=True, default='')

        # 跨刷新断点续传：若同一用户 24 小时内存在相同 fingerprint 未完成会话，直接续传
        if fp:
            cutoff = int(time.time()) - STALE_UPLOAD_SECONDS
            prev = one(
                'SELECT * FROM uploads WHERE owner=? AND fingerprint=? AND size=? AND used_work IS NULL AND mtime>=? ORDER BY mtime DESC LIMIT 1',
                g.uid,
                fp,
                size,
                cutoff,
            )
            if prev and (incoming / prev['id']).is_file():
                actual_size = (incoming / prev['id']).stat().st_size
                safe_off = min(prev['offset'], actual_size)
                return jsonify(id=prev['id'], offset=safe_off, resumed=True)

        check_quota(size)
        check_space(size)
        key = token()
        tags = suggest('C00', '', '', filename)['evidence'] if role_kind == 'main' else {}
        markers = [k for k, v in tags.items() if '文件名' in v]
        with tx() as con:
            con.execute(
                'INSERT INTO uploads VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                (key, g.uid, filename, ext, role_kind, size, 0, fp, int(time.time()), encode({'markers': markers}), None, None),
            )
            with (incoming / key).open('xb'):
                pass
        return jsonify(id=key, offset=0, resumed=False)

    @app.get('/api/uploads/<key>')
    def upload_status(key):
        u = owned_upload(key)
        return jsonify(id=u['id'], offset=u['offset'], size=u['size'], used_work=u['used_work'])

    @app.delete('/api/uploads/<key>')
    def discard_upload(key):
        with upload_locks[key]:
            u = owned_upload(key)
            require(not u['used_work'] and key not in busy_keys, '该文件已提交或正在处理中', 409)
            (incoming / key).unlink(missing_ok=True)
            with tx() as con:
                con.execute('DELETE FROM uploads WHERE id=?', (key,))
        return jsonify(ok=True)

    @app.put('/api/uploads/<key>')
    def upload_chunk(key):
        require(request.mimetype == 'application/octet-stream', '分块类型无效', 415)
        off_hdr = request.headers.get('Upload-Offset', '')
        require(re.fullmatch(r'[0-9]{1,15}', off_hdr), '缺少有效偏移量', 400)
        req_off = int(off_hdr)
        data = request.get_data(cache=False)
        require(0 < len(data) <= BLOCK, '分块为空或超过 4 MiB 上限', 413)

        # 细粒度单会话锁，绝不阻塞其他教师并发传片
        with upload_locks[key]:
            u = owned_upload(key)
            require(not u['used_work'] and key not in busy_keys and u['offset'] == req_off, '上传进度已变化，请重试对齐', 409)
            end = u['offset'] + len(data)
            require(end <= u['size'], '写入超出声明文件大小', 409)
            check_space(len(data))
            fpath = incoming / key
            with fpath.open('r+b') as f:
                require(f.seek(0, 2) >= u['offset'], '分块文件异常，请取消后重新上传', 409)
                f.seek(u['offset'])
                f.write(data)
                f.truncate()
                if end == u['size']:
                    f.flush()
                    os.fsync(f.fileno())
            with tx() as con:
                con.execute('UPDATE uploads SET offset=?,mtime=? WHERE id=?', (end, int(time.time()), key))
        return jsonify(offset=end)

    def build_archive_folder(pool, term_or_year, work_id, title, course_code='C00', origin_type='', director='', courses_map=None):
        pool_dir = POOLS[pool]['folder']
        t_clean = str(term_or_year or '').strip().replace('—', '-').replace('–', '-')
        t_clean = re.sub(r'\s*秋季$', '秋', t_clean)
        t_clean = re.sub(r'\s*春季$', '春', t_clean)
        t_clean = re.sub(r'\s+', '', t_clean)
        year_dir = safe_segment(t_clean, fallback='未分学期', max_len=20)
        cc = (course_code or 'C00').upper()
        if cc != 'C00' and courses_map and cc in courses_map:
            cname = str(courses_map[cc].get('name') or '').split('（')[0].strip()[:10]
            src_tag = f'{cc}{cname}'
        elif origin_type:
            src_tag = safe_segment(origin_type, fallback='', max_len=10)
        else:
            src_tag = POOLS[pool]['label'][:6]
        t_part = safe_segment(str(title or '').strip('《》 '), fallback='未命名作品', max_len=32)
        d_part = safe_segment(str(director or '').split('、')[0].strip(), fallback='', max_len=12)
        core = f'{src_tag}-《{t_part}》' + (f'_{d_part}' if d_part else '')
        work_dir = f'【{work_id}】{core}'[:72]
        return Path('archive') / pool_dir / year_dir / work_dir

    @app.post('/api/works')
    def create_work():
        p = body_obj()
        upload_id = field(p, 'upload', 48)
        poster_upload = field(p, 'poster_upload', 48, optional=True, default='')
        attach_uploads = str_list(p, 'attachment_uploads', max_items=MAX_ATTACHMENTS, max_len=48)
        courses_map = get_courses()

        with reserve(upload_id):
            u = owned_upload(upload_id)
            if u['used_work']:
                return jsonify(id=u['used_work'], repeat=True)
            require(u['role_kind'] == 'main' and u['offset'] == u['size'], '主文件尚未传完', 409)
            src_main = incoming / upload_id
            require(src_main.is_file() and src_main.stat().st_size == u['size'], '主文件长度异常', 409)

            sha = digest_file(src_main)
            dup = one('SELECT id,data FROM works WHERE sha256=?', sha)
            if dup and not p.get('allow_duplicate'):
                dup_title = json.loads(dup['data']).get('title', dup['id'])
                abort(409, description=f'库内已存在相同校验值的文件（{dup["id"]}《{dup_title}》），避免重复上传。')

            u_info = json.loads(u['info'] or '{}')
            work_id = 'YK-' + datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).strftime('%Y%m%d') + '-' + token(3).upper()
            meta = parse_work_metadata(p, courses_map, filename_markers=u_info.get('markers'), media=None)

            folder_rel = build_archive_folder(
                meta['pool'], meta['term_or_year'], work_id, meta['data']['title'],
                course_code=meta['course'], origin_type=meta['data'].get('origin_type', ''),
                director=meta['data'].get('director', ''), courses_map=courses_map,
            )
            folder_abs = safe_resolve_under(store, folder_rel)
            folder_abs.mkdir(parents=True, exist_ok=True)
            poster_abs = folder_abs / 'poster.jpg'

            try:
                # 探测主媒体并自动抽取关键帧封面
                media_info = probe_media(src_main, u['ext'], poster_dest=None if poster_upload else poster_abs)
                media_info['bytes'] = u['size']
                media_info['proxy_state'] = 'pending' if media_info.get('needs_proxy') else 'none'
                meta['data']['media'] = media_info
                if media_info.get('type'):
                    meta['data']['source'].setdefault(media_info['type'], []).append('格式核验')

                # 若教师上传了自定义海报，替换默认抽帧封面
                if poster_upload:
                    pu = owned_upload(poster_upload)
                    require(pu['role_kind'] == 'poster' and pu['offset'] == pu['size'] and not pu['used_work'], '封面文件未完成', 409)
                    probe_media(incoming / poster_upload, pu['ext'], poster_dest=poster_abs)
                    (incoming / poster_upload).unlink(missing_ok=True)
            except Exception:
                shutil.rmtree(folder_abs, ignore_errors=True)
                raise

            poster_rel = (folder_rel / 'poster.jpg').as_posix() if poster_abs.is_file() else ''
            main_name = f"{safe_segment(meta['data']['title'], fallback=work_id, max_len=48)}.{u['ext']}"
            main_rel = (folder_rel / main_name).as_posix()
            move_or_link(src_main, folder_abs / main_name)

            # 归档配套附件
            att_records = []
            now_s = stamp()
            for idx, aid in enumerate(attach_uploads, start=1):
                au = owned_upload(aid)
                require(au['role_kind'] == 'attachment' and au['offset'] == au['size'] and not au['used_work'], '附件未传完', 409)
                asrc = incoming / aid
                asha = digest_file(asrc)
                att_dir = folder_abs / 'attachments'
                att_dir.mkdir(parents=True, exist_ok=True)
                stem = safe_segment(au['filename'].rsplit('.', 1)[0], fallback=f'附件{idx}', max_len=40)
                aname = f'{idx:02d}_{stem}.{au["ext"]}'
                arel = (folder_rel / 'attachments' / aname).as_posix()
                move_or_link(asrc, att_dir / aname)
                att_records.append({
                    'id': token(6),
                    'upload_id': aid,
                    'work_id': work_id,
                    'kind': ATTACHMENT_FORMATS.get(au['ext'], '附件'),
                    'filename': au['filename'],
                    'ext': au['ext'],
                    'rel_path': arel,
                    'bytes': au['size'],
                    'sha256': asha,
                    'created': now_s,
                })

            # 敏感隐私（PII）防火墙检查：扫描作品简介与文本类附件，命中高危隐私自动切为内部归档受控
            pii_texts = [meta['data'].get('note', ''), meta['data'].get('reuse_note', '')]
            subtitle_cues_new = []
            for ar in att_records:
                afp = safe_resolve_under(store, ar['rel_path'])
                pii_texts.append(_extract_attachment_text_for_pii(afp, ar['ext']))
                if ar['ext'] in ('srt', 'vtt', 'ass', 'ssa') and not subtitle_cues_new:
                    try:
                        subtitle_cues_new = parse_subtitle_cues(afp.read_bytes())
                    except Exception:
                        subtitle_cues_new = []
            pii_check = scan_text_for_pii('\n'.join(pii_texts), main_name, meta['data'].get('title', ''))
            pii_auto_locked = False
            if pii_check['has_pii']:
                meta['access_level'] = '仅内部归档留存（目录隐藏）'
                pii_auto_locked = True

            with tx() as con:
                con.execute('UPDATE uploads SET hash=?,used_work=? WHERE id=?', (sha, work_id, upload_id))
                if poster_upload:
                    con.execute('UPDATE uploads SET used_work=? WHERE id=?', (work_id, poster_upload))
                con.execute(
                    'INSERT INTO works(id,owner,owner_name,pool,kind,ai_level,course,term_or_year,access_level,visibility_state,folder_rel,main_rel,poster_rel,data,sha256,bytes,created,updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (
                        work_id,
                        g.uid,
                        g.user['display_name'],
                        meta['pool'],
                        meta['kind'],
                        meta['ai_level'],
                        meta['course'],
                        meta['term_or_year'],
                        meta['access_level'],
                        'published',
                        folder_rel.as_posix(),
                        main_rel,
                        poster_rel,
                        encode(meta['data']),
                        sha,
                        u['size'],
                        now_s,
                        now_s,
                    ),
                )
                for ar in att_records:
                    con.execute('UPDATE uploads SET hash=?,used_work=? WHERE id=?', (ar['sha256'], work_id, ar['upload_id']))
                    con.execute(
                        'INSERT INTO attachments VALUES(?,?,?,?,?,?,?,?,?)',
                        (ar['id'], ar['work_id'], ar['kind'], ar['filename'], ar['ext'], ar['rel_path'], ar['bytes'], ar['sha256'], ar['created']),
                    )
                for idx_c, (s_ms, e_ms, txt_c) in enumerate(subtitle_cues_new):
                    con.execute(
                        'INSERT OR REPLACE INTO transcript_segments(work_id, seg_idx, start_ms, end_ms, text) VALUES(?,?,?,?,?)',
                        (work_id, idx_c, s_ms, e_ms, txt_c),
                    )
                log_event(con, work_id, '教师上传入库', f'{POOLS[meta["pool"]]["label"]} · {meta["kind"]} · {meta["ai_level"]}')
                if pii_auto_locked:
                    log_event(con, work_id, '隐私防火墙自动受控保护', pii_check['summary'])
                if meta.get('college_code') and meta['college_code'] != 'SIMA':
                    con.execute('UPDATE works SET college_code=? WHERE id=?', (meta['college_code'], work_id))
                work_row = one('SELECT * FROM works WHERE id=?', work_id)
                write_sidecar(work_row, meta['data'], att_records)

        if media_info.get('needs_proxy'):
            enqueue_proxy(work_id, media_info.get('proxy_kind') or 'video')
        if media_info.get('type') == '视频':
            enqueue_governance(work_id)
        maybe_backup_sqlite()
        return jsonify(id=work_id, repeat=False, pii_locked=pii_auto_locked, pii_summary=pii_check.get('summary', ''))

    @app.get('/api/works')
    def list_works():
        scope = request.args.get('scope', 'catalog')
        channel = request.args.get('channel', 'all')
        q = request.args.get('q', '').strip()
        require(len(q) <= 100, '检索词过长', 400)
        courses_map = get_courses()

        if scope == 'mine':
            rows = all_rows('SELECT * FROM works WHERE owner=? ORDER BY updated DESC', g.uid)
        elif scope == 'manage':
            require(g.user['role'] in ('admin', 'inspector'), '仅巡检人或管理员可访问后台巡检台', 403)
            rows = all_rows('SELECT * FROM works ORDER BY updated DESC')
        else:
            rows = all_rows(
                "SELECT * FROM works WHERE visibility_state='published' AND access_level<>'仅内部归档留存（目录隐藏）' ORDER BY updated DESC"
            )

        atts_by_work = defaultdict(list)
        for a in all_rows('SELECT id,work_id,kind,filename,ext,bytes,created FROM attachments ORDER BY created,id'):
            ad = dict(a)
            wid_k = ad.pop('work_id')
            atts_by_work[wid_k].append(ad)

        # 语音字幕台词检索：支持搜台词关键词直接返回命中秒数胶囊
        ts_counts = {r['work_id']: r['n'] for r in all_rows('SELECT work_id, count(*) AS n FROM transcript_segments GROUP BY work_id')}
        ts_hits_by_work = defaultdict(list)
        if q:
            q_terms = [w.strip() for w in q.split() if w.strip()]
            if q_terms:
                w_clauses = ' AND '.join('text LIKE ?' for _ in q_terms)
                w_params = [f'%{t}%' for t in q_terms]
                for sr in all_rows(
                    f'SELECT work_id, start_ms, end_ms, text FROM transcript_segments WHERE {w_clauses} ORDER BY start_ms ASC LIMIT 300',
                    *w_params,
                ):
                    if len(ts_hits_by_work[sr['work_id']]) < 4:
                        ts_hits_by_work[sr['work_id']].append({
                            'start_ms': sr['start_ms'],
                            'end_ms': sr['end_ms'],
                            'text': sr['text'],
                        })

        items = []
        tag_counts = defaultdict(int)
        tp_counts = defaultdict(int)
        course_set = set()
        stats = {'total': 0, 'original': 0, 'classic': 0, 'ai_works': 0, 'student': 0, 'teacher': 0, 'teaching_case': 0, 'teaching_case_original': 0, 'teaching_case_ref': 0}

        for r in rows:
            if getattr(g, 'is_external', False) and _row_is_ext_ref(r) and external_classic_policy == 'hide':
                continue
            item = hydrate_work(r, courses_map, include_log=(scope == 'manage'), preloaded_atts=atts_by_work.get(r['id'], []))
            item['subtitle_count'] = ts_counts.get(r['id'], 0)
            item['transcript_hits'] = ts_hits_by_work.get(r['id'], [])
            course_set.add(item['course'])
            stats['total'] += 1
            if item['is_original']:
                stats['original'] += 1
            else:
                stats['classic'] += 1
            if item['pool'] == 'student':
                stats['student'] += 1
            elif item['pool'] == 'teacher':
                stats['teacher'] += 1
            elif item['pool'] == 'teaching_case':
                stats['teaching_case'] += 1
                if item['is_original']:
                    stats['teaching_case_original'] += 1
                else:
                    stats['teaching_case_ref'] += 1
            if item['ai_level'] in AI_ACTIVE_LEVELS:
                stats['ai_works'] += 1

            if not channel_match(item, channel):
                continue
            if q and not (matches(item, q) or bool(item['transcript_hits'])):
                continue
            if request.args.get('college') and request.args.get('college').upper() != item.get('college_code', 'SIMA'):
                continue
            if request.args.get('pool') and request.args.get('pool') != item['pool']:
                continue
            if request.args.get('kind') and request.args.get('kind') != item['kind']:
                continue
            if request.args.get('ai_level') and request.args.get('ai_level') != item['ai_level']:
                continue
            req_course = request.args.get('course')
            if req_course and req_course != item['course'] and req_course not in (item.get('reuse_courses') or []):
                continue
            curr = request.args.get('curriculum', '').strip()
            if curr:
                if curr == 'major:双专业共享':
                    if item.get('course_majors_label') != '双专业共享':
                        continue
                elif curr.startswith('major:'):
                    target_major = curr.split(':', 1)[1]
                    if target_major not in (item.get('course_majors') or []):
                        continue
                elif curr.startswith('module:'):
                    target_mod = curr.split(':', 1)[1]
                    if item.get('course_module') != target_mod:
                        continue
            if request.args.get('orientation') and request.args.get('orientation') != (item.get('media') or {}).get('orientation'):
                continue
            if request.args.get('tag') and request.args.get('tag') not in (item.get('tags') or []):
                continue
            if request.args.get('tp') and request.args.get('tp') not in (item.get('teaching_points') or []):
                continue
            if request.args.get('visibility_state') and request.args.get('visibility_state') != item['visibility_state']:
                continue

            for t in item.get('tags') or []:
                tag_counts[t] += 1
            for tp in item.get('teaching_points') or []:
                tp_counts[tp] += 1
            items.append(item)

        return jsonify(
            items=items,
            stats=stats,
            courses=sorted(course_set),
            facets=sorted(tag_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:24],
            teaching_facets=sorted(tp_counts.items(), key=lambda kv: (-kv[1], kv[0])),
        )

    @app.get('/api/works/<work_id>')
    def get_work(work_id):
        row = one('SELECT * FROM works WHERE id=?', work_id)
        require(row is not None and can_view_work(row, g.user), '记录不存在或无权查看', 404)
        out = hydrate_work(row, get_courses(), include_log=True)
        out['transcript'] = [
            {
                'seg_idx': r['seg_idx'],
                'start_ms': r['start_ms'],
                'end_ms': r['end_ms'],
                'text': r['text'],
                'source': r['source'] or 'asr',
                'human_verified': bool(r['human_verified']),
            }
            for r in all_rows(
                'SELECT seg_idx, start_ms, end_ms, text, source, human_verified FROM transcript_segments WHERE work_id=? ORDER BY seg_idx ASC LIMIT 800',
                work_id,
            )
        ]
        return jsonify(out)

    @app.patch('/api/works/<work_id>/transcript')
    def save_work_transcript(work_id):
        """行内人工精校字幕台词：保存后锁定 human_verified=1（后台重扫绝不覆盖）并实时重写磁盘 .vtt 字幕轨。"""
        p = body_obj()
        edits = p.get('edits')
        require(isinstance(edits, list) and len(edits) > 0 and len(edits) <= 100, 'edits 必须为 1–100 条数组', 400)

        def _fmt_vtt_ts_local(ms):
            ms = max(0, int(ms))
            hh = ms // 3600000
            rem = ms % 3600000
            mm = rem // 60000
            rem %= 60000
            ss = rem // 1000
            msec = rem % 1000
            return f'{hh:02d}:{mm:02d}:{ss:02d}.{msec:03d}'

        with reserve_wait('work/' + work_id, timeout=15.0):
            row = one('SELECT * FROM works WHERE id=?', work_id)
            require(row is not None, '记录不存在', 404)
            is_staff = g.user['role'] in ('admin', 'campus_admin', 'inspector')
            require(is_staff or row['owner'] == g.uid, '无权编辑该作品字幕台词', 403)
            now_s = stamp()
            with tx() as con:
                for ed in edits:
                    require(isinstance(ed, dict) and 'seg_idx' in ed, '每条编辑需包含 seg_idx', 400)
                    seg_idx = int(ed['seg_idx'])
                    if ed.get('delete'):
                        con.execute('DELETE FROM transcript_segments WHERE work_id=? AND seg_idx=?', (work_id, seg_idx))
                        continue
                    new_txt = re.sub(r'\s+', ' ', str(ed.get('text') or '').strip())[:240]
                    require(bool(new_txt), '台词内容不能为空（如需移除请使用删除）', 400)
                    pii = scan_text_for_pii(new_txt)
                    require(not pii.get('has_pii'), f"台词中检测到敏感隐私（{pii.get('summary', '身份证/手机号')}），请脱敏后再保存", 400)
                    cur = con.execute(
                        'SELECT 1 FROM transcript_segments WHERE work_id=? AND seg_idx=?', (work_id, seg_idx)
                    ).fetchone()
                    require(cur is not None, f'台词行 {seg_idx} 不存在', 404)
                    con.execute(
                        "UPDATE transcript_segments SET text=?, source='human', human_verified=1 WHERE work_id=? AND seg_idx=?",
                        (new_txt, work_id, seg_idx),
                    )
                segs = con.execute(
                    'SELECT seg_idx, start_ms, end_ms, text, source, human_verified FROM transcript_segments WHERE work_id=? ORDER BY seg_idx ASC',
                    (work_id,),
                ).fetchall()
                vtt_lines = ['WEBVTT', '']
                for s in segs:
                    vtt_lines.append(f"{_fmt_vtt_ts_local(s['start_ms'])} --> {_fmt_vtt_ts_local(max(s['end_ms'], s['start_ms'] + 300))}")
                    vtt_lines.append(s['text'])
                    vtt_lines.append('')
                vtt_bytes = ('\n'.join(vtt_lines) + '\n').encode('utf-8')
                vtt_sha = hashlib.sha256(vtt_bytes).hexdigest()

                folder_abs = (VAULT / row['folder_rel']).resolve()
                att_dir = folder_abs / 'attachments'
                att_dir.mkdir(parents=True, exist_ok=True)
                existing_att = con.execute(
                    "SELECT id, rel_path FROM attachments WHERE work_id=? AND ext='vtt' ORDER BY created DESC LIMIT 1",
                    (work_id,),
                ).fetchone()
                if existing_att:
                    vtt_rel = existing_att['rel_path']
                    vtt_abs = (VAULT / vtt_rel).resolve()
                    vtt_abs.parent.mkdir(parents=True, exist_ok=True)
                    vtt_abs.write_bytes(vtt_bytes)
                    con.execute(
                        'UPDATE attachments SET bytes=?, sha256=?, created=? WHERE id=?',
                        (len(vtt_bytes), vtt_sha, now_s, existing_att['id']),
                    )
                else:
                    vtt_name = '99_AI自动语音字幕_zh.vtt'
                    vtt_abs = att_dir / vtt_name
                    vtt_abs.write_bytes(vtt_bytes)
                    vtt_rel = (Path(row['folder_rel']) / 'attachments' / vtt_name).as_posix()
                    d_obj = json.loads(row['data'] or '{}')
                    con.execute(
                        'INSERT INTO attachments VALUES(?,?,?,?,?,?,?,?,?)',
                        (secrets.token_hex(6), work_id, '字幕', f"《{d_obj.get('title', work_id)}》_人工精校字幕.vtt", 'vtt', vtt_rel, len(vtt_bytes), vtt_sha, now_s),
                    )
                con.execute('UPDATE works SET updated=? WHERE id=?', (now_s, work_id))
            updated_row = one('SELECT * FROM works WHERE id=?', work_id)
            if updated_row:
                atts = [dict(a) for a in all_rows('SELECT id,kind,filename,bytes,sha256 FROM attachments WHERE work_id=?', work_id)]
                write_sidecar(updated_row, json.loads(updated_row['data'] or '{}'), atts)
            transcript_out = [
                {
                    'seg_idx': r['seg_idx'], 'start_ms': r['start_ms'], 'end_ms': r['end_ms'],
                    'text': r['text'], 'source': r['source'] or 'asr', 'human_verified': bool(r['human_verified']),
                }
                for r in all_rows(
                    'SELECT seg_idx, start_ms, end_ms, text, source, human_verified FROM transcript_segments WHERE work_id=? ORDER BY seg_idx ASC LIMIT 800',
                    work_id,
                )
            ]
            return jsonify(ok=True, updated=now_s, transcript=transcript_out)

    @app.post('/api/works/<work_id>/clips')
    def save_work_clips(work_id):
        """保存作品详情页的课堂拉片时间点书签（支持日常点击跳转及一键导入 F 路教研沙盒）。"""
        p = body_obj()
        raw_clips = p.get('clips')
        require(isinstance(raw_clips, list), 'clips 必须为数组', 400)
        with reserve_wait('work/' + work_id, timeout=15.0):
            row = one('SELECT * FROM works WHERE id=?', work_id)
            require(row is not None, '记录不存在', 404)
            is_staff = g.user['role'] in ('admin', 'campus_admin', 'inspector')
            require(is_staff or row['owner'] == g.uid, '无权编辑该作品拉片书签', 403)
            d = json.loads(row['data'])
            dur_sec = float((d.get('media') or {}).get('seconds') or 0)
            dur_ms = int(round(dur_sec * 1000)) if dur_sec > 0 else 0
            clean_clips = []
            for idx, item in enumerate(raw_clips[:24], 1):
                require(isinstance(item, dict), '单条书签格式无效', 400)
                try:
                    s_ms = int(item.get('start_ms'))
                    e_ms = int(item.get('end_ms'))
                except (TypeError, ValueError):
                    abort(400, description='书签起止毫秒必须为整数')
                require(0 <= s_ms < e_ms, '书签起始时间必须小于结束时间', 400)
                if dur_ms > 0:
                    require(e_ms <= dur_ms + 500, '书签结束时间超出媒体总时长', 400)
                lbl = str(item.get('label') or '').strip()[:80]
                require(bool(lbl), '书签说明不可为空', 400)
                clean_clips.append({
                    'clip_id': str(item.get('clip_id') or f'CL{idx:02d}')[:24],
                    'start_ms': s_ms,
                    'end_ms': e_ms,
                    'label': lbl,
                    'teaching_point': str(item.get('teaching_point') or '')[:40],
                    'track': item.get('track') if item.get('track') in ('picture', 'sound', 'subtitle') else 'picture',
                })
            clean_clips.sort(key=lambda c_x: (c_x['start_ms'], c_x['end_ms']))
            d['clips'] = clean_clips
            with tx() as con:
                con.execute('UPDATE works SET data=?,updated=? WHERE id=?', (encode(d), stamp(), work_id))
                log_event(con, work_id, '更新拉片时间点书签', f'共 {len(clean_clips)} 条')
                fresh = one('SELECT * FROM works WHERE id=?', work_id)
                atts = [dict(a) for a in all_rows('SELECT * FROM attachments WHERE work_id=?', work_id)]
                write_sidecar(fresh, d, atts)
        return jsonify(ok=True, clips=clean_clips)

    @app.post('/api/works/<work_id>/transcode')
    def trigger_work_transcode(work_id):
        p = request.get_json(silent=True) or {}
        if not isinstance(p, dict):
            p = {}
        force = bool(p.get('force'))
        row = one('SELECT * FROM works WHERE id=?', work_id)
        require(row is not None and can_view_work(row, g.user), '记录不存在或无权查看', 404)
        d = json.loads(row['data'])
        m = d.get('media') or {}
        require(m.get('type') in ('视频', '声音'), '仅视频或声音作品支持生成兼容播放流', 400)
        pkind = 'audio' if m.get('type') == '声音' else 'video'
        pname = 'play_proxy.m4a' if pkind == 'audio' else 'play_proxy.mp4'
        folder_abs = safe_resolve_under(store, row['folder_rel'])
        if (folder_abs / pname).is_file() and not force:
            return jsonify(ok=True, proxy_state='ready')
        if force:
            require(g.user['role'] in ('admin', 'inspector') or row['owner'] == g.user['uid'], '仅上传者或管理员可强制重生成兼容流', 403)
            (folder_abs / pname).unlink(missing_ok=True)
        m['needs_proxy'] = True
        m['proxy_kind'] = pkind
        m['proxy_state'] = 'pending'
        d['media'] = m
        with tx() as con:
            con.execute('UPDATE works SET data=?,updated=? WHERE id=?', (encode(d), stamp(), work_id))
        enqueue_proxy(work_id, pkind)
        return jsonify(ok=True, proxy_state='pending')

    @app.patch('/api/works/<work_id>')
    def update_work(work_id):
        p = body_obj()
        with reserve_wait('work/' + work_id, timeout=15.0):
            row = one('SELECT * FROM works WHERE id=?', work_id)
            require(row is not None, '记录不存在', 404)
            is_staff = g.user['role'] in ('admin', 'inspector')
            require(is_staff or row['owner'] == g.uid, '无权修改该条记录', 403)

            courses_map = get_courses()
            old_data = json.loads(row['data'])
            crew_touched = any(k in p for k in ('team_members', 'team_name', 'director', 'screenwriter'))
            merged_payload = {
                'pool': p.get('pool', row['pool']),
                'title': p.get('title', old_data.get('title', '')),
                'note': p.get('note', old_data.get('note', '')),
                'kind': p.get('kind', row['kind']),
                'ai_level': p.get('ai_level', row['ai_level']),
                'course': p.get('course', row['course']),
                'term_or_year': p.get('term_or_year', row['term_or_year']),
                'access_level': p.get('access_level', row['access_level']),
                'origin_type': p.get('origin_type', old_data.get('origin_type', '')),
                'director': p.get('director', '' if 'team_members' in p else old_data.get('director', '')),
                'screenwriter': p.get('screenwriter', '' if 'team_members' in p else old_data.get('screenwriter', '')),
                'team_name': p.get('team_name', old_data.get('team_name', '')),
                'team_members': p.get('team_members', old_data.get('team_members', [])),
                'creators': p.get('creators', '' if crew_touched else old_data.get('creators', '')),
                'instructor': p.get('instructor', old_data.get('instructor', '')),
                'reuse_courses': p.get('reuse_courses', old_data.get('reuse_courses', [])),
                'series_code': p.get('series_code', old_data.get('series_code', '')),
                'clips': p.get('clips', old_data.get('clips', [])),
                'rights': p.get('rights', old_data.get('rights', {})),
                'batch_id': old_data.get('batch_id', ''),
                'governance_state': 'manual',
                'ai_stages': p.get('ai_stages', old_data.get('ai_stages', [])),
                'ai_tools': p.get('ai_tools', old_data.get('ai_tools', '')),
                'tags': p.get('tags', old_data.get('tags', [])),
                'teaching_points': p.get('teaching_points', old_data.get('teaching_points', [])),
                'reuse_note': p.get('reuse_note', old_data.get('reuse_note', '')),
            }
            meta = parse_work_metadata(merged_payload, courses_map, media=old_data.get('media'), fallback_pool=row['pool'])
            vis = row['visibility_state']
            action_name = '更新元数据'
            reason = field(p, 'reason', 160, optional=True, default='')
            if 'visibility_state' in p:
                require(is_staff, '仅巡检人或管理员可下架或恢复上架', 403)
                new_vis = field(p, 'visibility_state', 20)
                require(new_vis in ('published', 'hidden'), '可见状态无效', 400)
                vis = new_vis
                action_name = '巡检下架隐藏（保留原件）' if vis == 'hidden' else '巡检恢复上架'

            with tx() as con:
                con.execute(
                    """UPDATE works SET pool=?,kind=?,ai_level=?,course=?,term_or_year=?,access_level=?,
                       visibility_state=?,data=?,updated=? WHERE id=?""",
                    (
                        meta['pool'],
                        meta['kind'],
                        meta['ai_level'],
                        meta['course'],
                        meta['term_or_year'],
                        meta['access_level'],
                        vis,
                        encode(meta['data']),
                        stamp(),
                        work_id,
                    ),
                )
                log_event(con, work_id, action_name, reason)
                fresh = one('SELECT * FROM works WHERE id=?', work_id)
                atts = [dict(a) for a in all_rows('SELECT * FROM attachments WHERE work_id=?', work_id)]
                write_sidecar(fresh, meta['data'], atts)
        return jsonify(ok=True, visibility_state=vis)

    @app.delete('/api/works/<work_id>')
    def delete_work(work_id):
        p = request.get_json(silent=True) or {}
        if not isinstance(p, dict):
            p = {}
        permanent = bool(p.get('permanent')) or request.args.get('permanent') == '1'
        with reserve_wait('work/' + work_id, timeout=15.0):
            row = one('SELECT * FROM works WHERE id=?', work_id)
            require(row is not None, '记录不存在或已被删除', 404)
            require(can_delete_work(row, g.user), '仅作品上传者本人或系统管理员可删除该作品', 403)
            if permanent:
                require(g.user['role'] == 'admin', '仅系统管理员可执行彻底物理删除', 403)

            folder_abs = safe_resolve_under(store, row['folder_rel'])
            require(
                archive.resolve() in folder_abs.resolve().parents and not folder_abs.is_symlink(),
                '归档路径异常，拒绝删除',
                400,
            )
            atts = [dict(a) for a in all_rows('SELECT * FROM attachments WHERE work_id=?', work_id)]
            d = json.loads(row['data'])
            title = d.get('title', work_id)
            total_bytes = int(row['bytes'] or 0) + sum(int(a.get('bytes') or 0) for a in atts)
            now_s = stamp()

            if permanent:
                with tx() as con:
                    con.execute('DELETE FROM works WHERE id=?', (work_id,))
                    con.execute('DELETE FROM uploads WHERE used_work=?', (work_id,))
                    log_event(con, work_id, '管理员彻底删除作品', title)
                if folder_abs.exists():
                    shutil.rmtree(folder_abs, ignore_errors=True)
                    prune_empty_parents(folder_abs, archive)
                return jsonify(ok=True, permanent=True)

            trash_name = f"{folder_abs.name}_{int(time.time())}_{token(2)}"
            trash_rel = (Path('trash') / trash_name).as_posix()
            trash_abs = safe_resolve_under(store, trash_rel)
            snapshot = encode({'work': dict(row), 'attachments': atts})
            if folder_abs.exists():
                move_or_link(folder_abs, trash_abs)
                prune_empty_parents(folder_abs, archive)
            else:
                trash_abs.mkdir(parents=True, exist_ok=True)
            with tx() as con:
                con.execute(
                    'INSERT OR REPLACE INTO trashed_works VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                    (
                        work_id,
                        title,
                        row['owner'],
                        row['owner_name'],
                        row['pool'],
                        row['course'],
                        total_bytes,
                        trash_rel,
                        snapshot,
                        g.user['display_name'] or g.uid,
                        now_s,
                    ),
                )
                con.execute('DELETE FROM works WHERE id=?', (work_id,))
                con.execute('DELETE FROM uploads WHERE used_work=?', (work_id,))
                log_event(con, work_id, '删除作品（移入回收站）', title)
        return jsonify(ok=True, permanent=False, trash_rel=trash_rel)

    @app.post('/api/works/<work_id>/attachments')
    def add_attachment(work_id):
        p = body_obj()
        upload_id = field(p, 'upload', 48)
        with reserve_wait('work/' + work_id, timeout=15.0):
            row = one('SELECT * FROM works WHERE id=?', work_id)
            require(row is not None, '记录不存在', 404)
            require(g.user['role'] in ('admin', 'inspector') or row['owner'] == g.uid, '无权补充附件', 403)
            cur_cnt = one('SELECT count(*) n FROM attachments WHERE work_id=?', work_id)['n']
            require(cur_cnt < MAX_ATTACHMENTS, f'单部作品最多挂载 {MAX_ATTACHMENTS} 个附件', 400)

            au = owned_upload(upload_id)
            require(au['role_kind'] == 'attachment' and au['offset'] == au['size'] and not au['used_work'], '附件未传完', 409)
            asrc = incoming / upload_id
            asha = digest_file(asrc)
            folder_abs = safe_resolve_under(store, row['folder_rel'])
            att_dir = folder_abs / 'attachments'
            att_dir.mkdir(parents=True, exist_ok=True)
            stem = safe_segment(au['filename'].rsplit('.', 1)[0], fallback='附件', max_len=40)
            aid = token(6)
            aname = f'{cur_cnt + 1:02d}_{stem}_{aid[:4]}.{au["ext"]}'
            arel = (Path(row['folder_rel']) / 'attachments' / aname).as_posix()
            move_or_link(asrc, att_dir / aname)
            now_s = stamp()
            att_txt = _extract_attachment_text_for_pii(att_dir / aname, au['ext'])
            pii_att = scan_text_for_pii(att_txt, au['filename'])
            new_cues = []
            if au['ext'] in ('srt', 'vtt', 'ass', 'ssa'):
                try:
                    new_cues = parse_subtitle_cues((att_dir / aname).read_bytes())
                except Exception:
                    new_cues = []
            with tx() as con:
                con.execute('UPDATE uploads SET hash=?,used_work=? WHERE id=?', (asha, work_id, upload_id))
                con.execute(
                    'INSERT INTO attachments VALUES(?,?,?,?,?,?,?,?,?)',
                    (aid, work_id, ATTACHMENT_FORMATS.get(au['ext'], '附件'), au['filename'], au['ext'], arel, au['size'], asha, now_s),
                )
                if new_cues:
                    con.execute('DELETE FROM transcript_segments WHERE work_id=?', (work_id,))
                    for idx_c, (s_ms, e_ms, txt_c) in enumerate(new_cues):
                        con.execute(
                            'INSERT INTO transcript_segments(work_id, seg_idx, start_ms, end_ms, text) VALUES(?,?,?,?,?)',
                            (work_id, idx_c, s_ms, e_ms, txt_c),
                        )
                if pii_att['has_pii']:
                    con.execute("UPDATE works SET access_level='仅内部归档留存（目录隐藏）', updated=? WHERE id=?", (now_s, work_id))
                    log_event(con, work_id, '隐私防火墙自动受控保护', pii_att['summary'])
                log_event(con, work_id, '补充附件', au['filename'])
                fresh = one('SELECT * FROM works WHERE id=?', work_id)
                atts = [dict(a) for a in all_rows('SELECT * FROM attachments WHERE work_id=?', work_id)]
                write_sidecar(fresh, json.loads(fresh['data']), atts)
        return jsonify(ok=True, id=aid, pii_locked=pii_att['has_pii'], subtitle_segments=len(new_cues))

    # ---------- 流媒体拉片播放（HTTP Range 206）、封面、字幕与受控下载 ----------
    @app.get('/api/media/<work_id>/poster')
    def media_poster(work_id):
        row = one('SELECT * FROM works WHERE id=?', work_id)
        require(row is not None and can_view_work(row, g.user), '无权查看', 404)
        if row['poster_rel']:
            p = safe_resolve_under(store, row['poster_rel'])
            if p.is_file():
                resp = send_file(p, mimetype='image/jpeg', conditional=True)
                resp.headers['Cache-Control'] = 'private, max-age=3600'
                return resp
        # 音频或无封面时返回简洁 SVG 占位
        title = std_html.escape(str(json.loads(row['data']).get('title', '媒体资源'))[:18])
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 360">'
            '<rect width="640" height="360" fill="#173b37"/>'
            '<g stroke="#7bb7a8" stroke-width="4" stroke-linecap="round" opacity="0.8">'
            '<line x1="220" y1="180" x2="220" y2="180"/><line x1="245" y1="150" x2="245" y2="210"/>'
            '<line x1="270" y1="120" x2="270" y2="240"/><line x1="295" y1="95" x2="295" y2="265"/>'
            '<line x1="320" y1="130" x2="320" y2="230"/><line x1="345" y1="105" x2="345" y2="255"/>'
            '<line x1="370" y1="145" x2="370" y2="215"/><line x1="395" y1="165" x2="395" y2="195"/></g>'
            f'<text x="320" y="315" fill="#e4efe9" font-size="18" text-anchor="middle" font-family="sans-serif">{title}</text>'
            '</svg>'
        )
        return Response(svg, mimetype='image/svg+xml', headers={'Cache-Control': 'private, max-age=3600'})

    @app.get('/api/media/<work_id>/stream')
    def media_stream(work_id):
        row = one('SELECT * FROM works WHERE id=?', work_id)
        require(row is not None and can_view_work(row, g.user), '无权播放该媒体', 403)
        file_path = safe_resolve_under(store, row['main_rel'])
        require(file_path.is_file(), '媒体原件缺失', 404)

        use_raw = request.args.get('raw') == '1'
        mime = None
        if not use_raw:
            folder_abs = safe_resolve_under(store, row['folder_rel'])
            proxy_mp4 = folder_abs / 'play_proxy.mp4'
            proxy_m4a = folder_abs / 'play_proxy.m4a'
            web_jpg = folder_abs / 'web_preview.jpg'
            if proxy_mp4.is_file():
                file_path = proxy_mp4
                mime = 'video/mp4'
            elif proxy_m4a.is_file():
                file_path = proxy_m4a
                mime = 'audio/mp4'
            elif web_jpg.is_file():
                file_path = web_jpg
                mime = 'image/jpeg'

        total = file_path.stat().st_size
        if not mime:
            ext = file_path.suffix.lstrip('.').lower()
            mime = MIME_OVERRIDES.get(ext) or mimetypes.guess_type(file_path.name)[0] or 'application/octet-stream'
        range_hdr = request.headers.get('Range', '').strip()

        def generate(start_pos, length):
            remaining = length
            with file_path.open('rb') as f:
                f.seek(start_pos)
                while remaining > 0:
                    chunk = f.read(min(262144, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
                    yield chunk

        if not range_hdr:
            return Response(
                generate(0, total),
                status=200,
                mimetype=mime,
                headers={
                    'Accept-Ranges': 'bytes',
                    'Content-Length': str(total),
                    'Cache-Control': 'private, max-age=600',
                },
            )

        m = re.fullmatch(r'bytes=(\d*)-(\d*)', range_hdr)
        if not m or (not m.group(1) and not m.group(2)):
            return Response(status=416, headers={'Content-Range': f'bytes */{total}'})
        if m.group(1):
            start = int(m.group(1))
            end = int(m.group(2)) if m.group(2) else total - 1
        else:
            suffix_len = int(m.group(2))
            start = max(total - suffix_len, 0)
            end = total - 1
        if start >= total or end < start or end >= total:
            return Response(status=416, headers={'Content-Range': f'bytes */{total}'})

        length = end - start + 1
        return Response(
            generate(start, length),
            status=206,
            mimetype=mime,
            headers={
                'Accept-Ranges': 'bytes',
                'Content-Range': f'bytes {start}-{end}/{total}',
                'Content-Length': str(length),
                'Cache-Control': 'private, max-age=600',
            },
        )

    @app.get('/api/media/<work_id>/subtitle/<att_id>.vtt')
    def media_subtitle(work_id, att_id):
        row = one('SELECT * FROM works WHERE id=?', work_id)
        require(row is not None and can_view_work(row, g.user), '无权访问字幕', 403)
        att = one('SELECT * FROM attachments WHERE id=? AND work_id=?', att_id, work_id)
        require(att is not None and att['ext'] in ('srt', 'vtt', 'ass', 'ssa'), '字幕文件不存在', 404)
        fpath = safe_resolve_under(store, att['rel_path'])
        require(fpath.is_file(), '字幕原件缺失', 404)
        vtt_text = srt_to_vtt(fpath.read_bytes())
        return Response(vtt_text, mimetype='text/vtt; charset=utf-8', headers={'Cache-Control': 'private, max-age=600'})

    @app.get('/api/media/<work_id>/download')
    def media_download(work_id):
        row = one('SELECT * FROM works WHERE id=?', work_id)
        require(row is not None and can_view_work(row, g.user), '记录不存在或无权访问', 404)
        require(can_download_main(row, g.user), '该条目仅限院内在线播放，未开放原片下载', 403)
        fpath = safe_resolve_under(store, row['main_rel'])
        require(fpath.is_file(), '原片文件缺失', 404)
        d = json.loads(row['data'] or '{}')
        t_short = re.sub(r'\s+', '', str(row['term_or_year'] or '').replace('—', '-').replace('秋季', '秋').replace('春季', '春')) or '归档'
        c_tag = row['course'] if row['course'] and row['course'] != 'C00' else (d.get('origin_type') or '作品')
        dir_one = (d.get('director') or '').split('、')[0].strip()
        clean_t = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', '_', str(d.get('title') or fpath.stem)).strip('._ ')
        dl_name = f"【{t_short}】{c_tag}-《{clean_t}》{'_' + dir_one if dir_one else ''}{fpath.suffix.lower()}"
        resp = send_file(fpath, as_attachment=True, download_name=dl_name)
        resp.headers['Content-Disposition'] = f"attachment; filename*=UTF-8''{quote(dl_name)}"
        return resp

    @app.get('/api/media/<work_id>/attachment/<att_id>')
    def download_attachment(work_id, att_id):
        row = one('SELECT * FROM works WHERE id=?', work_id)
        require(row is not None and can_view_work(row, g.user), '无权访问', 403)
        att = one('SELECT * FROM attachments WHERE id=? AND work_id=?', att_id, work_id)
        require(att is not None, '附件不存在', 404)
        fpath = safe_resolve_under(store, att['rel_path'])
        require(fpath.is_file(), '附件原件缺失', 404)
        resp = send_file(fpath, as_attachment=True, download_name=att['filename'])
        resp.headers['Content-Disposition'] = f"attachment; filename*=UTF-8''{quote(att['filename'])}"
        return resp

    # ---------- 盘内大文件批量导入认领区（import_inbox） ----------
    @app.get('/api/import/scan')
    def scan_inbox():
        found = []
        inbox_res = inbox.resolve()
        for root_dir, dirs, files in os.walk(inbox_res, followlinks=False):
            rel_root = Path(root_dir).resolve().relative_to(inbox_res)
            # 最多向下扫描 2 层，过滤隐藏目录和符号链接
            dirs[:] = [d for d in dirs if not d.startswith('.') and not (Path(root_dir) / d).is_symlink()]
            if len(rel_root.parts) >= 2:
                dirs[:] = []
            for fname in sorted(files):
                if fname.startswith('.'):
                    continue
                fp = Path(root_dir) / fname
                if fp.is_symlink() or not fp.is_file():
                    continue
                ext = fname.rsplit('.', 1)[-1].lower() if '.' in fname else ''
                if ext not in MAIN_FORMATS:
                    continue
                st = fp.stat()
                if st.st_size <= 0:
                    continue
                if ext in ('ts', 'mts', 'm2ts'):
                    if st.st_size < 4096:
                        continue
                    try:
                        with fp.open('rb') as _fh:
                            _h = _fh.read(512)
                        if not (_h and (_h[0] == 0x47 or (len(_h) > 4 and _h[4] == 0x47))):
                            continue
                    except OSError:
                        continue
                rel_p = fp.relative_to(inbox_res).as_posix()
                hint = suggest('C00', fname.rsplit('.', 1)[0], '', fname, courses=get_courses())
                found.append({
                    'rel_path': rel_p,
                    'filename': fname,
                    'ext': ext,
                    'type': MAIN_FORMATS[ext],
                    'bytes': st.st_size,
                    'mtime': int(st.st_mtime),
                    'suggested_title': fname.rsplit('.', 1)[0][:80],
                    'suggested_kind': hint['suggested_kind'],
                    'suggested_tags': list(hint['evidence'].keys())[:8],
                })
        return jsonify(items=found)

    @app.post('/api/import/claim')
    def claim_inbox_file():
        p = body_obj()
        rel_path = field(p, 'rel_path', 300)
        require('..' not in Path(rel_path).parts and not rel_path.startswith('/'), '非法导入路径', 400)
        raw_target = inbox / rel_path
        require(not raw_target.is_symlink(), '拒绝导入符号链接文件', 400)
        src_path = safe_resolve_under(inbox, rel_path)
        require(src_path.is_file() and not src_path.is_symlink(), '待导入文件不存在', 404)
        ext = src_path.suffix.lstrip('.').lower()
        require(ext in MAIN_FORMATS, '文件类型不支持', 415)
        fsize = src_path.stat().st_size
        require(fsize > 0, '空文件不可认领', 400)

        with reserve('inbox/' + rel_path):
            sha = digest_file(src_path)
            dup = one('SELECT id,data FROM works WHERE sha256=?', sha)
            if dup and not p.get('allow_duplicate'):
                dup_title = json.loads(dup['data']).get('title', dup['id'])
                abort(409, description=f'库内已存在相同文件（{dup["id"]}《{dup_title}》）')

            courses_map = get_courses()
            markers = [k for k, v in suggest('C00', '', '', src_path.name)['evidence'].items() if '文件名' in v]
            meta = parse_work_metadata(p, courses_map, filename_markers=markers, media=None)
            work_id = 'YK-' + datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).strftime('%Y%m%d') + '-' + token(3).upper()
            folder_rel = build_archive_folder(
                meta['pool'], meta['term_or_year'], work_id, meta['data']['title'],
                course_code=meta['course'], origin_type=meta['data'].get('origin_type', ''),
                director=meta['data'].get('director', ''), courses_map=courses_map,
            )
            folder_abs = safe_resolve_under(store, folder_rel)
            folder_abs.mkdir(parents=True, exist_ok=True)
            poster_abs = folder_abs / 'poster.jpg'

            try:
                media_info = probe_media(src_path, ext, poster_dest=poster_abs)
            except Exception:
                shutil.rmtree(folder_abs, ignore_errors=True)
                raise
            media_info['bytes'] = fsize
            media_info['proxy_state'] = 'pending' if media_info.get('needs_proxy') else 'none'
            meta['data']['media'] = media_info
            poster_rel = (folder_rel / 'poster.jpg').as_posix() if poster_abs.is_file() else ''
            main_name = f"{safe_segment(meta['data']['title'], fallback=work_id, max_len=48)}.{ext}"
            main_rel = (folder_rel / main_name).as_posix()
            move_or_link(src_path, folder_abs / main_name)
            now_s = stamp()
            with tx() as con:
                con.execute(
                    'INSERT INTO works(id,owner,owner_name,pool,kind,ai_level,course,term_or_year,access_level,visibility_state,folder_rel,main_rel,poster_rel,data,sha256,bytes,created,updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (
                        work_id,
                        g.uid,
                        g.user['display_name'],
                        meta['pool'],
                        meta['kind'],
                        meta['ai_level'],
                        meta['course'],
                        meta['term_or_year'],
                        meta['access_level'],
                        'published',
                        folder_rel.as_posix(),
                        main_rel,
                        poster_rel,
                        encode(meta['data']),
                        sha,
                        fsize,
                        now_s,
                        now_s,
                    ),
                )
                log_event(con, work_id, '盘内大文件认领入库', rel_path)
                work_row = one('SELECT * FROM works WHERE id=?', work_id)
                write_sidecar(work_row, meta['data'], [])
        if media_info.get('needs_proxy'):
            enqueue_proxy(work_id, media_info.get('proxy_kind') or 'video')
        if media_info.get('type') == '视频':
            enqueue_governance(work_id)
        maybe_backup_sqlite()
        return jsonify(ok=True, id=work_id)

    # ---------- 片头片尾智能识读预填、盘内批量自动入库与保守静默治理 ----------
    @app.post('/api/uploads/<key>/extract-credits')
    def extract_upload_credits(key):
        u = owned_upload(key)
        fpath = incoming / key
        require(fpath.is_file(), '暂存文件不存在', 404)
        res = run_credits_ocr_subproc(fpath, u['filename'])
        return jsonify(ok=True, extracted=res)

    @app.post('/api/import/extract-credits')
    def extract_inbox_credits():
        p = body_obj()
        rel_path = field(p, 'rel_path', 300)
        require('..' not in Path(rel_path).parts and not rel_path.startswith('/'), '非法路径', 400)
        src_path = safe_resolve_under(inbox, rel_path)
        require(src_path.is_file() and not src_path.is_symlink(), '文件不存在', 404)
        res = run_credits_ocr_subproc(src_path, src_path.name)
        return jsonify(ok=True, extracted=res)

    @app.post('/api/import/auto-ingest')
    def auto_ingest_inbox():
        require(g.user['role'] in ('admin', 'inspector'), '仅管理员或巡检人可触发盘内批量自动编目入库', 403)
        p = request.get_json(silent=True) or {}
        pool = p.get('pool', 'student')
        require(pool in POOLS, '主库无效', 400)
        limit_n = min(max(int(p.get('limit', 20)), 1), 100)
        inbox_res = inbox.resolve()
        courses_map = get_courses()
        imported = []
        skipped = []
        for root_dir, dirs, files in os.walk(inbox_res, followlinks=False):
            dirs[:] = [d for d in dirs if not d.startswith('.') and not (Path(root_dir) / d).is_symlink()]
            for fname in sorted(files):
                if len(imported) >= limit_n:
                    break
                if fname.startswith('.'):
                    continue
                fp = Path(root_dir) / fname
                if fp.is_symlink() or not fp.is_file():
                    continue
                ext = fname.rsplit('.', 1)[-1].lower() if '.' in fname else ''
                if ext not in MAIN_FORMATS or fp.stat().st_size <= 0:
                    continue
                rel_p = fp.relative_to(inbox_res).as_posix()
                try:
                    sha = digest_file(fp)
                    if one('SELECT 1 FROM works WHERE sha256=?', sha):
                        skipped.append({'rel_path': rel_p, 'reason': '重复文件'})
                        continue
                    ext_c = run_credits_ocr_subproc(fp, fname)
                    title = ext_c.get('title') or fname.rsplit('.', 1)[0][:60]
                    kind = ext_c.get('suggested_kind') or '非虚构纪实'
                    if kind not in KINDS:
                        kind = '非虚构纪实'
                    work_id = 'YK-' + datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).strftime('%Y%m%d') + '-' + token(3).upper()
                    meta = parse_work_metadata({
                        'pool': pool,
                        'title': title,
                        'note': f'由盘内批量智能治理自动入库（来源：{rel_p}）',
                        'kind': kind,
                        'ai_level': POOLS[pool]['default_ai'],
                        'director': ext_c.get('director', ''),
                        'screenwriter': ext_c.get('screenwriter', ''),
                        'instructor': ext_c.get('instructor') or g.user['display_name'],
                        'governance_state': 'auto_filled',
                    }, courses_map, filename_markers=[])
                    folder_rel = build_archive_folder(
                meta['pool'], meta['term_or_year'], work_id, meta['data']['title'],
                course_code=meta['course'], origin_type=meta['data'].get('origin_type', ''),
                director=meta['data'].get('director', ''), courses_map=courses_map,
            )
                    folder_abs = safe_resolve_under(store, folder_rel)
                    folder_abs.mkdir(parents=True, exist_ok=True)
                    poster_abs = folder_abs / 'poster.jpg'
                    fsize = fp.stat().st_size
                    try:
                        media_info = probe_media(fp, ext, poster_dest=poster_abs)
                    except Exception:
                        shutil.rmtree(folder_abs, ignore_errors=True)
                        skipped.append({'rel_path': rel_p, 'reason': '媒体探测未通过'})
                        continue
                    media_info['bytes'] = fsize
                    media_info['proxy_state'] = 'pending' if media_info.get('needs_proxy') else 'none'
                    meta['data']['media'] = media_info
                    poster_rel = (folder_rel / 'poster.jpg').as_posix() if poster_abs.is_file() else ''
                    main_name = f"{safe_segment(meta['data']['title'], fallback=work_id, max_len=48)}.{ext}"
                    main_rel = (folder_rel / main_name).as_posix()
                    move_or_link(fp, folder_abs / main_name)
                    now_s = stamp()
                    with tx() as con:
                        con.execute(
                            'INSERT INTO works(id,owner,owner_name,pool,kind,ai_level,course,term_or_year,access_level,visibility_state,folder_rel,main_rel,poster_rel,data,sha256,bytes,created,updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                            (
                                work_id, g.uid, g.user['display_name'], meta['pool'], meta['kind'],
                                meta['ai_level'], meta['course'], meta['term_or_year'], meta['access_level'],
                                'published', folder_rel.as_posix(), main_rel, poster_rel,
                                encode(meta['data']), sha, fsize, now_s, now_s,
                            ),
                        )
                        log_event(con, work_id, '盘内批量自动治理入库', rel_p)
                        work_row = one('SELECT * FROM works WHERE id=?', work_id)
                        write_sidecar(work_row, meta['data'], [])
                    if media_info.get('needs_proxy'):
                        enqueue_proxy(work_id, media_info.get('proxy_kind') or 'video')
                    imported.append({'id': work_id, 'title': title, 'director': ext_c.get('director', ''), 'instructor': ext_c.get('instructor', '')})
                except Exception as exc:
                    skipped.append({'rel_path': rel_p, 'reason': str(exc)[:80]})
        maybe_backup_sqlite()
        return jsonify(ok=True, imported=imported, skipped=skipped)

    @app.get('/api/admin/asr')
    def admin_list_asr():
        require(g.user['role'] in ('admin', 'inspector'), '仅管理员或巡检人可查看语音转字幕队列', 403)
        seg_counts = {r['work_id']: r['n'] for r in all_rows('SELECT work_id, count(*) AS n FROM transcript_segments GROUP BY work_id')}
        jobs = {r['work_id']: dict(r) for r in all_rows('SELECT * FROM asr_jobs')}
        out = []
        for r in all_rows('SELECT id, pool, course, data FROM works ORDER BY created DESC'):
            d = json.loads(r['data'] or '{}')
            m = d.get('media') or {}
            if m.get('type') not in ('视频', '声音'):
                continue
            j = jobs.get(r['id']) or {}
            sc = seg_counts.get(r['id'], 0)
            out.append({
                'work_id': r['id'],
                'title': d.get('title', r['id']),
                'seconds': m.get('seconds') or 0,
                'segments_count': sc,
                'status': j.get('status') or ('done' if sc > 0 else 'pending'),
                'elapsed_sec': j.get('elapsed_sec') or 0,
                'error': j.get('error') or '',
                'updated': j.get('updated') or '',
            })
        return jsonify(ok=True, items=out)

    @app.post('/api/admin/asr/queue')
    def admin_queue_asr():
        p = request.get_json(silent=True) or {}
        wid = str(p.get('work_id') or '').strip()
        is_staff = g.user['role'] in ('admin', 'campus_admin', 'inspector')
        queued = []
        now_s = stamp()
        with tx() as con:
            if wid:
                wrow = one('SELECT owner FROM works WHERE id=?', wid)
                require(wrow is not None, '作品不存在', 404)
                require(is_staff or wrow['owner'] == g.uid, '仅管理员、巡检人或作品上传者可触发字幕双模态校准', 403)
                con.execute(
                    "INSERT OR REPLACE INTO asr_jobs(work_id,status,model,segments_count,elapsed_sec,error,updated) VALUES(?,?,?,?,?,?,?)",
                    (wid, 'queued', 'multimodal-turbo-ocr-3b', 0, 0.0, '', now_s),
                )
                queued.append(wid)
            else:
                require(is_staff, '仅管理员或巡检人可批量提交语音转字幕任务', 403)
                done_ids = {r['work_id'] for r in all_rows('SELECT DISTINCT work_id FROM transcript_segments')}
                for r in all_rows('SELECT id, data FROM works ORDER BY bytes ASC'):
                    if r['id'] in done_ids:
                        continue
                    m = (json.loads(r['data'] or '{}')).get('media') or {}
                    if m.get('type') in ('视频', '声音'):
                        con.execute(
                            "INSERT OR REPLACE INTO asr_jobs(work_id,status,model,segments_count,elapsed_sec,error,updated) VALUES(?,?,?,?,?,?,?)",
                            (r['id'], 'queued', 'multimodal-turbo-ocr-3b', 0, 0.0, '', now_s),
                        )
                        queued.append(r['id'])
        return jsonify(ok=True, queued=queued)

    @app.get('/api/admin/governance')
    def admin_list_governance():
        require(g.user['role'] in ('admin', 'inspector'), '仅管理员或巡检人可查看治理待复核池', 403)
        rows = all_rows("SELECT g.*, w.data AS wdata FROM governance_suggestions g JOIN works w ON w.id=g.work_id WHERE g.status='pending' ORDER BY g.at DESC")
        out = []
        for r in rows:
            wd = json.loads(r['wdata'] or '{}')
            out.append({
                'work_id': r['work_id'],
                'title': wd.get('title', r['work_id']),
                'at': r['at'],
                'proposed': json.loads(r['proposed'] or '{}'),
                'evidence': json.loads(r['evidence'] or '[]'),
            })
        return jsonify(items=out)

    @app.post('/api/admin/governance/scan')
    def admin_trigger_governance_scan():
        require(g.user['role'] in ('admin', 'inspector'), '仅管理员或巡检人可启动后台治理扫描', 403)
        queued = 0
        for r in all_rows('SELECT id, data FROM works ORDER BY updated DESC LIMIT 200'):
            d = json.loads(r['data'] or '{}')
            if (d.get('media') or {}).get('type') == '视频':
                if enqueue_governance(r['id']):
                    queued += 1
        return jsonify(ok=True, queued=queued)

    @app.post('/api/admin/governance/<work_id>/resolve')
    def admin_resolve_governance(work_id):
        require(g.user['role'] in ('admin', 'inspector'), '仅管理员或巡检人可处置治理建议', 403)
        p = body_obj()
        decision = field(p, 'decision', 16)
        require(decision in ('accept', 'dismiss'), 'decision 须为 accept 或 dismiss', 400)
        sug = one("SELECT * FROM governance_suggestions WHERE work_id=? AND status='pending'", work_id)
        require(sug is not None, '待复核建议不存在', 404)
        if decision == 'accept':
            proposed = json.loads(sug['proposed'] or '{}')
            with reserve_wait('work/' + work_id, timeout=15.0):
                row = one('SELECT * FROM works WHERE id=?', work_id)
                require(row is not None, '作品不存在', 404)
                d = json.loads(row['data'])
                for fk, pair in proposed.items():
                    if fk in ('director', 'screenwriter', 'instructor') and pair.get('suggested'):
                        d[fk] = pair['suggested']
                cp = []
                if d.get('director'):
                    cp.append(f"导演：{d['director']}")
                if d.get('screenwriter'):
                    cp.append(f"编剧：{d['screenwriter']}")
                if cp:
                    d['creators'] = ' ｜ '.join(cp)
                d['governance_state'] = 'verified'
                with tx() as con:
                    con.execute('UPDATE works SET data=?,updated=? WHERE id=?', (encode(d), stamp(), work_id))
                    con.execute("UPDATE governance_suggestions SET status='accepted' WHERE work_id=?", (work_id,))
                    log_event(con, work_id, '采纳片头片尾治理建议', ','.join(proposed.keys()))
                    fresh = one('SELECT * FROM works WHERE id=?', work_id)
                    atts = [dict(a) for a in all_rows('SELECT * FROM attachments WHERE work_id=?', work_id)]
                    write_sidecar(fresh, d, atts)
        else:
            with tx() as con:
                con.execute("UPDATE governance_suggestions SET status='dismissed' WHERE work_id=?", (work_id,))
        return jsonify(ok=True)

    # ---------- S1：高校文化资源分析系统（批次导入回滚、四维权利判定、受控脱敏导出） ----------
    def _evaluate_all_works(purpose, eval_date):
        courses_map = get_courses()
        atts_by_work = defaultdict(list)
        for a in all_rows('SELECT id,work_id,kind,filename,ext,bytes,created FROM attachments ORDER BY created,id'):
            ad = dict(a)
            wid_k = ad.pop('work_id')
            atts_by_work[wid_k].append(ad)
        rows = all_rows('SELECT * FROM works ORDER BY updated DESC')
        evaluated = []
        for r in rows:
            item = hydrate_work(r, courses_map, include_log=False, preloaded_atts=atts_by_work.get(r['id'], []))
            item['supply'] = evaluate_supply(item, purpose=purpose, eval_date=eval_date)
            evaluated.append(item)
        return evaluated

    @app.get('/api/s1/analysis')
    def s1_supply_analysis():
        require(g.user['role'] in ('admin', 'inspector'), '仅管理员或巡检人可访问高校文化资源供给分析', 403)
        purpose = request.args.get('purpose', '区域公共文化场馆展映')
        if purpose not in PURPOSES:
            purpose = '区域公共文化场馆展映'
        eval_date = request.args.get('eval_date', '').strip() or today_iso()
        evaluated = _evaluate_all_works(purpose, eval_date)
        summary = summarize_supply(evaluated, eval_date=eval_date)
        batches = [dict(b) for b in all_rows('SELECT * FROM import_batches ORDER BY created DESC LIMIT 30')]
        return jsonify(
            purpose=purpose,
            purposes=list(PURPOSES),
            allowed_scopes=list(ALLOWED_SCOPES),
            evidence_states=list(EVIDENCE_STATES),
            summary=summary,
            batches=batches,
            items=[
                {
                    'id': x['id'],
                    'title': x['title'],
                    'pool': x['pool'],
                    'pool_label': x['pool_label'],
                    'kind': x['kind'],
                    'courseName': x['courseName'],
                    'director': x.get('director', ''),
                    'instructor': x.get('instructor', ''),
                    'batch_id': x.get('batch_id', ''),
                    'supply': x['supply'],
                }
                for x in evaluated
            ],
        )

    @app.patch('/api/works/<work_id>/rights')
    def update_work_rights(work_id):
        require(g.user['role'] in ('admin', 'inspector'), '仅管理员或巡检人可修订权利与供给许可', 403)
        p = body_obj()
        with reserve_wait('work/' + work_id, timeout=15.0):
            row = one('SELECT * FROM works WHERE id=?', work_id)
            require(row is not None, '记录不存在', 404)
            d = json.loads(row['data'])
            old_r = d.get('rights') or {}
            merged_r = {**old_r, **p}
            norm_r = normalize_rights(merged_r, pool=row['pool'], access_level=row['access_level'])
            d['rights'] = norm_r
            with tx() as con:
                con.execute('UPDATE works SET data=?,updated=? WHERE id=?', (encode(d), stamp(), work_id))
                log_event(con, work_id, '修订四维权利许可', f"{norm_r['version_code']} · {norm_r['evidence_state']}")
                fresh = one('SELECT * FROM works WHERE id=?', work_id)
                atts = [dict(a) for a in all_rows('SELECT * FROM attachments WHERE work_id=?', work_id)]
                write_sidecar(fresh, d, atts)
        return jsonify(ok=True, rights=norm_r)

    @app.post('/api/s1/batches/import')
    def s1_import_batch():
        require(g.user['role'] in ('admin', 'inspector'), '仅管理员或巡检人可导入结构化资源目录批次', 403)
        p = body_obj()
        csv_text = field(p, 'csv', 512000)
        rows, errs = validate_batch_csv(csv_text)
        if errs:
            return jsonify(error='目录校验未通过', row_errors=errs), 400

        batch_id = 'BAT-' + datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).strftime('%Y%m%d') + '-' + token(3).upper()
        courses_map = get_courses()
        existing_pairs = {}
        for wr in all_rows('SELECT id, data FROM works'):
            wd = json.loads(wr['data'] or '{}')
            rr = wd.get('rights') or {}
            if rr.get('resource_code'):
                existing_pairs[(rr['resource_code'], rr.get('version_code', 'V1.0'))] = wr['id']

        imported_ids = []
        skipped_dup = 0
        version_updates = []
        now_s = stamp()
        for r in rows:
            pair = (r['resource_code'], r['version_code'])
            if r.get('_file_dup') or pair in existing_pairs:
                skipped_dup += 1
                continue
            same_code_vers = [vc for (rc, vc) in existing_pairs if rc == r['resource_code']]
            if same_code_vers:
                version_updates.append({'resource_code': r['resource_code'], 'prev': same_code_vers, 'new': r['version_code']})

            pool = r.get('pool') if r.get('pool') in POOLS else 'student'
            kind = r.get('kind') if r.get('kind') in KINDS else '非虚构纪实'
            ai_level = r.get('ai_level') if r.get('ai_level') in AI_LEVELS else POOLS[pool]['default_ai']
            access_level = r.get('access_level') if r.get('access_level') in ACCESS_LEVELS else POOLS[pool]['default_access']
            work_id = 'YK-' + datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).strftime('%Y%m%d') + '-' + token(3).upper()
            rights_in = {
                'resource_code': r['resource_code'],
                'version_code': r['version_code'],
                'can_browse': r.get('can_browse', '1'),
                'can_copy': r.get('can_copy', '0'),
                'can_exhibit': r.get('can_exhibit', '0'),
                'can_adapt': r.get('can_adapt', '0'),
                'allowed_scopes': r.get('allowed_scopes', '校内教学'),
                'valid_from': r.get('valid_from', ''),
                'valid_until': r.get('valid_until', ''),
                'evidence_state': r.get('evidence_state', '待核'),
                'has_subtitle': r.get('has_subtitle', '0'),
                'web_compatible': r.get('web_compatible', '1'),
            }
            dur_min = 0.0
            try:
                dur_min = max(0.0, float(r.get('duration_minutes') or 0))
            except ValueError:
                dur_min = 0.0

            meta = parse_work_metadata({
                'pool': pool,
                'title': r['title'][:100],
                'note': (r.get('note') or f"目录批次 {batch_id} 导入（资源号 {r['resource_code']} {r['version_code']}）")[:600],
                'kind': kind,
                'ai_level': ai_level,
                'course': r.get('course', 'C00'),
                'term_or_year': r.get('term_or_year') or term,
                'access_level': access_level,
                'director': r.get('director', ''),
                'screenwriter': r.get('screenwriter', ''),
                'instructor': r.get('instructor', ''),
                'tags': [t.strip() for t in re.split(r'[、,，;；]+', r.get('tags', '')) if t.strip()][:16],
                'rights': rights_in,
                'batch_id': batch_id,
            }, courses_map)
            meta['data']['media'] = {'type': '视频', 'format': 'CATALOG', 'seconds': round(dur_min * 60.0, 2), 'orientation': r.get('orientation') or '横屏', 'needs_proxy': False, 'proxy_state': 'none'}
            folder_rel = build_archive_folder(
                meta['pool'], meta['term_or_year'], work_id, meta['data']['title'],
                course_code=meta['course'], origin_type=meta['data'].get('origin_type', ''),
                director=meta['data'].get('director', ''), courses_map=courses_map,
            )
            folder_abs = safe_resolve_under(store, folder_rel)
            folder_abs.mkdir(parents=True, exist_ok=True)
            stub_name = f'{work_id}_catalog_record.json'
            stub_path = folder_abs / stub_name
            stub_bytes = json.dumps({'resource_code': r['resource_code'], 'version_code': r['version_code'], 'batch_id': batch_id}, ensure_ascii=False).encode('utf-8')
            stub_path.write_bytes(stub_bytes)
            sha = hashlib.sha256(stub_bytes).hexdigest()
            main_rel = (folder_rel / stub_name).as_posix()
            with tx() as con:
                con.execute(
                    'INSERT INTO works(id,owner,owner_name,pool,kind,ai_level,course,term_or_year,access_level,visibility_state,folder_rel,main_rel,poster_rel,data,sha256,bytes,created,updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (
                        work_id, g.uid, g.user['display_name'], meta['pool'], meta['kind'],
                        meta['ai_level'], meta['course'], meta['term_or_year'], meta['access_level'],
                        'published', folder_rel.as_posix(), main_rel, '', encode(meta['data']),
                        sha, len(stub_bytes), now_s, now_s,
                    ),
                )
                log_event(con, work_id, '目录批次导入', f"{batch_id} · {r['resource_code']} {r['version_code']}")
                work_row = one('SELECT * FROM works WHERE id=?', work_id)
                write_sidecar(work_row, meta['data'], [])
            existing_pairs[pair] = work_id
            imported_ids.append(work_id)

        with tx() as con:
            con.execute(
                'INSERT INTO import_batches VALUES(?,?,?,?,?,?,?,?)',
                (batch_id, g.uid, now_s, len(rows), len(imported_ids), skipped_dup, 'active', encode({'work_ids': imported_ids, 'version_updates': version_updates})),
            )
        maybe_backup_sqlite()
        return jsonify(ok=True, batch_id=batch_id, imported=len(imported_ids), skipped_dup=skipped_dup, version_updates=version_updates, work_ids=imported_ids)

    @app.post('/api/s1/batches/<batch_id>/rollback')
    def s1_rollback_batch(batch_id):
        require(g.user['role'] in ('admin', 'inspector'), '仅管理员或巡检人可撤销导入批次', 403)
        bat = one('SELECT * FROM import_batches WHERE batch_id=?', batch_id)
        require(bat is not None, '批次不存在', 404)
        require(bat['status'] == 'active', '该批次已撤销', 409)
        info = json.loads(bat['summary'] or '{}')
        wids = info.get('work_ids') or []
        removed = 0
        now_s = stamp()
        for wid in wids:
            row = one('SELECT * FROM works WHERE id=?', wid)
            if not row:
                continue
            folder_abs = safe_resolve_under(store, row['folder_rel'])
            with tx() as con:
                con.execute('DELETE FROM works WHERE id=?', (wid,))
                con.execute(
                    'INSERT OR REPLACE INTO revoked_resources VALUES(?,?,?,?,?)',
                    (wid, batch_id, now_s, g.uid, f'批次 {batch_id} 撤销'),
                )
                log_event(con, wid, '撤销导入批次', batch_id)
            if folder_abs.exists() and archive.resolve() in folder_abs.resolve().parents:
                shutil.rmtree(folder_abs, ignore_errors=True)
                prune_empty_parents(folder_abs, archive)
            removed += 1
        with tx() as con:
            con.execute("UPDATE import_batches SET status='rolled_back' WHERE batch_id=?", (batch_id,))
        maybe_backup_sqlite()
        return jsonify(ok=True, batch_id=batch_id, removed=removed)

    @app.get('/api/s1/export-supply')
    def s1_export_controlled_supply():
        require(g.user['role'] in ('admin', 'inspector'), '仅管理员或巡检人可导出受控对外供给清单', 403)
        fmt = request.args.get('fmt', 'json').lower()
        require(fmt in ('json', 'csv'), '仅支持 json 或 csv', 400)
        eval_date = request.args.get('eval_date', '').strip() or today_iso()
        evaluated = _evaluate_all_works('区域公共文化场馆展映', eval_date)
        revoked = [r['resource_id'] for r in all_rows('SELECT resource_id FROM revoked_resources ORDER BY revoked_at DESC')]
        payload = build_controlled_export(evaluated, eval_date=eval_date, revoked_ids=revoked)
        today_s = eval_date.replace('-', '')
        if fmt == 'csv':
            fname = f'【{today_s}】S1受控对外可供给文化资源目录_V1.0.csv'
            return Response(
                export_controlled_csv(payload),
                mimetype='text/csv; charset=utf-8',
                headers={'Content-Disposition': f"attachment; filename*=UTF-8''{quote(fname)}"},
            )
        fname = f'【{today_s}】S1受控对外可供给文化资源目录_V1.0.json'
        return Response(
            json.dumps(payload, ensure_ascii=False, indent=2),
            mimetype='application/json; charset=utf-8',
            headers={'Content-Disposition': f"attachment; filename*=UTF-8''{quote(fname)}"},
        )

    # ---------- 后台管理：账号、课程、超时分块清理、结构化导出 ----------
    @app.get('/api/admin/users')
    def admin_list_users():
        require(g.user['role'] == 'admin', '仅管理员可管理账号', 403)
        rows = all_rows('SELECT uid,display_name,role,source,disabled,created,last_login FROM users ORDER BY role,uid')
        return jsonify(items=[dict(r) for r in rows])

    @app.post('/api/admin/users')
    def admin_upsert_user():
        require(g.user['role'] == 'admin', '仅管理员可管理账号', 403)
        p = body_obj()
        uid = normalize_uid(field(p, 'uid', 48))
        require(valid_uid(uid), '账号名无效', 400)
        display_name = field(p, 'display_name', 48, optional=True, default=uid) or uid
        role = field(p, 'role', 20, optional=True, default='teacher')
        require(role in ROLES, '角色无效', 400)
        disabled = 1 if p.get('disabled') else 0
        if uid == g.uid and (disabled or role != 'admin'):
            abort(400, description='不能停用或降权当前正在使用的管理员账号')
        pw = field(p, 'password', 128, optional=True, default='')
        pw_hash = ''
        if pw:
            require(len(pw) >= 6, '本地登录密码至少 6 位', 400)
            pw_hash = generate_password_hash(pw, method='scrypt')
        now_s = stamp()
        with tx() as con:
            existing = one('SELECT uid,pw_hash FROM users WHERE uid=?', uid)
            if existing:
                final_pw = pw_hash if pw_hash else existing['pw_hash']
                con.execute(
                    'UPDATE users SET display_name=?,role=?,disabled=?,pw_hash=? WHERE uid=?',
                    (display_name, role, disabled, final_pw, uid),
                )
            else:
                con.execute(
                    'INSERT INTO users(uid,display_name,role,source,pw_hash,disabled,created) VALUES(?,?,?,?,?,?,?)',
                    (uid, display_name, role, 'local' if pw_hash else 'qnap', pw_hash, disabled, now_s),
                )
        return jsonify(ok=True)

    @app.post('/api/admin/users/import')
    def admin_import_users():
        require(g.user['role'] == 'admin', '仅管理员可批量导入账号', 403)
        p = body_obj()
        csv_text = field(p, 'csv', 65536)
        try:
            rows = parse_csv_accounts(csv_text)
        except ValueError as ex:
            abort(400, description=str(ex))
        now_s = stamp()
        with tx() as con:
            for item in rows:
                con.execute(
                    """INSERT INTO users(uid,display_name,role,source,pw_hash,disabled,created)
                       VALUES(?,?,?,?,?,?,?)
                       ON CONFLICT(uid) DO UPDATE SET
                       display_name=excluded.display_name,
                       role=excluded.role,
                       pw_hash=CASE WHEN excluded.pw_hash<>'' THEN excluded.pw_hash ELSE users.pw_hash END""",
                    (item['uid'], item['display_name'], item['role'], 'local' if item['pw_hash'] else 'qnap', item['pw_hash'], 0, now_s),
                )
        return jsonify(ok=True, count=len(rows))

    @app.post('/api/admin/courses')
    def admin_add_course():
        require(g.user['role'] in ('admin', 'inspector'), '仅巡检人或管理员可新增课程', 403)
        p = body_obj()
        code = field(p, 'code', 12).upper()
        require(re.fullmatch(r'[A-Z][A-Z0-9_-]{1,11}', code), '课程代码须以字母开头（如 C120、AI01）', 400)
        name = field(p, 'name', 48)
        topic = field(p, 'topic', 24, optional=True, default='')
        kind = field(p, 'kind', 24, optional=True, default='')
        if kind:
            require(kind in KINDS, '默认体裁无效', 400)
        major_label = field(p, 'major_label', 24, optional=True, default='双专业共享')
        if major_label == '广播电视编导':
            majors_json = encode(['广播电视编导'])
        elif major_label == '智能影像艺术':
            majors_json = encode(['智能影像艺术'])
        else:
            majors_json = encode(['广播电视编导', '智能影像艺术'])
        module = field(p, 'module', 32, optional=True, default='在线新增与拓展课程') or '在线新增与拓展课程'
        if module not in COURSE_MODULES:
            module = '在线新增与拓展课程'
        nature = field(p, 'nature', 16, optional=True, default='专业选修') or '专业选修'
        with tx() as con:
            con.execute(
                'INSERT OR REPLACE INTO custom_courses(code,name,topic,kind,active,majors,module,nature) VALUES(?,?,?,?,1,?,?,?)',
                (code, name, topic, kind, majors_json, module, nature),
            )
        return jsonify(ok=True, courses=get_courses())

    @app.post('/api/admin/cleanup-uploads')
    def admin_cleanup_uploads():
        require(g.user['role'] == 'admin', '仅管理员可清理超时残片', 403)
        cutoff = int(time.time()) - STALE_UPLOAD_SECONDS
        stale = all_rows('SELECT id FROM uploads WHERE used_work IS NULL AND mtime < ?', cutoff)
        removed = 0
        with tx() as con:
            for r in stale:
                if r['id'] in busy_keys:
                    continue
                (incoming / r['id']).unlink(missing_ok=True)
                con.execute('DELETE FROM uploads WHERE id=?', (r['id'],))
                removed += 1
        known_ids = {r['id'] for r in all_rows('SELECT id FROM uploads WHERE used_work IS NULL')}
        orphan_removed = 0
        now_ts = time.time()
        for fp in incoming.iterdir():
            if fp.is_file() and not fp.name.startswith('.') and fp.name not in known_ids and fp.name not in busy_keys:
                if now_ts - fp.stat().st_mtime > 3600:
                    fp.unlink(missing_ok=True)
                    orphan_removed += 1
        return jsonify(ok=True, removed=removed, orphan_removed=orphan_removed)

    @app.get('/api/admin/trash')
    def admin_list_trash():
        require(g.user['role'] == 'admin', '仅管理员可查看媒体库回收站', 403)
        rows = all_rows(
            'SELECT id,title,owner,owner_name,pool,course,bytes,trash_rel,deleted_by,deleted_at FROM trashed_works ORDER BY deleted_at DESC'
        )
        items = [dict(r) for r in rows]
        return jsonify(items=items, total_bytes=sum(int(x['bytes'] or 0) for x in items))

    @app.post('/api/admin/trash/<work_id>/restore')
    def admin_restore_trash(work_id):
        require(g.user['role'] == 'admin', '仅管理员可从回收站恢复作品', 403)
        with reserve_wait('work/' + work_id, timeout=15.0):
            tr = one('SELECT * FROM trashed_works WHERE id=?', work_id)
            require(tr is not None, '回收站中未找到该作品', 404)
            require(one('SELECT 1 FROM works WHERE id=?', work_id) is None, '库内已存在同编号作品，无法恢复', 409)
            trash_abs = safe_resolve_under(store, tr['trash_rel'])
            require(trash.resolve() in trash_abs.resolve().parents and trash_abs.is_dir() and not trash_abs.is_symlink(), '回收站目录缺失或异常', 404)

            snap = json.loads(tr['snapshot'])
            w = snap['work']
            atts = snap.get('attachments') or []
            orig_folder = Path(w['folder_rel'])
            dest_folder = orig_folder
            dest_abs = safe_resolve_under(store, dest_folder.as_posix())
            if dest_abs.exists():
                dest_folder = orig_folder.with_name(f"{orig_folder.name}_恢复_{token(2).upper()}")
                dest_abs = safe_resolve_under(store, dest_folder.as_posix())
            require(archive.resolve() in dest_abs.resolve().parents, '目标归档路径异常', 400)

            old_prefix = orig_folder.as_posix() + '/'
            new_prefix = dest_folder.as_posix() + '/'
            def remap(rel_p):
                if not rel_p:
                    return ''
                return (new_prefix + rel_p[len(old_prefix):]) if rel_p.startswith(old_prefix) else (dest_folder / Path(rel_p).name).as_posix()

            w['folder_rel'] = dest_folder.as_posix()
            w['main_rel'] = remap(w['main_rel'])
            w['poster_rel'] = remap(w['poster_rel'])
            w['updated'] = stamp()
            for a in atts:
                a['rel_path'] = remap(a['rel_path'])

            move_or_link(trash_abs, dest_abs)
            with tx() as con:
                con.execute(
                    'INSERT INTO works(id,owner,owner_name,pool,kind,ai_level,course,term_or_year,access_level,visibility_state,folder_rel,main_rel,poster_rel,data,sha256,bytes,created,updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (
                        w['id'], w['owner'], w['owner_name'], w['pool'], w['kind'], w['ai_level'],
                        w['course'], w['term_or_year'], w['access_level'], w['visibility_state'],
                        w['folder_rel'], w['main_rel'], w['poster_rel'], w['data'],
                        w['sha256'], w['bytes'], w['created'], w['updated'],
                    ),
                )
                for a in atts:
                    con.execute(
                        'INSERT INTO attachments VALUES(?,?,?,?,?,?,?,?,?)',
                        (a['id'], a['work_id'], a['kind'], a['filename'], a['ext'], a['rel_path'], a['bytes'], a['sha256'], a['created']),
                    )
                con.execute('DELETE FROM trashed_works WHERE id=?', (work_id,))
                log_event(con, work_id, '管理员从回收站恢复作品', tr['title'])
                fresh = one('SELECT * FROM works WHERE id=?', work_id)
                fresh_atts = [dict(a) for a in all_rows('SELECT * FROM attachments WHERE work_id=?', work_id)]
                write_sidecar(fresh, json.loads(fresh['data']), fresh_atts)
        return jsonify(ok=True, id=work_id)

    @app.delete('/api/admin/trash/<work_id>')
    def admin_purge_trash_item(work_id):
        require(g.user['role'] == 'admin', '仅管理员可彻底清除回收站作品', 403)
        with reserve_wait('work/' + work_id, timeout=15.0):
            tr = one('SELECT * FROM trashed_works WHERE id=?', work_id)
            require(tr is not None, '回收站中未找到该作品', 404)
            trash_abs = safe_resolve_under(store, tr['trash_rel'])
            require(trash.resolve() in trash_abs.resolve().parents and not trash_abs.is_symlink(), '回收站路径异常', 400)
            with tx() as con:
                con.execute('DELETE FROM trashed_works WHERE id=?', (work_id,))
                log_event(con, work_id, '管理员彻底清除回收站作品', tr['title'])
            if trash_abs.exists():
                shutil.rmtree(trash_abs, ignore_errors=True)
        return jsonify(ok=True)

    @app.post('/api/admin/trash/empty')
    def admin_empty_trash():
        require(g.user['role'] == 'admin', '仅管理员可清空回收站', 403)
        rows = all_rows('SELECT id,title,bytes,trash_rel FROM trashed_works')
        removed = 0
        freed = 0
        for r in rows:
            trash_abs = safe_resolve_under(store, r['trash_rel'])
            if trash.resolve() in trash_abs.resolve().parents and not trash_abs.is_symlink() and trash_abs.exists():
                shutil.rmtree(trash_abs, ignore_errors=True)
            removed += 1
            freed += int(r['bytes'] or 0)
        with tx() as con:
            con.execute('DELETE FROM trashed_works')
            if removed:
                log_event(con, 'TRASH', '管理员一键清空回收站', f'共清除 {removed} 部作品')
        return jsonify(ok=True, removed=removed, freed_bytes=freed)

    @app.get('/api/export/<fmt>')
    def export_catalog(fmt):
        require(fmt in ('csv', 'json'), '仅支持 csv 或 json 导出', 400)
        scope = request.args.get('scope', 'catalog')
        courses_map = get_courses()
        if scope == 'manage':
            require(g.user['role'] in ('admin', 'inspector'), '无权导出全库数据', 403)
            rows = all_rows('SELECT * FROM works ORDER BY updated DESC')
        elif scope == 'mine':
            rows = all_rows('SELECT * FROM works WHERE owner=? ORDER BY updated DESC', g.uid)
        else:
            rows = all_rows(
                "SELECT * FROM works WHERE visibility_state='published' AND access_level<>'仅内部归档留存（目录隐藏）' ORDER BY updated DESC"
            )
        hydrated = [hydrate_work(r, courses_map, include_log=False) for r in rows]
        today = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).strftime('%Y%m%d')

        if fmt == 'json':
            payload = {
                'schema_version': '2.1',
                'exported_at': stamp(),
                'summary': {
                    'total_records': len(hydrated),
                    'college_original_count': sum(1 for x in hydrated if x['is_original']),
                    'classic_reference_count': sum(1 for x in hydrated if not x['is_original']),
                },
                'items': hydrated,
            }
            fname = f'【{today}】学院影像媒体库元数据导出_V2.1.json'
            return Response(
                json.dumps(payload, ensure_ascii=False, indent=2),
                mimetype='application/json; charset=utf-8',
                headers={'Content-Disposition': f"attachment; filename*=UTF-8''{quote(fname)}"},
            )

        headers = [
            '作品编号', '资源主库', '是否本院原创', '子来源', '作品名称', '内容体裁',
            'AI参与等级', 'AI介入环节', 'AI工具栈', '学期或年代', '课程编号', '课程名称',
            '适用专业', '培养方案模块', '课程性质',
            '主创或导演', '指导或推荐教师', '题材标签', '教学示范点', '课堂复用备注',
            '媒体类型', '格式', '分辨率', '画幅方向', '时长秒', '附件数', '开放权限',
        ]
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(headers)
        for x in hydrated:
            m = x.get('media') or {}
            res_str = f"{m.get('width')}x{m.get('height')}" if m.get('width') and m.get('height') else ''
            writer.writerow([
                csv_escape_cell(v) for v in [
                    x['id'],
                    x['pool_label'],
                    '是' if x['is_original'] else '否（教学参考）',
                    x.get('origin_type', ''),
                    x.get('title', ''),
                    x['kind'],
                    x['ai_level'],
                    '、'.join(x.get('ai_stages') or []),
                    x.get('ai_tools', ''),
                    x['term_or_year'],
                    x['course'],
                    x['courseName'],
                    x.get('course_majors_label', ''),
                    x.get('course_module', ''),
                    x.get('course_nature', ''),
                    x.get('creators', ''),
                    x.get('instructor', ''),
                    '、'.join(x.get('tags') or []),
                    '、'.join(x.get('teaching_points') or []),
                    x.get('reuse_note', ''),
                    m.get('type', ''),
                    m.get('format', ''),
                    res_str,
                    m.get('orientation', ''),
                    m.get('seconds', ''),
                    len(x.get('attachments') or []),
                    x['access_level'],
                ]
            ])
        fname = f'【{today}】学院影像媒体库元数据宽表_V2.1.csv'
        return Response(
            '\ufeff' + buf.getvalue(),
            mimetype='text/csv; charset=utf-8',
            headers={'Content-Disposition': f"attachment; filename*=UTF-8''{quote(fname)}"},
        )

    if str(settings.get('enable_research_lab', '1')) != '0':
        def _lab_get_work(wid):
            r = one('SELECT * FROM works WHERE id=?', wid)
            if not r:
                return None, None
            return r, hydrate_work(r, get_courses())
        app.register_blueprint(create_montage_lab_blueprint(dbfile.parent, _lab_get_work, can_view_work))

    return app


def configured():
    mode = os.environ.get('INTAKE_MODE', 'lan')
    port = int(os.environ.get('PORT', '18765' if mode == 'demo' else '8080'))
    cfg = {
        'mode': mode,
        'origin': os.environ.get('SITE_ORIGIN', ''),
        'term': os.environ.get('SCHOOL_TERM', '2026—2027 秋季'),
        'accounts': os.environ.get('ACCOUNTS', '/settings/accounts.json'),
        'state': os.environ.get('STATE_DIR', '/state'),
        'vault': os.environ.get('VAULT_DIR', '/vault'),
        'limit': int(os.environ.get('FILE_MB', '512' if mode == 'demo' else '24576')),
        'quota': int(os.environ.get('QUOTA_MB', '4096' if mode == 'demo' else '10485760')),
        'qnap_auth_url': os.environ.get('QNAP_AUTH_URL', ''),
        'qnap_verify_tls': os.environ.get('QNAP_VERIFY_TLS', '0'),
        'admin_users': os.environ.get('ADMIN_USERS', ''),
        'trusted_proxies': os.environ.get('TRUSTED_PROXIES', '127.0.0.1,::1,172.16.0.0/12,100.64.0.0/10'),
        'allow_external_tunnel': os.environ.get('ALLOW_EXTERNAL_TUNNEL', '1'),
        'external_classic_policy': os.environ.get('EXTERNAL_CLASSIC_POLICY', 'hide'),
        'auto_governance': os.environ.get('AUTO_GOVERNANCE', '1'),
    }
    return cfg, port


if __name__ == '__main__':
    from waitress import serve
    os.umask(0o027)
    cfg, port = configured()
    app = create(cfg)
    serve(
        app,
        host='127.0.0.1' if cfg['mode'] == 'demo' else '0.0.0.0',
        port=port,
        threads=24,
        connection_limit=256,
        max_request_body_size=ATTACH_LIMIT + 1024 * 1024,
        expose_tracebacks=False,
        channel_timeout=1800,
        inbuf_overflow=BLOCK + 65536,
        ident='MediaLib-V2',
        url_scheme='https' if cfg['mode'] == 'https' else 'http',
    )
