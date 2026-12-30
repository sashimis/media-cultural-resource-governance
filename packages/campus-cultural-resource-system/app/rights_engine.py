"""高校文化资源分析系统（S1）核心引擎：版本去重追溯、四维权利与供给四态判定、受控脱敏导出。"""
import csv
import datetime
import io
import json
import re
from collections import defaultdict

from catalog import is_external_reference

ALLOWED_SCOPES = ('校内教学', '跨校交流', '区域公共文化场馆')
EVIDENCE_STATES = ('已核实', '待核', '权利冲突', '仅内网参考')
PURPOSES = ('区域公共文化场馆展映', '跨校学术观摩', '二次教学改编', '校内课堂拉片')

DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')


def today_iso():
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).strftime('%Y-%m-%d')


def csv_safe_cell(val):
    s = str(val if val is not None else '').replace('\r', ' ').replace('\n', ' ').replace('\t', ' ')
    s = re.sub(r'[\x00-\x1f\x7f]', ' ', s)
    if re.match(r'^[\s\u200b]*[=+\-@＝＋－＠]', s):
        s = "'" + s
    return s


def _as_bool(v, default=False):
    if isinstance(v, bool):
        return v
    if v is None or v == '':
        return default
    s = str(v).strip().lower()
    if s in ('1', 'true', 'yes', 'y', '是', '允许', '可'):
        return True
    if s in ('0', 'false', 'no', 'n', '否', '禁止', '不可'):
        return False
    return default


def normalize_rights(raw, pool='student', access_level='', has_subtitle=False, web_compatible=True, origin_type=''):
    """规范化四项独立权利与授权期限（严格 Fail-Closed）。"""
    raw = raw if isinstance(raw, dict) else {}
    is_classic = is_external_reference(pool, origin_type)
    is_hidden = (access_level == '仅内部归档留存（目录隐藏）')

    if is_classic:
        default_browse = True
        default_copy = False
        default_exhibit = False
        default_adapt = False
        default_scopes = ['校内教学']
        default_evidence = '仅内网参考'
    elif is_hidden:
        default_browse = False
        default_copy = False
        default_exhibit = False
        default_adapt = False
        default_scopes = ['校内教学']
        default_evidence = '待核'
    else:
        default_browse = True
        default_copy = (access_level == '院内在线播放+允许教师下载')
        default_exhibit = False
        default_adapt = False
        default_scopes = ['校内教学']
        default_evidence = '待核'

    scopes_in = raw.get('allowed_scopes')
    if isinstance(scopes_in, str):
        scopes_list = [x.strip() for x in re.split(r'[、,，;；/]+', scopes_in) if x.strip()]
    elif isinstance(scopes_in, list):
        scopes_list = [str(x).strip() for x in scopes_in if str(x).strip()]
    else:
        scopes_list = list(default_scopes)
    scopes = [s for s in scopes_list if s in ALLOWED_SCOPES] or list(default_scopes)

    ev = str(raw.get('evidence_state') or default_evidence).strip()
    if ev not in EVIDENCE_STATES:
        ev = '待核'

    vf = str(raw.get('valid_from') or '').strip()
    vu = str(raw.get('valid_until') or '').strip()
    if vf and not DATE_RE.match(vf):
        vf = ''
    if vu and not DATE_RE.match(vu):
        vu = ''

    return {
        'version_code': str(raw.get('version_code') or 'V1.0').strip()[:24] or 'V1.0',
        'resource_code': str(raw.get('resource_code') or '').strip()[:48],
        'can_browse': _as_bool(raw.get('can_browse'), default_browse),
        'can_copy': _as_bool(raw.get('can_copy'), default_copy),
        'can_exhibit': _as_bool(raw.get('can_exhibit'), default_exhibit),
        'can_adapt': _as_bool(raw.get('can_adapt'), default_adapt),
        'allowed_scopes': scopes,
        'valid_from': vf,
        'valid_until': vu,
        'evidence_state': ev,
        'has_subtitle': _as_bool(raw.get('has_subtitle'), has_subtitle),
        'web_compatible': _as_bool(raw.get('web_compatible'), web_compatible),
    }


def evaluate_supply(work, purpose='区域公共文化场馆展映', eval_date=None):
    """按指定用途与评估基准日确定性判定供给四态：可供 / 限用 / 待核 / 不可供。"""
    eval_d = eval_date if (eval_date and DATE_RE.match(str(eval_date))) else today_iso()
    pool = work.get('pool', 'student')
    origin_type = work.get('origin_type', '')
    vis = work.get('visibility_state', 'published')
    access_level = work.get('access_level', '')
    atts = work.get('attachments') or []
    has_sub = any(a.get('ext') in ('srt', 'vtt', 'ass', 'ssa') for a in atts)
    m = work.get('media') or {}
    web_compat = (not m.get('needs_proxy')) or (m.get('proxy_state') == 'ready') or (m.get('type') != '视频')

    rights = normalize_rights(
        work.get('rights'),
        pool=pool,
        access_level=access_level,
        has_subtitle=has_sub,
        web_compatible=web_compat,
        origin_type=origin_type,
    )
    reasons = []
    if vis == 'hidden' or access_level == '仅内部归档留存（目录隐藏）':
        return {'status': '不可供', 'reasons': ['内部归档隐藏或已下架，不对外供给'], 'rights': rights, 'eval_date': eval_d}

    if is_external_reference(pool, origin_type) and purpose != '校内课堂拉片':
        return {'status': '不可供', 'reasons': ['经典影视参考片及外部影视拉片截选仅限校内课堂拉片，严禁对外展映或分发'], 'rights': rights, 'eval_date': eval_d}

    if rights['evidence_state'] == '权利冲突':
        return {'status': '待核', 'reasons': ['同版本存在权利冲突记录，必须人工核查后方可判定'], 'rights': rights, 'eval_date': eval_d}

    if rights['evidence_state'] == '待核':
        return {'status': '待核', 'reasons': ['缺少完备授权凭据，未核实前禁止自动放行'], 'rights': rights, 'eval_date': eval_d}

    if rights['valid_from'] and eval_d < rights['valid_from']:
        return {'status': '不可供', 'reasons': [f"授权尚未生效（生效日 {rights['valid_from']}）"], 'rights': rights, 'eval_date': eval_d}

    if rights['valid_until'] and eval_d > rights['valid_until']:
        return {'status': '不可供', 'reasons': [f"授权已于 {rights['valid_until']} 到期（评估日 {eval_d}）"], 'rights': rights, 'eval_date': eval_d}

    if rights['valid_until'] and eval_d == rights['valid_until']:
        reasons.append(f"授权于评估当日（{eval_d}）到期")

    if purpose == '区域公共文化场馆展映':
        if not rights['can_exhibit']:
            return {'status': '不可供', 'reasons': ['仅获浏览/留存许可，未获公开展映授权'], 'rights': rights, 'eval_date': eval_d}
        if '区域公共文化场馆' not in rights['allowed_scopes']:
            return {'status': '不可供', 'reasons': ['授权受众范围未包含“区域公共文化场馆”'], 'rights': rights, 'eval_date': eval_d}
    elif purpose == '跨校学术观摩':
        if not rights['can_browse'] or '跨校交流' not in rights['allowed_scopes']:
            return {'status': '不可供', 'reasons': ['未获跨校学术观摩浏览授权'], 'rights': rights, 'eval_date': eval_d}
    elif purpose == '二次教学改编':
        if not rights['can_adapt']:
            return {'status': '不可供', 'reasons': ['未获二次教学改编授权'], 'rights': rights, 'eval_date': eval_d}
    else:
        if not rights['can_browse']:
            return {'status': '不可供', 'reasons': ['未获校内浏览许可'], 'rights': rights, 'eval_date': eval_d}

    # 满足主用途后检查附加限制条件
    if not rights['can_copy']:
        reasons.append('仅限现场展映/浏览，禁止复制原片')
    if not rights['has_subtitle'] and m.get('type') == '视频':
        reasons.append('暂缺无障碍中文字幕')
    if not rights['web_compatible']:
        reasons.append('原始编码待转制通用 H.264 兼容流')

    status = '限用' if reasons else '可供'
    if not reasons:
        reasons.append('权利齐备、在有效期内且满足当前用途与终端条件')
    return {'status': status, 'reasons': reasons, 'rights': rights, 'eval_date': eval_d}


def summarize_supply(evaluated_rows, eval_date=None):
    """汇总去重数、四态分布、即将到期与供给就绪率（零分母严格返回 NA）。"""
    eval_d = eval_date if (eval_date and DATE_RE.match(str(eval_date))) else today_iso()
    try:
        dt_eval = datetime.date.fromisoformat(eval_d)
    except ValueError:
        dt_eval = datetime.date.today()

    raw_count = len(evaluated_rows)
    groups = defaultdict(list)
    counts = {'可供': 0, '限用': 0, '待核': 0, '不可供': 0}
    expiring_30d = []
    expired_items = []
    version_diffs = []

    for row in evaluated_rows:
        st = row['supply']['status']
        counts[st] = counts.get(st, 0) + 1
        r = row['supply']['rights']
        gkey = r.get('resource_code') or row.get('title') or row.get('id')
        groups[gkey].append({
            'id': row['id'],
            'title': row.get('title', ''),
            'version_code': r.get('version_code', 'V1.0'),
            'status': st,
            'valid_until': r.get('valid_until', ''),
            'evidence_state': r.get('evidence_state', ''),
        })
        vu = r.get('valid_until')
        if vu and DATE_RE.match(vu):
            dt_vu = datetime.date.fromisoformat(vu)
            delta = (dt_vu - dt_eval).days
            if delta < 0:
                expired_items.append({'id': row['id'], 'title': row.get('title', ''), 'valid_until': vu})
            elif delta <= 30:
                expiring_30d.append({'id': row['id'], 'title': row.get('title', ''), 'valid_until': vu, 'days_left': delta})

    for gkey, vers in groups.items():
        if len(vers) > 1:
            version_diffs.append({'resource_group': gkey, 'version_count': len(vers), 'versions': vers})

    ready_num = counts['可供'] + counts['限用']
    ready_rate = f'{round(ready_num * 100.0 / raw_count, 1)}%' if raw_count > 0 else 'NA'
    return {
        'eval_date': eval_d,
        'raw_count': raw_count,
        'dedup_group_count': len(groups),
        'status_counts': counts,
        'supply_ready_count': ready_num,
        'supply_ready_rate': ready_rate,
        'expiring_30d': expiring_30d,
        'expired_items': expired_items,
        'version_diffs': version_diffs,
    }


def validate_batch_csv(csv_text):
    """解析并校验结构化目录 CSV，缺主键/错列/非法日期时精准定位 1-based 行号拒收。"""
    text = (csv_text or '').lstrip('\ufeff').strip()
    if not text:
        return [], ['导入内容为空']
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        return [], ['第 1 行缺少表头']
    required_cols = {'resource_code', 'title', 'version_code'}
    headers = {h.strip() for h in reader.fieldnames if h}
    missing = sorted(required_cols - headers)
    if missing:
        return [], [f"第 1 行缺少必要列：{', '.join(missing)}"]

    parsed = []
    errors = []
    seen_in_file = set()
    for line_no, raw_row in enumerate(reader, start=2):
        if not raw_row or not any(str(v or '').strip() for v in raw_row.values()):
            continue
        if None in raw_row:
            errors.append(f'第 {line_no} 行存在多余错列')
            continue
        row = {str(k).strip(): str(v or '').strip() for k, v in raw_row.items() if k is not None}
        rcode = row.get('resource_code', '')
        title = row.get('title', '')
        vcode = row.get('version_code', '')
        if not rcode or not title or not vcode:
            errors.append(f'第 {line_no} 行缺少主键字段（resource_code / title / version_code 均不能为空）')
            continue
        for dk in ('valid_from', 'valid_until'):
            if row.get(dk) and not DATE_RE.match(row[dk]):
                errors.append(f'第 {line_no} 行日期格式非法（{dk}={row[dk]}，须为 YYYY-MM-DD）')
        if row.get('valid_from') and row.get('valid_until') and row['valid_from'] > row['valid_until']:
            errors.append(f'第 {line_no} 行授权起止日期倒挂（{row["valid_from"]} > {row["valid_until"]}）')
        pair_key = (rcode, vcode)
        if pair_key in seen_in_file:
            row['_file_dup'] = True
        seen_in_file.add(pair_key)
        parsed.append(row)

    if not parsed and not errors:
        errors.append('未检测到有效数据行')
    return parsed, errors


def build_controlled_export(evaluated_rows, eval_date=None, revoked_ids=None):
    """生成物理剥离私密字段的受控最小对外供给目录（S1 -> S2 标准交换契约 v1）。"""
    eval_d = eval_date if (eval_date and DATE_RE.match(str(eval_date))) else today_iso()
    items = []
    for row in evaluated_rows:
        sup = row['supply']
        if sup['status'] not in ('可供', '限用'):
            continue
        r = sup['rights']
        m = row.get('media') or {}
        dur_sec = float(m.get('seconds') or 0)
        items.append({
            'resource_id': row['id'],
            'resource_code': r.get('resource_code') or row['id'],
            'version_code': r.get('version_code') or 'V1.0',
            'title': row.get('title', ''),
            'kind': row.get('kind', ''),
            'ai_level': row.get('ai_level', ''),
            'tags': row.get('tags') or [],
            'duration_minutes': round(dur_sec / 60.0, 2) if dur_sec > 0 else float(row.get('duration_minutes') or 0),
            'orientation': m.get('orientation', '横屏'),
            'has_subtitle': bool(r.get('has_subtitle')),
            'web_compatible': bool(r.get('web_compatible')),
            'supply_status': sup['status'],
            'allowed_purposes': [
                p for p, ok in [
                    ('区域公共文化场馆展映', r.get('can_exhibit') and '区域公共文化场馆' in (r.get('allowed_scopes') or [])),
                    ('跨校学术观摩', r.get('can_browse') and '跨校交流' in (r.get('allowed_scopes') or [])),
                    ('二次教学改编', r.get('can_adapt')),
                ] if ok
            ],
            'can_copy': bool(r.get('can_copy')),
            'valid_from': r.get('valid_from', ''),
            'valid_until': r.get('valid_until', ''),
            'reasons': sup['reasons'],
        })
    return {
        'exchange_schema': 'cultural_supply_exchange_v1',
        'exported_at': datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).isoformat(timespec='seconds'),
        'eval_date': eval_d,
        'revoked_resource_ids': list(revoked_ids or []),
        'item_count': len(items),
        'items': items,
    }


def export_controlled_csv(exchange_payload):
    headers = [
        'resource_id', 'resource_code', 'version_code', 'title', 'kind', 'ai_level',
        'tags', 'duration_minutes', 'orientation', 'has_subtitle', 'web_compatible',
        'supply_status', 'allowed_purposes', 'can_copy', 'valid_from', 'valid_until', 'reasons',
    ]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(headers)
    for x in exchange_payload.get('items') or []:
        w.writerow([
            csv_safe_cell(v) for v in [
                x['resource_id'], x['resource_code'], x['version_code'], x['title'],
                x['kind'], x['ai_level'], '、'.join(x.get('tags') or []),
                x['duration_minutes'], x['orientation'], '是' if x['has_subtitle'] else '否',
                '是' if x['web_compatible'] else '否', x['supply_status'],
                '、'.join(x.get('allowed_purposes') or []), '是' if x['can_copy'] else '否',
                x['valid_from'], x['valid_until'], '；'.join(x.get('reasons') or []),
            ]
        ])
    return '\ufeff' + buf.getvalue()
