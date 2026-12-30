"""智能影像与创意媒体学院 · 课程文档与教案知识库 V3.0（双引擎在线文档渲染 ＋ 管理员四合一后台治理）。"""
import csv
import datetime
import gzip
import hmac
import io
import ipaddress
import json
import mimetypes
import os
import re
import secrets
import sqlite3
import sys
import tempfile
import threading
import time
import urllib.request
from collections import Counter, defaultdict, deque
from pathlib import Path
from urllib.parse import urlsplit

from flask import Flask, Response, abort, g, jsonify, render_template, request, send_file, session
from werkzeug.exceptions import HTTPException
from werkzeug.security import check_password_hash, generate_password_hash

BASE = Path(__file__).resolve().parent
MEDIA_APP_CANDIDATES = [
    Path(os.environ.get('SHARED_APP_DIR', '')),
    Path('/shared_app'),
    BASE.parent.parent / '【20261228】R056影像作品媒体库_Qu805_V2.0/app',
]
for cand in MEDIA_APP_CANDIDATES:
    if cand and cand.is_dir() and str(cand) not in sys.path:
        sys.path.insert(0, str(cand))

from catalog import BASE_COURSES, COURSE_MODULES  # noqa: E402
from doc_indexer import (  # noqa: E402
    CATEGORIES,
    DOC_EXTS,
    extract_document_text,
    init_schema as _base_init_schema,
    now_iso,
    scan_sources,
    sha256_file,
    upsert_fts,
)
from doc_renderer import (  # noqa: E402
    can_pdf_render,
    convert_office_to_pdf,
    extract_docx_media,
    render_doc_preview,
    soffice_available,
)
from governance_center import find_near_duplicate_clusters, propose_virtual_merges  # noqa: E402
from naming_engine import build_folder_governance_map, propose_folder_segment, propose_name_and_tags  # noqa: E402
from pii_firewall import scan_library_pii, scan_text_for_pii  # noqa: E402
from qnap_auth import normalize_uid, valid_uid, verify_qnap_login  # noqa: E402

OVERLAY_VPN_NET = ipaddress.ip_network('100.64.0.0/10')
UPLOAD_MAX_BYTES = 128 * 1024 * 1024

ROOT_LABELS = {
    'college': '学院教学与评建共享库',
    'public': '学校与学院公共模板库',
    'upload': 'Web 新增与在线文档',
}

CAT_PRIORITY_SQL = """
CASE d.category
  WHEN '毕业论文（设计）规范与模板' THEN 1
  WHEN '期末考核与阅卷存档模板' THEN 2
  WHEN '培养方案与专业建设' THEN 3
  WHEN '课程大纲、教案与 AI+ 课程' THEN 4
  WHEN '实验实训与实验室管理制度' THEN 5
  WHEN '学校与学院官方通知制度' THEN 6
  WHEN '教学检查、教风与质量年报' THEN 7
  ELSE 9
END
"""


def init_schema(con):
    _base_init_schema(con)
    cols = {r[1] for r in con.execute('PRAGMA table_info(docs)').fetchall()}
    if 'pinned' not in cols:
        con.execute('ALTER TABLE docs ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0')
    if 'hidden' not in cols:
        con.execute('ALTER TABLE docs ADD COLUMN hidden INTEGER NOT NULL DEFAULT 0')
    if 'orig_title' not in cols:
        con.execute("ALTER TABLE docs ADD COLUMN orig_title TEXT NOT NULL DEFAULT ''")
    if 'keywords' not in cols:
        con.execute("ALTER TABLE docs ADD COLUMN keywords TEXT NOT NULL DEFAULT ''")
    if 'std_dir' not in cols:
        con.execute("ALTER TABLE docs ADD COLUMN std_dir TEXT NOT NULL DEFAULT ''")
    if 'sort_weight' not in cols:
        con.execute('ALTER TABLE docs ADD COLUMN sort_weight INTEGER NOT NULL DEFAULT 0')
    con.executescript("""
    CREATE TABLE IF NOT EXISTS naming_proposals(
      doc_id TEXT PRIMARY KEY,
      orig_filename TEXT NOT NULL,
      orig_title TEXT NOT NULL,
      proposed_title TEXT NOT NULL,
      proposed_filename TEXT NOT NULL,
      keywords TEXT NOT NULL DEFAULT '',
      confidence TEXT NOT NULL DEFAULT 'high',
      method TEXT NOT NULL DEFAULT 'rule',
      reason TEXT NOT NULL DEFAULT '',
      status TEXT NOT NULL DEFAULT 'pending',
      created TEXT NOT NULL,
      reviewed_at TEXT NOT NULL DEFAULT ''
    );
    CREATE INDEX IF NOT EXISTS idx_np_status ON naming_proposals(status);
    CREATE TABLE IF NOT EXISTS folder_proposals(
      orig_dir TEXT PRIMARY KEY,
      source_key TEXT NOT NULL,
      level INTEGER NOT NULL DEFAULT 1,
      orig_name TEXT NOT NULL,
      proposed_name TEXT NOT NULL,
      proposed_dir TEXT NOT NULL,
      doc_count INTEGER NOT NULL DEFAULT 0,
      confidence TEXT NOT NULL DEFAULT 'high',
      method TEXT NOT NULL DEFAULT 'rule',
      reason TEXT NOT NULL DEFAULT '',
      status TEXT NOT NULL DEFAULT 'pending',
      created TEXT NOT NULL,
      reviewed_at TEXT NOT NULL DEFAULT ''
    );
    CREATE INDEX IF NOT EXISTS idx_fp_status ON folder_proposals(status);
    CREATE TABLE IF NOT EXISTS pii_alerts(
      doc_id TEXT PRIMARY KEY,
      risk_level TEXT NOT NULL DEFAULT 'high',
      hit_types TEXT NOT NULL,
      hit_count INTEGER NOT NULL DEFAULT 0,
      masked_evidence TEXT NOT NULL DEFAULT '',
      prev_access_tier TEXT NOT NULL DEFAULT 'teacher',
      auto_locked INTEGER NOT NULL DEFAULT 1,
      status TEXT NOT NULL DEFAULT 'locked',
      detected_at TEXT NOT NULL,
      reviewed_at TEXT NOT NULL DEFAULT '',
      reviewed_by TEXT NOT NULL DEFAULT ''
    );
    CREATE INDEX IF NOT EXISTS idx_pii_status ON pii_alerts(status);
    """)
    con.commit()


def _orig_dir_of(rel_path):
    parts = [p for p in str(rel_path or '').split('/') if p]
    return '/'.join(parts[:-1]) if len(parts) > 1 else (parts[0] if parts else '')


def _effective_dir_of(rel_path, std_dir=''):
    sd = str(std_dir or '').strip().strip('/')
    return sd if sd else _orig_dir_of(rel_path)


def rebuild_docs_std_dir(con):
    """根据 folder_proposals 中已批准(approved)记录自顶向下重算全部文档的 std_dir 并同步 FTS 索引。"""
    approved = {
        r['orig_dir']: r['proposed_name']
        for r in con.execute("SELECT orig_dir, proposed_name FROM folder_proposals WHERE status='approved'").fetchall()
    }
    # Recompute proposed_dir for all folder_proposals based on approved ancestors
    all_fps = con.execute('SELECT orig_dir, orig_name, proposed_name, status FROM folder_proposals ORDER BY level ASC, orig_dir ASC').fetchall()
    resolved_dir = {}
    for fp in all_fps:
        od = fp['orig_dir']
        parts = od.split('/')
        parent = '/'.join(parts[:-1])
        parent_res = resolved_dir.get(parent, parent)
        eff_name = fp['proposed_name'] if fp['status'] == 'approved' else fp['orig_name']
        resolved_dir[od] = f'{parent_res}/{eff_name}' if parent_res else eff_name

    # Also update proposed_dir column so admin table reflects latest parent hierarchy
    for fp in all_fps:
        od = fp['orig_dir']
        parts = od.split('/')
        parent = '/'.join(parts[:-1])
        parent_res = resolved_dir.get(parent, parent)
        prop_full = f"{parent_res}/{fp['proposed_name']}" if parent_res else fp['proposed_name']
        con.execute('UPDATE folder_proposals SET proposed_dir=? WHERE orig_dir=?', (prop_full, od))

    updated = 0
    rows = con.execute(
        'SELECT id, rel_path, std_dir, title, orig_title, keywords, category, course_code, summary_note, extracted_text FROM docs'
    ).fetchall()
    for r in rows:
        od = _orig_dir_of(r['rel_path'])
        parts = od.split('/') if od else []
        if len(parts) <= 1:
            new_sd = od
        else:
            cur_segs = [parts[0]]
            acc = parts[0]
            for seg in parts[1:]:
                acc = f'{acc}/{seg}'
                cur_segs.append(approved.get(acc, seg))
            new_sd = '/'.join(cur_segs)
        if new_sd == od:
            new_sd = ''
        if (r['std_dir'] or '') != new_sd:
            con.execute('UPDATE docs SET std_dir=? WHERE id=?', (new_sd, r['id']))
            cname = (BASE_COURSES.get(r['course_code']) or {}).get('name', '')
            fts_title = f"{r['title']} {r['orig_title'] or ''} {r['keywords'] or ''}".strip()
            fts_path = f"{new_sd} {r['rel_path']}".strip() if new_sd else r['rel_path']
            upsert_fts(con, r['id'], fts_title, r['category'], r['course_code'], cname, fts_path, r['summary_note'], r['extracted_text'])
            updated += 1
    con.commit()
    return updated


def is_private_client(addr):
    if not addr:
        return False
    try:
        ip = ipaddress.ip_address(addr.split('%')[0])
        if getattr(ip, 'ipv4_mapped', None):
            ip = ip.ipv4_mapped
        return bool(ip.is_private or ip.is_loopback or ip.is_link_local or ip in OVERLAY_VPN_NET)
    except ValueError:
        return False


def require(ok, msg='操作超出当前权限', code=403):
    if not ok:
        abort(code, description=msg)


def safe_resolve(root, rel_path):
    root_r = Path(root).resolve()
    target = (root_r / rel_path).resolve()
    require(target == root_r or root_r in target.parents, '非法文件路径', 400)
    return target


def fmt_mtime_date(mtime_ns, fallback_iso=''):
    try:
        ns = int(mtime_ns or 0)
        if ns > 1_000_000_000_000_000:
            tz = datetime.timezone(datetime.timedelta(hours=8))
            return datetime.datetime.fromtimestamp(ns / 1e9, tz=tz).strftime('%Y-%m-%d')
    except Exception:
        pass
    return str(fallback_iso or '')[:10]


def build_snippet(text, query, max_len=190):
    if not text:
        return ''
    q_terms = [w for w in re.split(r'\s+', str(query or '').strip()) if w]
    if q_terms:
        low = text.lower()
        for w in q_terms:
            pos = low.find(w.lower())
            if pos >= 0:
                s = max(0, pos - 48)
                e = min(len(text), pos + len(w) + 120)
                prefix = '…' if s > 0 else ''
                suffix = '…' if e < len(text) else ''
                return (prefix + text[s:e].replace('\n', ' ') + suffix)[:max_len]
    return text.replace('\n', ' ')[:max_len]


def build_preview_lines(text, max_lines=4):
    if not text:
        return []
    lines = []
    for ln in text.split('\n'):
        s = ln.strip()
        if s:
            lines.append(s[:64])
        if len(lines) >= max_lines:
            break
    return lines


def format_bucket(ext):
    e = (ext or '').lower()
    if e in ('.docx', '.doc', '.wps', '.rtf'):
        return 'word'
    if e == '.pdf':
        return 'pdf'
    if e in ('.xlsx', '.xls', '.csv', '.et'):
        return 'excel'
    if e in ('.pptx', '.ppt'):
        return 'ppt'
    if e in ('.jpg', '.jpeg', '.png', '.webp', '.gif'):
        return 'image'
    return 'other'


def create_app(settings):
    state_dir = Path(settings['state']).resolve()
    uploads_dir = Path(settings['uploads']).resolve()
    cache_dir = state_dir / 'preview_cache'
    state_dir.mkdir(parents=True, exist_ok=True)
    uploads_dir.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)

    source_roots = {}
    for k, v in (settings.get('sources') or {}).items():
        if v and Path(v).is_dir():
            source_roots[k] = Path(v).resolve()

    mode = settings.get('mode', 'lan')
    demo = mode == 'demo'
    qnap_auth_url = (settings.get('qnap_auth_url') or '').strip()
    qnap_verify_tls = str(settings.get('qnap_verify_tls', '0')).lower() in ('1', 'true', 'yes')
    admin_users = {normalize_uid(x) for x in re.split(r'[,;\s]+', settings.get('admin_users') or '') if x.strip()}
    qnap_verifier = settings.get('qnap_verifier') or verify_qnap_login
    media_db_path = Path(settings.get('media_db') or '') if settings.get('media_db') else None
    agent_url = (settings.get('agent_url') or '').strip().rstrip('/')

    dbfile = state_dir / 'doclib.sqlite'
    sync_lock = threading.Lock()
    pdf_sem = threading.BoundedSemaphore(2)
    rate_lock = threading.Lock()
    attempts = defaultdict(deque)
    fake_pw = generate_password_hash(secrets.token_hex(16))

    def open_db():
        con = sqlite3.connect(str(dbfile), timeout=25)
        con.row_factory = sqlite3.Row
        con.execute('PRAGMA journal_mode=WAL')
        return con

    with open_db() as _c:
        init_schema(_c)
        if demo:
            now_s = now_iso()
            for uid, name, role in [
                ('teacher_demo', '林老师（任课教师）', 'teacher'),
                ('admin_demo', '孔老师（系统管理员）', 'admin'),
            ]:
                _c.execute(
                    'INSERT OR IGNORE INTO users(uid,display_name,role,source,pw_hash,disabled,created,last_login) VALUES(?,?,?,?,?,?,?,?)',
                    (uid, name, role, 'demo', '', 0, now_s, ''),
                )
            _c.commit()

    def db():
        if 'conn' not in g:
            g.conn = open_db()
        return g.conn

    def check_media_local_pw(uid, pw):
        if not media_db_path or not media_db_path.is_file():
            return None
        try:
            mc = sqlite3.connect(f'file:{media_db_path}?mode=ro', uri=True, timeout=5)
            mc.row_factory = sqlite3.Row
            row = mc.execute('SELECT uid,display_name,role,pw_hash,disabled FROM users WHERE uid=?', (uid,)).fetchone()
            mc.close()
            if not row:
                return None
            if row['disabled']:
                return {'disabled': True}
            if row['pw_hash']:
                return {
                    'has_local': True,
                    'ok': check_password_hash(row['pw_hash'], pw),
                    'role': row['role'],
                    'display_name': row['display_name'],
                }
            return {'has_local': False, 'role': row['role'], 'display_name': row['display_name']}
        except Exception:
            return None

    secret_file = state_dir / '.session_secret'
    if secret_file.is_file():
        sec_key = secret_file.read_bytes()
    else:
        sec_key = secrets.token_bytes(32)
        try:
            secret_file.write_bytes(sec_key)
            os.chmod(secret_file, 0o600)
        except OSError:
            pass

    app = Flask(__name__, template_folder=str(BASE / 'templates'), static_folder=str(BASE / 'static'))
    app.config.update(
        SECRET_KEY=sec_key,
        MAX_CONTENT_LENGTH=UPLOAD_MAX_BYTES + 2 * 1024 * 1024,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE='Lax',
        SESSION_COOKIE_NAME='doclib_session',
        PERMANENT_SESSION_LIFETIME=30 * 24 * 3600,
        SESSION_REFRESH_EACH_REQUEST=True,
    )

    @app.teardown_appcontext
    def _close_db(ex):
        c = g.pop('conn', None)
        if c is not None:
            c.close()

    @app.before_request
    def _gate():
        remote = request.remote_addr or ''
        require(is_private_client(remote), '仅允许校园内网或受控专网访问', 403)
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
            row = db().execute('SELECT uid,display_name,role,source,disabled FROM users WHERE uid=?', (g.uid,)).fetchone()
            if row and not row['disabled']:
                g.user = dict(row)
            else:
                session.clear()
                g.uid = None
        if request.path.startswith('/api/') and request.endpoint not in ('boot', 'login'):
            require(g.user is not None, '请先登录教师账号', 401)

    @app.after_request
    def _headers(resp):
        resp.headers.setdefault('X-Content-Type-Options', 'nosniff')
        resp.headers.setdefault('Referrer-Policy', 'same-origin')
        if request.endpoint in ('doc_inline', 'doc_pdf', 'doc_docx_media'):
            resp.headers['X-Frame-Options'] = 'SAMEORIGIN'
        else:
            resp.headers.setdefault('X-Frame-Options', 'DENY')
        if request.path.startswith('/static/'):
            if request.args.get('v'):
                resp.headers['Cache-Control'] = 'public, max-age=604800'
            else:
                resp.headers['Cache-Control'] = 'no-cache, must-revalidate'
        if (
            resp.status_code == 200
            and not resp.direct_passthrough
            and 'Content-Encoding' not in resp.headers
            and 'gzip' in (request.headers.get('Accept-Encoding') or '').lower()
            and request.endpoint not in ('doc_inline', 'doc_pdf', 'doc_download', 'doc_docx_media')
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
        return resp

    @app.errorhandler(HTTPException)
    def _http_err(e):
        msg = e.description if isinstance(e.description, str) and not e.description.isascii() else '请求不符合要求'
        return jsonify(error=msg), e.code

    def _visibility_clause(tier_filter='', include_hidden=False):
        is_admin = bool(g.user and g.user['role'] == 'admin')
        parts = []
        params = []
        if not (is_admin and include_hidden):
            parts.append('d.hidden=0')
        if not is_admin:
            parts.append("(d.access_tier='teacher' OR d.owner=?)")
            params.append(g.user['uid'])
        elif tier_filter in ('teacher', 'admin_only'):
            parts.append('d.access_tier=?')
            params.append(tier_filter)
        return (' AND '.join(parts) if parts else '1=1'), params

    @app.get('/')
    def index():
        return render_template('index.html')

    @app.get('/health')
    def health():
        n = db().execute('SELECT count(*) FROM docs').fetchone()[0]
        return jsonify(ok=True, version='3.5', mode=mode, docs_count=n, soffice=soffice_available())

    @app.get('/api/boot')
    def boot():
        if not session.get('csrf'):
            session['csrf'] = secrets.token_hex(16)
        is_admin = bool(g.user and g.user['role'] == 'admin')
        con = db()
        teacher_cnt = con.execute("SELECT count(*) FROM docs WHERE access_tier='teacher' AND hidden=0").fetchone()[0]
        if is_admin:
            total = con.execute('SELECT count(*) FROM docs WHERE hidden=0').fetchone()[0]
            admin_cnt = con.execute("SELECT count(*) FROM docs WHERE access_tier='admin_only' AND hidden=0").fetchone()[0]
            hidden_cnt = con.execute('SELECT count(*) FROM docs WHERE hidden=1').fetchone()[0]
            pii_locked_cnt = con.execute("SELECT count(*) FROM pii_alerts WHERE status='locked'").fetchone()[0]
        else:
            total = teacher_cnt
            admin_cnt = 0
            hidden_cnt = 0
            pii_locked_cnt = 0
        return jsonify(
            version='3.5',
            mode=mode,
            demo=demo,
            soffice=soffice_available(),
            qnap_auth=bool(qnap_auth_url),
            csrf=session['csrf'],
            user=g.user,
            categories=CATEGORIES if is_admin else [c for c in CATEGORIES if c != '受控评建与学工敏感档案'],
            courses=BASE_COURSES,
            course_modules=COURSE_MODULES,
            root_labels=ROOT_LABELS,
            stats={'visible_total': total, 'teacher_visible': teacher_cnt, 'admin_only': admin_cnt, 'hidden': hidden_cnt, 'pii_locked': pii_locked_cnt},
        )

    @app.post('/api/login')
    def login():
        p = request.get_json(silent=True) or {}
        uid = normalize_uid(str(p.get('uid') or '').strip())
        require(valid_uid(uid), '账号格式无效', 400)
        con = db()

        if demo:
            row = con.execute('SELECT * FROM users WHERE uid=? AND disabled=0', (uid,)).fetchone()
            require(row is not None, '请选择演示身份', 401)
            con.execute('UPDATE users SET last_login=? WHERE uid=?', (now_iso(), uid))
            con.commit()
            session.clear()
            session.permanent = True
            session.update(uid=uid, csrf=secrets.token_hex(16))
            return jsonify(ok=True)

        pw = str(p.get('password') or '')
        require(1 <= len(pw) <= 128, '请输入登录密码', 400)
        rk = f'{request.remote_addr}:{uid}'
        with rate_lock:
            now_m = time.monotonic()
            q = attempts[rk]
            while q and q[0] < now_m - 90:
                q.popleft()
            require(len(q) < 10, '登录尝试过于频繁，请稍后重试', 429)
            q.append(now_m)

        local_row = con.execute('SELECT * FROM users WHERE uid=?', (uid,)).fetchone()
        if local_row and local_row['disabled']:
            abort(403, description='该账号已被停用')

        authed = False
        auth_src = 'local'
        disp = uid
        qnap_admin = False

        media_info = check_media_local_pw(uid, pw)
        if media_info and media_info.get('disabled'):
            abort(403, description='该账号已被停用')
        if local_row and local_row['pw_hash']:
            authed = check_password_hash(local_row['pw_hash'], pw)
            auth_src = local_row['source']
            disp = local_row['display_name']
        elif media_info and media_info.get('has_local'):
            authed = bool(media_info.get('ok'))
            auth_src = 'qnap'
            disp = media_info.get('display_name') or uid
            qnap_admin = (media_info.get('role') == 'admin')
        elif qnap_auth_url:
            res = qnap_verifier(qnap_auth_url, uid, pw, verify_tls=qnap_verify_tls)
            if res.get('ok'):
                authed = True
                auth_src = 'qnap'
                disp = res.get('display_name') or uid
                qnap_admin = bool(res.get('is_admin'))
            elif not res.get('reachable'):
                abort(503, description='本地 NAS 账号认证暂不可达，请稍后重试')
        else:
            check_password_hash(fake_pw, pw)

        require(authed, '账号或密码错误，请使用原本地 NAS 账号密码登录', 401)
        now_s = now_iso()
        is_adm = (
            qnap_admin
            or uid in admin_users
            or bool(media_info and media_info.get('role') == 'admin')
            or bool(local_row and local_row['role'] == 'admin')
        )
        role = 'admin' if is_adm else 'teacher'
        if local_row is None:
            con.execute(
                'INSERT INTO users(uid,display_name,role,source,pw_hash,disabled,created,last_login) VALUES(?,?,?,?,?,?,?,?)',
                (uid, disp, role, auth_src, '', 0, now_s, now_s),
            )
        else:
            con.execute('UPDATE users SET role=?,last_login=? WHERE uid=?', (role, now_s, uid))
        con.commit()
        session.clear()
        session.permanent = True
        session.update(uid=uid, csrf=secrets.token_hex(16))
        return jsonify(ok=True)

    @app.post('/api/logout')
    def logout():
        session.clear()
        return jsonify(ok=True)

    def _resolve_doc_file(row):
        sk = row['source_key']
        rp = row['rel_path']
        if sk == 'upload':
            sub = rp[len('upload/'):] if rp.startswith('upload/') else rp
            return safe_resolve(uploads_dir, sub)
        root = source_roots.get(sk)
        require(root is not None, '文档源目录未挂载', 404)
        sub = rp[len(sk) + 1:] if rp.startswith(sk + '/') else rp
        return safe_resolve(root, sub)

    def _can_access(row):
        if g.user and g.user['role'] == 'admin':
            return True
        if row['hidden']:
            return False
        if row['access_tier'] == 'teacher':
            return True
        return bool(g.user and row['owner'] == g.user['uid'])

    @app.get('/api/overview')
    def overview():
        is_admin = bool(g.user and g.user['role'] == 'admin')
        tier = (request.args.get('tier') or '').strip()
        vis_sql, vis_params = _visibility_clause(tier, include_hidden=False)
        con = db()
        rows = con.execute(
            f"""SELECT id, rel_path, title, ext, doc_group, category, course_code, access_tier,
                       bytes, mtime_ns, text_len, sha256, updated, pinned
                FROM docs d WHERE {vis_sql}
                ORDER BY d.pinned DESC, {CAT_PRIORITY_SQL}, d.mtime_ns DESC, d.title ASC""",
            vis_params,
        ).fetchall()

        total = len(rows)
        docs_n = sum(1 for r in rows if r['doc_group'] == 'document')
        assets_n = total - docs_n
        fulltext_n = sum(1 for r in rows if (r['text_len'] or 0) > 0)
        course_bound_n = sum(1 for r in rows if r['course_code'] and r['course_code'] != 'C00')
        dup_groups = sum(1 for v in Counter(r['sha256'] for r in rows if r['sha256']).values() if v > 1)

        cat_counts = Counter()
        cat_samples = defaultdict(list)
        fmt_counts = Counter()
        course_counts = Counter()
        for r in rows:
            cat = r['category']
            cat_counts[cat] += 1
            if len(cat_samples[cat]) < 3 and r['doc_group'] == 'document':
                cat_samples[cat].append({'id': r['id'], 'title': r['title'], 'ext': r['ext'], 'mtime_date': fmt_mtime_date(r['mtime_ns'], r['updated'])})
            fmt_counts[format_bucket(r['ext'])] += 1
            cc = r['course_code'] or 'C00'
            if cc != 'C00':
                course_counts[cc] += 1

        allowed_cats = CATEGORIES if (is_admin and tier != 'teacher') else [c for c in CATEGORIES if c != '受控评建与学工敏感档案']
        return jsonify(
            metrics={
                'total': total,
                'documents': docs_n,
                'assets': assets_n,
                'fulltext': fulltext_n,
                'course_bound': course_bound_n,
                'covered_courses': len(course_counts),
                'total_courses': len([k for k in BASE_COURSES if k != 'C00']),
                'duplicate_groups': dup_groups,
                'teacher_visible': con.execute("SELECT count(*) FROM docs WHERE access_tier='teacher' AND hidden=0").fetchone()[0],
                'admin_only': con.execute("SELECT count(*) FROM docs WHERE access_tier='admin_only' AND hidden=0").fetchone()[0] if is_admin else 0,
            },
            categories=[{'name': c, 'count': cat_counts.get(c, 0), 'restricted': c == '受控评建与学工敏感档案', 'samples': cat_samples.get(c, [])} for c in allowed_cats],
            formats={k: fmt_counts.get(k, 0) for k in ('word', 'excel', 'pdf', 'ppt', 'image', 'other')},
            top_courses=[{'code': cc, 'name': (BASE_COURSES.get(cc) or {}).get('name', cc), 'count': cnt} for cc, cnt in course_counts.most_common(12)],
        )

    @app.get('/api/tree')
    def folder_tree():
        tier = (request.args.get('tier') or '').strip()
        vis_sql, vis_params = _visibility_clause(tier, include_hidden=False)
        rows = db().execute(f'SELECT rel_path, std_dir FROM docs d WHERE {vis_sql}', vis_params).fetchall()
        tree = {}
        for r in rows:
            eff_dir = _effective_dir_of(r['rel_path'], r['std_dir'])
            parts = [p for p in eff_dir.split('/') if p]
            if not parts:
                continue
            node = tree
            cur = ''
            for idx, seg in enumerate(parts[:12]):
                cur = seg if idx == 0 else f'{cur}/{seg}'
                if seg not in node:
                    node[seg] = {'name': ROOT_LABELS.get(seg, seg) if idx == 0 else seg, 'path': cur, 'count': 0, 'children': {}}
                node[seg]['count'] += 1
                node = node[seg]['children']

        def ser(dmap):
            out = [{'name': it['name'], 'path': it['path'], 'count': it['count'], 'children': ser(it['children'])} for it in dmap.values()]
            out.sort(key=lambda x: (-x['count'], x['name']))
            return out

        return jsonify(nodes=ser(tree), total=len(rows))

    @app.get('/api/courses/summary')
    def courses_summary():
        tier = (request.args.get('tier') or '').strip()
        vis_sql, vis_params = _visibility_clause(tier, include_hidden=False)
        rows = db().execute(
            f"SELECT course_code, category, count(*) AS n FROM docs d WHERE {vis_sql} AND course_code != 'C00' GROUP BY course_code, category",
            vis_params,
        ).fetchall()
        by_c = defaultdict(lambda: {'total': 0, 'syllabus': 0, 'exam': 0, 'other': 0})
        for r in rows:
            cc, cat, n = r['course_code'], r['category'], r['n']
            by_c[cc]['total'] += n
            if cat in ('课程大纲、教案与 AI+ 课程', '培养方案与专业建设', '实验实训与实验室管理制度'):
                by_c[cc]['syllabus'] += n
            elif cat in ('期末考核与阅卷存档模板', '毕业论文（设计）规范与模板'):
                by_c[cc]['exam'] += n
            else:
                by_c[cc]['other'] += n
        items = []
        for code, info in BASE_COURSES.items():
            if code == 'C00':
                continue
            st = by_c.get(code, {'total': 0, 'syllabus': 0, 'exam': 0, 'other': 0})
            items.append({'code': code, 'name': info.get('name', code), 'module': info.get('module', '未分模块'), 'aliases': info.get('aliases', []), **st})
        items.sort(key=lambda x: (-x['total'], x['code']))
        return jsonify(courses=items, modules=COURSE_MODULES)

    @app.get('/api/docs')
    def list_docs():
        is_admin = bool(g.user and g.user['role'] == 'admin')
        q = (request.args.get('q') or '').strip()
        cat = (request.args.get('category') or '').strip()
        course = (request.args.get('course') or '').strip().upper()
        ext_grp = (request.args.get('ext') or '').strip().lower()
        tier_filter = (request.args.get('tier') or '').strip()
        prefix = (request.args.get('prefix') or '').strip().strip('/')
        sort_by = (request.args.get('sort') or 'teaching').strip()
        dedup = request.args.get('dedup', '1') != '0'
        include_hidden = is_admin and request.args.get('include_hidden') == '1'
        only_hidden = is_admin and request.args.get('only_hidden') == '1'
        only_pinned = request.args.get('only_pinned') == '1'
        only_unbound = is_admin and request.args.get('only_unbound') == '1'
        page_num = max(1, int(request.args.get('page') or 1))
        page_size = min(100, max(12, int(request.args.get('page_size') or 36)))

        where, params = [], []
        vis_sql, vis_params = _visibility_clause(tier_filter, include_hidden=(include_hidden or only_hidden))
        where.append(vis_sql)
        params.extend(vis_params)
        if only_hidden:
            where.append('d.hidden=1')
        if only_pinned:
            where.append('d.pinned=1')
        if only_unbound:
            where.append("d.course_code='C00'")
        if cat and cat != 'all':
            where.append('d.category=?')
            params.append(cat)
        if course:
            where.append('d.course_code=?')
            params.append(course)
        if prefix:
            where.append('(d.std_dir = ? OR d.std_dir LIKE ? OR d.rel_path = ? OR d.rel_path LIKE ?)')
            params.extend([prefix, prefix + '/%', prefix, prefix + '/%'])
        if ext_grp == 'word':
            where.append("d.ext IN ('.docx','.doc','.wps','.rtf')")
        elif ext_grp == 'pdf':
            where.append("d.ext='.pdf'")
        elif ext_grp == 'excel':
            where.append("d.ext IN ('.xlsx','.xls','.csv','.et')")
        elif ext_grp == 'ppt':
            where.append("d.ext IN ('.pptx','.ppt')")
        elif ext_grp == 'image':
            where.append("d.ext IN ('.jpg','.jpeg','.png','.webp','.gif')")
        if q:
            like = f'%{q}%'
            where.append('(d.title LIKE ? OR d.orig_title LIKE ? OR d.keywords LIKE ? OR d.std_dir LIKE ? OR d.rel_path LIKE ? OR d.extracted_text LIKE ? OR d.summary_note LIKE ? OR d.course_code LIKE ?)')
            params.extend([like, like, like, like, like, like, like, like])

        if sort_by == 'mtime':
            order_sql = 'd.pinned DESC, d.sort_weight DESC, d.mtime_ns DESC, d.title ASC'
        elif sort_by == 'size':
            order_sql = 'd.pinned DESC, d.bytes DESC, d.title ASC'
        elif sort_by == 'title':
            order_sql = 'd.pinned DESC, d.title ASC'
        elif sort_by == 'version_first':
            order_sql = 'd.pinned DESC, d.sort_weight DESC, d.mtime_ns DESC, d.text_len DESC, d.title ASC'
        else:
            order_sql = (
                "d.pinned DESC, d.sort_weight DESC, CASE WHEN d.source_key='upload' THEN 0 ELSE 1 END, "
                "CASE WHEN d.access_tier='teacher' THEN 0 ELSE 1 END, "
                f"{CAT_PRIORITY_SQL}, d.mtime_ns DESC, d.title ASC"
            )

        con = db()
        rows = con.execute(
            f"""SELECT d.id, d.source_key, d.rel_path, d.std_dir, d.filename, d.title, d.ext, d.doc_group,
                       d.category, d.course_code, d.access_tier, d.owner, d.owner_name,
                       d.summary_note, d.bytes, d.mtime_ns, d.sha256, d.text_len, d.extracted_text,
                       d.updated, d.pinned, d.hidden
                FROM docs d WHERE {' AND '.join(where)} ORDER BY {order_sql} LIMIT 2500""",
            params,
        ).fetchall()

        sub_counter = Counter()
        p_depth = len(prefix.split('/')) if prefix else 0
        for r in rows:
            eff_dir = _effective_dir_of(r['rel_path'], r['std_dir'])
            parts = [p for p in eff_dir.split('/') if p]
            if len(parts) > p_depth:
                seg = parts[p_depth]
                sp = seg if not prefix else f'{prefix}/{seg}'
                sub_counter[(seg, sp)] += 1
        subfolders = [{'name': ROOT_LABELS.get(seg, seg) if p_depth == 0 else seg, 'path': sp, 'count': cnt} for (seg, sp), cnt in sub_counter.most_common(32)]

        dup_counts = Counter(r['sha256'] for r in rows if r['sha256'])
        out_rows, seen_sha = [], set()
        for r in rows:
            sha = r['sha256']
            if dedup and sha and sha in seen_sha:
                continue
            if sha:
                seen_sha.add(sha)
            out_rows.append(r)

        total = len(out_rows)
        start = (page_num - 1) * page_size
        items = []
        for r in out_rows[start:start + page_size]:
            cc = r['course_code'] or 'C00'
            eff_d = _effective_dir_of(r['rel_path'], r['std_dir'])
            orig_d = _orig_dir_of(r['rel_path'])
            items.append({
                'id': r['id'], 'source_key': r['source_key'], 'rel_path': r['rel_path'], 'std_dir': eff_d, 'orig_dir': orig_d, 'filename': r['filename'],
                'title': r['title'], 'ext': r['ext'], 'fmt': format_bucket(r['ext']), 'doc_group': r['doc_group'],
                'category': r['category'], 'course_code': cc, 'course_name': (BASE_COURSES.get(cc) or {}).get('name', ''),
                'access_tier': r['access_tier'], 'owner_name': r['owner_name'], 'summary_note': r['summary_note'],
                'bytes': r['bytes'], 'mtime_date': fmt_mtime_date(r['mtime_ns'], r['updated']),
                'text_len': r['text_len'], 'snippet': build_snippet(r['extracted_text'], q),
                'preview_lines': build_preview_lines(r['extracted_text']), 'dup_count': dup_counts.get(r['sha256'], 1),
                'pinned': bool(r['pinned']), 'hidden': bool(r['hidden']), 'updated': r['updated'],
                'can_edit': bool(is_admin or r['owner'] == g.user['uid']),
                'can_delete': bool(r['source_key'] == 'upload' and (is_admin or r['owner'] == g.user['uid'])),
            })

        cv_sql, cv_params = _visibility_clause(tier_filter, include_hidden=False)
        cat_counts = {row['category']: row['n'] for row in con.execute(f'SELECT category, count(*) AS n FROM docs d WHERE {cv_sql} GROUP BY category', cv_params)}
        return jsonify(items=items, total=total, page=page_num, page_size=page_size, cat_counts=cat_counts, subfolders=subfolders, prefix=prefix)

    @app.get('/api/docs/<doc_id>')
    def get_doc(doc_id):
        row = db().execute('SELECT * FROM docs WHERE id=?', (doc_id,)).fetchone()
        require(row is not None and _can_access(row), '文档不存在或无权限查看', 404)
        is_admin = g.user['role'] == 'admin'
        cc = row['course_code'] or 'C00'
        raw_content = None
        if row['source_key'] == 'upload' and row['ext'].lower() in ('.md', '.txt'):
            try:
                raw_content = _resolve_doc_file(row).read_text(encoding='utf-8', errors='replace')
            except Exception:
                raw_content = row['extracted_text']
        return jsonify(
            id=row['id'], source_key=row['source_key'], rel_path=row['rel_path'], filename=row['filename'],
            title=row['title'], ext=row['ext'], fmt=format_bucket(row['ext']), category=row['category'],
            course_code=cc, course_name=(BASE_COURSES.get(cc) or {}).get('name', ''),
            access_tier=row['access_tier'], summary_note=row['summary_note'], bytes=row['bytes'],
            mtime_date=fmt_mtime_date(row['mtime_ns'], row['updated']), pinned=bool(row['pinned']),
            hidden=bool(row['hidden']), raw_content=raw_content,
            can_edit=bool(is_admin or row['owner'] == g.user['uid']),
            can_delete=bool(row['source_key'] == 'upload' and (is_admin or row['owner'] == g.user['uid'])),
        )

    @app.get('/api/docs/<doc_id>/render')
    def doc_render(doc_id):
        row = db().execute('SELECT * FROM docs WHERE id=?', (doc_id,)).fetchone()
        require(row is not None and _can_access(row), '文档不存在或无权限查看', 404)
        fp = None
        try:
            fp = _resolve_doc_file(row)
        except Exception:
            fp = None
        preview = render_doc_preview(fp, row['ext'], row['extracted_text'])
        is_admin = g.user['role'] == 'admin'
        siblings = []
        if row['sha256']:
            for s in db().execute('SELECT id, rel_path, access_tier FROM docs WHERE sha256=? AND id!=? AND hidden=0', (row['sha256'], doc_id)):
                if is_admin or s['access_tier'] == 'teacher':
                    siblings.append({'id': s['id'], 'rel_path': s['rel_path']})
        cc = row['course_code'] or 'C00'
        ext_low = (row['ext'] or '').lower()
        pdf_ready = can_pdf_render(ext_low)
        cache_pdf = cache_dir / f"{row['id']}_{(row['sha256'] or 'nosha')[:12]}.pdf"
        default_mode = 'pdf' if (ext_low in ('.pdf', '.doc', '.ppt', '.pptx') and pdf_ready) else 'web'
        # Build right-hand Studio Inspector payload (5D completeness + governance receipt)
        con_ins = db()
        if cc != 'C00':
            c_rows = con_ins.execute(
                'SELECT title, category, rel_path FROM docs WHERE hidden=0 AND course_code=?', (cc,)
            ).fetchall()
            n_syl = n_les = n_exm = 0
            for cr in c_rows:
                txt_c = f"{cr['title'] or ''} {cr['category'] or ''} {cr['rel_path'] or ''}"
                if any(k in txt_c for k in ('大纲', '培养方案', '教学计划', '课程标准')):
                    n_syl += 1
                if any(k in txt_c for k in ('教案', '课件', '讲义', '进度表', '教学设计', 'PPT', 'ppt')):
                    n_les += 1
                if any(k in txt_c for k in ('考核', '试卷', '评分', '作业', '任务书', '毕业', '实验', '实训', '标准')):
                    n_exm += 1
            n_case = n_stu = 0
            m_db = Path(os.environ.get('MEDIALIB_STATE_DIR') or '/medialib_state') / 'medialib.sqlite'
            if m_db.is_file():
                try:
                    mcon = sqlite3.connect(f'file:{m_db}?mode=ro', uri=True, timeout=2.0)
                    for mr in mcon.execute(
                        "SELECT pool FROM works WHERE visibility_state!='deleted' AND (course=? OR reuse_courses LIKE ?)",
                        (cc, f'%{cc}%'),
                    ):
                        if mr[0] in ('teaching_case', 'teacher', 'classic'):
                            n_case += 1
                        elif mr[0] == 'student':
                            n_stu += 1
                    mcon.close()
                except Exception:
                    pass
            dims = [
                {'label': '01 教学大纲', 'count': n_syl, 'ok': n_syl > 0},
                {'label': '02 教案与课件', 'count': n_les, 'ok': n_les > 0},
                {'label': '03 考核与评分模板', 'count': n_exm, 'ok': n_exm > 0},
                {'label': '04 课堂示例视频', 'count': n_case, 'ok': n_case > 0},
                {'label': '05 学生结课作品', 'count': n_stu, 'ok': n_stu > 0},
            ]
            course_5d = {
                'mode': 'course',
                'course_code': cc,
                'course_name': (BASE_COURSES.get(cc) or {}).get('name', ''),
                'ready_count': sum(1 for x in dims if x['ok']),
                'total_dims': 5,
                'dims': dims,
            }
        else:
            cat_cnt = con_ins.execute(
                'SELECT COUNT(*) FROM docs WHERE hidden=0 AND category=?', (row['category'],)
            ).fetchone()[0]
            dims = [
                {'label': '01 全文检索索引 (FTS5)', 'count': row['text_len'] or 0, 'ok': bool((row['text_len'] or 0) > 0)},
                {'label': '02 双引擎原版版式支持', 'count': 1 if pdf_ready else 0, 'ok': bool(pdf_ready or ext_low == '.pdf')},
                {'label': '03 同专题在馆档案数', 'count': cat_cnt, 'ok': cat_cnt > 0},
                {'label': '04 共享盘只读无损映射', 'count': 1, 'ok': True},
                {'label': '05 隐私与密级分级管控', 'count': 1, 'ok': True},
            ]
            course_5d = {
                'mode': 'general',
                'course_code': 'C00',
                'course_name': row['category'] or '院级通用档案',
                'ready_count': sum(1 for x in dims if x['ok']),
                'total_dims': 5,
                'dims': dims,
            }

        pii_row = con_ins.execute(
            'SELECT risk_level, hit_types, status, masked_evidence FROM pii_alerts WHERE doc_id=?', (doc_id,)
        ).fetchone()
        if pii_row and pii_row['status'] != 'released':
            pii_info = {
                'clean': False,
                'status': pii_row['status'],
                'risk_level': pii_row['risk_level'],
                'hit_types': pii_row['hit_types'],
                'summary': f"命中敏感类型：{pii_row['hit_types']}（已受控保护）",
            }
        else:
            pii_info = {'clean': True, 'status': 'clean', 'summary': '零身份证号 / 零学生手机号敏感暴露'}

        core_tok = re.sub(r'【[^】]*】|\[[^\]]*\]|[\s_\-—()（）\.]+', '', row['title'] or '')[:8]
        rel_vers = 0
        if len(core_tok) >= 4:
            for vr in con_ins.execute(
                'SELECT id, title FROM docs WHERE hidden=0 AND id!=? AND category=? LIMIT 300',
                (doc_id, row['category']),
            ):
                vt = re.sub(r'【[^】]*】|\[[^\]]*\]|[\s_\-—()（）\.]+', '', vr['title'] or '')
                if core_tok in vt:
                    rel_vers += 1

        return jsonify(
            doc={
                'id': row['id'], 'source_key': row['source_key'], 'rel_path': row['rel_path'],
                'std_dir': _effective_dir_of(row['rel_path'], row['std_dir']), 'orig_dir': _orig_dir_of(row['rel_path']),
                'filename': row['filename'],
                'title': row['title'], 'orig_title': row['orig_title'], 'keywords': row['keywords'],
                'ext': row['ext'], 'fmt': format_bucket(row['ext']), 'category': row['category'],
                'course_code': cc, 'course_name': (BASE_COURSES.get(cc) or {}).get('name', ''),
                'access_tier': row['access_tier'], 'summary_note': row['summary_note'], 'bytes': row['bytes'],
                'mtime_date': fmt_mtime_date(row['mtime_ns'], row['updated']), 'pinned': bool(row['pinned']),
                'hidden': bool(row['hidden']), 'siblings': siblings,
                'can_pdf_render': pdf_ready, 'pdf_cached': bool(ext_low == '.pdf' or (cache_pdf.is_file() and cache_pdf.stat().st_size > 512)),
                'default_mode': default_mode,
                'can_edit_body': bool(row['source_key'] == 'upload' and ext_low in ('.md', '.txt') and (is_admin or row['owner'] == g.user['uid'])),
                'can_edit': bool(is_admin or row['owner'] == g.user['uid']),
                'can_delete': bool(row['source_key'] == 'upload' and (is_admin or row['owner'] == g.user['uid'])),
            },
            preview=preview,
            inspector={
                'course_5d': course_5d,
                'governance': {
                    'pii': pii_info,
                    'same_hash_dups': len(siblings),
                    'related_versions': rel_vers,
                },
            },
        )

    @app.get('/api/docs/<doc_id>/pdf')
    def doc_pdf(doc_id):
        row = db().execute('SELECT * FROM docs WHERE id=?', (doc_id,)).fetchone()
        require(row is not None and _can_access(row), '文档不存在或无权预览', 404)
        fp = _resolve_doc_file(row)
        require(fp.is_file(), '原文件不存在', 404)
        ext_low = (row['ext'] or '').lower()
        if ext_low == '.pdf':
            return send_file(fp, mimetype='application/pdf', as_attachment=False, download_name=row['filename'])
        require(can_pdf_render(ext_low), '该文档类型不支持版式 PDF 渲染', 400)
        cache_pdf = cache_dir / f"{row['id']}_{(row['sha256'] or 'nosha')[:12]}.pdf"
        try:
            out_pdf = convert_office_to_pdf(fp, cache_pdf, pdf_sem, timeout=45)
        except Exception as exc:
            abort(500, description=str(exc))
        return send_file(out_pdf, mimetype='application/pdf', as_attachment=False, download_name=f"{row['title']}.pdf")

    @app.get('/api/docs/<doc_id>/docx_media/<media_name>')
    def doc_docx_media(doc_id, media_name):
        row = db().execute('SELECT * FROM docs WHERE id=?', (doc_id,)).fetchone()
        require(row is not None and _can_access(row), '无权访问该内嵌图片', 404)
        require((row['ext'] or '').lower() == '.docx', '仅支持 Word 内嵌图', 400)
        fp = _resolve_doc_file(row)
        require(fp.is_file(), '原文件不存在', 404)
        data = extract_docx_media(fp, media_name)
        require(data is not None, '图片不存在或名称非法', 404)
        mime = mimetypes.guess_type(media_name)[0] or 'image/png'
        return send_file(io.BytesIO(data), mimetype=mime, as_attachment=False)

    @app.get('/api/docs/<doc_id>/download')
    def doc_download(doc_id):
        row = db().execute('SELECT * FROM docs WHERE id=?', (doc_id,)).fetchone()
        require(row is not None and _can_access(row), '文档不存在或无权下载', 404)
        fp = _resolve_doc_file(row)
        require(fp.is_file(), '原文件已不存在', 404)
        dl_name = f"{row['title']}{row['ext']}" if (row['orig_title'] and row['title'] != row['orig_title']) else row['filename']
        return send_file(fp, as_attachment=True, download_name=dl_name)

    @app.post('/api/docs/suggest_name')
    def suggest_name():
        f = request.files.get('file')
        require(f is not None and bool(f.filename), '请选择要分析的文档文件', 400)
        orig_name = Path(f.filename).name
        ext = Path(orig_name).suffix.lower()
        extracted = ''
        tmp_f = None
        try:
            if ext in DOC_EXTS:
                fd_num, tmp_p = tempfile.mkstemp(suffix=ext, prefix='doc_sug_')
                os.close(fd_num)
                tmp_f = Path(tmp_p)
                f.save(str(tmp_f))
                if tmp_f.stat().st_size <= 24 * 1024 * 1024:
                    extracted = extract_document_text(tmp_f, ext)[:1800]
        except Exception:
            extracted = ''
        finally:
            if tmp_f:
                tmp_f.unlink(missing_ok=True)

        if agent_url:
            try:
                req = urllib.request.Request(
                    f'{agent_url}/suggest',
                    data=json.dumps({'filename': orig_name, 'ext': ext, 'extracted_text': extracted, 'rel_path': f'upload/{orig_name}'}).encode('utf-8'),
                    headers={'Content-Type': 'application/json'},
                )
                with urllib.request.urlopen(req, timeout=4.0) as resp:
                    j = json.loads(resp.read().decode('utf-8'))
                    if j.get('ok'):
                        return jsonify(**j)
            except Exception:
                pass
        res = propose_name_and_tags(orig_name, f'upload/{orig_name}', ext, extracted, 0, BASE_COURSES, 'upload')
        res['method'] = 'rule'
        return jsonify(ok=True, **res)

    @app.get('/api/docs/<doc_id>/inline')
    def doc_inline(doc_id):
        row = db().execute('SELECT * FROM docs WHERE id=?', (doc_id,)).fetchone()
        require(row is not None and _can_access(row), '文档不存在或无权预览', 404)
        fp = _resolve_doc_file(row)
        require(fp.is_file(), '原文件已不存在', 404)
        mime = 'application/pdf' if row['ext'] == '.pdf' else (mimetypes.guess_type(row['filename'])[0] or 'application/octet-stream')
        return send_file(fp, mimetype=mime, as_attachment=False, download_name=row['filename'])

    @app.post('/api/docs/upload')
    def upload_doc():
        f = request.files.get('file')
        require(f is not None and bool(f.filename), '请选择要上传的文档文件', 400)
        orig_name = Path(f.filename).name
        ext = Path(orig_name).suffix.lower()
        require(ext in DOC_EXTS, f'暂不支持该扩展名（{ext or "无"}）', 400)
        title = (request.form.get('title') or Path(orig_name).stem).strip()[:140]
        category = (request.form.get('category') or '课程大纲、教案与 AI+ 课程').strip()
        if category not in CATEGORIES:
            category = '课程大纲、教案与 AI+ 课程'
        course_code = (request.form.get('course_code') or 'C00').strip().upper()
        if course_code not in BASE_COURSES:
            course_code = 'C00'
        summary_note = (request.form.get('summary_note') or '').strip()[:400]
        access_tier = (request.form.get('access_tier') or 'teacher').strip()
        if access_tier not in ('teacher', 'admin_only'):
            access_tier = 'teacher'

        doc_id = 'UP-' + datetime.datetime.now().strftime('%Y%m%d') + '-' + secrets.token_hex(3).upper()
        safe_stem = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', '_', Path(orig_name).stem).strip('._ ') or doc_id
        save_name = f'{doc_id}_{safe_stem[:60]}{ext}'
        dst = uploads_dir / save_name
        f.save(str(dst))
        st = dst.stat()
        if st.st_size > UPLOAD_MAX_BYTES:
            dst.unlink(missing_ok=True)
            abort(413, description='单份文档超出 128 MiB 上限')

        extracted = extract_document_text(dst, ext)
        sha = sha256_file(dst)
        now_s = now_iso()
        rel_key = f'upload/{save_name}'
        sug = propose_name_and_tags(orig_name, rel_key, ext, extracted, st.st_mtime_ns, BASE_COURSES, 'upload')
        kw_str = sug.get('keywords_str', '')

        # 敏感隐私（PII）自动锁定防火墙：实时拦截身份证号、手机号名单、未脱敏成绩单/选票
        pii_res = scan_text_for_pii(extracted, orig_name, title, summary_note)
        prev_tier = access_tier
        pii_locked = False
        if pii_res['has_pii']:
            access_tier = 'admin_only'
            pii_locked = True

        con = db()
        con.execute(
            """INSERT INTO docs(id,source_key,rel_path,filename,title,ext,doc_group,category,course_code,
               access_tier,owner,owner_name,summary_note,bytes,mtime_ns,sha256,text_len,extracted_text,
               manual_override,pinned,hidden,orig_title,keywords,created,updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (doc_id, 'upload', rel_key, orig_name, title, ext, 'document', category, course_code,
             access_tier, g.user['uid'], g.user['display_name'], summary_note, st.st_size, st.st_mtime_ns,
             sha, len(extracted), extracted, 1, 0, 0, Path(orig_name).stem, kw_str, now_s, now_s),
        )
        if pii_locked:
            con.execute(
                """INSERT OR REPLACE INTO pii_alerts(
                   doc_id, risk_level, hit_types, hit_count, masked_evidence,
                   prev_access_tier, auto_locked, status, detected_at, reviewed_at, reviewed_by
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (doc_id, pii_res['risk_level'], '、'.join(pii_res['hit_types']), pii_res['hit_count'],
                 pii_res['masked_evidence'], prev_tier, 1, 'locked', now_s, '', ''),
            )
        upsert_fts(con, doc_id, f'{title} {Path(orig_name).stem} {kw_str}', category, course_code, (BASE_COURSES.get(course_code) or {}).get('name', ''), rel_key, summary_note, extracted)
        con.commit()
        return jsonify(ok=True, id=doc_id, text_len=len(extracted), access_tier=access_tier, pii_locked=pii_locked, pii_summary=pii_res.get('summary', ''))

    @app.post('/api/admin/docs/create_online')
    def admin_create_online():
        require(g.user['role'] == 'admin', '仅管理员可在线新建文档', 403)
        p = request.get_json(silent=True) or {}
        title = str(p.get('title') or '').strip()[:140]
        content = str(p.get('content') or '').strip()
        require(bool(title) and bool(content), '请填写文档标题与正文内容', 400)
        cat = str(p.get('category') or '学校与学院官方通知制度').strip()
        if cat not in CATEGORIES:
            cat = '学校与学院官方通知制度'
        cc = str(p.get('course_code') or 'C00').strip().upper()
        if cc not in BASE_COURSES:
            cc = 'C00'
        tier = str(p.get('access_tier') or 'teacher').strip()
        if tier not in ('teacher', 'admin_only'):
            tier = 'teacher'
        pinned = 1 if p.get('pinned') else 0
        snote = str(p.get('summary_note') or '').strip()[:400]
        pii_res = scan_text_for_pii(content, f'{title}.md', title, snote)
        prev_tier = tier
        pii_locked = False
        if pii_res['has_pii']:
            tier = 'admin_only'
            pii_locked = True

        doc_id = 'MD-' + datetime.datetime.now().strftime('%Y%m%d') + '-' + secrets.token_hex(3).upper()
        safe_stem = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', '_', title).strip('._ ') or doc_id
        save_name = f'{doc_id}_{safe_stem[:50]}.md'
        dst = uploads_dir / save_name
        dst.write_text(content, encoding='utf-8')
        st = dst.stat()
        sha = sha256_file(dst)
        now_s = now_iso()
        rel_key = f'upload/{save_name}'
        con = db()
        con.execute(
            """INSERT INTO docs(id,source_key,rel_path,filename,title,ext,doc_group,category,course_code,
               access_tier,owner,owner_name,summary_note,bytes,mtime_ns,sha256,text_len,extracted_text,
               manual_override,pinned,hidden,created,updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (doc_id, 'upload', rel_key, f'{title}.md', title, '.md', 'document', cat, cc,
             tier, g.user['uid'], g.user['display_name'], snote, st.st_size, st.st_mtime_ns,
             sha, len(content), content[:24000], 1, pinned, 0, now_s, now_s),
        )
        if pii_locked:
            con.execute(
                """INSERT OR REPLACE INTO pii_alerts(
                   doc_id, risk_level, hit_types, hit_count, masked_evidence,
                   prev_access_tier, auto_locked, status, detected_at, reviewed_at, reviewed_by
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (doc_id, pii_res['risk_level'], '、'.join(pii_res['hit_types']), pii_res['hit_count'],
                 pii_res['masked_evidence'], prev_tier, 1, 'locked', now_s, '', ''),
            )
        upsert_fts(con, doc_id, title, cat, cc, (BASE_COURSES.get(cc) or {}).get('name', ''), rel_key, snote, content[:24000])
        con.commit()
        return jsonify(ok=True, id=doc_id, access_tier=tier, pii_locked=pii_locked, pii_summary=pii_res.get('summary', ''))

    @app.patch('/api/docs/<doc_id>')
    def update_doc(doc_id):
        con = db()
        row = con.execute('SELECT * FROM docs WHERE id=?', (doc_id,)).fetchone()
        require(row is not None, '文档不存在', 404)
        is_admin = g.user['role'] == 'admin'
        require(is_admin or row['owner'] == g.user['uid'], '仅管理员或上传者可编辑', 403)
        p = request.get_json(silent=True) or {}
        title = str(p.get('title') or row['title']).strip()[:140] or row['title']
        cat = str(p.get('category') or row['category']).strip()
        if cat not in CATEGORIES:
            cat = row['category']
        cc = str(p.get('course_code') or row['course_code']).strip().upper()
        if cc not in BASE_COURSES:
            cc = 'C00'
        tier = str(p.get('access_tier') or row['access_tier']).strip()
        if tier not in ('teacher', 'admin_only') or (not is_admin and row['source_key'] != 'upload'):
            tier = row['access_tier']
        snote = str(p.get('summary_note') if 'summary_note' in p else row['summary_note']).strip()[:400]
        pinned = (1 if p['pinned'] else 0) if (is_admin and 'pinned' in p) else row['pinned']
        hidden = (1 if p['hidden'] else 0) if (is_admin and 'hidden' in p) else row['hidden']

        extracted = row['extracted_text']
        sz = row['bytes']
        sha = row['sha256']
        if 'raw_content' in p and row['source_key'] == 'upload' and (row['ext'] or '').lower() in ('.md', '.txt'):
            new_body = str(p.get('raw_content') or '')
            fp = _resolve_doc_file(row)
            fp.write_text(new_body, encoding='utf-8')
            sz = fp.stat().st_size
            sha = sha256_file(fp)
            extracted = new_body[:24000]

        now_s = now_iso()
        con.execute(
            """UPDATE docs SET title=?,category=?,course_code=?,access_tier=?,summary_note=?,
               pinned=?,hidden=?,bytes=?,sha256=?,text_len=?,extracted_text=?,manual_override=1,updated=? WHERE id=?""",
            (title, cat, cc, tier, snote, pinned, hidden, sz, sha, len(extracted), extracted, now_s, doc_id),
        )
        upsert_fts(con, doc_id, title, cat, cc, (BASE_COURSES.get(cc) or {}).get('name', ''), row['rel_path'], snote, extracted)
        con.commit()
        return jsonify(ok=True)

    @app.delete('/api/docs/<doc_id>')
    def delete_doc(doc_id):
        con = db()
        row = con.execute('SELECT * FROM docs WHERE id=?', (doc_id,)).fetchone()
        require(row is not None, '文档不存在', 404)
        require(row['source_key'] == 'upload', '共享盘只读索引文档不可在 Web 端物理删除，可使用「前台隐藏」', 403)
        require(g.user['role'] == 'admin' or row['owner'] == g.user['uid'], '无权删除该文档', 403)
        _resolve_doc_file(row).unlink(missing_ok=True)
        con.execute('DELETE FROM docs WHERE id=?', (doc_id,))
        con.execute('DELETE FROM docs_fts WHERE doc_id=?', (doc_id,))
        con.commit()
        return jsonify(ok=True)

    # ==================== 管理员四合一后台接口 ====================
    @app.get('/api/admin/folders')
    def admin_folders():
        require(g.user['role'] == 'admin', '仅管理员可访问目录治理台', 403)
        rows = db().execute('SELECT rel_path, std_dir, access_tier, hidden, category FROM docs').fetchall()
        fmap = defaultdict(lambda: {'total': 0, 'teacher': 0, 'admin_only': 0, 'hidden': 0, 'cats': Counter(), 'orig_sample': ''})
        for r in rows:
            eff = _effective_dir_of(r['rel_path'], r['std_dir'])
            orig_d = _orig_dir_of(r['rel_path'])
            parts = [p for p in eff.split('/') if p]
            if len(parts) < 2:
                continue
            for depth in (2, 3):
                if len(parts) >= depth:
                    fp = '/'.join(parts[:depth])
                    st = fmap[fp]
                    st['total'] += 1
                    if not st['orig_sample']:
                        op = [p for p in orig_d.split('/') if p]
                        st['orig_sample'] = '/'.join(op[:depth]) if len(op) >= depth else orig_d
                    if r['hidden']:
                        st['hidden'] += 1
                    elif r['access_tier'] == 'teacher':
                        st['teacher'] += 1
                    else:
                        st['admin_only'] += 1
                    st['cats'][r['category']] += 1
        out = []
        for fp, st in fmap.items():
            segs = fp.split('/')
            top_cat = st['cats'].most_common(1)[0][0] if st['cats'] else ''
            out.append({
                'path': fp,
                'orig_path': st['orig_sample'],
                'root_label': ROOT_LABELS.get(segs[0], segs[0]),
                'label': ' / '.join(segs[1:]),
                'depth': len(segs),
                'total': st['total'],
                'teacher_cnt': st['teacher'],
                'admin_cnt': st['admin_only'],
                'hidden_cnt': st['hidden'],
                'top_category': top_cat,
            })
        out.sort(key=lambda x: (-x['total'], x['path']))
        return jsonify(folders=out[:120])

    @app.get('/api/admin/folder_proposals')
    def admin_folder_proposals():
        require(g.user['role'] == 'admin', '仅管理员可查看文件夹治理台', 403)
        status = (request.args.get('status') or 'all').strip()
        method = (request.args.get('method') or '').strip()
        q = (request.args.get('q') or '').strip()
        page_num = max(1, int(request.args.get('page') or 1))
        page_size = min(100, max(15, int(request.args.get('page_size') or 40)))
        con = db()
        where, params = [], []
        if status and status != 'all':
            where.append('status=?')
            params.append(status)
        if method in ('rule', 'llm'):
            where.append('method=?')
            params.append(method)
        if q:
            like = f'%{q}%'
            where.append('(orig_dir LIKE ? OR orig_name LIKE ? OR proposed_name LIKE ? OR proposed_dir LIKE ? OR reason LIKE ?)')
            params.extend([like, like, like, like, like])
        wsql = (' WHERE ' + ' AND '.join(where)) if where else ''
        total = con.execute(f'SELECT count(*) FROM folder_proposals{wsql}', params).fetchone()[0]
        rows = con.execute(
            f'SELECT * FROM folder_proposals{wsql} ORDER BY level ASC, doc_count DESC, orig_dir ASC LIMIT ? OFFSET ?',
            params + [page_size, (page_num - 1) * page_size],
        ).fetchall()
        counts = {r['status']: r['n'] for r in con.execute('SELECT status, count(*) AS n FROM folder_proposals GROUP BY status')}
        llm_n = con.execute("SELECT count(*) FROM folder_proposals WHERE method='llm'").fetchone()[0]
        changed_n = con.execute('SELECT count(*) FROM folder_proposals WHERE orig_name != proposed_name').fetchone()[0]
        return jsonify(
            items=[dict(r) for r in rows],
            total=total,
            page=page_num,
            page_size=page_size,
            summary={
                'total': sum(counts.values()),
                'pending': counts.get('pending', 0),
                'approved': counts.get('approved', 0),
                'ignored': counts.get('ignored', 0),
                'llm_refined': llm_n,
                'changed': changed_n,
            },
        )

    @app.post('/api/admin/folder_proposals/decide')
    def admin_folder_proposals_decide():
        require(g.user['role'] == 'admin', '仅管理员可审批文件夹治理', 403)
        p = request.get_json(silent=True) or {}
        action = str(p.get('action') or '').strip()
        require(action in ('approve', 'ignore', 'revert'), '无效审批动作', 400)
        con = db()
        now_s = now_iso()
        affected = 0
        if p.get('approve_all') and action == 'approve':
            cur = con.execute("UPDATE folder_proposals SET status='approved', reviewed_at=? WHERE status='pending'", (now_s,))
            affected = cur.rowcount
        else:
            items = p.get('items') or []
            for it in items:
                od = str(it.get('orig_dir') or '').strip()
                if not od:
                    continue
                if action == 'approve':
                    custom = str(it.get('custom_name') or '').strip()[:64]
                    if custom:
                        con.execute(
                            "UPDATE folder_proposals SET proposed_name=?, status='approved', reviewed_at=? WHERE orig_dir=?",
                            (custom, now_s, od),
                        )
                    else:
                        con.execute(
                            "UPDATE folder_proposals SET status='approved', reviewed_at=? WHERE orig_dir=?",
                            (now_s, od),
                        )
                elif action == 'ignore':
                    con.execute("UPDATE folder_proposals SET status='ignored', reviewed_at=? WHERE orig_dir=?", (now_s, od))
                elif action == 'revert':
                    con.execute("UPDATE folder_proposals SET status='pending', reviewed_at='' WHERE orig_dir=?", (od,))
                affected += 1
        con.commit()
        docs_updated = rebuild_docs_std_dir(con)
        return jsonify(ok=True, affected=affected, docs_updated=docs_updated)

    @app.get('/api/admin/folder_proposals/export_csv')
    def admin_folder_proposals_export_csv():
        require(g.user['role'] == 'admin', '仅管理员可导出文件夹治理台账', 403)
        rows = db().execute('SELECT * FROM folder_proposals ORDER BY level ASC, doc_count DESC, orig_dir ASC').fetchall()
        buf = io.StringIO()
        buf.write('\ufeff')
        w = csv.writer(buf)
        w.writerow(['层级', '审批状态', '治理引擎', '包含文档数', '本地 NAS 原目录路径', '原目录名', '规范目录名', '规范完整路径', '治理依据'])
        for r in rows:
            w.writerow([
                f"L{r['level']}", r['status'], r['method'], r['doc_count'],
                r['orig_dir'], r['orig_name'], r['proposed_name'], r['proposed_dir'], r['reason'],
            ])
        return Response(
            buf.getvalue().encode('utf-8'),
            mimetype='text/csv; charset=utf-8',
            headers={'Content-Disposition': 'attachment; filename="folder_naming_governance.csv"'},
        )

    @app.post('/api/admin/batch')
    def admin_batch():
        require(g.user['role'] == 'admin', '仅管理员可执行批量调整', 403)
        p = request.get_json(silent=True) or {}
        doc_ids = [str(x).strip() for x in (p.get('doc_ids') or []) if str(x).strip()]
        folder_prefix = str(p.get('folder_prefix') or '').strip().strip('/')
        require(bool(doc_ids) or bool(folder_prefix), '请指定待操作的文档或目录', 400)

        sets, vals = ['manual_override=1', 'updated=?'], [now_iso()]
        if 'access_tier' in p and p['access_tier'] in ('teacher', 'admin_only'):
            sets.append('access_tier=?')
            vals.append(p['access_tier'])
        if 'category' in p and p['category'] in CATEGORIES:
            sets.append('category=?')
            vals.append(p['category'])
        if 'course_code' in p and str(p['course_code']).upper() in BASE_COURSES:
            sets.append('course_code=?')
            vals.append(str(p['course_code']).upper())
        if 'pinned' in p:
            sets.append('pinned=?')
            vals.append(1 if p['pinned'] else 0)
        if 'hidden' in p:
            sets.append('hidden=?')
            vals.append(1 if p['hidden'] else 0)
        if 'sort_weight' in p:
            sets.append('sort_weight=?')
            vals.append(max(-100, min(1000, int(p['sort_weight'] or 0))))
        require(len(sets) > 2, '未指定任何有效修改字段', 400)

        con = db()
        if doc_ids:
            ph = ','.join('?' for _ in doc_ids)
            cur = con.execute(f'UPDATE docs SET {", ".join(sets)} WHERE id IN ({ph})', vals + doc_ids)
        else:
            cur = con.execute(
                f'UPDATE docs SET {", ".join(sets)} WHERE std_dir=? OR std_dir LIKE ? OR rel_path=? OR rel_path LIKE ?',
                vals + [folder_prefix, folder_prefix + '/%', folder_prefix, folder_prefix + '/%'],
            )
        con.commit()
        return jsonify(ok=True, affected=cur.rowcount)

    @app.get('/api/admin/users')
    def admin_users_list():
        require(g.user['role'] == 'admin', '仅管理员可查看账号台账', 403)
        rows = db().execute('SELECT uid, display_name, role, source, disabled, created, last_login, (pw_hash != "") AS has_local_pw FROM users ORDER BY role ASC, last_login DESC').fetchall()
        return jsonify(users=[dict(r) for r in rows])

    @app.post('/api/admin/users')
    def admin_users_update():
        require(g.user['role'] == 'admin', '仅管理员可调整账号权限', 403)
        p = request.get_json(silent=True) or {}
        uid = normalize_uid(str(p.get('uid') or '').strip())
        require(valid_uid(uid), '账号格式无效', 400)
        con = db()
        row = con.execute('SELECT * FROM users WHERE uid=?', (uid,)).fetchone()
        role = str(p.get('role') or (row['role'] if row else 'teacher')).strip()
        if role not in ('admin', 'teacher'):
            role = 'teacher'
        disabled = 1 if p.get('disabled') else 0
        if uid == g.user['uid']:
            require(role == 'admin' and disabled == 0, '为防止误锁系统，不可降级或停用当前登录管理员自身', 400)
        new_pw = str(p.get('password') or '').strip()
        disp = str(p.get('display_name') or (row['display_name'] if row else uid)).strip()[:40] or uid
        now_s = now_iso()
        if row is None:
            pw_h = generate_password_hash(new_pw) if new_pw else ''
            con.execute(
                'INSERT INTO users(uid,display_name,role,source,pw_hash,disabled,created,last_login) VALUES(?,?,?,?,?,?,?,?)',
                (uid, disp, role, 'local', pw_h, disabled, now_s, ''),
            )
        else:
            pw_h = generate_password_hash(new_pw) if new_pw else row['pw_hash']
            con.execute('UPDATE users SET display_name=?,role=?,pw_hash=?,disabled=? WHERE uid=?', (disp, role, pw_h, disabled, uid))
        con.commit()
        return jsonify(ok=True)

    @app.get('/api/admin/agent_status')
    def admin_agent_status():
        require(g.user['role'] == 'admin', '仅管理员可查看智能体状态', 403)
        con = db()
        np_counts = {r['status']: r['n'] for r in con.execute('SELECT status, count(*) AS n FROM naming_proposals GROUP BY status')}
        llm_n = con.execute("SELECT count(*) FROM naming_proposals WHERE method='llm'").fetchone()[0]
        high_pending = con.execute("SELECT count(*) FROM naming_proposals WHERE status='pending' AND (confidence='high' OR method='llm')").fetchone()[0]
        tagged_n = con.execute("SELECT count(*) FROM docs WHERE keywords != ''").fetchone()[0]
        agent_info = {'online': False}
        if agent_url:
            try:
                with urllib.request.urlopen(f'{agent_url}/health', timeout=2.0) as resp:
                    agent_info = {'online': True, **json.loads(resp.read().decode('utf-8'))}
            except Exception as exc:
                agent_info = {'online': False, 'error': str(exc)[:120]}
        return jsonify(
            agent=agent_info,
            proposals={
                'pending': np_counts.get('pending', 0),
                'approved': np_counts.get('approved', 0),
                'ignored': np_counts.get('ignored', 0),
                'llm_refined': llm_n,
                'high_pending': high_pending,
            },
            tagged_docs=tagged_n,
        )

    @app.post('/api/admin/agent_patrol')
    def admin_agent_patrol():
        require(g.user['role'] == 'admin', '仅管理员可唤醒智能体巡检', 403)
        if agent_url:
            try:
                req = urllib.request.Request(f'{agent_url}/patrol', data=b'{}', headers={'Content-Type': 'application/json'})
                with urllib.request.urlopen(req, timeout=180) as resp:
                    return jsonify(**json.loads(resp.read().decode('utf-8')))
            except Exception as exc:
                abort(502, description=f'轻量智能体容器暂不可达：{exc}')
        # 本地回退：直接扫描并补齐预审建议
        con = db()
        sync_stats = scan_sources(con, source_roots, BASE_COURSES)
        existing_np = {r[0] for r in con.execute('SELECT doc_id FROM naming_proposals').fetchall()}
        now_s = now_iso()
        new_np = 0
        for r in con.execute('SELECT id, source_key, rel_path, filename, title, ext, category, course_code, mtime_ns, summary_note, extracted_text, orig_title, keywords FROM docs'):
            res = propose_name_and_tags(r['filename'], r['rel_path'], r['ext'], r['extracted_text'], r['mtime_ns'], BASE_COURSES, r['source_key'])
            if not (r['keywords'] or '').strip() and res['keywords_str']:
                con.execute('UPDATE docs SET keywords=? WHERE id=?', (res['keywords_str'], r['id']))
            if r['id'] not in existing_np and r['source_key'] != 'upload' and not res['already_clean']:
                con.execute(
                    """INSERT OR IGNORE INTO naming_proposals(doc_id,orig_filename,orig_title,proposed_title,proposed_filename,
                       keywords,confidence,method,reason,status,created,reviewed_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (r['id'], r['filename'], r['title'], res['proposed_title'], res['proposed_filename'],
                     res['keywords_str'], res['confidence'], 'rule', res['reason'], 'pending', now_s, ''),
                )
                new_np += 1
        con.commit()
        return jsonify(ok=True, sync=sync_stats, new_proposals=new_np)

    @app.get('/api/admin/naming_proposals')
    def admin_naming_proposals():
        require(g.user['role'] == 'admin', '仅管理员可查看命名对比预审表', 403)
        status = (request.args.get('status') or 'pending').strip()
        method = (request.args.get('method') or '').strip()
        q = (request.args.get('q') or '').strip()
        page_num = max(1, int(request.args.get('page') or 1))
        page_size = min(100, max(15, int(request.args.get('page_size') or 35)))

        where, params = [], []
        if status in ('pending', 'approved', 'ignored'):
            where.append('np.status=?')
            params.append(status)
        if method in ('llm', 'rule'):
            where.append('np.method=?')
            params.append(method)
        if q:
            like = f'%{q}%'
            where.append('(np.orig_filename LIKE ? OR np.proposed_title LIKE ? OR np.keywords LIKE ? OR d.rel_path LIKE ?)')
            params.extend([like, like, like, like])
        w_sql = ('WHERE ' + ' AND '.join(where)) if where else ''
        con = db()
        total = con.execute(f'SELECT count(*) FROM naming_proposals np JOIN docs d ON d.id=np.doc_id {w_sql}', params).fetchone()[0]
        rows = con.execute(
            f"""SELECT np.*, d.rel_path, d.category, d.course_code, d.access_tier, d.title AS live_title, d.ext
                FROM naming_proposals np JOIN docs d ON d.id=np.doc_id {w_sql}
                ORDER BY CASE WHEN np.method='llm' THEN 0 ELSE 1 END,
                         CASE WHEN d.access_tier='teacher' THEN 0 ELSE 1 END,
                         np.orig_filename ASC
                LIMIT ? OFFSET ?""",
            params + [page_size, (page_num - 1) * page_size],
        ).fetchall()
        return jsonify(items=[dict(r) for r in rows], total=total, page=page_num, page_size=page_size)

    @app.post('/api/admin/naming_proposals/decide')
    def admin_naming_decide():
        require(g.user['role'] == 'admin', '仅管理员可审批规范命名', 403)
        p = request.get_json(silent=True) or {}
        action = str(p.get('action') or '').strip()
        require(action in ('approve', 'ignore', 'revert'), '无效审批动作', 400)
        approve_all_high = bool(p.get('approve_all_high'))
        items = p.get('items') or []
        con = db()
        now_s = now_iso()

        if approve_all_high and action == 'approve':
            rows = con.execute("SELECT doc_id, proposed_title FROM naming_proposals WHERE status='pending' AND (confidence='high' OR method='llm')").fetchall()
            items = [{'doc_id': r['doc_id'], 'custom_title': r['proposed_title']} for r in rows]

        require(bool(items), '请先选择至少一条命名建议', 400)
        affected = 0
        for it in items:
            did = str(it.get('doc_id') or '').strip()
            if not did:
                continue
            prop = con.execute('SELECT * FROM naming_proposals WHERE doc_id=?', (did,)).fetchone()
            doc = con.execute('SELECT * FROM docs WHERE id=?', (did,)).fetchone()
            if not prop or not doc:
                continue
            cname = (BASE_COURSES.get(doc['course_code']) or {}).get('name', '')
            if action == 'approve':
                final_title = str(it.get('custom_title') or prop['proposed_title']).strip()[:120] or prop['proposed_title']
                orig_t = doc['orig_title'] or doc['title']
                kw = prop['keywords'] or doc['keywords']
                con.execute(
                    'UPDATE docs SET title=?, orig_title=?, keywords=?, manual_override=1, updated=? WHERE id=?',
                    (final_title, orig_t, kw, now_s, did),
                )
                con.execute(
                    'UPDATE naming_proposals SET proposed_title=?, proposed_filename=?, status=?, reviewed_at=? WHERE doc_id=?',
                    (final_title, f"{final_title}{doc['ext']}", 'approved', now_s, did),
                )
                upsert_fts(con, did, f"{final_title} {orig_t} {kw}", doc['category'], doc['course_code'], cname, doc['rel_path'], doc['summary_note'], doc['extracted_text'])
                affected += 1
            elif action == 'revert':
                orig_t = doc['orig_title'] or prop['orig_title']
                con.execute('UPDATE docs SET title=?, updated=? WHERE id=?', (orig_t, now_s, did))
                con.execute("UPDATE naming_proposals SET status='pending', reviewed_at=? WHERE doc_id=?", (now_s, did))
                upsert_fts(con, did, f"{orig_t} {doc['keywords']}", doc['category'], doc['course_code'], cname, doc['rel_path'], doc['summary_note'], doc['extracted_text'])
                affected += 1
            elif action == 'ignore':
                con.execute("UPDATE naming_proposals SET status='ignored', reviewed_at=? WHERE doc_id=?", (now_s, did))
                affected += 1
        con.commit()
        return jsonify(ok=True, affected=affected)

    @app.get('/api/admin/naming_proposals/export_csv')
    def admin_naming_export_csv():
        require(g.user['role'] == 'admin', '仅管理员可导出预审对照表', 403)
        con = db()
        rows = con.execute(
            """SELECT np.doc_id, np.status, np.method, np.confidence, d.access_tier, d.category,
                      d.rel_path, np.orig_filename, np.proposed_filename, np.keywords, np.reason
               FROM naming_proposals np JOIN docs d ON d.id=np.doc_id
               ORDER BY CASE WHEN np.method='llm' THEN 0 ELSE 1 END, d.rel_path ASC"""
        ).fetchall()
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(['文档ID', '审批状态', '治理引擎', '置信度', '可见级别', '专题分类', '本地 NAS 原相对路径', '原文件名', '拟规范文件名', '自动索引关键词', '提炼依据'])
        for r in rows:
            w.writerow([r['doc_id'], r['status'], r['method'], r['confidence'], r['access_tier'], r['category'],
                        r['rel_path'], r['orig_filename'], r['proposed_filename'], r['keywords'], r['reason']])
        data = ('\ufeff' + buf.getvalue()).encode('utf-8')
        return Response(
            data,
            mimetype='text/csv; charset=utf-8',
            headers={'Content-Disposition': 'attachment; filename="arts_doclib_naming_proposals.csv"'},
        )

    @app.get('/api/admin/media_audit')
    def admin_media_audit():
        require(g.user['role'] == 'admin', '仅管理员可查看双库影像治理台', 403)
        require(bool(agent_url), '轻量智能体未配置', 400)
        with urllib.request.urlopen(f'{agent_url}/media/audit_names', timeout=30) as resp:
            return jsonify(**json.loads(resp.read().decode('utf-8')))

    @app.post('/api/admin/media_apply_renames')
    def admin_media_apply_renames():
        require(g.user['role'] == 'admin', '仅管理员可执行影像库规范重命名', 403)
        require(bool(agent_url), '轻量智能体未配置', 400)
        p = request.get_json(silent=True) or {}
        req = urllib.request.Request(f'{agent_url}/media/apply_renames', data=json.dumps(p).encode('utf-8'), headers={'Content-Type': 'application/json'})
        with urllib.request.urlopen(req, timeout=180) as resp:
            return jsonify(**json.loads(resp.read().decode('utf-8')))

    @app.post('/api/admin/media_stage_inbox')
    def admin_media_stage_inbox():
        require(g.user['role'] == 'admin', '仅管理员可归集散落视频', 403)
        require(bool(agent_url), '轻量智能体未配置', 400)
        p = request.get_json(silent=True) or {}
        req = urllib.request.Request(f'{agent_url}/media/stage_inbox', data=json.dumps(p).encode('utf-8'), headers={'Content-Type': 'application/json'})
        with urllib.request.urlopen(req, timeout=120) as resp:
            return jsonify(**json.loads(resp.read().decode('utf-8')))

    @app.get('/api/admin/courses_completeness')
    def admin_courses_completeness():
        require(g.user['role'] == 'admin', '仅管理员可查看双库课程齐套体检', 403)
        require(bool(agent_url), '轻量智能体未配置', 400)
        with urllib.request.urlopen(f'{agent_url}/courses/completeness', timeout=30) as resp:
            return jsonify(**json.loads(resp.read().decode('utf-8')))

    @app.get('/api/admin/courses_completeness/export_csv')
    def admin_courses_completeness_csv():
        require(g.user['role'] == 'admin', '仅管理员可导出齐套核查表', 403)
        require(bool(agent_url), '轻量智能体未配置', 400)
        only_missing = request.args.get('only_missing') == '1'
        with urllib.request.urlopen(f'{agent_url}/courses/completeness', timeout=30) as resp:
            data = json.loads(resp.read().decode('utf-8'))
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(['课程代码', '专业课程名称', '培养方案模块', '课程大纲', '授课教案/课件', '考核/毕设模板', '课堂示例视频', '学生结课作品', '五维齐套度', '齐套状态', '缺件清单'])
        for c in (data.get('courses') or []):
            if only_missing and c.get('ready_dims', 0) >= 5:
                continue
            w.writerow([
                c['code'], c['name'], c['module'],
                c.get('syllabus_docs', 0), c.get('lesson_plan_docs', 0), c.get('exam_docs', 0),
                c.get('case_videos', 0), c.get('student_videos', 0),
                f"{c.get('ready_dims', 0)}/5 ({c.get('completeness_pct', 0)}%)",
                c['status'], c.get('missing_text', ''),
            ])
        fname = 'arts_119_courses_missing_checklist.csv' if only_missing else 'arts_119_courses_completeness_v2.csv'
        return Response(
            ('\ufeff' + buf.getvalue()).encode('utf-8'),
            mimetype='text/csv; charset=utf-8',
            headers={'Content-Disposition': f'attachment; filename="{fname}"'},
        )

    @app.post('/api/admin/llm_unload')
    def admin_llm_unload():
        require(g.user['role'] == 'admin', '仅管理员可释放本机 3B 模型内存', 403)
        require(bool(agent_url), '轻量智能体未配置', 400)
        req = urllib.request.Request(f'{agent_url}/llm/unload', data=b'{}', headers={'Content-Type': 'application/json'})
        with urllib.request.urlopen(req, timeout=15) as resp:
            return jsonify(**json.loads(resp.read().decode('utf-8')))

    # ==================== 能力 2：敏感隐私（PII）自动锁定防火墙 ====================
    @app.get('/api/admin/pii_alerts')
    def admin_pii_alerts():
        require(g.user['role'] == 'admin', '仅管理员可查看隐私防火墙告警台', 403)
        status = (request.args.get('status') or 'all').strip()
        con = db()
        where = ''
        params = []
        if status in ('locked', 'confirmed_restricted', 'released'):
            where = 'WHERE p.status=?'
            params.append(status)
        rows = con.execute(
            f"""SELECT p.*, d.title, d.filename, d.rel_path, d.std_dir, d.category, d.access_tier, d.hidden
                FROM pii_alerts p JOIN docs d ON d.id=p.doc_id {where}
                ORDER BY CASE WHEN p.status='locked' THEN 0 ELSE 1 END, p.detected_at DESC LIMIT 200""",
            params,
        ).fetchall()
        counts = {r['status']: r['n'] for r in con.execute('SELECT status, count(*) AS n FROM pii_alerts GROUP BY status')}
        return jsonify(
            items=[dict(r) for r in rows],
            summary={
                'total': sum(counts.values()),
                'locked': counts.get('locked', 0),
                'confirmed_restricted': counts.get('confirmed_restricted', 0),
                'released': counts.get('released', 0),
            },
        )

    @app.post('/api/admin/pii_alerts/scan')
    def admin_pii_scan():
        require(g.user['role'] == 'admin', '仅管理员可触发全库隐私扫描', 403)
        res = scan_library_pii(db(), now_iso, auto_lock_teacher=True)
        return jsonify(ok=True, **res)

    @app.post('/api/admin/pii_alerts/decide')
    def admin_pii_decide():
        require(g.user['role'] == 'admin', '仅管理员可处置隐私告警', 403)
        p = request.get_json(silent=True) or {}
        doc_id = str(p.get('doc_id') or '').strip()
        action = str(p.get('action') or '').strip()
        require(bool(doc_id) and action in ('confirm_lock', 'release'), '参数无效', 400)
        con = db()
        now_s = now_iso()
        actor = g.user.get('display_name') or g.user['uid']
        if action == 'confirm_lock':
            con.execute("UPDATE docs SET access_tier='admin_only', manual_override=1, updated=? WHERE id=?", (now_s, doc_id))
            con.execute("UPDATE pii_alerts SET status='confirmed_restricted', reviewed_at=?, reviewed_by=? WHERE doc_id=?", (now_s, actor, doc_id))
        else:
            con.execute("UPDATE docs SET access_tier='teacher', manual_override=1, updated=? WHERE id=?", (now_s, doc_id))
            con.execute("UPDATE pii_alerts SET status='released', reviewed_at=?, reviewed_by=? WHERE doc_id=?", (now_s, actor, doc_id))
        con.commit()
        return jsonify(ok=True, doc_id=doc_id, action=action)

    # ==================== 能力 3：近似多版本查重与跨目录虚拟归并 ====================
    @app.get('/api/admin/near_duplicates')
    def admin_near_duplicates():
        require(g.user['role'] == 'admin', '仅管理员可查看近似多版本查重台', 403)
        min_sim = float(request.args.get('min_sim') or 0.55)
        res = find_near_duplicate_clusters(db(), min_sim=min_sim)
        return jsonify(ok=True, **res)

    @app.post('/api/admin/near_duplicates/clean')
    def admin_near_duplicates_clean():
        require(g.user['role'] == 'admin', '仅管理员可清理旧废稿', 403)
        p = request.get_json(silent=True) or {}
        action = str(p.get('action') or 'hide_old').strip()
        con = db()
        now_s = now_iso()
        hide_ids = [str(x).strip() for x in (p.get('hide_ids') or []) if str(x).strip()]
        keep_id = str(p.get('keep_id') or '').strip()
        if p.get('clean_all_high'):
            res = find_near_duplicate_clusters(con, min_sim=0.55)
            for cl in res['clusters']:
                if cl['max_similarity_pct'] >= 80:
                    hide_ids.extend(cl['old_ids'])
        hide_ids = list(dict.fromkeys(hide_ids))
        affected = 0
        if action == 'restore':
            for did in hide_ids:
                cur = con.execute('UPDATE docs SET hidden=0, manual_override=1, updated=? WHERE id=?', (now_s, did))
                affected += cur.rowcount
        else:
            for did in hide_ids:
                cur = con.execute('UPDATE docs SET hidden=1, manual_override=1, updated=? WHERE id=?', (now_s, did))
                affected += cur.rowcount
            if keep_id:
                con.execute('UPDATE docs SET hidden=0, sort_weight=MAX(sort_weight, 10), manual_override=1, updated=? WHERE id=?', (now_s, keep_id))
        con.commit()
        return jsonify(ok=True, affected=affected, action=action)

    @app.get('/api/admin/virtual_merges')
    def admin_virtual_merges():
        require(g.user['role'] == 'admin', '仅管理员可查看虚拟归并建议', 403)
        use_llm = request.args.get('llm') == '1'
        if use_llm and agent_url:
            try:
                with urllib.request.urlopen(f'{agent_url}/governance/virtual_merges?llm=1', timeout=40) as resp:
                    return jsonify(**json.loads(resp.read().decode('utf-8')))
            except Exception:
                pass
        res = propose_virtual_merges(db(), BASE_COURSES)
        return jsonify(ok=True, **res)

    @app.post('/api/admin/virtual_merges/apply')
    def admin_virtual_merges_apply():
        require(g.user['role'] == 'admin', '仅管理员可执行跨目录虚拟归并', 403)
        p = request.get_json(silent=True) or {}
        doc_ids = [str(x).strip() for x in (p.get('doc_ids') or []) if str(x).strip()]
        target_dir = str(p.get('target_dir') or '').strip().strip('/')
        target_cat = str(p.get('target_category') or '').strip()
        course_code = str(p.get('course_code') or '').strip().upper()
        require(bool(doc_ids) and bool(target_dir), '请提供待归并文档与目标虚拟目录', 400)
        con = db()
        now_s = now_iso()
        affected = 0
        for did in doc_ids:
            row = con.execute('SELECT * FROM docs WHERE id=?', (did,)).fetchone()
            if not row:
                continue
            new_cat = target_cat if target_cat in CATEGORIES else row['category']
            new_cc = course_code if course_code in BASE_COURSES else row['course_code']
            con.execute(
                'UPDATE docs SET std_dir=?, category=?, course_code=?, sort_weight=MAX(sort_weight, 5), manual_override=1, updated=? WHERE id=?',
                (target_dir, new_cat, new_cc, now_s, did),
            )
            cname = (BASE_COURSES.get(new_cc) or {}).get('name', '')
            fts_title = f"{row['title']} {row['orig_title'] or ''} {row['keywords'] or ''}".strip()
            upsert_fts(con, did, fts_title, new_cat, new_cc, cname, f"{target_dir} {row['rel_path']}", row['summary_note'], row['extracted_text'])
            affected += 1
        con.commit()
        return jsonify(ok=True, affected=affected, target_dir=target_dir)

    # ==================== 能力 4/5：语音转字幕代理 & 每晚账实巡检与 14 天快照 ====================
    @app.get('/api/admin/media_asr_status')
    def admin_media_asr_status():
        require(g.user['role'] == 'admin', '仅管理员可查看视频转字幕队列', 403)
        require(bool(agent_url), '轻量智能体未配置', 400)
        with urllib.request.urlopen(f'{agent_url}/media/asr_status', timeout=15) as resp:
            return jsonify(**json.loads(resp.read().decode('utf-8')))

    @app.post('/api/admin/media_transcribe')
    def admin_media_transcribe():
        require(g.user['role'] == 'admin', '仅管理员可触发语音转字幕', 403)
        require(bool(agent_url), '轻量智能体未配置', 400)
        p = request.get_json(silent=True) or {}
        req = urllib.request.Request(f'{agent_url}/media/transcribe', data=json.dumps(p).encode('utf-8'), headers={'Content-Type': 'application/json'})
        with urllib.request.urlopen(req, timeout=30) as resp:
            return jsonify(**json.loads(resp.read().decode('utf-8')))

    @app.get('/api/admin/ops_status')
    def admin_ops_status():
        require(g.user['role'] == 'admin', '仅管理员可查看灾备快照台账', 403)
        if agent_url:
            try:
                with urllib.request.urlopen(f'{agent_url}/ops/status', timeout=15) as resp:
                    return jsonify(**json.loads(resp.read().decode('utf-8')))
            except Exception:
                pass
        return jsonify(ok=True, retention_days=14, snapshot_count=0, snapshots=[], history=[], latest=None)

    @app.post('/api/admin/ops_run_now')
    def admin_ops_run_now():
        require(g.user['role'] == 'admin', '仅管理员可执行账实巡检与快照备份', 403)
        require(bool(agent_url), '轻量智能体未配置', 400)
        req = urllib.request.Request(f'{agent_url}/ops/run_now', data=b'{}', headers={'Content-Type': 'application/json'})
        with urllib.request.urlopen(req, timeout=120) as resp:
            return jsonify(**json.loads(resp.read().decode('utf-8')))

    @app.get('/api/admin/ops_snapshots/<snap_name>')
    def admin_ops_download_snapshot(snap_name):
        require(g.user['role'] == 'admin', '仅管理员可下载元数据快照', 403)
        require(bool(re.fullmatch(r'dual_library_meta_[0-9_]+\.tar\.gz', snap_name)), '快照文件名无效', 400)
        fp = safe_resolve(state_dir / 'backups', snap_name)
        require(fp.is_file(), '快照文件不存在', 404)
        return send_file(fp, as_attachment=True, download_name=snap_name)

    @app.post('/api/admin/prewarm_pdfs')
    def admin_prewarm_pdfs():
        require(g.user['role'] == 'admin', '仅管理员可预热版式缓存', 403)
        require(soffice_available(), '当前环境未启用 LibreOffice 渲染引擎', 400)
        p = request.get_json(silent=True) or {}
        limit = min(40, max(5, int(p.get('limit') or 20)))
        rows = db().execute(
            f"""SELECT id, source_key, rel_path, ext, sha256 FROM docs d
                WHERE d.hidden=0 AND d.access_tier='teacher' AND d.ext IN ('.doc','.docx','.pptx','.ppt')
                ORDER BY d.pinned DESC, {CAT_PRIORITY_SQL}, d.mtime_ns DESC LIMIT ?""",
            (limit,),
        ).fetchall()
        warmed, skipped, failed = 0, 0, 0
        for r in rows:
            cpath = cache_dir / f"{r['id']}_{(r['sha256'] or 'nosha')[:12]}.pdf"
            if cpath.is_file() and cpath.stat().st_size > 512:
                skipped += 1
                continue
            try:
                fp = _resolve_doc_file(r)
                convert_office_to_pdf(fp, cpath, pdf_sem, timeout=45)
                warmed += 1
            except Exception:
                failed += 1
        return jsonify(ok=True, warmed=warmed, already_cached=skipped, failed=failed)

    @app.post('/api/admin/sync')
    def admin_sync():
        require(g.user['role'] == 'admin', '仅管理员可执行共享盘增量同步', 403)
        with sync_lock:
            stats = scan_sources(db(), source_roots, BASE_COURSES)
        return jsonify(ok=True, sync=stats, summary=_summary_stats(db()))

    @app.get('/api/admin/stats')
    def admin_stats():
        require(g.user['role'] == 'admin', '仅管理员可查看治理台账', 403)
        return jsonify(_summary_stats(db()))

    def _summary_stats(con):
        total = con.execute('SELECT count(*) FROM docs').fetchone()[0]
        docs_only = con.execute("SELECT count(*) FROM docs WHERE doc_group='document'").fetchone()[0]
        assets_only = con.execute("SELECT count(*) FROM docs WHERE doc_group='asset'").fetchone()[0]
        teacher_n = con.execute("SELECT count(*) FROM docs WHERE access_tier='teacher' AND hidden=0").fetchone()[0]
        admin_n = con.execute("SELECT count(*) FROM docs WHERE access_tier='admin_only' AND hidden=0").fetchone()[0]
        hidden_n = con.execute('SELECT count(*) FROM docs WHERE hidden=1').fetchone()[0]
        pinned_n = con.execute('SELECT count(*) FROM docs WHERE pinned=1').fetchone()[0]
        with_text = con.execute('SELECT count(*) FROM docs WHERE text_len > 0').fetchone()[0]
        course_bound = con.execute("SELECT count(*) FROM docs WHERE course_code != 'C00'").fetchone()[0]
        dup_groups = con.execute('SELECT count(*) FROM (SELECT sha256 FROM docs WHERE sha256!="" GROUP BY sha256 HAVING count(*)>1)').fetchone()[0]
        pdf_cached = len(list(cache_dir.glob('*.pdf'))) if cache_dir.is_dir() else 0
        by_cat = {r['category']: r['n'] for r in con.execute('SELECT category, count(*) AS n FROM docs WHERE hidden=0 GROUP BY category ORDER BY n DESC')}
        by_ext = {r['ext']: r['n'] for r in con.execute('SELECT ext, count(*) AS n FROM docs WHERE hidden=0 GROUP BY ext ORDER BY n DESC LIMIT 12')}
        return {
            'total_indexed': total, 'documents': docs_only, 'assets': assets_only,
            'teacher_visible': teacher_n, 'admin_only_isolated': admin_n, 'hidden_count': hidden_n,
            'pinned_count': pinned_n, 'fulltext_extracted': with_text, 'course_bound': course_bound,
            'duplicate_groups': dup_groups, 'pdf_cached': pdf_cached, 'soffice': soffice_available(),
            'by_category': by_cat, 'by_ext': by_ext,
        }

    return app


def main():
    mode = os.environ.get('DOCLIB_MODE', 'lan')
    port = int(os.environ.get('PORT', '8091'))
    sources = {}
    if os.environ.get('SRC_COLLEGE') and Path(os.environ['SRC_COLLEGE']).is_dir():
        sources['college'] = os.environ['SRC_COLLEGE']
    if os.environ.get('SRC_PUBLIC') and Path(os.environ['SRC_PUBLIC']).is_dir():
        sources['public'] = os.environ['SRC_PUBLIC']
    app = create_app({
        'mode': mode,
        'state': os.environ.get('STATE_DIR', str(BASE.parent / 'state')),
        'uploads': os.environ.get('UPLOADS_DIR', str(BASE.parent / 'uploads')),
        'sources': sources,
        'qnap_auth_url': os.environ.get('QNAP_AUTH_URL', ''),
        'qnap_verify_tls': os.environ.get('QNAP_VERIFY_TLS', '0'),
        'admin_users': os.environ.get('ADMIN_USERS', ''),
        'media_db': os.environ.get('MEDIA_DB', ''),
        'agent_url': os.environ.get('AGENT_URL', ''),
    })
    from waitress import serve
    host = '127.0.0.1' if mode == 'demo' else '0.0.0.0'
    serve(app, host=host, port=port, threads=8)


if __name__ == '__main__':
    main()
