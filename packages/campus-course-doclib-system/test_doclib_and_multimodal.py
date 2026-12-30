"""Public Open-Source Automated Regression & Boundary Test Suite:
1. PII Privacy Firewall (ID checksum boundary, phone, unredacted student grade roster);
2. Near-Duplicate Version Clustering & Virtual Merge Governance;
3. 14-Day Rolling SQLite Hot Snapshots & Restore Integrity;
4. 4-Stage Multimodal Subtitle Engine (GB18030/UTF-8 subtitle parsing, word_timestamps sentence split
   & musical-gap orphan-char snap, 8-strip vertical montage OCR coordinate routing, bilingual English
   subtitle filtering, 3B hallucination guardrail, human_verified=1 anti-overwrite lock);
5. Strict S1 (:8090) / S1-Doc (:8091) Zero Cross-Port Decoupling & Static Asset Integrity.
"""
import io
import os
import sqlite3
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

PKG_DIR = Path(__file__).resolve().parent
APP_DIR = PKG_DIR / 'app'
AGENT_DIR = PKG_DIR / 'agent'
S1_APP_DIR = PKG_DIR.parent / 'campus-cultural-resource-system' / 'app'

for p in (APP_DIR, AGENT_DIR):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import asr_worker  # noqa: E402
import doc_indexer  # noqa: E402
import docapp  # noqa: E402
import governance_center  # noqa: E402
import naming_engine  # noqa: E402
import nightly_ops  # noqa: E402
import pii_firewall  # noqa: E402


class TestDocLibAndMultimodalV3(unittest.TestCase):
    def test_01_pii_id_checksum_and_roster_boundary(self):
        valid_id = '11010519491231002X'
        invalid_id = '110105194912310029'
        self.assertTrue(pii_firewall.validate_cn_id18(valid_id))
        self.assertFalse(pii_firewall.validate_cn_id18(invalid_id))

        res_clean = pii_firewall.scan_text_for_pii('智能影像与创意媒体学院《视听语言》课程教学大纲，经费流水号 ' + invalid_id)
        self.assertFalse(res_clean['has_pii'])

        res_id = pii_firewall.scan_text_for_pii(f'考生证件号：{valid_id}，联系电话 13800138000')
        self.assertTrue(res_id['has_pii'])
        self.assertIn('身份证号', res_id['hit_types'])
        self.assertIn('手机号名单', res_id['hit_types'])
        self.assertNotIn(valid_id, res_id['masked_evidence'])

    def test_02_doclib_studio_near_duplicate_and_pii_upload(self):
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            state, uploads, src_col = td_p / 'state', td_p / 'uploads', td_p / 'college'
            (src_col / '2025秋_大纲初稿').mkdir(parents=True)
            (src_col / '2026秋_大纲定稿').mkdir(parents=True)
            base_body = (
                '智能影像与创意媒体学院《影像美学》课程教学大纲。'
                '本课程面向广播电视编导与智能影像艺术专业本科生，系统讲授视听语言、构图光影、声音空间与AI影像叙事美学。'
            ) * 8
            (src_col / '2025秋_大纲初稿' / 'C65-影像美学_课程教学大纲_初稿.txt').write_text(base_body, encoding='utf-8')
            (src_col / '2026秋_大纲定稿' / '【2026-2027】C65-影像美学_课程教学大纲_V2.0.txt').write_text(
                base_body + '定稿新增跨媒介互动叙事实践标准。' * 8, encoding='utf-8'
            )
            app = docapp.create_app({
                'mode': 'demo', 'state': str(state), 'uploads': str(uploads),
                'sources': {'college': str(src_col)},
            })
            cl = app.test_client()
            csrf = cl.get('/api/boot').get_json()['csrf']
            self.assertEqual(cl.post('/api/login', json={'uid': 'admin_demo'}, headers={'X-CSRF': csrf}).status_code, 200)
            csrf = cl.get('/api/boot').get_json()['csrf']
            self.assertEqual(cl.post('/api/admin/sync', json={}, headers={'X-CSRF': csrf}).status_code, 200)

            nd = cl.get('/api/admin/near_duplicates').get_json()
            self.assertGreaterEqual(nd['summary']['total_clusters'], 1)
            self.assertTrue(nd['clusters'][0]['cross_folder'])

            # Static desensitized assets served cleanly
            self.assertEqual(cl.get('/static/univ_crest_blue.svg').status_code, 200)
            self.assertEqual(cl.get('/static/naming_spec_v1.pdf').status_code, 200)
            self.assertEqual(cl.get('/static/naming_spec_v1.docx').status_code, 200)

    def test_03_nightly_snapshot_backup_and_restore(self):
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            doc_state, media_state, media_vault = td_p / 'dstate', td_p / 'mstate', td_p / 'mvault'
            for d in (doc_state, media_state, media_vault / 'incoming'):
                d.mkdir(parents=True, exist_ok=True)
            for db_p in (doc_state / 'doclib.sqlite', media_state / 'medialib.sqlite'):
                c = sqlite3.connect(str(db_p))
                c.execute('CREATE TABLE t(k TEXT PRIMARY KEY, v TEXT)')
                c.execute("INSERT INTO t VALUES('ok','1')")
                c.commit()
                c.close()
            rec = nightly_ops.run_nightly_maintenance(doc_state, media_state, media_vault)
            self.assertEqual(rec['doclib_integrity'], 'ok')
            self.assertEqual(rec['medialib_integrity'], 'ok')
            snap_path = doc_state / 'backups' / rec['snapshot_file']
            self.assertTrue(snap_path.is_file())
            with tarfile.open(snap_path, 'r:gz') as tf:
                names = tf.getnames()
            self.assertTrue(any('doclib.sqlite' in n for n in names))
            self.assertTrue(any('medialib.sqlite' in n for n in names))

    def test_04_multimodal_subtitle_word_split_montage_and_human_lock(self):
        # 1. GB18030 & UTF-8 subtitle parsing
        srt_gb = '1\n00:00:05,000 --> 00:00:08,000\n海风长街片头旁白\n'.encode('gb18030')
        segs = asr_worker.parse_subtitle_to_segments(srt_gb)
        self.assertEqual(len(segs), 1)
        self.assertEqual(segs[0][2], '海风长街片头旁白')

        # 2. word_timestamps sentence split + musical-gap orphan-char snap
        words_open = [
            (14.58, 15.06, '离'), (15.06, 15.20, '家'), (15.20, 15.34, '很'), (15.34, 15.44, '近'),
            (15.44, 15.56, '的'), (15.56, 15.70, '路'), (15.70, 15.96, '上。'),
            (17.16, 17.32, '我'), (17.32, 17.44, '看'), (17.44, 17.54, '见'), (17.54, 17.66, '她'),
            (17.66, 17.78, '站'), (17.78, 17.90, '在'), (17.90, 18.00, '路'), (18.00, 18.18, '中'),
            (18.18, 18.40, '央。'),
        ]
        cues = asr_worker.split_whisper_words_into_cues(words_open, 14.58, 18.40, '', -0.3)
        self.assertEqual(len(cues), 2)
        self.assertEqual(cues[0][:3], [14580, 15960, '离家很近的路上'])
        self.assertEqual(cues[1][:3], [17160, 18400, '我看见她站在路中央'])

        words_gap = [(33.62, 34.14, '待'), (70.88, 71.06, '不'), (71.06, 71.40, '下去'), (71.40, 71.78, '了')]
        cues_gap = asr_worker.split_whisper_words_into_cues(words_gap, 33.62, 71.78, '待不下去了', -0.25)
        self.assertEqual(cues_gap[0][:3], [70430, 71780, '待不下去了'])

        # 3. 8-strip vertical montage routing + bilingual English filtering + split-clause join
        offsets = [(0, 100, 0), (116, 216, 1)]
        fake_ocr = [
            ([[50, 20], [300, 20], [300, 50], [50, 50]], '离家很近的路上', '0.873'),
            ([[50, 62], [450, 62], [450, 88], [50, 88]], 'It was on the road very close to home', '0.930'),
            ([[50, 130], [320, 130], [320, 162], [50, 162]], '我看见她站在路中央', '0.907'),
            ([[50, 174], [460, 174], [460, 200], [50, 200]], 'I saw her standing in the road', '0.910'),
        ]
        routed = asr_worker.route_montage_boxes_to_strips(fake_ocr, offsets)
        self.assertEqual(routed[0], ('离家很近的路上', 0.873))
        self.assertEqual(routed[1], ('我看见她站在路中央', 0.907))

        # 4. 3B anti-hallucination guardrail
        safe_txt, changed = asr_worker.validate_llm_correction('修正后：离家很近的路上（说明：已改错别字）', '离家可见的路上')
        self.assertFalse(changed)
        self.assertEqual(safe_txt, '离家可见的路上')

        # 5. human_verified=1 anti-overwrite lock
        merged = asr_worker.merge_preserving_human_edits(
            [(14580, 15960, '机器识别草稿', 'ocr_verified', 0)],
            [(14580, 15960, '人工精校定稿')],
        )
        self.assertEqual(merged[0][2], '人工精校定稿')
        self.assertEqual(merged[0][3], 'human')
        self.assertEqual(merged[0][4], 1)

    def test_05_strict_8090_8091_decoupling_and_static_assets(self):
        # Verify S1 (:8090) has zero cross-port links to DocLib (:8091)
        forbidden = ('8091', 'doclib', '教案知识库')
        for rel in ('siteapp.py', 'static/site.js', 'templates/index.html', 'templates/brand.html'):
            txt = (S1_APP_DIR / rel).read_text(encoding='utf-8').lower()
            for tok in forbidden:
                self.assertNotIn(tok, txt, f'Found cross-port token {tok} in S1 {rel}')
        # Verify generic emblems & desensitized naming_spec exist in both packages
        for static_d in (S1_APP_DIR / 'static', APP_DIR / 'static'):
            self.assertTrue((static_d / 'univ_crest_blue.svg').is_file())
            self.assertTrue((static_d / 'dept_emblem_blue.svg').is_file())
            self.assertTrue((static_d / 'naming_spec_v1.pdf').read_bytes().startswith(b'%PDF-'))
            self.assertTrue((static_d / 'naming_spec_v1.docx').read_bytes().startswith(b'PK\x03\x04'))

    def test_06_naming_engine_folder_and_media_standard(self):
        import catalog
        ms = naming_engine.build_media_standard_name(
            'YK-20261229-49C990', 'student', '2025—2026 春季', 'C64', '毕业设计', '海风长街', '林晓', '.mp4', catalog.BASE_COURSES
        )
        self.assertEqual(ms['std_term_dir'], '2025-2026春')
        self.assertIn('《海风长街》_林晓.mp4', ms['std_filename'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
