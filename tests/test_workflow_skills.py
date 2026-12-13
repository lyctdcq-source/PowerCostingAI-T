"""对话可调用的流程技能：意图识别、缺资料卡片、执行状态与结果摘要（模型调用与清洗执行以桩替代）。"""
import sys
from pathlib import Path
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import copy
import tempfile
import time
import unittest
from unittest.mock import patch

import openpyxl

import price_checks
import quota_library
import server as app
import workflow_skills
from tests.test_earthwork import SNAPSHOT


class MatchTests(unittest.TestCase):
    def test_step_names_invoke_but_questions_and_rule_edits_do_not(self):
        cases = [('数量评审', 'review', 'review.quantity'), ('帮我做一下数量评审', 'review', 'review.quantity'),
                 ('开始价格评审吧', 'review', 'review.price'), ('生成报告', 'review', 'review.report'),
                 ('资料清洗', 'review', 'review.clean'), ('资料清洗', 'earthwork', 'earthwork.clean'),
                 ('三维建模', 'earthwork', 'earthwork.model'), ('建构筑物建模', 'earthwork', 'earthwork.structures'),
                 ('放坡寻优：在合成坡度限值内同时寻优场地标高和纵横坡，找出造价最低的方案。', 'earthwork', 'earthwork.optimize'),
                 ('数量评审结果为什么不一致？', 'review', ''), ('修改资料清洗规则：忽略汇总表', 'review', ''),
                 ('标高降低0.5m', 'earthwork', ''), ('三维建模', 'review', '')]
        for text, module, expected in cases:
            self.assertEqual(workflow_skills.match(text, module), expected, text)

    def test_qualified_names_cross_modules_and_price_skills_work_everywhere(self):
        self.assertEqual(workflow_skills.match('土石方资料清洗', 'review'), 'earthwork.clean')
        self.assertEqual(workflow_skills.match('物资资料清洗', 'earthwork'), 'review.clean')
        self.assertEqual(workflow_skills.match('导入信息价', 'earthwork'), 'price.import')
        self.assertEqual(workflow_skills.match('发布信息价', 'review'), 'price.publish')
        self.assertEqual(workflow_skills.match(r'定额入库 D:\定额\损耗率.xlsx 2025版 损耗率', 'review'), 'quota.import')
        self.assertEqual(workflow_skills.match('信息价入库要准备哪些资料？', 'review'), '')
        self.assertEqual(workflow_skills.parse_form('price.import', r'导入信息价 D:\价格\2026Q4.xlsx 期次 2026Q4 除税 税率 9'),
                         {'path': r'D:\价格\2026Q4.xlsx', 'period': '2026Q4', 'tax': '除税', 'tax_rate': '9'})
        self.assertEqual(workflow_skills.parse_form('quota.import', '定额入库 /x/表.csv 2018版 损耗率 架空线路'),
                         {'path': '/x/表.csv', 'edition': '2018', 'kind': '损耗率', 'book': '架空线路'})

    def test_sources_follow_their_labels_then_file_type(self):
        self.assertEqual(workflow_skills.parse_sources(r'地形图 D:\资料\布置图.pdf，钻孔 D:\资料\勘察报告.pdf'),
                         {'terrain': r'D:\资料\布置图.pdf', 'holes': r'D:\资料\勘察报告.pdf'})
        self.assertEqual(workflow_skills.parse_sources('/a/holes.csv /a/site.dxf /a/plan.pdf'),
                         {'holes': '/a/holes.csv', 'terrain': '/a/site.dxf', 'plan': '/a/plan.pdf'})
        self.assertEqual(workflow_skills.match(r'资料清洗 C:\Users\ludon\Desktop\模拟数据\土石方三维建模', 'earthwork'), 'earthwork.clean')
        self.assertEqual(workflow_skills.parse_folders(r'资料清洗 C:\Users\ludon\Desktop\模拟数据'), [r'C:\Users\ludon\Desktop\模拟数据'])


class QuotaLibraryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.dir = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_material_table_with_section_rows_and_loss_table_with_ranges(self):
        book = openpyxl.Workbook()
        sheet = book.active
        for row in [['2018版典型材料价格表'], ['材料编码', '材料名称', '规格型号', '单位', '预算价（元）'], [None, '钢材', None, None, None],
                    ['C01020000', '型钢', '综合', 'kg', 3.5], ['C0102', '圆钢', '', 'kg', '3.2'], ['C01030000', '钢板', '', 't', None]]:
            sheet.append(row)
        book.save(self.dir / 'm.xlsx')
        draft = quota_library.parse(self.dir / 'm.xlsx', 'materials', '2018', '2018 版典型材料价格')
        self.assertEqual(draft['data']['materials'][0], ['C01020000', '型钢 综合', 'kg', 3.5, '钢材'])
        self.assertEqual(draft['count'], 2)
        self.assertTrue(any('C0102' in w for w in draft['warnings']) and any('钢板' in w for w in draft['warnings']))
        (self.dir / 'l.csv').write_text('定额册,材料类别,损耗率(%)\n电气,防火材料、堵料,3\n架空线路,钢筋（加工制作）,2~6\n,螺栓,3\n', encoding='utf-8')
        loss = quota_library.parse(self.dir / 'l.csv', 'loss_rates', '2018')
        self.assertEqual(loss['data']['架空线路']['items'][0]['range'], [2.0, 6.0])
        self.assertEqual(loss['data']['电气']['items'][0]['match'], '防火材料|堵料')
        self.assertEqual(loss['count'], 2)
        with self.assertRaisesRegex(ValueError, '定额版本'):
            quota_library.parse(self.dir / 'l.csv', 'loss_rates', '二〇一八')

    def test_published_versions_overlay_builtin_rules_until_deactivated(self):
        store = quota_library.QuotaStore(self.dir / 'q.json')
        rules = {'base_prices': {'2025': {'source': '内置', 'materials': [['C1', '型钢', 'kg', 3.96, '']]}}, 'loss_rates': {'2025': {}}}
        draft = {'kind': 'materials', 'edition': '2018', 'source': '2018 版', 'file': 'm.xlsx', 'count': 1,
                 'data': {'materials': [['C1', '型钢', 'kg', 3.5, '']]}}
        self.assertEqual(quota_library.compare(dict(draft, edition='2025'), rules), {'added': 0, 'changed': 1, 'missing': 0, 'current': 1})
        version = store.publish(draft)
        merged = store.apply(rules)
        self.assertEqual(merged['base_prices']['2018']['materials'][0][3], 3.5)
        self.assertEqual(rules['base_prices'].keys(), {'2025'})          # 内置规则不被改动
        store.deactivate(version['id'])
        self.assertNotIn('2018', store.apply(rules)['base_prices'])


class InvokeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.old = app.DATA, copy.deepcopy(app.STATE), dict(app.CONFIG), app.load, app.llm
        app.DATA = Path(self.temp.name)
        app.STATE.update(app.session_defaults(), running=False, pause=False, artifacts=[], workspace='', stage=0,
                         dataset=None, rows=[], prices=[], price_blocks=[], price_duplicates=[])
        app.CONFIG['api_key'] = ''

    def tearDown(self):
        self.wait()
        app.DATA, app.load, app.llm = self.old[0], self.old[3], self.old[4]
        app.STATE.clear(); app.STATE.update(self.old[1])
        app.CONFIG.clear(); app.CONFIG.update(self.old[2])
        self.temp.cleanup()

    def wait(self):
        for _ in range(200):
            # 后台任务在同一把锁中清除 running 并落盘，等待落盘结束再切换测试目录。
            with app.LOCK:
                if not app.STATE['running']:
                    return
            time.sleep(0.02)
        self.fail('后台任务未结束')

    def card(self):
        return app.STATE['messages'][-1].get('skill') or {}

    def test_review_skills_list_what_is_missing_before_running(self):
        app.chat('资料清洗')
        self.assertEqual((self.card()['status'], self.card()['action']), ('needs', 'workspace'))
        app.chat('数量评审')
        self.assertEqual((self.card()['id'], self.card()['action']), ('review.quantity', 'pick_review_folder'))
        app.STATE['workspace'] = self.temp.name
        app.chat('数量评审')
        self.assertEqual((self.card()['id'], self.card()['action']), ('review.quantity', 'run:review.clean'))
        app.STATE['stage'] = 1
        app.chat('数量评审')
        self.assertEqual(self.card()['action'], 'settings')
        self.assertFalse(app.STATE['running'])
        self.assertEqual(self.card()['panel'], {'view': 'quantity', 'tab': 'quantity'})

    def test_quantity_review_without_workspace_cleans_then_requires_consent(self):
        app.CONFIG['api_key'] = 'test-key'
        app.chat('数量评审')
        card = self.card()
        self.assertEqual((card['id'], card['status'], card['action']), ('review.quantity', 'needs', 'pick_review_folder'))
        self.assertIn('设计清册', app.STATE['messages'][-1]['text'])

        folder = Path(self.temp.name) / '物资评审'
        folder.mkdir()
        called = []

        def fake_load(mode, path):
            called.append(('load', path))
            app.STATE['dataset'] = {'origin': path, 'sources': [{'序号': 1}], 'targets': [{'序号': 1}]}
            app.STATE['stage'] = 1

        def fake_quantity():
            called.append(('quantity', app.STATE['workspace']))
            app.STATE['stage'] = 3
            app.STATE['rows'] = [{'band': '一致'}]

        app.load = fake_load
        with patch.object(app, 'quantity_review', fake_quantity):
            # 在对话中补充文件夹（或卡片选定文件夹）后：自动在本机清洗，确认后再衔接数量评审
            app.chat(str(folder))
            self.wait()
            self.assertEqual(app.STATE['workspace'], str(folder))
            self.assertEqual(called, [('load', str(folder))])
            self.assertEqual(self.card()['action'], 'consent')
            app.skill_invoke('review.quantity', consent=True)
            self.wait()
            self.assertEqual(called, [('load', str(folder)), ('quantity', str(folder))])
            cards = [m['skill'] for m in app.STATE['messages'] if m.get('skill')]
            self.assertIn(('review.clean', 'done'), [(c['id'], c['status']) for c in cards])
            self.assertEqual((cards[-1]['id'], cards[-1]['status']), ('review.quantity', 'done'))

    def test_running_card_ends_with_result_summary(self):
        app.STATE['workspace'] = self.temp.name

        def fake_load(mode, path):
            app.execution_log('读取工作空间')
            app.STATE['dataset'] = {'sources': [1, 2, 3], 'targets': [1, 2]}
        app.load = fake_load
        app.chat('重新清洗')
        self.wait()
        card = next(m['skill'] for m in app.STATE['messages'] if m.get('skill'))
        self.assertEqual((card['id'], card['status'], card['result']), ('review.clean', 'done', '造价物资 3 条、清册物资 2 条'))
        record = app.STATE['executions'][-1]
        self.assertEqual(record['status'], 'completed')
        self.assertTrue(any(s['text'] == '读取工作空间' for s in record['steps']))

    def test_price_review_is_a_skill_of_the_review_flow(self):
        app.chat('价格评审')
        self.assertEqual((self.card()['id'], self.card()['action']), ('review.price', 'run:review.clean'))
        app.STATE['stage'] = 1
        old = app.price_review
        app.price_review = lambda: app.STATE.update(price_results=[{'delta': 12.0, 'band': '偏差较大'}, {'delta': None, 'band': ''}])
        try:
            app.chat('开始价格评审')
            self.wait()
        finally:
            app.price_review = old
        cards = [m['skill'] for m in app.STATE['messages'] if m.get('skill')]
        self.assertEqual((cards[-2]['status'], cards[-2]['panel']['tab'], cards[-2]['result']), ('done', 'price', '比较 1 条，需关注 1 条'))
        # 价格库还没有信息价：规则复核照做，接着给出信息价入库的表单
        self.assertEqual((cards[-1]['id'], cards[-1]['action']), ('price.import', 'form'))
        self.assertIn('期次', cards[-1]['missing'])

    def test_price_import_asks_for_declarations_then_imports_from_the_chat(self):
        app.chat('导入信息价')
        self.assertEqual((self.card()['action'], self.card()['missing']), ('form', ['信息价文件', '期次']))
        path = Path(self.temp.name) / '2026Q4.xlsx'
        path.write_bytes(b'x')
        app.chat(f'导入信息价 {path} 期次 2026Q4')                 # 没声明税口径：仍回表单，不按默认值导入
        self.assertEqual((self.card()['status'], self.card()['form'][0]['value']), ('needs', str(path)))
        seen = {}

        def fake_parse(file, meta):
            seen.update(meta)
            item = {'code': 'P1', 'name': '钢芯铝绞线', 'spec': 'JL/G1A-240/30', 'unit': '吨', 'price': 18000, 'key': 'k', 'block': 1, 'approved': False, 'period': meta['period']}
            return {'items': [item], 'blocks': [{'id': 1, 'label': '导线', 'label_auto': True}], 'duplicates': [], 'rejected': [], 'warnings': [],
                    'file': path.name, 'period': meta['period'], 'tax': meta['tax'], 'tax_rate': meta['tax_rate'], 'composition': meta['composition']}
        with patch.object(app.price_library, 'parse', fake_parse):
            app.chat(f'{path} 期次 2026Q4 除税 税率 13')            # 接着表单卡片补充资料
            self.wait()
        card = [m['skill'] for m in app.STATE['messages'] if m.get('skill')][-1]
        self.assertEqual((card['id'], card['status']), ('price.import', 'done'))
        self.assertIn('1 块待确认标签', card['result'])
        self.assertEqual((seen['tax'], seen['tax_rate'], seen['period']), ('除税', 13.0, '2026Q4'))
        # 发布：先确认标签，再审核
        app.chat('发布信息价')
        self.assertEqual((self.card()['id'], self.card()['action']), ('price.publish', 'open'))
        app.STATE['price_blocks'][0]['label_auto'] = False
        app.chat('发布信息价')
        self.assertEqual(self.card()['action'], 'approve')
        app.skill_invoke('price.publish', inputs={'approve': True}, user='admin')
        self.wait()
        self.assertEqual((len(app.STATE['versions']), app.STATE['versions'][-1]['period']), (1, '2026Q4'))
        self.assertIn('admin', app.STATE['prices'][0]['review_note'])

    def test_quota_import_drafts_then_publishes_on_confirmation(self):
        old_store = app.QUOTA
        app.QUOTA = quota_library.QuotaStore(Path(self.temp.name) / 'quota.json')
        app.QUOTA_DRAFT.clear()
        try:
            table = Path(self.temp.name) / 'loss.csv'
            table.write_text('材料类别,损耗率\n防火材料,2.5\n', encoding='utf-8')
            app.chat(f'定额入库 {table} 2018版 损耗率')               # 表里没有定额册列，也没选：回表单
            self.assertEqual((self.card()['status'], self.card()['action']), ('needs', 'form'))
            self.assertIn('属于哪一册', app.STATE['messages'][-1]['text'])
            app.chat(f'定额入库 {table} 2018版 损耗率 电气')
            self.wait()
            cards = [m['skill'] for m in app.STATE['messages'] if m.get('skill')]
            self.assertEqual((cards[-2]['status'], cards[-1]['status'], cards[-1]['action']), ('done', 'ready', 'quota_publish'))
            self.assertIn('2018 版损耗率 1 条', cards[-2]['result'])
            self.assertEqual(app.QUOTA.summary(), [])                 # 确认前不入库
            app.quota_publish('admin')
            card = [m['skill'] for m in app.STATE['messages'] if m.get('skill')][-1]
            self.assertEqual((card['status'], card['result']), ('done', '已入库 v1：2018 版损耗率 1 条'))
            self.assertEqual(price_checks.load_rules()['loss_rates']['2018']['电气']['items'][0]['range'], [2.5, 2.5])
        finally:
            app.QUOTA = old_store
            app.QUOTA_DRAFT.clear()

    def test_earthwork_clean_asks_for_files_then_takes_paths_from_the_chat(self):
        app.earthwork_chat('资料清洗', None)
        card = self.card()
        self.assertEqual((card['action'], card['missing']), ('form', ['地形与场地图', '钻孔资料']))
        self.assertEqual([f['slot'] for f in card['form']], ['terrain', 'holes', 'plan', 'structures'])
        app.earthwork_chat('地形图 /no/such/site.dxf，钻孔 /no/such/holes.csv', None)
        card = self.card()
        self.assertEqual(card['status'], 'needs')
        self.assertIn('文件不存在', app.STATE['messages'][-1]['text'])
        self.assertEqual(card['form'][0]['value'], '/no/such/site.dxf')

    def test_earthwork_steps_need_their_predecessors(self):
        app.earthwork_chat('三维建模', None)
        self.assertEqual((self.card()['id'], self.card()['action'], self.card()['missing']),
                         ('earthwork.model', 'form', ['地形与场地图', '钻孔资料']))
        app.earthwork_chat('建构筑物建模', None)
        self.assertEqual(self.card()['action'], 'run:earthwork.model')
        app.earthwork_chat('建构筑物建模', SNAPSHOT)
        self.assertEqual((self.card()['status'], self.card()['action']), ('ready', 'structures'))

    def _make_mock_workspace(self):
        root = Path(self.temp.name) / '模拟数据'
        ew_dir = root / '土石方三维建模'
        st_dir = root / '建构筑物建模' / '01_总平面与土建总说明'
        ew_dir.mkdir(parents=True)
        st_dir.mkdir(parents=True)
        (ew_dir / '01_场地地形与布置图.pdf').write_bytes(b'%PDF-1.4')
        (ew_dir / '03_钻孔柱状图.pdf').write_bytes(b'%PDF-1.4')
        (ew_dir / '04_勘探点平面位置图.pdf').write_bytes(b'%PDF-1.4')
        (st_dir / '02-站区土建总平面及竖向布置图.pdf').write_bytes(b'%PDF-1.4')
        (st_dir / '220kV变电站工程土建专业总说明书.pdf').write_bytes(b'%PDF-1.4')
        return root, ew_dir, root / '建构筑物建模'

    def _fake_clean_report(self):
        return {
            'base': {'contours': {'total': 100, 'pending': 0}, 'points': {'with_elevation': 50, 'total': 50},
                     'land': {'closed': True}, 'platform': {'area': 29969}},
            'holes': {'count': 93, 'layers': 307, 'problem_count': 0},
            'sources': {'plan': '04_勘探点平面位置图.pdf'},
            'checklist': {'ready': True, 'missing': []},
            'warnings': [],
        }

    def test_earthwork_clean_uses_workspace_for_terrain_and_structures(self):
        root, ew_dir, st_dir = self._make_mock_workspace()
        app.STATE['workspace'] = str(root)
        called = {}

        def fake_clean(folder, terrain, holes, plan, **kwargs):
            called.update(folder=str(folder), terrain=terrain, holes=holes, plan=plan)
            return self._fake_clean_report()

        with patch.object(app.earthwork_clean, 'clean_sources', fake_clean):
            app.earthwork_chat('资料清洗', None)
            self.wait()

        self.assertEqual(Path(called['terrain']).name, '01_场地地形与布置图.pdf')
        self.assertEqual(Path(called['holes']).name, '03_钻孔柱状图.pdf')
        self.assertEqual(Path(called['plan']).name, '04_勘探点平面位置图.pdf')
        self.assertEqual(Path(app.ew_state()['structures_folder']).resolve(), st_dir.resolve())
        manifest = ew_dir / app.earthwork_clean.OUTPUT_DIR / '建构筑物核心图纸清单.csv'
        self.assertTrue(manifest.is_file())
        card = [m['skill'] for m in app.STATE['messages'] if m.get('skill')][-1]
        self.assertEqual((card['id'], card['status']), ('earthwork.clean', 'done'))
        self.assertIn('建构筑物核心施工图 2 份', card['result'])

    def test_earthwork_model_without_workspace_prompts_pdfs_then_runs_full_autoflow(self):
        root, ew_dir, st_dir = self._make_mock_workspace()
        app.earthwork_chat('三维建模', None)
        card = self.card()
        self.assertEqual((card['id'], card['status'], card['action']), ('earthwork.model', 'needs', 'form'))
        self.assertIn('PDF', app.STATE['messages'][-1]['text'])

        fake_stats = {
            'time': '2026-12-03T12:00:00', 'grid': '179×145', 'dx': 2.0, 'dem_range': [1830.0, 1855.0],
            'platform_area': 29969.0, 'spots': 539, 'contours': 263, 'holes': 93,
            'collar_mean_abs': 0.1, 'collar_max': 0.5, 'units': {'粘土': 90}, 'cv': {}, 'warnings': [],
        }
        fake_items = [{'id': 'ctrl_bldg', 'name': '主控通信楼'}]
        fake_rep = {'site_plan': '02-站区土建总平面及竖向布置图.pdf', 'summary': '已自动识别出 1 项建构筑物'}

        with patch.object(app.earthwork_clean, 'clean_sources', return_value=self._fake_clean_report()), \
             patch.object(app.earthwork_model, 'build', return_value=fake_stats), \
             patch.object(app.earthwork, 'load_model', return_value={'platform': [[0, 0], [200, 0], [200, 160], [0, 160]]}), \
             patch.object(app.earthwork_structures, 'auto_extract_structures', return_value=(fake_items, [200.0, 160.0], fake_rep)), \
             patch.object(app.earthwork_structures, 'save_structures_data') as save_st:
            # 用户在对话中补充必需的 PDF 资料后，自动依次执行资料清洗 → 三维建模 → 建构筑物识别
            app.earthwork_chat(f'地形图 {ew_dir / "01_场地地形与布置图.pdf"}，钻孔 {ew_dir / "03_钻孔柱状图.pdf"}', None)
            self.wait()

        cards = [m['skill'] for m in app.STATE['messages'] if m.get('skill')]
        done_ids = [c['id'] for c in cards if c['status'] == 'done']
        self.assertEqual(done_ids, ['earthwork.clean', 'earthwork.model', 'earthwork.structures'])
        self.assertTrue(save_st.called)
        flow = app.ew_state().get('autoflow')
        self.assertTrue(flow and flow['structures'] and not flow['done'])

        snap = copy.deepcopy(SNAPSHOT)
        snap['structures'] = {'pitCut': 1200, 'rock': 300, 'rubbleVol': 200, 'gravelVol': 80,
                              'pitBackfill': 500, 'extraSpoil': 700, 'subCost': 1500000}
        app.earthwork_autoflow_done({'id': flow['id'], 'snapshot': snap})
        self.assertTrue(app.ew_state()['autoflow']['done'])
        summary = app.STATE['messages'][-1]['text']
        self.assertIn('标高寻优完成', summary)
        self.assertIn('建构筑物建模完成', summary)

    def test_optimize_card_finishes_when_the_engine_reports_back(self):
        app.llm = lambda *a, **k: self.fail('未配置模型时不应调用模型')
        app.earthwork_chat('标高寻优', SNAPSHOT); self.wait()
        pending = app.STATE['earthwork']['pending']
        self.assertTrue(pending['card'])
        app.earthwork_result({'id': pending['id'], 'steps': [{'label': '寻优', 'ok': True}], 'before': SNAPSHOT, 'after': SNAPSHOT}); self.wait()
        card = next(m['skill'] for m in app.STATE['messages'] if m.get('skill'))
        self.assertEqual(card['status'], 'done')
        self.assertIn('1843.07', card['result'])


if __name__ == '__main__':
    unittest.main()
