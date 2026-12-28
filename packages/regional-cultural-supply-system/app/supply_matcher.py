"""区域文化资源供给分析系统（S2）核心算法：多约束逐项筛除配对、零匹配缺口诊断与情景测算引擎。"""
import datetime
import re
from collections import Counter

VENUE_TYPES = ('社区文化中心', '乡村农家书屋', '区级文化馆', '中小学美育基地', '市民艺术夜校', '街道党群服务中心')
TERMINAL_PROFILES = {
    'standard_h264_box': '标准 H.264 投屏机/一体机（需网页兼容编码）',
    'pro_4k_player': '专业多格式放映机（支持原始高码率编码）',
    'mobile_tablet': '移动平板/弱网终端（需网页兼容流）',
}
NETWORK_PROFILES = ('离线优盘放映', '校园/政务专线', '社区普通宽带', '弱网移动热点')
DEMAND_PURPOSES = ('区域公共文化场馆展映', '跨校学术观摩', '二次教学改编')


def _norm_tokens(raw):
    if isinstance(raw, list):
        items = raw
    else:
        items = re.split(r'[、,，;；\s/]+', str(raw or ''))
    return [str(x).strip().lower() for x in items if str(x).strip()]


def _date_in_window(start_d, end_d, valid_from, valid_until):
    """校验活动起止日期（含跨日活动）是否完全落入资源授权有效期内。"""
    if not start_d:
        return True, ''
    act_end = end_d or start_d
    if valid_from and start_d < valid_from:
        return False, f'活动开始日（{start_d}）早于资源授权生效日（{valid_from}）'
    if valid_until and act_end > valid_until:
        return False, f'活动结束日（{act_end}）超出资源授权截止日（{valid_until}）'
    return True, ''


def evaluate_single_candidate(demand, cand, override_captions=False, override_terminal=False):
    """对单条候选供给资源执行硬约束逐项筛除，返回 (passed, exclusion_reasons, gap_tags, score_tuple)。"""
    reasons = []
    gap_tags = []

    if cand.get('revoked_in_upstream'):
        reasons.append('该资源版本已在上游目录中撤回或失效，禁止新配对')
        gap_tags.append('版本失效缺口')
        return False, reasons, gap_tags, (0, 0.0, cand.get('resource_id', ''))

    status = cand.get('supply_status', '')
    if status not in ('可供', '限用'):
        reasons.append(f'资源供给状态为“{status or "未核"}”，未达准入条件')
        gap_tags.append('权利与授权缺口')

    req_purpose = demand.get('purpose') or '区域公共文化场馆展映'
    allowed_purposes = cand.get('allowed_purposes') or []
    if req_purpose not in allowed_purposes:
        reasons.append(f'未获得“{req_purpose}”用途授权')
        gap_tags.append('权利与授权缺口')

    ok_date, date_msg = _date_in_window(
        demand.get('start_date', ''),
        demand.get('end_date', ''),
        cand.get('valid_from', ''),
        cand.get('valid_until', ''),
    )
    if not ok_date:
        reasons.append(date_msg)
        gap_tags.append('授权时段缺口')

    has_sub = True if override_captions else bool(cand.get('has_subtitle'))
    if demand.get('require_captions') and not has_sub:
        reasons.append('场馆要求无障碍中文字幕，该候选资源缺少字幕')
        gap_tags.append('无障碍字幕缺口')

    term_prof = demand.get('terminal_profile') or 'standard_h264_box'
    web_compat = True if override_terminal else bool(cand.get('web_compatible'))
    if term_prof in ('standard_h264_box', 'mobile_tablet') and not web_compat:
        reasons.append('场馆终端仅支持通用 H.264 兼容流，该资源尚未转制兼容版')
        gap_tags.append('终端编码缺口')

    dur_min = float(cand.get('duration_minutes') or 0.0)
    min_m = float(demand.get('min_minutes') or 0.0)
    max_m = float(demand.get('max_minutes') or 9999.0)
    if dur_min > 0:
        if min_m > 0 and dur_min < min_m:
            reasons.append(f'片长 {dur_min:.1f} 分钟低于场馆最小时长 {min_m:.1f} 分钟')
            gap_tags.append('时长适配缺口')
        if max_m > 0 and dur_min > max_m:
            reasons.append(f'片长 {dur_min:.1f} 分钟超过场馆排期上限 {max_m:.1f} 分钟')
            gap_tags.append('时长适配缺口')

    if reasons:
        return False, reasons, list(dict.fromkeys(gap_tags)), (0, 0.0, cand.get('resource_id', ''))

    # 通过硬约束后计算可解释主题契合分与时长贴合分（并列稳定排序）
    d_topics = set(_norm_tokens(demand.get('topics')))
    c_topics = set(_norm_tokens(cand.get('tags')) + _norm_tokens([cand.get('kind', ''), cand.get('title', '')]))
    overlap = sorted(d_topics & c_topics)
    topic_score = len(overlap)
    if d_topics and topic_score == 0:
        reasons.append('主题词未命中场馆需求主题')
        gap_tags.append('主题内容缺口')
        return False, reasons, gap_tags, (0, 0.0, cand.get('resource_id', ''))

    mid_dur = (min_m + max_m) / 2.0 if max_m < 999 else max(min_m, 15.0)
    dur_diff = abs(dur_min - mid_dur) if dur_min > 0 else 5.0
    fit_score = round(max(0.0, 100.0 - dur_diff), 2)

    explain = []
    if overlap:
        explain.append(f"命中主题：{', '.join(overlap)}")
    explain.append(f"授权有效（{cand.get('valid_until') or '长期'}）")
    if has_sub:
        explain.append('具备无障碍字幕')
    if web_compat:
        explain.append('适配场馆标准终端')
    if status == '限用':
        explain.append('限用条件：' + '；'.join(cand.get('reasons') or ['按许可范围使用']))

    return True, explain, [], (topic_score, fit_score, cand.get('resource_id', ''))


def match_demand(demand, candidates, override_captions=False, override_terminal=False):
    """对单张区域需求单执行全量候选筛除与解释性配对，全部不合时返回零匹配与缺口明细。"""
    matched = []
    excluded = []
    gap_counter = Counter()

    for cand in candidates:
        ok, info_list, gtags, sort_key = evaluate_single_candidate(
            demand,
            cand,
            override_captions=override_captions,
            override_terminal=override_terminal,
        )
        if ok:
            matched.append({
                'resource_id': cand['resource_id'],
                'resource_code': cand.get('resource_code', cand['resource_id']),
                'version_code': cand.get('version_code', 'V1.0'),
                'title': cand.get('title', ''),
                'supply_status': cand.get('supply_status', ''),
                'duration_minutes': cand.get('duration_minutes', 0),
                'has_subtitle': bool(cand.get('has_subtitle')),
                'web_compatible': bool(cand.get('web_compatible')),
                'topic_score': sort_key[0],
                'fit_score': sort_key[1],
                'match_reasons': info_list,
            })
        else:
            for gt in gtags:
                gap_counter[gt] += 1
            excluded.append({
                'resource_id': cand['resource_id'],
                'title': cand.get('title', ''),
                'version_code': cand.get('version_code', 'V1.0'),
                'exclusion_reasons': info_list,
                'gap_tags': gtags,
            })

    # 稳定确定性排序：主题命中高 -> 时长贴合高 -> 资源号升序（保留并列候选）
    matched.sort(key=lambda x: (-x['topic_score'], -x['fit_score'], x['resource_id']))
    zero_match = len(matched) == 0
    return {
        'demand_id': demand['demand_id'],
        'venue_name': demand.get('venue_name', ''),
        'demand_title': demand.get('title', ''),
        'zero_match': zero_match,
        'matched_count': len(matched),
        'matched_candidates': matched,
        'excluded_count': len(excluded),
        'excluded_details': excluded,
        'primary_gaps': [k for k, _ in gap_counter.most_common()],
    }


def simulate_what_if(demands, candidates):
    """对比测算“补配无障碍字幕”与“升级场馆终端/兼容流”两种改进情景的新增满足量（显式标为测算值）。"""
    base_results = [match_demand(d, candidates) for d in demands]
    base_met = {r['demand_id'] for r in base_results if not r['zero_match']}

    cap_results = [match_demand(d, candidates, override_captions=True, override_terminal=False) for d in demands]
    cap_met = {r['demand_id'] for r in cap_results if not r['zero_match']}

    term_results = [match_demand(d, candidates, override_captions=False, override_terminal=True) for d in demands]
    term_met = {r['demand_id'] for r in term_results if not r['zero_match']}

    both_results = [match_demand(d, candidates, override_captions=True, override_terminal=True) for d in demands]
    both_met = {r['demand_id'] for r in both_results if not r['zero_match']}

    total = len(demands)
    def pct(n):
        return f'{round(n * 100.0 / total, 1)}%' if total > 0 else 'NA'

    return {
        'is_simulation': True,
        'disclaimer': '以下为基于现存候选目录与需求约束的反事实情景测算值，不代表已实际发生的场馆投放。',
        'total_demands': total,
        'baseline': {
            'met_count': len(base_met),
            'unmet_count': total - len(base_met),
            'coverage_rate': pct(len(base_met)),
        },
        'scenario_add_captions': {
            'label': '情景 A：为无字幕候选作品补配无障碍中文字幕',
            'met_count': len(cap_met),
            'incremental_gain': len(cap_met - base_met),
            'newly_satisfied_ids': sorted(cap_met - base_met),
            'coverage_rate': pct(len(cap_met)),
        },
        'scenario_upgrade_terminal': {
            'label': '情景 B：升级场馆播放终端或生成全终端 H.264 兼容流',
            'met_count': len(term_met),
            'incremental_gain': len(term_met - base_met),
            'newly_satisfied_ids': sorted(term_met - base_met),
            'coverage_rate': pct(len(term_met)),
        },
        'scenario_combined': {
            'label': '情景 C：补配字幕 + 终端兼容双措施并行',
            'met_count': len(both_met),
            'incremental_gain': len(both_met - base_met),
            'newly_satisfied_ids': sorted(both_met - base_met),
            'coverage_rate': pct(len(both_met)),
        },
    }
