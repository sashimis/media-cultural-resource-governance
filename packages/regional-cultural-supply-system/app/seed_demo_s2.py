"""为 S2《区域文化资源供给分析系统 V1.0》写入显式标注的合成测试演示样例（用于离线演示与说明书截图）。"""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from regional_app import create_regional_app


def seed_s2_demo(state_dir):
    app = create_regional_app(state_dir)
    c = app.test_client()

    # 1. 导入模拟上游 S1 导出的脱敏供给清单（显式标注合成测试数据）
    c.post('/api/catalog/import', json={
        'source_label': '合成测试供给目录（非实地统计）',
        'eval_date': '2026-12-28',
        'items': [
            {
                'resource_id': 'SYN-RES-001', 'resource_code': 'CR-001', 'version_code': 'V1.2',
                'title': '【合成样例】大运河非遗手作微纪录', 'kind': '非虚构纪实',
                'tags': ['运河', '非遗', '城市记忆'], 'duration_minutes': 12.5,
                'has_subtitle': True, 'web_compatible': True, 'supply_status': '可供',
                'allowed_purposes': ['区域公共文化场馆展映', '跨校学术观摩'], 'can_copy': False,
                'valid_from': '2026-01-01', 'valid_until': '2027-12-31',
                'reasons': ['权利齐备、在有效期内'],
            },
            {
                'resource_id': 'SYN-RES-002', 'resource_code': 'CR-002', 'version_code': 'V1.0',
                'title': '【合成样例】老城街巷口述史（缺字幕版）', 'kind': '非虚构纪实',
                'tags': ['城市记忆', '口述史', '乡村'], 'duration_minutes': 18.0,
                'has_subtitle': False, 'web_compatible': True, 'supply_status': '限用',
                'allowed_purposes': ['区域公共文化场馆展映'], 'can_copy': False,
                'valid_from': '2026-01-01', 'valid_until': '2027-06-30',
                'reasons': ['暂缺无障碍中文字幕'],
            },
            {
                'resource_id': 'SYN-RES-003', 'resource_code': 'CR-003', 'version_code': 'V1.0',
                'title': '【合成样例】生态湿地航拍诗意短片（原始高码率）', 'kind': '实验与跨媒介',
                'tags': ['生态', '乡村', '航拍'], 'duration_minutes': 9.0,
                'has_subtitle': True, 'web_compatible': False, 'supply_status': '限用',
                'allowed_purposes': ['区域公共文化场馆展映'], 'can_copy': False,
                'valid_from': '2026-01-01', 'valid_until': '2027-06-30',
                'reasons': ['原始编码待转制通用 H.264 兼容流'],
            },
        ],
    })

    # 2. 登记 3 个区域公共文化服务点位
    c.post('/api/venues', json={'venue_id': 'VN-01', 'venue_name': '江宁区某社区文化活动中心（测试点位）', 'venue_type': '社区文化中心', 'district': '城南片区', 'terminal_profile': 'standard_h264_box', 'network_profile': '社区普通宽带'})
    c.post('/api/venues', json={'venue_id': 'VN-02', 'venue_name': '滨河农家书屋（测试点位）', 'venue_type': '乡村农家书屋', 'district': '近郊片区', 'terminal_profile': 'standard_h264_box', 'network_profile': '离线优盘放映'})
    c.post('/api/venues', json={'venue_id': 'VN-03', 'venue_name': '区青少年美育实践馆（测试点位）', 'venue_type': '中小学美育基地', 'district': '主城片区', 'terminal_profile': 'pro_4k_player', 'network_profile': '校园/政务专线'})

    # 3. 登记 3 张多约束需求单（1 张精准匹配 + 1 张缺字幕零匹配 + 1 张终端编码零匹配）
    c.post('/api/demands', json={
        'demand_id': 'DM-01', 'venue_id': 'VN-01', 'title': '周末非遗文化银发观影专场',
        'audience_group': '社区老年居民', 'purpose': '区域公共文化场馆展映',
        'topics': ['非遗', '运河'], 'start_date': '2026-12-28', 'end_date': '2026-12-30',
        'min_minutes': 5, 'max_minutes': 30, 'require_captions': True,
    })
    c.post('/api/demands', json={
        'demand_id': 'DM-02', 'venue_id': 'VN-02', 'title': '乡村记忆口述史无障碍展映',
        'audience_group': '乡村听障与老年群体', 'purpose': '区域公共文化场馆展映',
        'topics': ['口述史'], 'start_date': '2026-12-28', 'end_date': '2026-12-29',
        'min_minutes': 10, 'max_minutes': 40, 'require_captions': True,
    })
    c.post('/api/demands', json={
        'demand_id': 'DM-03', 'venue_id': 'VN-02', 'title': '乡村生态文明户外大屏展播',
        'audience_group': '亲子家庭', 'purpose': '区域公共文化场馆展映',
        'topics': ['生态', '航拍'], 'start_date': '2026-12-28', 'end_date': '2026-12-29',
        'min_minutes': 5, 'max_minutes': 20, 'require_captions': True, 'terminal_profile': 'standard_h264_box',
    })

    # 4. 登记四态投放记录与问题复测闭环样例
    c.post('/api/deliveries', json={'delivery_id': 'DLV-01', 'batch_no': 'B202612-01', 'demand_id': 'DM-01', 'venue_id': 'VN-01', 'resource_id': 'SYN-RES-001', 'stage': 'service_completed', 'unique_participants': 46, 'attendance_person_times': 52, 'feedback_note': '合成测试：画面与字幕清晰'})
    c.post('/api/deliveries', json={'delivery_id': 'DLV-02', 'batch_no': 'B202612-02', 'demand_id': 'DM-01', 'venue_id': 'VN-03', 'resource_id': 'SYN-RES-001', 'stage': 'venue_accepted', 'feedback_note': '已确认接收，排期尚未投放'})
    c.post('/api/issues', json={'issue_code': 'ISS-2026-01', 'delivery_id': 'DLV-01', 'demand_id': 'DM-01', 'category': '字幕字号适配', 'description': '老年专场需放大字幕外挂样式', 'status': 'retest_passed', 'retest_note': '已调整并复测通过'})
    c.post('/api/issues', json={'issue_code': 'ISS-2026-02', 'delivery_id': 'DLV-02', 'demand_id': 'DM-02', 'category': '无障碍字幕缺失', 'description': '候选片缺少中文字幕轨', 'status': 'modified_untested', 'retest_note': '已补配字幕草稿，待场馆复测'})
    return app


if __name__ == '__main__':
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else (HERE.parent / 'state_s2_demo')
    seed_s2_demo(target)
    print('S2 demo seeded at:', target)
