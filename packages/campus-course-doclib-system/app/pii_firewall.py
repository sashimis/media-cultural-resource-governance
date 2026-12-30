"""敏感隐私（PII）自动锁定防火墙（GB 11643-1999 校验位核验 ＋ 手机号群组 ＋ 未脱敏成绩单/选票名单识别）。

安全红线：
1. 仅记录脱敏后的证据样本（如 320102********123X、138****5678），严禁将明文身份证号或手机号写入数据库或日志；
2. 18 位身份证号强制通过省码、出生年月日与 GB 11643-1999 MOD 11-2 校验位三重验证，避免项目经费号/长流水号误报；
3. 支持文档库（:8091）上传拦截＋全库巡检，以及影像库（:8090）作品简介与文本类附件隐私拦截。
"""
import re
from collections import Counter

try:
    from rust_core_client import core_scan_pii, core_scan_pii_batch
except Exception:
    core_scan_pii = None
    core_scan_pii_batch = None

ID18_RE = re.compile(r'(?<![0-9A-Za-z])([1-8]\d{5}(?:19[4-9]\d|20[0-2]\d)(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx])(?![0-9A-Za-z])')
PHONE_RE = re.compile(r'(?<!\d)(1[3-9]\d{9})(?!\d)')
STUID_RE = re.compile(r'(?<![0-9A-Za-z])([A-Za-z]?20[1-2]\d{7,10})(?![0-9A-Za-z])')

VALID_PROVINCES = {
    11, 12, 13, 14, 15, 21, 22, 23, 31, 32, 33, 34, 35, 36, 37,
    41, 42, 43, 44, 45, 46, 50, 51, 52, 53, 54, 61, 62, 63, 64, 65,
    71, 81, 82, 83,
}
ID_WEIGHTS = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
ID_CHECKSUM = ('1', '0', 'X', '9', '8', '7', '6', '5', '4', '3', '2')

PHONE_CTX_RE = re.compile(r'身份证|家庭住址|银行卡|紧急联系人|家长电话|联系电话|联系方式|手机号码|通信录|通讯录|个人简历|学籍')
ROSTER_SENSITIVE_KW = (
    '成绩单', '总评成绩', '平时成绩', '期末成绩', '课程成绩', '成绩登记表', '绩点', '补考名单', '挂科',
    '选票', '得票数', '赞成票', '投票统计', '民主评议', '违纪处分', '处分决定', '贫困认定', '国家助学金',
    '家庭经济困难', '心理筛查', '身份证号', '银行卡号',
)


def validate_cn_id18(raw):
    """严格按 GB 11643-1999 核验 18 位中国公民身份号码。"""
    s = str(raw or '').strip().upper()
    if len(s) != 18 or not s[:17].isdigit() or s[17] not in '0123456789X':
        return False
    prov = int(s[:2])
    if prov not in VALID_PROVINCES:
        return False
    yr, mo, dy = int(s[6:10]), int(s[10:12]), int(s[12:14])
    if not (1940 <= yr <= 2025 and 1 <= mo <= 12 and 1 <= dy <= 31):
        return False
    if mo in (4, 6, 9, 11) and dy > 30:
        return False
    if mo == 2:
        leap = (yr % 4 == 0 and yr % 100 != 0) or (yr % 400 == 0)
        if dy > (29 if leap else 28):
            return False
    total = sum(int(s[i]) * ID_WEIGHTS[i] for i in range(17))
    return ID_CHECKSUM[total % 11] == s[17]


def mask_id18(s):
    s = str(s or '').upper()
    return f'{s[:6]}********{s[-4:]}' if len(s) == 18 else '***'


def mask_phone(s):
    s = str(s or '')
    return f'{s[:3]}****{s[-4:]}' if len(s) == 11 else '***'


def scan_text_for_pii(text, filename='', title='', summary_note='', _allow_rust=True):
    """扫描文本内容与标题/文件名是否包含高危敏感隐私（PII）。

    返回 dict:
      has_pii (bool), risk_level ('none'|'high'), hit_types (list[str]),
      hit_count (int), masked_evidence (str), summary (str)
    """
    if _allow_rust and core_scan_pii is not None:
        rs = core_scan_pii(text, filename, title, summary_note)
        if isinstance(rs, dict) and 'has_pii' in rs:
            return rs
    hay = '\n'.join(x for x in (title, filename, summary_note, text) if x)
    if not hay.strip():
        return {
            'has_pii': False,
            'risk_level': 'none',
            'hit_types': [],
            'hit_count': 0,
            'masked_evidence': '',
            'summary': '',
        }

    hit_types = []
    ev_parts = []
    total_hits = 0

    # 1. 严格校验位核验的 18 位中国身份证号
    valid_ids = []
    seen_ids = set()
    for m in ID18_RE.finditer(hay):
        cand = m.group(1).upper()
        if cand not in seen_ids and validate_cn_id18(cand):
            seen_ids.add(cand)
            valid_ids.append(cand)
    if valid_ids:
        hit_types.append('身份证号')
        total_hits += len(valid_ids)
        samples = '、'.join(mask_id18(x) for x in valid_ids[:3])
        ev_parts.append(f'身份证号 {len(valid_ids)} 处（如 {samples}）')

    # 2. 手机号群组或敏感语境下的个人手机号
    phones = []
    seen_ph = set()
    ctx_phone_hit = False
    for m in PHONE_RE.finditer(hay):
        ph = m.group(1)
        if ph not in seen_ph:
            seen_ph.add(ph)
            phones.append(ph)
        if not ctx_phone_hit:
            s_i = max(0, m.start() - 40)
            e_i = min(len(hay), m.end() + 40)
            if PHONE_CTX_RE.search(hay[s_i:e_i]):
                ctx_phone_hit = True
    if len(phones) >= 3 or (len(phones) >= 1 and ctx_phone_hit):
        hit_types.append('手机号名单')
        total_hits += len(phones)
        samples = '、'.join(mask_phone(x) for x in phones[:3])
        ev_parts.append(f'手机号 {len(phones)} 处（如 {samples}）')

    # 3. 未脱敏密集学号名单 + 成绩单/选票/处分/资助关键词
    stu_ids = []
    seen_sid = set()
    for m in STUID_RE.finditer(hay):
        sid = m.group(1)
        # 排除明显日期时间戳 202612291530
        if len(sid) >= 12 and sid.startswith('202') and sid[4:6] in ('01', '02', '03', '04', '05', '06', '07', '08', '09', '10', '11', '12'):
            continue
        if sid not in seen_sid:
            seen_sid.add(sid)
            stu_ids.append(sid)
    matched_kws = [kw for kw in ROSTER_SENSITIVE_KW if kw in hay]
    if len(stu_ids) >= 5 and matched_kws:
        hit_types.append('未脱敏成绩/选票/学工名单')
        total_hits += len(stu_ids)
        ev_parts.append(f'密集学号 {len(stu_ids)} 条 + 敏感词（{"、".join(matched_kws[:3])}）')
    elif len(matched_kws) >= 2 and any(k in matched_kws for k in ('成绩单', '总评成绩', '选票', '违纪处分', '贫困认定', '国家助学金', '心理筛查')) and len(phones) >= 2:
        hit_types.append('敏感评议/成绩/资助表')
        total_hits += len(matched_kws)
        ev_parts.append(f'敏感表册关键词（{"、".join(matched_kws[:3])}）+ 联系信息')

    has_pii = bool(hit_types)
    masked_ev = '；'.join(ev_parts)[:320]
    summary = f'检测到{"、".join(hit_types)}（{masked_ev}）' if has_pii else ''
    return {
        'has_pii': has_pii,
        'risk_level': 'high' if has_pii else 'none',
        'hit_types': hit_types,
        'hit_count': total_hits,
        'masked_evidence': masked_ev,
        'summary': summary,
    }


def scan_library_pii(con, now_iso_fn, auto_lock_teacher=True):
    """全库巡检所有未隐藏文档的 PII 风险；对暴露在 teacher 级且未被管理员放行(released)的文档自动锁定为 admin_only。"""
    released_ids = {
        r[0] for r in con.execute("SELECT doc_id FROM pii_alerts WHERE status='released'").fetchall()
    }
    rows = con.execute(
        'SELECT id, title, filename, access_tier, summary_note, extracted_text, hidden FROM docs WHERE hidden=0'
    ).fetchall()
    now_s = now_iso_fn()
    stats = Counter(scanned=0, hit_total=0, auto_locked_now=0, already_restricted=0, skipped_released=0)
    newly_locked = []

    pending_rows = []
    for r in rows:
        stats['scanned'] += 1
        did = r['id']
        if did in released_ids:
            stats['skipped_released'] += 1
            continue
        pending_rows.append(r)

    rust_hits_map = None
    if core_scan_pii_batch is not None and pending_rows:
        batch_payload = [
            {
                'id': r['id'],
                'text': r['extracted_text'] or '',
                'filename': r['filename'] or '',
                'title': r['title'] or '',
                'summary_note': r['summary_note'] or '',
            }
            for r in pending_rows
        ]
        batch_res = core_scan_pii_batch(batch_payload, only_hits=True)
        if isinstance(batch_res, dict) and 'results' in batch_res:
            rust_hits_map = {it['id']: it for it in batch_res['results']}
            stats['engine'] = 'sacm-core-rs'

    for r in pending_rows:
        did = r['id']
        if rust_hits_map is not None:
            res = rust_hits_map.get(did)
            if not res or not res.get('has_pii'):
                continue
        else:
            res = scan_text_for_pii(r['extracted_text'], r['filename'], r['title'], r['summary_note'], _allow_rust=False)
            if not res['has_pii']:
                continue
        stats['hit_total'] += 1
        prev_tier = r['access_tier']
        locked_flag = 0
        status_val = 'confirmed_restricted'
        if prev_tier == 'teacher' and auto_lock_teacher:
            con.execute(
                "UPDATE docs SET access_tier='admin_only', manual_override=1, updated=? WHERE id=?",
                (now_s, did),
            )
            locked_flag = 1
            status_val = 'locked'
            stats['auto_locked_now'] += 1
            newly_locked.append({'doc_id': did, 'title': r['title'], 'summary': res['summary']})
        else:
            stats['already_restricted'] += 1
        existing = con.execute('SELECT status FROM pii_alerts WHERE doc_id=?', (did,)).fetchone()
        if existing:
            # 保留既有已复核状态，但刷新最新命中摘要；若本次刚从 teacher 自动锁定则切回 locked
            keep_st = 'locked' if locked_flag else existing['status']
            con.execute(
                'UPDATE pii_alerts SET hit_types=?, hit_count=?, masked_evidence=?, status=?, detected_at=? WHERE doc_id=?',
                ('、'.join(res['hit_types']), res['hit_count'], res['masked_evidence'], keep_st, now_s, did),
            )
        else:
            con.execute(
                """INSERT INTO pii_alerts(
                   doc_id, risk_level, hit_types, hit_count, masked_evidence,
                   prev_access_tier, auto_locked, status, detected_at, reviewed_at, reviewed_by
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    did, res['risk_level'], '、'.join(res['hit_types']), res['hit_count'],
                    res['masked_evidence'], prev_tier, locked_flag, status_val, now_s, '', '',
                ),
            )
    con.commit()
    return {'stats': dict(stats), 'newly_locked': newly_locked[:30]}
