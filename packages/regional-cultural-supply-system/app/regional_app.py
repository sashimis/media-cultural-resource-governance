"""区域文化资源供给分析系统 V1.0（S2）独立 Web 应用后端（零 S1 源码依赖，独立数据库与端口）。"""
import csv
import datetime
import io
import json
import os
import re
import secrets
import sqlite3
from pathlib import Path
from urllib.parse import quote

from flask import Flask, Response, abort, g, jsonify, render_template, request, session
from werkzeug.exceptions import HTTPException

from service_tracker import (
    DELIVERY_STAGES,
    ISSUE_LABELS,
    ISSUE_STATES,
    STAGE_LABELS,
    compute_funnel_metrics,
    validate_non_negative_int,
)
from supply_matcher import (
    DEMAND_PURPOSES,
    NETWORK_PROFILES,
    TERMINAL_PROFILES,
    VENUE_TYPES,
    match_demand,
    simulate_what_if,
)

HERE = Path(__file__).resolve().parent


def now_iso():
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).isoformat(timespec='seconds')


def safe_csv_val(val):
    s = str(val if val is not None else '').replace('\r', ' ').replace('\n', ' ').replace('\t', ' ')
    if re.match(r'^[\s\u200b]*[=+\-@＝＋－＠]', s):
        s = "'" + s
    return s


def create_regional_app(state_dir):
    state_path = Path(state_dir).resolve()
    state_path.mkdir(parents=True, exist_ok=True)
    db_file = state_path / 'regional_supply.sqlite'

    def connect_db():
        con = sqlite3.connect(str(db_file), timeout=20, isolation_level=None)
        con.row_factory = sqlite3.Row
        con.execute('PRAGMA foreign_keys=ON')
        con.execute('PRAGMA journal_mode=WAL')
        return con

    init_con = connect_db()
    init_con.executescript("""
    CREATE TABLE IF NOT EXISTS catalog_snapshots(
        snapshot_id TEXT PRIMARY KEY,
        source_label TEXT NOT NULL,
        eval_date TEXT NOT NULL,
        imported_at TEXT NOT NULL,
        item_count INTEGER NOT NULL,
        revoked_count INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS candidate_resources(
        resource_id TEXT PRIMARY KEY,
        resource_code TEXT NOT NULL,
        version_code TEXT NOT NULL,
        title TEXT NOT NULL,
        kind TEXT NOT NULL DEFAULT '',
        tags_json TEXT NOT NULL DEFAULT '[]',
        duration_minutes REAL NOT NULL DEFAULT 0,
        orientation TEXT NOT NULL DEFAULT '横屏',
        has_subtitle INTEGER NOT NULL DEFAULT 0,
        web_compatible INTEGER NOT NULL DEFAULT 1,
        supply_status TEXT NOT NULL,
        allowed_purposes_json TEXT NOT NULL DEFAULT '[]',
        can_copy INTEGER NOT NULL DEFAULT 0,
        valid_from TEXT NOT NULL DEFAULT '',
        valid_until TEXT NOT NULL DEFAULT '',
        reasons_json TEXT NOT NULL DEFAULT '[]',
        revoked_in_upstream INTEGER NOT NULL DEFAULT 0,
        snapshot_id TEXT NOT NULL DEFAULT ''
    );
    CREATE TABLE IF NOT EXISTS regional_venues(
        venue_id TEXT PRIMARY KEY,
        venue_name TEXT NOT NULL,
        venue_type TEXT NOT NULL,
        district TEXT NOT NULL DEFAULT '',
        terminal_profile TEXT NOT NULL DEFAULT 'standard_h264_box',
        network_profile TEXT NOT NULL DEFAULT '社区普通宽带',
        created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS demand_orders(
        demand_id TEXT PRIMARY KEY,
        venue_id TEXT NOT NULL REFERENCES regional_venues(venue_id) ON DELETE CASCADE,
        title TEXT NOT NULL,
        audience_group TEXT NOT NULL DEFAULT '',
        purpose TEXT NOT NULL DEFAULT '区域公共文化场馆展映',
        topics_json TEXT NOT NULL DEFAULT '[]',
        start_date TEXT NOT NULL DEFAULT '',
        end_date TEXT NOT NULL DEFAULT '',
        min_minutes REAL NOT NULL DEFAULT 0,
        max_minutes REAL NOT NULL DEFAULT 120,
        require_captions INTEGER NOT NULL DEFAULT 0,
        terminal_profile TEXT NOT NULL DEFAULT 'standard_h264_box',
        network_profile TEXT NOT NULL DEFAULT '社区普通宽带',
        created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS service_deliveries(
        delivery_id TEXT PRIMARY KEY,
        batch_no TEXT NOT NULL,
        demand_id TEXT NOT NULL,
        venue_id TEXT NOT NULL,
        resource_id TEXT NOT NULL,
        resource_version TEXT NOT NULL DEFAULT 'V1.0',
        stage TEXT NOT NULL DEFAULT 'recommended',
        unique_participants INTEGER,
        attendance_person_times INTEGER,
        feedback_note TEXT NOT NULL DEFAULT '',
        updated_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS service_issues(
        issue_id TEXT PRIMARY KEY,
        issue_code TEXT UNIQUE NOT NULL,
        delivery_id TEXT NOT NULL DEFAULT '',
        demand_id TEXT NOT NULL DEFAULT '',
        category TEXT NOT NULL,
        description TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'open',
        retest_note TEXT NOT NULL DEFAULT '',
        updated_at TEXT NOT NULL
    );
    """)
    init_con.close()

    app = Flask(__name__, template_folder=str(HERE / 'templates'), static_folder=str(HERE / 'static'))
    app.config.update(
        SECRET_KEY=secrets.token_bytes(32),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE='Lax',
        SESSION_COOKIE_NAME='regional_s2_session',
    )

    def db():
        if 'db' not in g:
            g.db = connect_db()
        return g.db

    @app.teardown_appcontext
    def close_db(_exc):
        if 'db' in g:
            g.db.close()

    def load_candidates():
        rows = db().execute('SELECT * FROM candidate_resources ORDER BY resource_id').fetchall()
        out = []
        for r in rows:
            out.append({
                'resource_id': r['resource_id'],
                'resource_code': r['resource_code'],
                'version_code': r['version_code'],
                'title': r['title'],
                'kind': r['kind'],
                'tags': json.loads(r['tags_json'] or '[]'),
                'duration_minutes': float(r['duration_minutes'] or 0),
                'orientation': r['orientation'],
                'has_subtitle': bool(r['has_subtitle']),
                'web_compatible': bool(r['web_compatible']),
                'supply_status': r['supply_status'],
                'allowed_purposes': json.loads(r['allowed_purposes_json'] or '[]'),
                'can_copy': bool(r['can_copy']),
                'valid_from': r['valid_from'],
                'valid_until': r['valid_until'],
                'reasons': json.loads(r['reasons_json'] or '[]'),
                'revoked_in_upstream': bool(r['revoked_in_upstream']),
                'snapshot_id': r['snapshot_id'],
            })
        return out

    def load_demands():
        rows = db().execute(
            'SELECT d.*, v.venue_name, v.venue_type, v.district FROM demand_orders d JOIN regional_venues v ON v.venue_id=d.venue_id ORDER BY d.created_at DESC'
        ).fetchall()
        out = []
        for r in rows:
            out.append({
                'demand_id': r['demand_id'],
                'venue_id': r['venue_id'],
                'venue_name': r['venue_name'],
                'venue_type': r['venue_type'],
                'district': r['district'],
                'title': r['title'],
                'audience_group': r['audience_group'],
                'purpose': r['purpose'],
                'topics': json.loads(r['topics_json'] or '[]'),
                'start_date': r['start_date'],
                'end_date': r['end_date'],
                'min_minutes': float(r['min_minutes'] or 0),
                'max_minutes': float(r['max_minutes'] or 120),
                'require_captions': bool(r['require_captions']),
                'terminal_profile': r['terminal_profile'],
                'network_profile': r['network_profile'],
                'created_at': r['created_at'],
            })
        return out

    @app.errorhandler(HTTPException)
    def on_http_err(exc):
        return jsonify(error=exc.description or '请求不符合要求'), exc.code

    @app.get('/')
    def home():
        return render_template('regional_index.html')

    @app.get('/health')
    def health():
        return jsonify(ok=True, system='S2-区域文化资源供给分析系统', version='1.0')

    @app.get('/api/meta')
    def api_meta():
        session.setdefault('csrf', secrets.token_hex(16))
        return jsonify(
            version='1.0',
            system_name='区域文化资源供给分析系统',
            csrf=session['csrf'],
            venue_types=list(VENUE_TYPES),
            terminal_profiles=TERMINAL_PROFILES,
            network_profiles=list(NETWORK_PROFILES),
            purposes=list(DEMAND_PURPOSES),
            delivery_stages=STAGE_LABELS,
            issue_states=ISSUE_LABELS,
        )

    @app.get('/api/catalog')
    def api_catalog():
        snaps = [dict(r) for r in db().execute('SELECT * FROM catalog_snapshots ORDER BY imported_at DESC LIMIT 20').fetchall()]
        return jsonify(items=load_candidates(), snapshots=snaps)

    @app.post('/api/catalog/import')
    def api_import_catalog():
        p = request.get_json(silent=True)
        if not isinstance(p, dict):
            abort(400, description='需要合法的 JSON 供给目录数据')
        items = p.get('items')
        if not isinstance(items, list):
            abort(400, description='缺少 items 资源列表')
        revoked_ids = set(str(x) for x in (p.get('revoked_resource_ids') or []))
        source_label = str(p.get('source_label') or p.get('exchange_schema') or '外部合法供给目录')[:80]
        eval_date = str(p.get('eval_date') or datetime.date.today().isoformat())[:16]
        snap_id = 'SNP-' + datetime.datetime.now().strftime('%Y%m%d') + '-' + secrets.token_hex(3).upper()
        now_s = now_iso()

        con = db()
        con.execute('BEGIN')
        try:
            # 将上游显式撤回的资源标记为 revoked_in_upstream=1，阻断新匹配同时保留既有服务记录
            for rid in revoked_ids:
                con.execute('UPDATE candidate_resources SET revoked_in_upstream=1 WHERE resource_id=?', (rid,))
            imported_ids = set()
            for item in items:
                rid = str(item.get('resource_id') or '').strip()
                title = str(item.get('title') or '').strip()
                if not rid or not title:
                    raise ValueError('候选目录条目缺少 resource_id 或 title')
                imported_ids.add(rid)
                con.execute(
                    """INSERT OR REPLACE INTO candidate_resources VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        rid,
                        str(item.get('resource_code') or rid),
                        str(item.get('version_code') or 'V1.0'),
                        title[:120],
                        str(item.get('kind') or ''),
                        json.dumps(item.get('tags') or [], ensure_ascii=False),
                        float(item.get('duration_minutes') or 0),
                        str(item.get('orientation') or '横屏'),
                        1 if item.get('has_subtitle') else 0,
                        1 if item.get('web_compatible', True) else 0,
                        str(item.get('supply_status') or '待核'),
                        json.dumps(item.get('allowed_purposes') or [], ensure_ascii=False),
                        1 if item.get('can_copy') else 0,
                        str(item.get('valid_from') or ''),
                        str(item.get('valid_until') or ''),
                        json.dumps(item.get('reasons') or [], ensure_ascii=False),
                        0,
                        snap_id,
                    ),
                )
            con.execute(
                'INSERT INTO catalog_snapshots VALUES(?,?,?,?,?,?)',
                (snap_id, source_label, eval_date, now_s, len(imported_ids), len(revoked_ids)),
            )
            con.commit()
        except Exception as exc:
            con.execute('ROLLBACK')
            abort(400, description=str(exc))
        return jsonify(ok=True, snapshot_id=snap_id, imported=len(imported_ids), revoked_marked=len(revoked_ids))

    @app.get('/api/venues')
    def api_list_venues():
        rows = [dict(r) for r in db().execute('SELECT * FROM regional_venues ORDER BY created_at DESC').fetchall()]
        return jsonify(items=rows)

    @app.post('/api/venues')
    def api_create_venue():
        p = request.get_json(silent=True) or {}
        name = str(p.get('venue_name') or '').strip()
        vtype = str(p.get('venue_type') or VENUE_TYPES[0]).strip()
        if not name:
            abort(400, description='请填写区域场馆点位名称')
        vid = str(p.get('venue_id') or ('VN-' + secrets.token_hex(3).upper())).strip()
        term_p = p.get('terminal_profile') if p.get('terminal_profile') in TERMINAL_PROFILES else 'standard_h264_box'
        net_p = p.get('network_profile') if p.get('network_profile') in NETWORK_PROFILES else NETWORK_PROFILES[0]
        db().execute(
            'INSERT OR REPLACE INTO regional_venues VALUES(?,?,?,?,?,?,?)',
            (vid, name[:80], vtype[:32], str(p.get('district') or '')[:40], term_p, net_p, now_iso()),
        )
        return jsonify(ok=True, venue_id=vid)

    @app.get('/api/demands')
    def api_list_demands():
        return jsonify(items=load_demands())

    @app.post('/api/demands')
    def api_create_demand():
        p = request.get_json(silent=True) or {}
        vid = str(p.get('venue_id') or '').strip()
        title = str(p.get('title') or '').strip()
        if not vid or not title:
            abort(400, description='请指定场馆点位与需求名称')
        venue = db().execute('SELECT * FROM regional_venues WHERE venue_id=?', (vid,)).fetchone()
        if not venue:
            abort(404, description='关联场馆不存在')
        did = str(p.get('demand_id') or ('DM-' + secrets.token_hex(3).upper())).strip()
        topics = p.get('topics') if isinstance(p.get('topics'), list) else [x.strip() for x in re.split(r'[、,，;；\s]+', str(p.get('topics') or '')) if x.strip()]
        min_m = max(0.0, float(p.get('min_minutes') or 0))
        max_m = max(min_m, float(p.get('max_minutes') or 120))
        db().execute(
            'INSERT OR REPLACE INTO demand_orders VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
            (
                did, vid, title[:100], str(p.get('audience_group') or '')[:60],
                str(p.get('purpose') or DEMAND_PURPOSES[0]),
                json.dumps(topics, ensure_ascii=False),
                str(p.get('start_date') or ''), str(p.get('end_date') or ''),
                min_m, max_m, 1 if p.get('require_captions') else 0,
                p.get('terminal_profile') or venue['terminal_profile'],
                p.get('network_profile') or venue['network_profile'],
                now_iso(),
            ),
        )
        return jsonify(ok=True, demand_id=did)

    @app.get('/api/matching')
    def api_matching():
        cands = load_candidates()
        dems = load_demands()
        results = [match_demand(d, cands) for d in dems]
        sim = simulate_what_if(dems, cands)
        return jsonify(results=results, simulation=sim)

    @app.get('/api/deliveries')
    def api_list_deliveries():
        dels = [dict(r) for r in db().execute('SELECT * FROM service_deliveries ORDER BY updated_at DESC').fetchall()]
        iss = [dict(r) for r in db().execute('SELECT * FROM service_issues ORDER BY updated_at DESC').fetchall()]
        metrics = compute_funnel_metrics(dels, iss)
        return jsonify(deliveries=dels, issues=iss, metrics=metrics)

    @app.post('/api/deliveries')
    def api_record_delivery():
        p = request.get_json(silent=True) or {}
        demand_id = str(p.get('demand_id') or '').strip()
        venue_id = str(p.get('venue_id') or '').strip()
        resource_id = str(p.get('resource_id') or '').strip()
        stage = str(p.get('stage') or 'recommended').strip()
        if stage not in DELIVERY_STAGES:
            abort(400, description='投放阶段状态无效')
        if not demand_id or not venue_id or not resource_id:
            abort(400, description='缺少需求单、场馆或资源编号')
        cand = db().execute('SELECT version_code, revoked_in_upstream FROM candidate_resources WHERE resource_id=?', (resource_id,)).fetchone()
        if cand and cand['revoked_in_upstream'] and stage == 'recommended':
            abort(409, description='该资源版本已在上游撤回，禁止发起新的推荐投放')
        try:
            u_part = validate_non_negative_int(p.get('unique_participants'), '原始人数')
            p_times = validate_non_negative_int(p.get('attendance_person_times'), '服务人次')
        except ValueError as ex:
            abort(400, description=str(ex))
        if u_part is not None and p_times is not None and p_times < u_part:
            abort(400, description='服务人次不能小于原始覆盖人数')

        did = str(p.get('delivery_id') or ('DLV-' + secrets.token_hex(3).upper())).strip()
        batch_no = str(p.get('batch_no') or did).strip()
        rver = str(p.get('resource_version') or (cand['version_code'] if cand else 'V1.0'))
        db().execute(
            'INSERT OR REPLACE INTO service_deliveries VALUES(?,?,?,?,?,?,?,?,?,?,?)',
            (did, batch_no, demand_id, venue_id, resource_id, rver, stage, u_part, p_times, str(p.get('feedback_note') or '')[:300], now_iso()),
        )
        return jsonify(ok=True, delivery_id=did)

    @app.post('/api/issues')
    def api_upsert_issue():
        p = request.get_json(silent=True) or {}
        code = str(p.get('issue_code') or ('ISS-' + secrets.token_hex(3).upper())).strip()
        cat = str(p.get('category') or '播放与字幕问题').strip()
        desc = str(p.get('description') or '').strip()
        st = str(p.get('status') or 'open').strip()
        if st not in ISSUE_STATES:
            abort(400, description='问题复测状态无效')
        if not desc:
            abort(400, description='请填写问题描述')
        existing = db().execute('SELECT issue_id FROM service_issues WHERE issue_code=?', (code,)).fetchone()
        iid = existing['issue_id'] if existing else ('I-' + secrets.token_hex(4).upper())
        db().execute(
            """INSERT INTO service_issues VALUES(?,?,?,?,?,?,?,?,?)
               ON CONFLICT(issue_code) DO UPDATE SET
               category=excluded.category, description=excluded.description,
               status=excluded.status, retest_note=excluded.retest_note, updated_at=excluded.updated_at""",
            (iid, code, str(p.get('delivery_id') or ''), str(p.get('demand_id') or ''), cat[:40], desc[:300], st, str(p.get('retest_note') or '')[:240], now_iso()),
        )
        return jsonify(ok=True, issue_code=code, status=st)

    @app.get('/api/report/export')
    def api_export_report():
        cands = load_candidates()
        dems = load_demands()
        matches = [match_demand(d, cands) for d in dems]
        sim = simulate_what_if(dems, cands)
        dels = [dict(r) for r in db().execute('SELECT * FROM service_deliveries ORDER BY updated_at DESC').fetchall()]
        iss = [dict(r) for r in db().execute('SELECT * FROM service_issues ORDER BY updated_at DESC').fetchall()]
        metrics = compute_funnel_metrics(dels, iss)
        fmt = request.args.get('fmt', 'csv').lower()
        today_s = datetime.date.today().strftime('%Y%m%d')
        if fmt == 'json':
            payload = {'exported_at': now_iso(), 'metrics': metrics, 'simulation': sim, 'matching': matches}
            fname = f'【{today_s}】S2区域文化资源供给诊断与复测报表_V1.0.json'
            return Response(json.dumps(payload, ensure_ascii=False, indent=2), mimetype='application/json; charset=utf-8', headers={'Content-Disposition': f"attachment; filename*=UTF-8''{quote(fname)}"})
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(['需求编号', '场馆点位', '需求名称', '是否零匹配', '合规候选数', '首选推荐资源', '主要缺口类型'])
        for m in matches:
            top = m['matched_candidates'][0]['title'] if m['matched_candidates'] else '无匹配'
            w.writerow([safe_csv_val(v) for v in [m['demand_id'], m['venue_name'], m['demand_title'], '是' if m['zero_match'] else '否', m['matched_count'], top, '、'.join(m['primary_gaps'])]])
        fname = f'【{today_s}】S2区域文化资源供给缺口对账表_V1.0.csv'
        return Response('\ufeff' + buf.getvalue(), mimetype='text/csv; charset=utf-8', headers={'Content-Disposition': f"attachment; filename*=UTF-8''{quote(fname)}"})

    return app


if __name__ == '__main__':
    from waitress import serve
    state = os.environ.get('S2_STATE_DIR', str(HERE.parent / 'state_s2'))
    port = int(os.environ.get('S2_PORT', '18770'))
    app = create_regional_app(state)
    serve(app, host='127.0.0.1', port=port, threads=8)
