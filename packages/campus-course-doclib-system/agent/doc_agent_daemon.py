"""双库统一超轻量智能体容器服务 V3.0（同时治理文档库 :8091 与影像库 :8090，端口 8092）。

V3.0 完整能力：
1. 衔接本地 NAS 本机按需 3B 轻量模型容器（`arts-llm-lite-1`，闲时 0 MB 模型内存）；
2. 119 门专业课「文档＋影像」五维齐套率体检（大纲 / 教案课件 / 考核模板 / 课堂示例视频 / 学生结课作品）＋ 缺件清单；
3. 敏感隐私（PII）自动锁定防火墙全库后台巡检；
4. 跨目录「近似多版本」查重聚类与同课程/同专题虚拟归并建议；
5. 纪录片/讲座视频闲时语音转字幕（INT8 `faster-whisper-small`）队列与点单；
6. 每晚 02:30 自动双库账实巡检、超 24h 断传残片清理与 14 天滚动元数据防丢快照。
"""
import datetime
import json
import os
import resource
import shutil
import sqlite3
import sys
import threading
import time
import urllib.request
from collections import defaultdict
from pathlib import Path

from flask import Flask, jsonify, request

BASE = Path(__file__).resolve().parent
APP_DIR = Path(os.environ.get('APP_DIR', str(BASE.parent / 'app')))
SHARED_APP_DIR = Path(os.environ.get('SHARED_APP_DIR', '/shared_app'))
for p in (BASE, APP_DIR, SHARED_APP_DIR):
    if p.is_dir() and str(p) not in sys.path:
        sys.path.insert(0, str(p))

from asr_worker import ensure_asr_schema, get_asr_status, index_existing_subtitles, is_whisper_ready, transcribe_work  # noqa: E402
from catalog import BASE_COURSES, COURSE_MODULES  # noqa: E402
from doc_indexer import init_schema as _base_init, now_iso, scan_sources, upsert_fts  # noqa: E402
from governance_center import find_near_duplicate_clusters, propose_virtual_merges  # noqa: E402
from naming_engine import (  # noqa: E402
    MEDIA_EXTS,
    build_media_standard_name,
    clean_double_brackets,
    parse_scattered_video_name,
    propose_name_and_tags,
    refine_batch_with_ollama,
)
from nightly_ops import list_snapshots_and_history, run_nightly_maintenance  # noqa: E402
from pii_firewall import scan_library_pii  # noqa: E402

try:
    import audit as media_audit  # noqa: E402
except Exception:
    media_audit = None

try:
    import credits_ocr  # noqa: E402
except Exception:
    credits_ocr = None

STATE_DIR = Path(os.environ.get('STATE_DIR', '/state'))
DB_FILE = STATE_DIR / 'doclib.sqlite'
MEDIA_STATE_DIR = Path(os.environ.get('MEDIA_STATE_DIR', '/media_state'))
MEDIA_VAULT_DIR = Path(os.environ.get('MEDIA_VAULT_DIR', '/media_vault'))
MEDIA_DB_FILE = MEDIA_STATE_DIR / 'medialib.sqlite'

PATROL_INTERVAL = max(120, int(os.environ.get('PATROL_INTERVAL_SEC', '900')))
OLLAMA_URL = (os.environ.get('OLLAMA_URL') or '').strip()
OLLAMA_MODEL = (os.environ.get('OLLAMA_MODEL') or 'qwen2.5-3b-instruct').strip()

SOURCES = {}
if os.environ.get('SRC_COLLEGE') and Path(os.environ['SRC_COLLEGE']).is_dir():
    SOURCES['college'] = os.environ['SRC_COLLEGE']
if os.environ.get('SRC_PUBLIC') and Path(os.environ['SRC_PUBLIC']).is_dir():
    SOURCES['public'] = os.environ['SRC_PUBLIC']

patrol_lock = threading.Lock()
agent_state = {
    'started_at': now_iso(),
    'last_patrol_at': '',
    'last_patrol_sec': 0.0,
    'last_sync': {},
    'patrol_runs': 0,
    'last_nightly_day': '',
    'last_pii_scan': {},
}


def _now_cn():
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8)))


def _llm_base_url():
    if not OLLAMA_URL:
        return ''
    return OLLAMA_URL.split('/api/')[0].rstrip('/')


def fetch_llm_health():
    base = _llm_base_url()
    if not base:
        return {'configured': False, 'ok': False}
    try:
        with urllib.request.urlopen(f'{base}/health', timeout=2.5) as resp:
            return {'configured': True, **json.loads(resp.read().decode('utf-8'))}
    except Exception as exc:
        return {'configured': True, 'ok': False, 'error': str(exc)[:120]}


def open_db():
    con = sqlite3.connect(str(DB_FILE), timeout=30)
    con.row_factory = sqlite3.Row
    con.execute('PRAGMA journal_mode=WAL')
    return con


def open_media_db(readonly=True):
    if not MEDIA_DB_FILE.is_file():
        return None
    if readonly:
        con = sqlite3.connect(f'file:{MEDIA_DB_FILE}?mode=ro', uri=True, timeout=15)
    else:
        con = sqlite3.connect(str(MEDIA_DB_FILE), timeout=30)
        con.execute('PRAGMA journal_mode=WAL')
    con.row_factory = sqlite3.Row
    return con


def ensure_schema(con):
    _base_init(con)
    cols = {r[1] for r in con.execute('PRAGMA table_info(docs)').fetchall()}
    for col, ddl in (
        ('pinned', 'ALTER TABLE docs ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0'),
        ('hidden', 'ALTER TABLE docs ADD COLUMN hidden INTEGER NOT NULL DEFAULT 0'),
        ('orig_title', "ALTER TABLE docs ADD COLUMN orig_title TEXT NOT NULL DEFAULT ''"),
        ('keywords', "ALTER TABLE docs ADD COLUMN keywords TEXT NOT NULL DEFAULT ''"),
        ('std_dir', "ALTER TABLE docs ADD COLUMN std_dir TEXT NOT NULL DEFAULT ''"),
        ('sort_weight', 'ALTER TABLE docs ADD COLUMN sort_weight INTEGER NOT NULL DEFAULT 0'),
    ):
        if col not in cols:
            con.execute(ddl)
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


def run_patrol(force_proposals=True, run_pii=True):
    if not patrol_lock.acquire(blocking=False):
        return {'ok': True, 'busy': True}
    t0 = time.time()
    try:
        con = open_db()
        ensure_schema(con)
        sync_stats = scan_sources(con, SOURCES, BASE_COURSES) if SOURCES else {}
        new_proposals = 0
        tags_updated = 0
        now_s = now_iso()

        if force_proposals:
            existing_np = {r[0] for r in con.execute('SELECT doc_id FROM naming_proposals').fetchall()}
            rows = con.execute(
                'SELECT id, source_key, rel_path, filename, title, ext, category, course_code, mtime_ns, summary_note, extracted_text, orig_title, keywords FROM docs'
            ).fetchall()
            llm_candidates = []
            for r in rows:
                need_tag = not (r['keywords'] or '').strip()
                need_np = (r['id'] not in existing_np) and (r['source_key'] != 'upload')
                if not need_tag and not need_np:
                    continue
                res = propose_name_and_tags(
                    r['filename'], r['rel_path'], r['ext'], r['extracted_text'], r['mtime_ns'], BASE_COURSES, r['source_key']
                )
                if need_tag and res['keywords_str']:
                    con.execute('UPDATE docs SET keywords=? WHERE id=?', (res['keywords_str'], r['id']))
                    cname = (BASE_COURSES.get(r['course_code']) or {}).get('name', '')
                    fts_title = f"{r['title']} {r['orig_title'] or ''} {res['keywords_str']}".strip()
                    upsert_fts(con, r['id'], fts_title, r['category'], r['course_code'], cname, r['rel_path'], r['summary_note'], r['extracted_text'])
                    tags_updated += 1
                if need_np and not res['already_clean']:
                    clean_t = clean_double_brackets(res['proposed_title'])
                    con.execute(
                        """INSERT OR IGNORE INTO naming_proposals(
                           doc_id,orig_filename,orig_title,proposed_title,proposed_filename,
                           keywords,confidence,method,reason,status,created,reviewed_at
                        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (
                            r['id'], r['filename'], r['title'], clean_t, f"{clean_t}{r['ext']}",
                            res['keywords_str'], res['confidence'], 'rule', res['reason'], 'pending', now_s, '',
                        ),
                    )
                    new_proposals += 1
                    if OLLAMA_URL and res['confidence'] == 'needs_llm' and len(llm_candidates) < 8:
                        llm_candidates.append({
                            'doc_id': r['id'], 'ext': r['ext'], 'fn': r['filename'],
                            'dir': r['rel_path'], 'rule_draft': clean_t, 'head': (r['extracted_text'] or '')[:180],
                        })
            con.commit()

            # 对新入库的疑难文件名用本地 NAS 本机按需 3B 模型自动精修
            if OLLAMA_URL and llm_candidates:
                try:
                    batch = [{'idx': i, 'fn': x['fn'], 'dir': x['dir'], 'rule_draft': x['rule_draft'], 'head': x['head']} for i, x in enumerate(llm_candidates)]
                    refined = refine_batch_with_ollama(batch, ollama_url=OLLAMA_URL, model=OLLAMA_MODEL, timeout=45)
                    for i, (new_t, rsn) in refined.items():
                        it = llm_candidates[i]
                        ct = clean_double_brackets(new_t)
                        con.execute(
                            "UPDATE naming_proposals SET proposed_title=?, proposed_filename=?, method='llm', confidence='high', reason=? WHERE doc_id=?",
                            (ct, f"{ct}{it['ext']}", rsn, it['doc_id']),
                        )
                    con.commit()
                except Exception:
                    pass

        pii_res = scan_library_pii(con, now_iso, auto_lock_teacher=True) if run_pii else {}
        con.close()

        # 同步索引影像库已挂载的外挂字幕
        if MEDIA_DB_FILE.is_file():
            try:
                index_existing_subtitles(MEDIA_DB_FILE, MEDIA_VAULT_DIR)
            except Exception:
                pass

        dt = round(time.time() - t0, 2)
        agent_state.update({
            'last_patrol_at': now_iso(),
            'last_patrol_sec': dt,
            'last_sync': sync_stats,
            'last_pii_scan': pii_res.get('stats', {}) if isinstance(pii_res, dict) else {},
            'patrol_runs': agent_state['patrol_runs'] + 1,
        })
        return {'ok': True, 'elapsed_sec': dt, 'sync': sync_stats, 'new_proposals': new_proposals, 'tags_updated': tags_updated, 'pii': pii_res}
    finally:
        patrol_lock.release()


def scan_scattered_videos():
    found = []
    inbox_dir = MEDIA_VAULT_DIR / 'import_inbox'
    inbox_names = set(os.listdir(inbox_dir)) if inbox_dir.is_dir() else set()
    for sk, root in SOURCES.items():
        rp = Path(root)
        if not rp.is_dir():
            continue
        for dp, dns, fns in os.walk(rp):
            dns[:] = [d for d in sorted(dns) if not d.startswith('.') and not d.startswith('@')]
            for fn in sorted(fns):
                fp = Path(dp) / fn
                if fp.suffix.lower() not in MEDIA_EXTS:
                    continue
                try:
                    sz = fp.stat().st_size
                except OSError:
                    continue
                rel_local = os.path.relpath(fp, rp).replace('\\', '/')
                info = parse_scattered_video_name(fn, f'{sk}/{rel_local}')
                info['source_key'] = sk
                info['rel_local'] = rel_local
                info['bytes'] = sz
                info['staged'] = info['std_filename'] in inbox_names
                found.append(info)
    return found


def audit_media_works():
    works_out = []
    mcon = open_media_db(readonly=True)
    if mcon is not None:
        try:
            for r in mcon.execute('SELECT id, pool, kind, course, term_or_year, folder_rel, main_rel, poster_rel, bytes, data FROM works ORDER BY created DESC'):
                d = json.loads(r['data'] or '{}')
                cur_fn = Path(r['main_rel']).name
                cur_folder_rel = Path(r['folder_rel'])
                cur_term_dir = cur_folder_rel.parent.name
                cur_folder = cur_folder_rel.name
                std = build_media_standard_name(
                    r['id'], r['pool'], r['term_or_year'], r['course'], d.get('origin_type', ''),
                    d.get('title', ''), d.get('director', ''), Path(cur_fn).suffix, BASE_COURSES,
                )
                std_rel_folder = f"{cur_folder_rel.parent.parent.as_posix()}/{std['std_term_dir']}/{std['std_folder_name']}"
                needs_rename = (
                    cur_fn != std['std_filename']
                    or cur_folder != std['std_folder_name']
                    or cur_term_dir != std['std_term_dir']
                )
                works_out.append({
                    'id': r['id'],
                    'title': d.get('title', ''),
                    'director': d.get('director', ''),
                    'course': r['course'],
                    'term': r['term_or_year'],
                    'bytes': r['bytes'],
                    'cur_folder': f'{cur_term_dir}/{cur_folder}',
                    'cur_filename': cur_fn,
                    'std_folder': f"{std['std_term_dir']}/{std['std_folder_name']}",
                    'std_rel_folder': std_rel_folder,
                    'std_filename': std['std_filename'],
                    'needs_rename': needs_rename,
                })
        finally:
            mcon.close()
    return works_out


def _process_asr_queue_once(idle_auto=False):
    if not MEDIA_DB_FILE.is_file() or not is_whisper_ready():
        return
    mcon = open_media_db(readonly=False)
    if mcon is None:
        return
    target_id = ''
    try:
        ensure_asr_schema(mcon)
        row = mcon.execute("SELECT work_id FROM asr_jobs WHERE status='queued' ORDER BY updated ASC LIMIT 1").fetchone()
        if row:
            target_id = row['work_id']
        elif idle_auto:
            done_ids = {r[0] for r in mcon.execute('SELECT DISTINCT work_id FROM transcript_segments').fetchall()}
            failed_ids = {r[0] for r in mcon.execute("SELECT work_id FROM asr_jobs WHERE status IN ('failed','processing')").fetchall()}
            for w in mcon.execute('SELECT id, data FROM works ORDER BY bytes ASC').fetchall():
                if w['id'] in done_ids or w['id'] in failed_ids:
                    continue
                m = (json.loads(w['data'] or '{}')).get('media') or {}
                if m.get('type') in ('视频', '声音'):
                    target_id = w['id']
                    break
    finally:
        mcon.close()

    if target_id:
        try:
            transcribe_work(MEDIA_DB_FILE, MEDIA_VAULT_DIR, target_id)
        except Exception:
            pass


def _bg_loop():
    time.sleep(20)
    last_patrol_m = 0.0
    while True:
        try:
            now_m = time.monotonic()
            if now_m - last_patrol_m >= PATROL_INTERVAL:
                run_patrol(force_proposals=True, run_pii=True)
                last_patrol_m = time.monotonic()

            now_cn = _now_cn()
            day_s = now_cn.strftime('%Y%m%d')
            # 每日凌晨 02:30 自动执行双库账实巡检与 14 天滚动快照
            if now_cn.hour == 2 and now_cn.minute >= 30 and agent_state['last_nightly_day'] != day_s:
                try:
                    run_nightly_maintenance(STATE_DIR, MEDIA_STATE_DIR, MEDIA_VAULT_DIR, media_audit_mod=media_audit)
                    agent_state['last_nightly_day'] = day_s
                except Exception:
                    pass

            # 消费手动点单的语音转字幕队列；凌晨 01:00–06:30 自动转写无字幕视频
            in_idle_window = (1 <= now_cn.hour < 6) or (now_cn.hour == 6 and now_cn.minute <= 30)
            _process_asr_queue_once(idle_auto=in_idle_window)
        except Exception:
            pass
        time.sleep(15)


app = Flask(__name__)


@app.get('/health')
def health():
    rss_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    rss_mb = round(rss_kb / 1024.0, 1) if sys.platform.startswith('linux') else round(rss_kb / (1024.0 * 1024.0), 1)
    docs_n, tagged_n, pending_n, pii_locked_n, media_works_n = 0, 0, 0, 0, 0
    if DB_FILE.is_file():
        try:
            con = open_db()
            ensure_schema(con)
            docs_n = con.execute('SELECT count(*) FROM docs').fetchone()[0]
            tagged_n = con.execute("SELECT count(*) FROM docs WHERE keywords != ''").fetchone()[0]
            pending_n = con.execute("SELECT count(*) FROM naming_proposals WHERE status='pending'").fetchone()[0]
            pii_locked_n = con.execute("SELECT count(*) FROM pii_alerts WHERE status='locked'").fetchone()[0]
            con.close()
        except Exception:
            pass
    mcon = open_media_db(readonly=True)
    if mcon is not None:
        try:
            media_works_n = mcon.execute('SELECT count(*) FROM works').fetchone()[0]
        except Exception:
            pass
        finally:
            mcon.close()
    ocr_ok = bool(credits_ocr and credits_ocr._get_ocr_engine() is not None)
    return jsonify(
        ok=True,
        agent='arts-docagent-lite',
        version='3.0',
        rss_mb=rss_mb,
        docs_count=docs_n,
        tagged_count=tagged_n,
        pending_proposals=pending_n,
        pii_locked_count=pii_locked_n,
        media_connected=MEDIA_DB_FILE.is_file(),
        media_works_count=media_works_n,
        rapidocr_ready=ocr_ok,
        whisper_ready=is_whisper_ready(),
        ollama_hook=bool(OLLAMA_URL),
        llm_service=fetch_llm_health(),
        **agent_state,
    )


@app.post('/llm/unload')
def llm_unload():
    base = _llm_base_url()
    if not base:
        return jsonify(ok=False, error='未配置本机 3B 模型服务'), 400
    req = urllib.request.Request(f'{base}/unload', data=b'{}', headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=10) as resp:
        return jsonify(**json.loads(resp.read().decode('utf-8')))


@app.post('/suggest')
def suggest():
    p = request.get_json(silent=True) or {}
    fn = str(p.get('filename') or '').strip()
    ext = str(p.get('ext') or Path(fn).suffix).lower()
    rel = str(p.get('rel_path') or '').strip()
    txt = str(p.get('extracted_text') or '')[:2000]
    res = propose_name_and_tags(fn, rel, ext, txt, 0, BASE_COURSES, 'upload')
    res['proposed_title'] = clean_double_brackets(res['proposed_title'])
    res['proposed_filename'] = f"{res['proposed_title']}{ext}"
    method = 'rule'
    if OLLAMA_URL and res['confidence'] == 'needs_llm':
        try:
            refined = refine_batch_with_ollama(
                [{'idx': 0, 'fn': fn, 'dir': rel, 'rule_draft': res['proposed_title'], 'head': txt[:220]}],
                ollama_url=OLLAMA_URL,
                model=OLLAMA_MODEL,
                timeout=35.0,
            )
            if 0 in refined:
                res['proposed_title'], res['reason'] = refined[0]
                res['proposed_filename'] = f"{res['proposed_title']}{ext}"
                method = 'llm'
        except Exception:
            pass
    res['method'] = method
    return jsonify(ok=True, **res)


@app.post('/patrol')
def patrol():
    return jsonify(run_patrol(force_proposals=True, run_pii=True))


@app.post('/pii/scan')
def pii_scan_now():
    con = open_db()
    ensure_schema(con)
    try:
        res = scan_library_pii(con, now_iso, auto_lock_teacher=True)
        return jsonify(ok=True, **res)
    finally:
        con.close()


@app.get('/governance/near_duplicates')
def governance_near_duplicates():
    con = open_db()
    ensure_schema(con)
    try:
        min_sim = float(request.args.get('min_sim') or 0.55)
        res = find_near_duplicate_clusters(con, min_sim=min_sim)
        return jsonify(ok=True, **res)
    finally:
        con.close()


@app.get('/governance/virtual_merges')
def governance_virtual_merges():
    use_llm = request.args.get('llm', '0') == '1'
    con = open_db()
    ensure_schema(con)
    try:
        res = propose_virtual_merges(
            con, BASE_COURSES,
            llm_url=(OLLAMA_URL if use_llm else ''),
            llm_model=OLLAMA_MODEL,
        )
        return jsonify(ok=True, **res)
    finally:
        con.close()


@app.get('/media/audit_names')
def media_audit_names():
    return jsonify(
        ok=True,
        media_connected=MEDIA_DB_FILE.is_file(),
        works=audit_media_works(),
        scattered=scan_scattered_videos(),
        asr=get_asr_status(MEDIA_DB_FILE),
    )


@app.get('/media/asr_status')
def media_asr_status():
    return jsonify(ok=True, **get_asr_status(MEDIA_DB_FILE))


@app.post('/media/transcribe')
def media_transcribe_trigger():
    if not MEDIA_DB_FILE.is_file():
        return jsonify(ok=False, error='影像库数据库未挂载'), 400
    p = request.get_json(silent=True) or {}
    wid = str(p.get('work_id') or '').strip()
    sync_mode = bool(p.get('sync'))
    if sync_mode and wid:
        try:
            res = transcribe_work(MEDIA_DB_FILE, MEDIA_VAULT_DIR, wid)
            return jsonify(**res)
        except Exception as exc:
            return jsonify(ok=False, error=str(exc)), 500
    mcon = open_media_db(readonly=False)
    queued = []
    try:
        ensure_asr_schema(mcon)
        if wid:
            mcon.execute(
                "INSERT OR REPLACE INTO asr_jobs(work_id,status,model,segments_count,elapsed_sec,error,updated) VALUES(?,?,?,?,?,?,?)",
                (wid, 'queued', 'faster-whisper-small-int8', 0, 0.0, '', now_iso()),
            )
            queued.append(wid)
        else:
            done_ids = {r[0] for r in mcon.execute('SELECT DISTINCT work_id FROM transcript_segments').fetchall()}
            for w in mcon.execute('SELECT id, data FROM works ORDER BY bytes ASC').fetchall():
                if w['id'] in done_ids:
                    continue
                m = (json.loads(w['data'] or '{}')).get('media') or {}
                if m.get('type') in ('视频', '声音'):
                    mcon.execute(
                        "INSERT OR REPLACE INTO asr_jobs(work_id,status,model,segments_count,elapsed_sec,error,updated) VALUES(?,?,?,?,?,?,?)",
                        (w['id'], 'queued', 'faster-whisper-small-int8', 0, 0.0, '', now_iso()),
                    )
                    queued.append(w['id'])
        mcon.commit()
    finally:
        mcon.close()
    return jsonify(ok=True, queued=queued)


@app.post('/media/apply_renames')
def media_apply_renames():
    """安全规范重命名 :8090 受管 vault 内的视频目录与主文件，并更新 SQLite + metadata.json + 账实核验。"""
    if not MEDIA_DB_FILE.is_file() or not MEDIA_VAULT_DIR.is_dir():
        return jsonify(ok=False, error='影像库目录未挂载'), 400
    p = request.get_json(silent=True) or {}
    target_ids = set(p.get('work_ids') or [])
    mcon = open_media_db(readonly=False)
    renamed = []
    try:
        rows = mcon.execute('SELECT * FROM works').fetchall()
        now_s = now_iso()
        for r in rows:
            wid = r['id']
            if target_ids and wid not in target_ids:
                continue
            d = json.loads(r['data'] or '{}')
            old_folder_rel = Path(r['folder_rel'])
            old_main_rel = Path(r['main_rel'])
            old_poster_rel = Path(r['poster_rel']) if r['poster_rel'] else None
            ext = old_main_rel.suffix.lower()

            std = build_media_standard_name(
                wid, r['pool'], r['term_or_year'], r['course'], d.get('origin_type', ''),
                d.get('title', ''), d.get('director', ''), ext, BASE_COURSES,
            )
            new_folder_rel = old_folder_rel.parent.parent / std['std_term_dir'] / std['std_folder_name']
            new_main_rel = new_folder_rel / std['std_filename']
            new_poster_rel = (new_folder_rel / old_poster_rel.name) if old_poster_rel else None

            if str(new_folder_rel) == str(old_folder_rel) and str(new_main_rel) == str(old_main_rel):
                continue

            old_folder_abs = (MEDIA_VAULT_DIR / old_folder_rel).resolve()
            new_folder_abs = (MEDIA_VAULT_DIR / new_folder_rel).resolve()
            if not old_folder_abs.is_dir():
                continue

            active_folder_abs = old_folder_abs
            old_term_parent = old_folder_abs.parent
            if old_folder_abs != new_folder_abs:
                if new_folder_abs.exists():
                    continue
                new_folder_abs.parent.mkdir(parents=True, exist_ok=True)
                os.rename(old_folder_abs, new_folder_abs)
                active_folder_abs = new_folder_abs
                try:
                    if old_term_parent != new_folder_abs.parent and old_term_parent.is_dir() and not any(old_term_parent.iterdir()):
                        old_term_parent.rmdir()
                except OSError:
                    pass

            cur_main_abs = active_folder_abs / old_main_rel.name
            new_main_abs = active_folder_abs / std['std_filename']
            if cur_main_abs.is_file() and cur_main_abs != new_main_abs and not new_main_abs.exists():
                os.rename(cur_main_abs, new_main_abs)

            if old_folder_rel != new_folder_rel:
                for att in mcon.execute('SELECT id, rel_path FROM attachments WHERE work_id=?', (wid,)).fetchall():
                    arp = att['rel_path']
                    if arp.startswith(str(old_folder_rel) + '/'):
                        new_arp = str(new_folder_rel) + arp[len(str(old_folder_rel)):]
                        mcon.execute('UPDATE attachments SET rel_path=? WHERE id=?', (new_arp, att['id']))

            if not d.get('orig_main_file'):
                d['orig_main_file'] = old_main_rel.name
            mcon.execute(
                'UPDATE works SET folder_rel=?, main_rel=?, poster_rel=?, data=?, updated=? WHERE id=?',
                (str(new_folder_rel), str(new_main_rel), str(new_poster_rel) if new_poster_rel else '', json.dumps(d, ensure_ascii=False, separators=(',', ':')), now_s, wid),
            )
            sidecar_p = active_folder_abs / 'metadata.json'
            if sidecar_p.is_file():
                try:
                    sc = json.loads(sidecar_p.read_text(encoding='utf-8'))
                    sc['folder_rel'] = str(new_folder_rel)
                    sc['main_rel'] = str(new_main_rel)
                    if new_poster_rel:
                        sc['poster_rel'] = str(new_poster_rel)
                    sc['updated'] = now_s
                    sidecar_p.write_text(json.dumps(sc, ensure_ascii=False, indent=2), encoding='utf-8')
                except Exception:
                    pass
            renamed.append({'id': wid, 'old_main': str(old_main_rel), 'new_main': str(new_main_rel)})
        mcon.commit()
    finally:
        mcon.close()

    audit_rep = dict(media_audit.inspect(MEDIA_STATE_DIR, MEDIA_VAULT_DIR, verify=bool(p.get('verify_sha256')))) if media_audit else {}
    return jsonify(ok=True, renamed_count=len(renamed), renamed=renamed, audit=audit_rep)


@app.post('/media/stage_inbox')
def media_stage_inbox():
    p = request.get_json(silent=True) or {}
    sk = str(p.get('source_key') or '').strip()
    rel_local = str(p.get('rel_local') or '').strip().lstrip('/')
    root = SOURCES.get(sk)
    if not root or not rel_local:
        return jsonify(ok=False, error='源视频参数无效'), 400
    src_root = Path(root).resolve()
    src_fp = (src_root / rel_local).resolve()
    if not (src_root in src_fp.parents and src_fp.is_file()):
        return jsonify(ok=False, error='源文件不存在或路径非法'), 404
    info = parse_scattered_video_name(src_fp.name, f'{sk}/{rel_local}')
    inbox_dir = MEDIA_VAULT_DIR / 'import_inbox'
    inbox_dir.mkdir(parents=True, exist_ok=True)
    dst_fp = inbox_dir / info['std_filename']
    if not dst_fp.exists():
        shutil.copy2(src_fp, dst_fp)
    return jsonify(ok=True, staged_filename=info['std_filename'], pii_stripped=info['pii_stripped'])


@app.get('/courses/completeness')
def courses_completeness():
    """119 门专业课「文档库 :8091 ＋ 影像库 :8090」五维齐套率体检（大纲/教案课件/考核模板/课堂示例视频/学生结课作品）。"""
    doc_stats = defaultdict(lambda: {'syllabus': 0, 'lesson_plan': 0, 'exam': 0, 'other': 0})
    if DB_FILE.is_file():
        con = open_db()
        try:
            for r in con.execute("SELECT course_code, category, title, filename, ext FROM docs WHERE hidden=0 AND course_code != 'C00'"):
                cc, cat = r['course_code'], r['category']
                hay = f"{r['title']} {r['filename']}"
                ext = (r['ext'] or '').lower()
                if cat in ('期末考核与阅卷存档模板', '毕业论文（设计）规范与模板') or any(k in hay for k in ('试卷', '考核', '评分', '任务书', '开题', '答辩', '阅卷')):
                    doc_stats[cc]['exam'] += 1
                elif any(k in hay for k in ('大纲', '课程标准', '培养方案', '教学计划')):
                    doc_stats[cc]['syllabus'] += 1
                elif ext in ('.ppt', '.pptx') or any(k in hay for k in ('教案', '讲义', '课件', '教学方案', '项目制', '实验', '实训', '进度表')) or cat in ('课程大纲、教案与 AI+ 课程', '实验实训与实验室管理制度'):
                    doc_stats[cc]['lesson_plan'] += 1
                else:
                    doc_stats[cc]['other'] += 1
        finally:
            con.close()

    vid_stats = defaultdict(lambda: {'case_video': 0, 'student_video': 0})
    mcon = open_media_db(readonly=True)
    if mcon is not None:
        try:
            for r in mcon.execute("SELECT course, pool, data FROM works WHERE visibility_state='published'"):
                d = json.loads(r['data'] or '{}')
                cc = r['course'] or 'C00'
                pool = r['pool'] or 'student'
                if cc != 'C00':
                    if pool == 'student':
                        vid_stats[cc]['student_video'] += 1
                    else:
                        vid_stats[cc]['case_video'] += 1
                for rc in (d.get('reuse_courses') or []):
                    if rc and rc != 'C00' and rc != cc:
                        vid_stats[rc]['case_video'] += 1
        finally:
            mcon.close()

    items = []
    full_ok, partial_ok, missing_all = 0, 0, 0
    for code, info in sorted(BASE_COURSES.items()):
        if code == 'C00':
            continue
        ds = doc_stats[code]
        vs = vid_stats[code]
        checks = [
            ('大纲', ds['syllabus'] > 0),
            ('教案/课件', ds['lesson_plan'] > 0),
            ('考核/毕设模板', ds['exam'] > 0),
            ('课堂示例视频', vs['case_video'] > 0),
            ('学生结课作品', vs['student_video'] > 0),
        ]
        ready_dims = sum(1 for _, ok in checks if ok)
        missing_items = [f'缺{lbl}' for lbl, ok in checks if not ok]
        if ready_dims == 5:
            status = '五项全齐'
            full_ok += 1
        elif ready_dims > 0:
            status = '部分齐套'
            partial_ok += 1
        else:
            status = '尚缺材料'
            missing_all += 1
        items.append({
            'code': code,
            'name': info.get('name', code),
            'module': info.get('module', '未分模块'),
            'syllabus_docs': ds['syllabus'],
            'lesson_plan_docs': ds['lesson_plan'],
            'exam_docs': ds['exam'],
            'other_docs': ds['other'],
            'case_videos': vs['case_video'],
            'student_videos': vs['student_video'],
            'video_works': vs['case_video'] + vs['student_video'],
            'ready_dims': ready_dims,
            'completeness_pct': int(round(ready_dims * 20)),
            'missing_items': missing_items,
            'missing_text': '、'.join(missing_items) if missing_items else '五项全齐',
            'status': status,
        })
    items.sort(key=lambda x: (-x['ready_dims'], -(x['video_works'] * 5 + x['syllabus_docs'] + x['lesson_plan_docs'] + x['exam_docs']), x['code']))
    return jsonify(
        ok=True,
        summary={
            'total_courses': len(items),
            'full_complete': full_ok,
            'partial': partial_ok,
            'missing': missing_all,
            'with_syllabus': sum(1 for x in items if x['syllabus_docs'] > 0),
            'with_lesson_plan': sum(1 for x in items if x['lesson_plan_docs'] > 0),
            'with_exam': sum(1 for x in items if x['exam_docs'] > 0),
            'with_case_video': sum(1 for x in items if x['case_videos'] > 0),
            'with_student_video': sum(1 for x in items if x['student_videos'] > 0),
        },
        courses=items,
    )


@app.get('/ops/status')
def ops_status():
    return jsonify(ok=True, schedule='每日 02:30 (Asia/Shanghai)', **list_snapshots_and_history(STATE_DIR))


@app.post('/ops/run_now')
def ops_run_now():
    rec = run_nightly_maintenance(STATE_DIR, MEDIA_STATE_DIR, MEDIA_VAULT_DIR, media_audit_mod=media_audit)
    agent_state['last_nightly_day'] = _now_cn().strftime('%Y%m%d')
    return jsonify(ok=True, record=rec, **list_snapshots_and_history(STATE_DIR))


if __name__ == '__main__':
    try:
        os.nice(15)
    except OSError:
        pass
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with open_db() as _c:
        ensure_schema(_c)
    t = threading.Thread(target=_bg_loop, daemon=True)
    t.start()
    from waitress import serve
    serve(app, host='0.0.0.0', port=int(os.environ.get('AGENT_PORT', '8092')), threads=3)
