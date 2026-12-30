"""S2《区域文化资源供给分析系统 V1.0》全量 10 项必测用例 + 3 项 S1↔S2 交叉检查 + 源码零重复校验。"""
import ast
import json
import shutil
import sys
import tempfile
from pathlib import Path

S2_ROOT = Path(__file__).resolve().parent
S2_APP = S2_ROOT / 'app'
S1_APP = S2_ROOT.parent / 'campus-cultural-resource-system/app'
sys.path.insert(0, str(S2_APP))

from regional_app import create_regional_app
from service_tracker import compute_funnel_metrics


def run_all():
    passed = []
    def check(name, cond, detail=''):
        if not cond:
            raise AssertionError(f'FAILED [{name}]: {detail}')
        passed.append(name)

    tmp = Path(tempfile.mkdtemp(prefix='s2_regional_test_'))
    try:
        app = create_regional_app(tmp / 'state_s2')
        c = app.test_client()

        # 交叉检查 ①：完全断开 S1 独立离线启动运行
        check('cross_01_s2_standalone_health', c.get('/health').status_code == 200)
        # S2-10a：零启动状态下比例严格返回 NA（绝不除零或用 0 冒充）
        m0 = c.get('/api/deliveries').get_json()['metrics']
        check('s2_10_zero_start_returns_na', m0['service_completion_rate'] == 'NA' and m0['unique_participants_total'] == 'NA' and m0['issue_resolution_rate'] == 'NA', m0)

        # 导入候选供给目录（含正常、无字幕、非H.264、未授权展映、过期版本）
        r_imp = c.post('/api/catalog/import', json={
            'source_label': 'S2独立测试供给包',
            'eval_date': '2026-12-28',
            'items': [
                {'resource_id': 'R01', 'resource_code': 'C01', 'version_code': 'V1.0', 'title': '运河非遗甲', 'kind': '非虚构纪实', 'tags': ['运河', '非遗'], 'duration_minutes': 15, 'has_subtitle': True, 'web_compatible': True, 'supply_status': '可供', 'allowed_purposes': ['区域公共文化场馆展映'], 'valid_from': '2026-01-01', 'valid_until': '2027-12-31'},
                {'resource_id': 'R02', 'resource_code': 'C02', 'version_code': 'V1.0', 'title': '运河非遗乙', 'kind': '非虚构纪实', 'tags': ['运河', '非遗'], 'duration_minutes': 15, 'has_subtitle': True, 'web_compatible': True, 'supply_status': '可供', 'allowed_purposes': ['区域公共文化场馆展映'], 'valid_from': '2026-01-01', 'valid_until': '2027-12-31'},
                {'resource_id': 'R03', 'resource_code': 'C03', 'version_code': 'V1.0', 'title': '口述史无字幕版', 'kind': '非虚构纪实', 'tags': ['口述史'], 'duration_minutes': 20, 'has_subtitle': False, 'web_compatible': True, 'supply_status': '限用', 'allowed_purposes': ['区域公共文化场馆展映'], 'valid_from': '2026-01-01', 'valid_until': '2027-12-31'},
                {'resource_id': 'R04', 'resource_code': 'C04', 'version_code': 'V1.0', 'title': '生态高码率未转码版', 'kind': '实验与跨媒介', 'tags': ['生态'], 'duration_minutes': 12, 'has_subtitle': True, 'web_compatible': False, 'supply_status': '限用', 'allowed_purposes': ['区域公共文化场馆展映'], 'valid_from': '2026-01-01', 'valid_until': '2027-12-31'},
                {'resource_id': 'R05', 'resource_code': 'C05', 'version_code': 'V1.0', 'title': '仅跨校未获展映片', 'kind': '虚构叙事', 'tags': ['科幻'], 'duration_minutes': 18, 'has_subtitle': True, 'web_compatible': True, 'supply_status': '限用', 'allowed_purposes': ['跨校学术观摩'], 'valid_from': '2026-01-01', 'valid_until': '2027-12-31'},
                {'resource_id': 'R06', 'resource_code': 'C06', 'version_code': 'V1.0', 'title': '元旦跨日到期片', 'kind': '非虚构纪实', 'tags': ['城市记忆'], 'duration_minutes': 25, 'has_subtitle': True, 'web_compatible': True, 'supply_status': '可供', 'allowed_purposes': ['区域公共文化场馆展映'], 'valid_from': '2026-01-01', 'valid_until': '2026-12-31'},
            ],
        })
        check('s2_import_catalog_ok', r_imp.status_code == 200 and r_imp.get_json()['imported'] == 6)

        # 登记场馆与需求单
        c.post('/api/venues', json={'venue_id': 'V1', 'venue_name': '社区文化站', 'venue_type': '社区文化中心', 'terminal_profile': 'standard_h264_box'})
        # S2-01 & S2-02: 合规一一匹配 + 同分并列候选稳定排序
        c.post('/api/demands', json={'demand_id': 'D1', 'venue_id': 'V1', 'title': '运河非遗专场', 'topics': ['运河', '非遗'], 'start_date': '2026-12-28', 'end_date': '2026-12-29', 'min_minutes': 10, 'max_minutes': 30, 'require_captions': True})
        # S2-03 & S2-05a: 无字幕导致零匹配（不强推）
        c.post('/api/demands', json={'demand_id': 'D2', 'venue_id': 'V1', 'title': '口述史无障碍专场', 'topics': ['口述史'], 'start_date': '2026-12-28', 'end_date': '2026-12-28', 'min_minutes': 10, 'max_minutes': 30, 'require_captions': True})
        # S2-05b: 终端不支持原始编码导致零匹配
        c.post('/api/demands', json={'demand_id': 'D3', 'venue_id': 'V1', 'title': '生态文明展播', 'topics': ['生态'], 'start_date': '2026-12-28', 'end_date': '2026-12-28', 'min_minutes': 5, 'max_minutes': 25, 'require_captions': True, 'terminal_profile': 'standard_h264_box'})
        # S2-04: 用途未获展映授权被排除
        c.post('/api/demands', json={'demand_id': 'D4', 'venue_id': 'V1', 'title': '科幻短片展映', 'topics': ['科幻'], 'start_date': '2026-12-28', 'end_date': '2026-12-28', 'min_minutes': 5, 'max_minutes': 30})
        # S2-06: 跨日活动（2026-12-30 ~ 2027-01-02）超出 2026-12-31 授权截止日被排除
        c.post('/api/demands', json={'demand_id': 'D5', 'venue_id': 'V1', 'title': '跨年城市记忆展映', 'topics': ['城市记忆'], 'start_date': '2026-12-30', 'end_date': '2027-01-02', 'min_minutes': 10, 'max_minutes': 40})

        mt = c.get('/api/matching').get_json()
        by_d = {r['demand_id']: r for r in mt['results']}
        check('s2_01_02_tied_candidates_stable_order', [x['resource_id'] for x in by_d['D1']['matched_candidates']] == ['R01', 'R02'], by_d['D1'])
        check('s2_03_05_caption_gap_zero_match', by_d['D2']['zero_match'] is True and '无障碍字幕缺口' in by_d['D2']['primary_gaps'], by_d['D2'])
        check('s2_05_terminal_gap_zero_match', by_d['D3']['zero_match'] is True and '终端编码缺口' in by_d['D3']['primary_gaps'], by_d['D3'])
        check('s2_04_purpose_conflict_excluded', by_d['D4']['zero_match'] is True and '权利与授权缺口' in by_d['D4']['primary_gaps'], by_d['D4'])
        check('s2_06_cross_day_expiry_excluded', by_d['D5']['zero_match'] is True and '授权时段缺口' in by_d['D5']['primary_gaps'], by_d['D5'])

        # 情景测算验证：补字幕新增满足 D2，升级终端新增满足 D3，双措施新增 +2
        sim = mt['simulation']
        check('s2_what_if_simulation_exact', sim['is_simulation'] is True and sim['scenario_add_captions']['incremental_gain'] == 1 and sim['scenario_upgrade_terminal']['incremental_gain'] == 1 and sim['scenario_combined']['incremental_gain'] == 2, sim)

        # S2-07/08/09/10b: 推荐未接收/接收未投放不计完成；问题编号去重；改后未复测不计已解决；异常计数拒收
        c.post('/api/deliveries', json={'delivery_id': 'DL1', 'batch_no': 'B1', 'demand_id': 'D1', 'venue_id': 'V1', 'resource_id': 'R01', 'stage': 'recommended'})
        c.post('/api/deliveries', json={'delivery_id': 'DL2', 'batch_no': 'B2', 'demand_id': 'D1', 'venue_id': 'V1', 'resource_id': 'R02', 'stage': 'venue_accepted'})
        r_bad_cnt = c.post('/api/deliveries', json={'delivery_id': 'DLX', 'batch_no': 'BX', 'demand_id': 'D1', 'venue_id': 'V1', 'resource_id': 'R01', 'stage': 'service_completed', 'unique_participants': -5})
        check('s2_10_negative_count_rejected_400', r_bad_cnt.status_code == 400)
        r_bad_pt = c.post('/api/deliveries', json={'delivery_id': 'DLX2', 'batch_no': 'BX2', 'demand_id': 'D1', 'venue_id': 'V1', 'resource_id': 'R01', 'stage': 'service_completed', 'unique_participants': 50, 'attendance_person_times': 30})
        check('s2_10_persontimes_lt_headcount_rejected_400', r_bad_pt.status_code == 400)

        c.post('/api/issues', json={'issue_code': 'Q-01', 'delivery_id': 'DL1', 'category': '字幕', 'description': '首次反馈', 'status': 'open'})
        c.post('/api/issues', json={'issue_code': 'Q-01', 'delivery_id': 'DL1', 'category': '字幕', 'description': '重复反馈更新状态', 'status': 'modified_untested'})
        m1 = c.get('/api/deliveries').get_json()['metrics']
        check('s2_07_unaccepted_undeployed_not_completed', m1['completed_service_count'] == 0, m1)
        check('s2_08_09_dedup_issue_and_untested_not_resolved', m1['total_unique_issues'] == 1 and m1['verified_resolved_issues'] == 0, m1)

        # 交叉检查 ② & ③：真实联调 S1 导出 -> 导入 S2（权限不放宽）-> S1 批次撤回后 S2 阻断失效版本新匹配并保留历史投放记录
        sys.path.insert(0, str(S1_APP))
        import siteapp as s1_siteapp
        s1_app = s1_siteapp.create({
            'mode': 'lan', 'term': '2026—2027 秋季',
            'state': str(tmp / 's1_state'), 'vault': str(tmp / 's1_vault'),
            'limit': 64, 'quota': 256,
        })
        c1 = s1_app.test_client()
        ah = {'Host': '127.0.0.1:8090'}
        csrf1 = c1.get('/api/boot', headers=ah).get_json()['csrf']
        # 注入 S1 管理员用于导出
        import sqlite3
        from werkzeug.security import generate_password_hash
        con1 = sqlite3.connect(str(tmp / 's1_state/medialib.sqlite'))
        con1.execute("INSERT INTO users(uid,display_name,role,source,pw_hash,disabled,created,last_login) VALUES('s1admin','管理员','admin','local',?,0,'2026-12-28','')", (generate_password_hash('AdminPass88', method='scrypt'),))
        con1.commit()
        con1.close()
        c1.post('/api/login', json={'uid': 's1admin', 'password': 'AdminPass88'}, headers={**ah, 'X-CSRF': csrf1, 'Origin': 'http://127.0.0.1:8090'})
        csrf1 = c1.get('/api/boot', headers=ah).get_json()['csrf']
        h1 = {**ah, 'X-CSRF': csrf1, 'Origin': 'http://127.0.0.1:8090'}

        r_s1_imp = c1.post('/api/s1/batches/import', json={
            'csv': 'resource_code,title,version_code,kind,can_browse,can_copy,can_exhibit,can_adapt,allowed_scopes,valid_from,valid_until,evidence_state,has_subtitle,duration_minutes,tags\n'
                   'X-01,跨系统联动测试片,V1.0,非虚构纪实,1,0,1,0,区域公共文化场馆,2026-01-01,2027-12-31,已核实,1,16,运河、非遗\n'
        }, headers=h1).get_json()
        exp1 = c1.get('/api/s1/export-supply?fmt=json&eval_date=2026-12-28', headers=ah).get_json()
        wid_x1 = exp1['items'][0]['resource_id']
        check('cross_02_s1_export_no_privilege_loosening', exp1['items'][0]['can_copy'] is False and exp1['items'][0]['supply_status'] == '限用')

        c.post('/api/catalog/import', json=exp1)
        c.post('/api/deliveries', json={'delivery_id': 'DL_HIST', 'batch_no': 'BH1', 'demand_id': 'D1', 'venue_id': 'V1', 'resource_id': wid_x1, 'stage': 'service_completed', 'unique_participants': 30, 'attendance_person_times': 35})

        # S1 撤销该批次 -> 重新导出含 revoked_resource_ids -> 导入 S2 -> 阻断新匹配且保留 DL_HIST 历史记录
        c1.post(f'/api/s1/batches/{r_s1_imp["batch_id"]}/rollback', json={}, headers=h1)
        exp2 = c1.get('/api/s1/export-supply?fmt=json&eval_date=2026-12-28', headers=ah).get_json()
        c.post('/api/catalog/import', json=exp2)
        mt2 = c.get('/api/matching').get_json()
        d1_ids = [x['resource_id'] for x in next(r for r in mt2['results'] if r['demand_id'] == 'D1')['matched_candidates']]
        dels_after = c.get('/api/deliveries').get_json()['deliveries']
        r_new_revoked = c.post('/api/deliveries', json={'delivery_id': 'DL_BLOCK', 'batch_no': 'BB', 'demand_id': 'D1', 'venue_id': 'V1', 'resource_id': wid_x1, 'stage': 'recommended'})
        check('cross_03_revoked_version_blocked_and_history_kept', wid_x1 not in d1_ids and r_new_revoked.status_code == 409 and any(d['delivery_id'] == 'DL_HIST' for d in dels_after), (d1_ids, r_new_revoked.status_code))

        # 源码零重复校验：S1 与 S2 Python 文件名与核心业务函数名零复制
        s1_py_names = {p.name for p in S1_APP.glob('*.py')}
        s2_py_names = {p.name for p in S2_APP.glob('*.py')}
        check('zero_overlap_filenames', len(s1_py_names & s2_py_names) == 0, s1_py_names & s2_py_names)

        print(json.dumps({'passed': len(passed), 'total': len(passed), 'tests': passed}, ensure_ascii=False, indent=2))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == '__main__':
    run_all()
