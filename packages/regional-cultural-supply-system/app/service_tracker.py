"""区域文化资源供给分析系统（S2）投放追踪与问题复测统计引擎（严格分离四态与去重核算）。"""

DELIVERY_STAGES = ('recommended', 'venue_accepted', 'onsite_deployed', 'service_completed')
STAGE_LABELS = {
    'recommended': '已系统推荐（未接收）',
    'venue_accepted': '场馆已接收（未投放）',
    'onsite_deployed': '现场已投放（待结项）',
    'service_completed': '服务已完成',
}
ISSUE_STATES = ('open', 'modified_untested', 'retest_passed', 'retest_failed')
ISSUE_LABELS = {
    'open': '待整改',
    'modified_untested': '已修改待复测（不计已解决）',
    'retest_passed': '复测通过（已解决）',
    'retest_failed': '复测未通过',
}


def validate_non_negative_int(value, field_name):
    if value is None or value == '':
        return None
    try:
        iv = int(value)
    except (TypeError, ValueError):
        raise ValueError(f'{field_name} 必须为非负整数')
    if iv < 0 or iv > 10_000_000:
        raise ValueError(f'{field_name} 数值超出合理范围')
    return iv


def compute_funnel_metrics(deliveries, issues):
    """按服务批次与问题编号严格去重，分离核算人数、人次、资源数、点位数与复测闭环率（零启动标 NA）。"""
    stage_counts = {k: 0 for k in DELIVERY_STAGES}
    dedup_batches = {}
    for d in deliveries:
        st = d.get('stage') or 'recommended'
        if st in stage_counts:
            stage_counts[st] += 1
        key = (d.get('batch_no') or d.get('delivery_id'), d.get('venue_id'), d.get('resource_id'))
        dedup_batches[key] = d

    completed_rows = [d for d in dedup_batches.values() if d.get('stage') == 'service_completed']
    deployed_or_done = [d for d in dedup_batches.values() if d.get('stage') in ('onsite_deployed', 'service_completed')]

    # 原始人数与服务人次分开核算：仅累加有真实记录的非空值；全缺失返回 NA，严禁用 0 冒充缺测
    head_vals = [d['unique_participants'] for d in deployed_or_done if d.get('unique_participants') is not None]
    pt_vals = [d['attendance_person_times'] for d in deployed_or_done if d.get('attendance_person_times') is not None]

    unique_participants_total = sum(head_vals) if head_vals else 'NA'
    person_times_total = sum(pt_vals) if pt_vals else 'NA'
    covered_venues = len({d['venue_id'] for d in deployed_or_done if d.get('venue_id')})
    covered_resources = len({d['resource_id'] for d in deployed_or_done if d.get('resource_id')})

    total_rec = len(dedup_batches)
    completion_rate = f'{round(len(completed_rows) * 100.0 / total_rec, 1)}%' if total_rec > 0 else 'NA'

    # 问题按 issue_code 去重，改后未复测（modified_untested）绝不计为已解决
    dedup_issues = {}
    for iss in issues:
        code = iss.get('issue_code') or iss.get('issue_id')
        dedup_issues[code] = iss
    issue_counts = {k: 0 for k in ISSUE_STATES}
    for iss in dedup_issues.values():
        ist = iss.get('status') or 'open'
        if ist in issue_counts:
            issue_counts[ist] += 1
    total_issues = len(dedup_issues)
    resolved_issues = issue_counts['retest_passed']
    resolve_rate = f'{round(resolved_issues * 100.0 / total_issues, 1)}%' if total_issues > 0 else 'NA'

    return {
        'total_delivery_batches': total_rec,
        'stage_counts': stage_counts,
        'completed_service_count': len(completed_rows),
        'service_completion_rate': completion_rate,
        'covered_venues_count': covered_venues,
        'covered_resources_count': covered_resources,
        'unique_participants_total': unique_participants_total,
        'attendance_person_times_total': person_times_total,
        'total_unique_issues': total_issues,
        'issue_status_counts': issue_counts,
        'verified_resolved_issues': resolved_issues,
        'issue_resolution_rate': resolve_rate,
    }
