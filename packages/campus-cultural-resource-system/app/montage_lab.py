"""可插拔教研复核沙盒模块（F路单版成片/课程案例关系标引与盲判复核，完全独立 SQLite，主库零污染）。"""
import datetime
import hashlib
import json
import sqlite3
import uuid
from pathlib import Path

from flask import Blueprint, g, jsonify, request

RELATIONS = ('alternate', 'echo', 'lead', 'carry', 'single', 'other')
TRACKS = ('picture', 'sound', 'subtitle', 'document')
HINT_SOURCES = ('rule', 'model', 'teacher', 'sampled')
HINT_OUTCOMES = ('hit', 'no_hit', 'failed', 'not_run')
DECISIONS = ('accept', 'revise', 'multiple', 'insufficient', 'reject')
PUB_STATES = ('pending', 'verified', 'discussion', 'withheld', 'stale', 'revoked')


def _now_iso():
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).isoformat(timespec='microseconds')


def _anon_code(prefix, raw):
    h = hashlib.sha256(str(raw).encode('utf-8')).hexdigest()[:8].upper()
    return f'{prefix}{h}'


def create_montage_lab_blueprint(state_dir, get_work_fn, can_view_fn):
    """创建独立挂载的 /api/lab Blueprint，使用独立 state/montage_lab.db。"""
    bp = Blueprint('montage_lab', __name__, url_prefix='/api/lab')
    db_path = Path(state_dir) / 'montage_lab.db'

    def conn():
        c = sqlite3.connect(str(db_path), timeout=15)
        c.row_factory = sqlite3.Row
        c.execute('PRAGMA foreign_keys = ON')
        c.execute('PRAGMA journal_mode = WAL')
        return c

    def init_db():
        db_path.parent.mkdir(parents=True, exist_ok=True)
        with conn() as c:
            c.executescript("""
            CREATE TABLE IF NOT EXISTS lab_versions(
                version_id TEXT PRIMARY KEY,
                work_id TEXT NOT NULL,
                cluster_id TEXT NOT NULL,
                batch_id TEXT NOT NULL DEFAULT 'F-PILOT',
                course_code TEXT NOT NULL DEFAULT 'C00',
                source_basis TEXT,
                media_ref TEXT NOT NULL,
                duration_ms INTEGER NOT NULL,
                timeline TEXT NOT NULL DEFAULT 'source_ms',
                clock_ref TEXT,
                audio TEXT NOT NULL DEFAULT 'available',
                research TEXT NOT NULL DEFAULT 'approved',
                grant_ref TEXT NOT NULL,
                revision INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS lab_units(
                unit_id TEXT PRIMARY KEY,
                version_id TEXT NOT NULL REFERENCES lab_versions(version_id),
                track TEXT NOT NULL,
                local_ref TEXT NOT NULL,
                start_ms INTEGER,
                end_ms INTEGER,
                locator TEXT,
                observed TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS lab_groups(
                group_id TEXT PRIMARY KEY,
                version_id TEXT NOT NULL REFERENCES lab_versions(version_id),
                picture_ids TEXT NOT NULL,
                linked_ids TEXT NOT NULL DEFAULT '[]',
                context_ids TEXT NOT NULL DEFAULT '[]'
            );
            CREATE TABLE IF NOT EXISTS lab_claims(
                claim_id TEXT PRIMARY KEY,
                group_id TEXT NOT NULL REFERENCES lab_groups(group_id),
                relation TEXT NOT NULL,
                point TEXT NOT NULL,
                question TEXT NOT NULL,
                cut_ms INTEGER
            );
            CREATE TABLE IF NOT EXISTS lab_hints(
                hint_id TEXT PRIMARY KEY,
                claim_id TEXT NOT NULL REFERENCES lab_claims(claim_id),
                source TEXT NOT NULL DEFAULT 'rule',
                engine TEXT,
                outcome TEXT NOT NULL DEFAULT 'hit',
                proposal TEXT
            );
            CREATE TABLE IF NOT EXISTS lab_reviews(
                review_id TEXT PRIMARY KEY,
                claim_id TEXT NOT NULL REFERENCES lab_claims(claim_id),
                actor TEXT NOT NULL,
                phase TEXT NOT NULL,
                prior_id TEXT,
                hint_id TEXT,
                decision TEXT,
                selected_ids TEXT NOT NULL DEFAULT '[]',
                reason TEXT,
                alternative TEXT,
                keep_scope TEXT,
                at TEXT NOT NULL,
                active_s INTEGER
            );
            CREATE TABLE IF NOT EXISTS lab_decisions(
                decision_id TEXT PRIMARY KEY,
                claim_id TEXT NOT NULL REFERENCES lab_claims(claim_id),
                approver TEXT NOT NULL,
                at TEXT NOT NULL,
                basis_reviews TEXT NOT NULL,
                state TEXT NOT NULL,
                statement TEXT,
                visibility TEXT NOT NULL DEFAULT 'allowed',
                version_revision INTEGER NOT NULL
            );
            """)

    init_db()

    def need(cond, msg, code=400):
        if not cond:
            return jsonify(error=msg), code
        return None

    def require_auth():
        if not hasattr(g, 'user') or not g.user:
            return jsonify(error='请先登录'), 401
        return None

    @bp.get('/health')
    def lab_health():
        err = require_auth()
        if err:
            return err
        with conn() as c:
            cnt_v = c.execute('SELECT COUNT(*) FROM lab_versions').fetchone()[0]
            cnt_c = c.execute('SELECT COUNT(*) FROM lab_claims').fetchone()[0]
            cnt_r = c.execute('SELECT COUNT(*) FROM lab_reviews').fetchone()[0]
        return jsonify(ok=True, mode='F-route-teaching-case-sandbox', versions=cnt_v, claims=cnt_c, reviews=cnt_r)

    @bp.post('/versions/from-work/<work_id>')
    def create_version_from_work(work_id):
        err = require_auth()
        if err:
            return err
        row, hydrated = get_work_fn(work_id)
        if not row or not can_view_fn(row, g.user):
            return jsonify(error='作品不存在或无权查看'), 404
        if not hydrated.get('is_original'):
            return jsonify(error='外部版权参考片禁止进入教研标引沙盒'), 403
        p = request.get_json(silent=True) or {}
        m = hydrated.get('media') or {}
        dur_ms = int(p.get('duration_ms') or round(float(m.get('seconds') or 0) * 1000))
        if dur_ms <= 0:
            return jsonify(error='缺少可核正整数毫秒时长，禁止进入教研沙盒'), 400
        drift = m.get('proxy_drift_ms')
        if m.get('proxy_state') == 'ready' and drift is not None and drift <= 250:
            timeline = 'mapped_ms'
            clock_ref = f'AUTO_DRIFT_{drift}MS'
        else:
            if p.get('require_proxy_sync') and drift is not None and drift > 250:
                return jsonify(error=f'兼容流与源片时长偏差过大({drift}ms)，请回源核对后再入沙盒'), 400
            timeline = 'source_ms'
            clock_ref = None

        vid = 'V' + uuid.uuid4().hex[:8].upper()
        cluster_id = str(p.get('cluster_id') or ('CL' + uuid.uuid4().hex[:6].upper())).strip()[:40]
        batch_id = str(p.get('batch_id') or 'F-PILOT').strip()[:40]
        grant_ref = str(p.get('grant_ref') or f'GRANT_{work_id[-6:]}').strip()[:40]
        audio = str(p.get('audio') or ('available' if m.get('has_audio', True) else 'absent'))
        if audio not in ('available', 'absent', 'unknown'):
            audio = 'available'

        with conn() as c:
            c.execute(
                """INSERT INTO lab_versions(version_id,work_id,cluster_id,batch_id,course_code,source_basis,
                   media_ref,duration_ms,timeline,clock_ref,audio,research,grant_ref,revision,created_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    vid,
                    work_id,
                    cluster_id,
                    batch_id,
                    hydrated.get('course') or 'C00',
                    p.get('source_basis') or None,
                    _anon_code('M', hydrated.get('sha256') or work_id),
                    dur_ms,
                    timeline,
                    clock_ref,
                    audio,
                    'approved',
                    grant_ref,
                    1,
                    _now_iso(),
                ),
            )
            imported_units = []
            for idx, clip in enumerate(hydrated.get('clips') or [], 1):
                s_ms = int(clip.get('start_ms', -1))
                e_ms = int(clip.get('end_ms', -1))
                trk = clip.get('track') if clip.get('track') in TRACKS else 'picture'
                if trk != 'document' and 0 <= s_ms < e_ms <= dur_ms:
                    uid = f'{vid}_U{idx}'
                    c.execute(
                        'INSERT INTO lab_units(unit_id,version_id,track,local_ref,start_ms,end_ms,locator,observed) VALUES(?,?,?,?,?,?,?,?)',
                        (uid, vid, trk, f'SRC_{idx}', s_ms, e_ms, None, str(clip.get('label') or f'片段{idx}')[:200]),
                    )
                    imported_units.append(uid)
        return jsonify(version_id=vid, cluster_id=cluster_id, duration_ms=dur_ms, timeline=timeline, clock_ref=clock_ref, imported_units=imported_units)

    @bp.post('/units')
    def add_unit():
        err = require_auth()
        if err:
            return err
        p = request.get_json(silent=True) or {}
        vid = str(p.get('version_id') or '').strip()
        track = str(p.get('track') or 'picture').strip()
        observed = str(p.get('observed') or '').strip()
        if track not in TRACKS or not observed:
            return jsonify(error='模态或可观察内容无效'), 400
        with conn() as c:
            v = c.execute('SELECT * FROM lab_versions WHERE version_id=?', (vid,)).fetchone()
            if not v:
                return jsonify(error='版本不存在'), 404
            if track == 'sound' and v['audio'] != 'available':
                return jsonify(error='该版本无可用声轨，禁止登记声轨证据'), 400
            if track == 'document':
                s_ms, e_ms = None, None
                locator = str(p.get('locator') or '').strip()
                if not locator:
                    return jsonify(error='文档证据必须提供页码或条次定位'), 400
            else:
                locator = None
                try:
                    s_ms, e_ms = int(p.get('start_ms')), int(p.get('end_ms'))
                except (TypeError, ValueError):
                    return jsonify(error='起止毫秒必须为整数'), 400
                if not (0 <= s_ms < e_ms <= v['duration_ms']):
                    return jsonify(error='时间区间越界（须满足 0 <= start_ms < end_ms <= duration_ms）'), 400
            uid = str(p.get('unit_id') or ('U' + uuid.uuid4().hex[:8].upper())).strip()[:40]
            local_ref = str(p.get('local_ref') or ('SRC_' + uuid.uuid4().hex[:6].upper())).strip()[:40]
            try:
                c.execute(
                    'INSERT INTO lab_units(unit_id,version_id,track,local_ref,start_ms,end_ms,locator,observed) VALUES(?,?,?,?,?,?,?,?)',
                    (uid, vid, track, local_ref, s_ms, e_ms, locator, observed[:300]),
                )
            except sqlite3.IntegrityError:
                return jsonify(error='出现ID已存在（同素材重现必须新建独立出现ID）'), 409
        return jsonify(unit_id=uid, version_id=vid)

    @bp.post('/groups')
    def add_group():
        err = require_auth()
        if err:
            return err
        p = request.get_json(silent=True) or {}
        vid = str(p.get('version_id') or '').strip()
        pics = p.get('picture_ids') or []
        linked = p.get('linked_ids') or []
        ctx = p.get('context_ids') or []
        all_ids = list(pics) + list(linked) + list(ctx)
        if not pics or len(all_ids) != len(set(all_ids)):
            return jsonify(error='画面序列不可为空且所有证据ID不可重复'), 400
        with conn() as c:
            rows = {r['unit_id']: dict(r) for r in c.execute('SELECT * FROM lab_units WHERE version_id=?', (vid,))}
            if any(u not in rows for u in all_ids):
                return jsonify(error='包含不属于本版本的证据ID（禁止跨版混组）'), 400
            if any(rows[u]['track'] != 'picture' for u in pics):
                return jsonify(error='picture_ids 只能包含画面模态'), 400
            if any(rows[u]['track'] == 'picture' for u in linked):
                return jsonify(error='linked_ids 只能包含非画面模态'), 400
            starts = [rows[u]['start_ms'] for u in pics]
            if any(a >= b for a, b in zip(starts, starts[1:])):
                return jsonify(error='画面出现序列必须按源起点严格递增'), 400
            gid = 'G' + uuid.uuid4().hex[:8].upper()
            c.execute(
                'INSERT INTO lab_groups(group_id,version_id,picture_ids,linked_ids,context_ids) VALUES(?,?,?,?,?)',
                (gid, vid, json.dumps(pics), json.dumps(linked), json.dumps(ctx)),
            )
        return jsonify(group_id=gid, version_id=vid)

    @bp.post('/claims')
    def add_claim():
        err = require_auth()
        if err:
            return err
        p = request.get_json(silent=True) or {}
        gid = str(p.get('group_id') or '').strip()
        rel = str(p.get('relation') or 'alternate').strip()
        point = str(p.get('point') or '蒙太奇与剪辑节奏').strip()
        question = str(p.get('question') or '').strip()
        cut_ms = p.get('cut_ms')
        if rel not in RELATIONS or not question:
            return jsonify(error='关系类型或中性问题无效'), 400
        with conn() as c:
            grp = c.execute('SELECT * FROM lab_groups WHERE group_id=?', (gid,)).fetchone()
            if not grp:
                return jsonify(error='镜头组不存在'), 404
            pics = json.loads(grp['picture_ids'])
            if rel in ('lead', 'carry'):
                valid_cuts = [
                    c.execute('SELECT start_ms FROM lab_units WHERE unit_id=?', (u,)).fetchone()[0]
                    for u in pics[1:]
                ]
                if cut_ms not in valid_cuts:
                    return jsonify(error='声画关系题必须指定组内目标画面起点作为参照切点 cut_ms'), 400
            cid = 'C' + uuid.uuid4().hex[:8].upper()
            c.execute(
                'INSERT INTO lab_claims(claim_id,group_id,relation,point,question,cut_ms) VALUES(?,?,?,?,?,?)',
                (cid, gid, rel, point[:60], question[:300], cut_ms),
            )
            hint_in = p.get('hint')
            hid = None
            if isinstance(hint_in, dict):
                hid = 'H' + uuid.uuid4().hex[:8].upper()
                outcome = hint_in.get('outcome') if hint_in.get('outcome') in HINT_OUTCOMES else 'hit'
                source = hint_in.get('source') if hint_in.get('source') in HINT_SOURCES else 'rule'
                c.execute(
                    'INSERT INTO lab_hints(hint_id,claim_id,source,engine,outcome,proposal) VALUES(?,?,?,?,?,?)',
                    (hid, cid, source, hint_in.get('engine') or 'rule-v2.5', outcome, hint_in.get('proposal') if outcome == 'hit' else None),
                )
        return jsonify(claim_id=cid, hint_id=hid)

    @bp.get('/claims/<claim_id>')
    def get_claim_for_reviewer(claim_id):
        """盲判隔离：未提交本人 blind 初判前，物理剥离 hints、他评与裁决。"""
        err = require_auth()
        if err:
            return err
        actor = _anon_code('ACT', g.uid)
        with conn() as c:
            cl = c.execute('SELECT * FROM lab_claims WHERE claim_id=?', (claim_id,)).fetchone()
            if not cl:
                return jsonify(error='主张不存在'), 404
            grp = dict(c.execute('SELECT * FROM lab_groups WHERE group_id=?', (cl['group_id'],)).fetchone())
            grp['picture_ids'] = json.loads(grp['picture_ids'])
            grp['linked_ids'] = json.loads(grp['linked_ids'])
            grp['context_ids'] = json.loads(grp['context_ids'])
            units = [dict(r) for r in c.execute('SELECT * FROM lab_units WHERE version_id=?', (grp['version_id'],))]
            my_revs = [
                dict(r)
                for r in c.execute(
                    'SELECT * FROM lab_reviews WHERE claim_id=? AND actor=? ORDER BY at, review_id',
                    (claim_id, actor),
                )
            ]
            has_revealed = any(r['phase'] == 'reveal' for r in my_revs)
            resp = {
                'claim': dict(cl),
                'group': grp,
                'units': units,
                'my_reviews': my_revs,
                'blind_locked': any(r['phase'] == 'blind' for r in my_revs),
                'revealed': has_revealed,
            }
            if has_revealed:
                resp['hints'] = [dict(h) for h in c.execute('SELECT * FROM lab_hints WHERE claim_id=?', (claim_id,))]
            return jsonify(resp)

    @bp.post('/claims/<claim_id>/review')
    def submit_review(claim_id):
        err = require_auth()
        if err:
            return err
        p = request.get_json(silent=True) or {}
        phase = str(p.get('phase') or '').strip()
        if phase not in ('blind', 'reveal', 'final', 'adjudicate'):
            return jsonify(error='无效的复核阶段'), 400
        actor = _anon_code('ACT', g.uid)
        with conn() as c:
            cl = c.execute('SELECT * FROM lab_claims WHERE claim_id=?', (claim_id,)).fetchone()
            if not cl:
                return jsonify(error='主张不存在'), 404
            grp = c.execute('SELECT * FROM lab_groups WHERE group_id=?', (cl['group_id'],)).fetchone()
            allowed_ids = set(json.loads(grp['picture_ids']) + json.loads(grp['linked_ids']) + json.loads(grp['context_ids']))
            my_revs = [
                dict(r)
                for r in c.execute(
                    'SELECT * FROM lab_reviews WHERE claim_id=? AND actor=? ORDER BY at, review_id',
                    (claim_id, actor),
                )
            ]
            rid = 'R' + uuid.uuid4().hex[:8].upper()
            now = _now_iso()
            if phase == 'blind':
                if any(r['phase'] == 'blind' for r in my_revs):
                    return jsonify(error='初判已锁定，不可覆盖'), 409
                dec = p.get('decision')
                reason = str(p.get('reason') or '').strip()
                sel = p.get('selected_ids') or []
                if dec not in DECISIONS or not reason or not (set(sel) <= allowed_ids):
                    return jsonify(error='初判缺少有效结论、理由或包含越界证据ID'), 400
                if dec in ('accept', 'revise') and (not sel or not str(p.get('keep_scope') or '').strip()):
                    return jsonify(error='通过或修订时须选择证据并填写最低保留语境 keep_scope'), 400
                if dec == 'multiple' and not str(p.get('alternative') or '').strip():
                    return jsonify(error='多解判定须填写替代解释 alternative'), 400
                c.execute(
                    """INSERT INTO lab_reviews(review_id,claim_id,actor,phase,prior_id,hint_id,decision,
                       selected_ids,reason,alternative,keep_scope,at,active_s) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (rid, claim_id, actor, 'blind', None, None, dec, json.dumps(sel), reason, p.get('alternative') or None, p.get('keep_scope') or None, now, p.get('active_s')),
                )
                return jsonify(review_id=rid, phase='blind', locked=True)

            if phase == 'reveal':
                blind_r = next((r for r in my_revs if r['phase'] == 'blind'), None)
                if not blind_r:
                    return jsonify(error='必须先提交并锁定初判，才允许请求揭示候选提示'), 403
                hint = c.execute('SELECT * FROM lab_hints WHERE claim_id=? LIMIT 1', (claim_id,)).fetchone()
                hid = hint['hint_id'] if hint else None
                if not hid:
                    hid = 'H' + uuid.uuid4().hex[:8].upper()
                    c.execute(
                        'INSERT INTO lab_hints(hint_id,claim_id,source,engine,outcome,proposal) VALUES(?,?,?,?,?,?)',
                        (hid, claim_id, 'rule', 'rule-v2.5', 'not_run', None),
                    )
                    hint = c.execute('SELECT * FROM lab_hints WHERE hint_id=?', (hid,)).fetchone()
                c.execute(
                    """INSERT INTO lab_reviews(review_id,claim_id,actor,phase,prior_id,hint_id,decision,
                       selected_ids,reason,alternative,keep_scope,at,active_s) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (rid, claim_id, actor, 'reveal', blind_r['review_id'], hid, None, '[]', None, None, None, now, None),
                )
                return jsonify(review_id=rid, phase='reveal', hint=dict(hint))

            if phase == 'final':
                rev_r = next((r for r in my_revs if r['phase'] == 'reveal'), None)
                if not rev_r:
                    return jsonify(error='必须先完成揭示步骤再提交终判'), 403
                dec = p.get('decision')
                reason = str(p.get('reason') or '').strip()
                sel = p.get('selected_ids') or []
                if dec not in DECISIONS or not reason or not (set(sel) <= allowed_ids):
                    return jsonify(error='终判缺少有效结论、理由或包含越界证据ID'), 400
                if dec in ('accept', 'revise') and (not sel or not str(p.get('keep_scope') or '').strip()):
                    return jsonify(error='终判通过或修订时须选择证据并填写 keep_scope'), 400
                if dec == 'multiple' and not str(p.get('alternative') or '').strip():
                    return jsonify(error='多解判定须填写替代解释 alternative'), 400
                c.execute(
                    """INSERT INTO lab_reviews(review_id,claim_id,actor,phase,prior_id,hint_id,decision,
                       selected_ids,reason,alternative,keep_scope,at,active_s) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (rid, claim_id, actor, 'final', rev_r['review_id'], rev_r['hint_id'], dec, json.dumps(sel), reason, p.get('alternative') or None, p.get('keep_scope') or None, now, p.get('active_s')),
                )
                return jsonify(review_id=rid, phase='final')

            # adjudicate
            prior_id = str(p.get('prior_id') or '').strip()
            prior = c.execute('SELECT * FROM lab_reviews WHERE review_id=? AND claim_id=? AND phase=?', (prior_id, claim_id, 'final')).fetchone()
            if not prior:
                return jsonify(error='裁决必须指向已有终判记录'), 400
            dec = p.get('decision')
            reason = str(p.get('reason') or '').strip()
            sel = p.get('selected_ids') or []
            if dec not in DECISIONS or not reason or not (set(sel) <= allowed_ids):
                return jsonify(error='裁决参数无效'), 400
            c.execute(
                """INSERT INTO lab_reviews(review_id,claim_id,actor,phase,prior_id,hint_id,decision,
                   selected_ids,reason,alternative,keep_scope,at,active_s) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (rid, claim_id, actor, 'adjudicate', prior_id, prior['hint_id'], dec, json.dumps(sel), reason, p.get('alternative') or None, p.get('keep_scope') or None, now, p.get('active_s')),
            )
            return jsonify(review_id=rid, phase='adjudicate')

    @bp.post('/claims/<claim_id>/decision')
    def publish_decision(claim_id):
        err = require_auth()
        if err:
            return err
        if g.user['role'] not in ('admin', 'campus_admin', 'inspector'):
            return jsonify(error='仅巡检人或管理员可核定发布教学结论'), 403
        p = request.get_json(silent=True) or {}
        state = str(p.get('state') or 'verified').strip()
        vis = str(p.get('visibility') or 'allowed').strip()
        basis = p.get('basis_reviews') or []
        stmt = p.get('statement')
        if state not in PUB_STATES or vis not in ('allowed', 'hold', 'revoked'):
            return jsonify(error='发布状态或展示许可无效'), 400
        with conn() as c:
            cl = c.execute('SELECT * FROM lab_claims WHERE claim_id=?', (claim_id,)).fetchone()
            if not cl:
                return jsonify(error='主张不存在'), 404
            grp = c.execute('SELECT * FROM lab_groups WHERE group_id=?', (cl['group_id'],)).fetchone()
            ver = c.execute('SELECT * FROM lab_versions WHERE version_id=?', (grp['version_id'],)).fetchone()
            did = 'D' + uuid.uuid4().hex[:8].upper()
            c.execute(
                """INSERT INTO lab_decisions(decision_id,claim_id,approver,at,basis_reviews,state,statement,visibility,version_revision)
                   VALUES(?,?,?,?,?,?,?,?,?)""",
                (did, claim_id, _anon_code('ED', g.uid), _now_iso(), json.dumps(basis), state, stmt if state in ('verified', 'discussion') else None, vis, ver['revision']),
            )
        return jsonify(decision_id=did, state=state, version_revision=ver['revision'])

    @bp.post('/versions/<version_id>/bump')
    def bump_version(version_id):
        """换版/变更声轨时修订号+1，旧已核发布自动标记为 stale，防止跨版沿用旧结论。"""
        err = require_auth()
        if err:
            return err
        if g.user['role'] not in ('admin', 'campus_admin', 'inspector'):
            return jsonify(error='无权执行换版失效'), 403
        with conn() as c:
            ver = c.execute('SELECT * FROM lab_versions WHERE version_id=?', (version_id,)).fetchone()
            if not ver:
                return jsonify(error='版本不存在'), 404
            new_rev = ver['revision'] + 1
            c.execute('UPDATE lab_versions SET revision=? WHERE version_id=?', (new_rev, version_id))
            c.execute(
                """UPDATE lab_decisions SET state='stale', statement=NULL
                   WHERE state IN ('verified','discussion') AND claim_id IN (
                       SELECT c.claim_id FROM lab_claims c JOIN lab_groups g ON c.group_id=g.group_id WHERE g.version_id=?
                   )""",
                (version_id,),
            )
            stale_cnt = c.execute('SELECT changes()').fetchone()[0]
        return jsonify(version_id=version_id, revision=new_rev, invalidated_decisions=stale_cnt)

    @bp.get('/export')
    def export_r056_m1():
        """按 R056-M1 合约导出脱敏研究包（匿名化 work_id/actor/approver，不含真实姓名与路径）。"""
        err = require_auth()
        if err:
            return err
        if g.user['role'] not in ('admin', 'campus_admin', 'inspector'):
            return jsonify(error='仅管理员或巡检人可导出匿名研究包'), 403
        with conn() as c:
            versions = []
            for r in c.execute('SELECT * FROM lab_versions ORDER BY version_id'):
                d = dict(r)
                d.pop('created_at', None)
                d['work_id'] = _anon_code('W', d['work_id'])
                versions.append(d)
            units = [dict(r) for r in c.execute('SELECT * FROM lab_units ORDER BY unit_id')]
            groups = []
            for r in c.execute('SELECT * FROM lab_groups ORDER BY group_id'):
                d = dict(r)
                d['picture_ids'] = json.loads(d['picture_ids'])
                d['linked_ids'] = json.loads(d['linked_ids'])
                d['context_ids'] = json.loads(d['context_ids'])
                groups.append(d)
            claims = [dict(r) for r in c.execute('SELECT * FROM lab_claims ORDER BY claim_id')]
            hints = [dict(r) for r in c.execute('SELECT * FROM lab_hints ORDER BY hint_id')]
            reviews = []
            for r in c.execute('SELECT * FROM lab_reviews ORDER BY at, review_id'):
                d = dict(r)
                d['selected_ids'] = json.loads(d['selected_ids'])
                reviews.append(d)
            decisions = []
            for r in c.execute('SELECT * FROM lab_decisions ORDER BY at, decision_id'):
                d = dict(r)
                d['basis_reviews'] = json.loads(d['basis_reviews'])
                decisions.append(d)
        return jsonify(
            fixture='SYNTHETIC_ONLY' if request.args.get('synthetic') == '1' else 'RESEARCH_ANON_EXPORT',
            schema='R056-M1',
            tables={
                'versions': versions,
                'units': units,
                'groups': groups,
                'claims': claims,
                'hints': hints,
                'reviews': reviews,
                'decisions': decisions,
            },
        )

    return bp
