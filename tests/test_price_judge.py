"""价格评审第二遍：词面召回、模型判定与人工指定参考条目。

模型只在程序召回的候选里选，不接受候选以外的编号，也不接受漏答；置信度不足的不作为参考条目。
判定结果与人工指定都存成“指定”，阈值或口径改变后重算仍然沿用。
"""
import sys
from pathlib import Path
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import unittest
from unittest.mock import patch

import price_library as PL
import server


def entry(code, name, spec, unit, price, **extra):
    record = dict(code=code, name=name, spec=spec, unit=unit, price=price, tax='含税', tax_rate=13.0,
                  composition=1.0, period='20261031', region='XX公司', block=1, block_label='主网设备',
                  source='信息价1031.xlsx', row=int(code[-3:]), notes='', **extra)
    record['key'] = PL.item_key(record)
    return record


LIBRARY = [
    entry('B01R003', '110kV三相三绕组油浸式电力变压器', 'SSZ-50000/110', '台', 3380000),
    entry('B01R004', '110kV三相双绕组油浸式电力变压器', 'SZ-50000/110', '台', 2700000),
    entry('B01R005', '110kV三相三绕组油浸式电力变压器', 'SSZ-63000/110', '台', 3530000),
    entry('B02R010', '铝包钢芯铝绞线', 'JL/LB20A-300/40', '吨', 21011),
    entry('B02R011', '复合绝缘子', 'FXBW4-35/100', '只', 285),
]
SOURCES = [
    {'序号': 1, 'Estimation_Name': '110kV 三相三绕组油浸式电力变压器　SSZ20-50000/110', '型号及规范': '',
     'Estimation_Unit': '台', 'Estimation_Quantity': '1', 'Estimation_Price': '3280000', 'Supply_Type': '甲设',
     '层级': '主变压器系统'},
    # 导线这类写法差异已由属性解析在本机认定（JL/LB20A 300/40 ＝ JL/LB20A-300/40），留给模型的是型号写法本机判不了的
    {'序号': 2, 'Estimation_Name': '复合绝缘子　FXBW-35/100', '型号及规范': '', 'Estimation_Unit': '只',
     'Estimation_Quantity': '30', 'Estimation_Price': '260', 'Supply_Type': '乙材', '层级': '配电装置',
     '市场价': 270, '比价基准': '主材价差表市场价（不含税）'},
]


class RecallTests(unittest.TestCase):

    def test_model_fragments_recall_a_different_spelling(self):
        """SSZ20-50000/110 要能召回 SSZ-50000/110：靠型号拆出的“50000”“110”。"""
        index = PL.build_recall_index(LIBRARY)
        got = PL.recall(dict(name='110kV 三相三绕组油浸式电力变压器　SSZ20-50000/110', spec='', unit='台'),
                        LIBRARY, index)
        self.assertEqual(got[0][0]['code'], 'B01R003')
        self.assertEqual(got[0][1], 100.0)                       # 分数归一到最高分
        self.assertGreater(len(got), 1)

    def test_unit_that_cannot_convert_is_ranked_lower(self):
        index = PL.build_recall_index(LIBRARY)
        ranked = PL.recall(dict(name='铝包钢芯铝绞线　JL/LB20A 300/40', spec='', unit='吨'), LIBRARY, index)
        self.assertEqual(ranked[0][0]['code'], 'B02R010')
        wrong_unit = PL.recall(dict(name='铝包钢芯铝绞线　JL/LB20A 300/40', spec='', unit='米'), LIBRARY, index)
        self.assertLess(wrong_unit[0][1], ranked[0][1])

    def test_nothing_recalled_without_shared_words(self):
        index = PL.build_recall_index(LIBRARY)
        self.assertEqual(PL.recall(dict(name='完全无关的东西', spec='', unit='台'), LIBRARY, index), [])


class JudgeTests(unittest.TestCase):

    def setUp(self):
        server.STATE.update(prices=[dict(x) for x in LIBRARY], price_results=[], price_picks={}, price_web_refs={}, rows=[],
                            messages=[], logs=[], threshold=10, cost_tax='', stage=1, scope='', pause=False,
                            dataset=dict(label='样例', origin='', warnings=[], targets=[],
                                         sources=[dict(x) for x in SOURCES]))
        self.key = server.CONFIG['api_key']
        self.base_url = server.CONFIG['base_url']
        server.CONFIG['api_key'] = 'test-key'
        server.price_review()

    def tearDown(self):
        # STATE 是全局的：指定记录与价格库必须还原，否则后面的用例会读到本用例的残留
        server.STATE.update(price_picks={}, price_web_refs={}, prices=[], price_results=[], rows=[], dataset=None)
        server.CONFIG['api_key'] = self.key
        server.CONFIG['base_url'] = self.base_url

    def judge(self, reply):
        with patch.object(server, 'llm', return_value=reply) as call:
            server.price_judge()
        return call

    def test_pending_items_get_candidates_and_a_pick(self):
        self.assertEqual([r['status'] for r in server.STATE['price_results']], ['型号不同', '型号不同'])
        call = self.judge({'results': [
            {'id': '1', 'code': 'B01R003', 'confidence': 90, 'reason': '同为110kV三绕组50000kVA，型号写法不同'},
            {'id': '2', 'code': 'B02R011', 'confidence': 88, 'reason': '同为35kV 100kN棒形复合绝缘子'}]})
        prompt = call.call_args[0][0]
        self.assertIn('候选 B01R003', prompt)
        self.assertIn('不要勉强凑', prompt)
        self.assertNotIn('相关度', prompt)                        # 召回分不给模型，避免被分数带偏
        first = server.STATE['price_results'][0]
        self.assertEqual((first['status'], first['pick']['by'], first['pick']['confidence']), ('已比较', '模型', 90))
        self.assertAlmostEqual(first['delta'], (3280000 - 3380000) / 3380000 * 100, places=6)
        self.assertIn('模型指定参考条目（置信度 90）：同为110kV三绕组50000kVA', first['reason'])
        self.assertIn('认定同一物资 2 条', server.STATE['messages'][-1]['text'])

    def test_low_confidence_and_none_are_not_adopted(self):
        self.judge({'results': [{'id': '1', 'code': 'B01R003', 'confidence': 40, 'reason': '不确定'},
                                {'id': '2', 'code': 'none', 'confidence': 95, 'reason': '候选里没有同一物资'}]})
        self.assertEqual(server.STATE['price_picks'], {})
        self.assertEqual([r['status'] for r in server.STATE['price_results']], ['型号不同', '型号不同'])
        self.assertIn('置信度不足 2 条', server.STATE['messages'][-1]['text'])

    def test_invented_code_or_missing_row_fails_the_batch(self):
        self.judge({'results': [{'id': '1', 'code': 'B09R999', 'confidence': 99, 'reason': '编造的编号'},
                                {'id': '2', 'code': 'B02R011', 'confidence': 90, 'reason': '对的'}]})
        self.assertEqual(server.STATE['price_picks'], {})        # 整批作废，不采信其中任何一条
        self.assertIn('请求失败', server.STATE['messages'][-1]['text'])
        self.assertTrue(any('漏答' in x['text'] for x in server.STATE['logs']))

    def test_manual_pick_overrides_and_survives_recompute(self):
        self.judge({'results': [{'id': '1', 'code': 'B01R003', 'confidence': 90, 'reason': '同一物资'},
                                {'id': '2', 'code': 'B02R011', 'confidence': 88, 'reason': '同一物资'}]})
        server.STATE['price_picks']['1'] = dict(code='B01R005', by='人工', reason='按容量复核应取63000', confidence=100)
        server.price_compare(server.price_items(server.STATE['dataset']['sources']), server.set_exclusions())
        first = server.STATE['price_results'][0]
        self.assertEqual(first['reference']['code'], 'B01R005')
        self.assertIn('人工指定参考条目', first['reason'])
        server.chat('价格阈值 30', admin=True)                     # 改阈值重算，指定仍然生效
        self.assertEqual(server.STATE['price_results'][0]['reference']['code'], 'B01R005')

    def test_pick_pointing_at_a_removed_entry_is_reported(self):
        server.STATE['price_picks']['1'] = dict(code='B09R999', by='人工', reason='', confidence=100)
        server.price_compare(server.price_items(server.STATE['dataset']['sources']), server.set_exclusions())
        first = server.STATE['price_results'][0]
        self.assertEqual(first['status'], '指定条目已失效')
        self.assertIn('不在当前价格库版本里', first['reason'])

    def test_judge_needs_results_and_a_key(self):
        server.STATE['price_results'] = []
        with self.assertRaisesRegex(ValueError, '请先执行价格评审'):
            server.price_judge()
        server.price_review()
        server.CONFIG['api_key'] = ''
        with self.assertRaisesRegex(ValueError, 'API Key'):
            server.price_judge()

    def test_web_search_fallback_and_three_stage_skill(self):
        """信息价库 LLM 未匹配到的条目自动走联网搜索参考价：校验 URL 来源、按口径换算并标 D 级参考价。"""
        server.CONFIG['base_url'] = 'https://api.deepseek.com'
        fake_hits = [{'title': '2026年110kV主变市场参考价', 'url': 'https://example.com/trans-price',
                      'site_name': '电力造价网', 'date': '2026-08-15', 'authority': 3, 'rerank_score': 2.0,
                      'summary': '110kV油浸式电力变压器 SSZ20-50000/110 含税市场参考价约 3000000 元/台。'}]
        # 第1次 LLM 为信息价库匹配：#1 未匹配，#2 匹配到 B02R011；第2次 LLM 为联网查价抽取：#1 命中有效 URL
        llm_replies = [
            {'results': [
                {'id': '1', 'code': 'none', 'confidence': 20, 'reason': '信息价库无对应条目'},
                {'id': '2', 'code': 'B02R011', 'confidence': 92, 'reason': '同规格铝绞线'},
            ]},
            {'results': [
                {'id': '1', 'found': True, 'price': 3000000, 'unit': '台', 'tax': '含税',
                 'source_title': '2026年110kV主变市场参考价', 'source_url': 'https://example.com/trans-price',
                 'source_date': '2026-08-15', 'confidence': 85, 'reason': '电力造价网2026年8月参考价'},
            ]},
        ]
        with patch.object(server.web_search, 'search', return_value=fake_hits), \
             patch.object(server, 'llm', side_effect=llm_replies):
            server.price_review_skill()
        first, second = server.STATE['price_results']
        self.assertEqual(second['status'], '已比较')
        self.assertEqual(second['grade'], 'A')
        self.assertEqual(first['status'], '联网比价')
        self.assertEqual(first['grade'], 'D')
        self.assertTrue(first['reference']['web'])
        self.assertEqual(first['reference']['url'], 'https://example.com/trans-price')
        self.assertAlmostEqual(first['delta'], (3280000 - 3000000) / 3000000 * 100, places=4)
        self.assertIsNone(first['audited'])  # D 级联网参考价不自动计核增减

    def test_web_search_rejects_hallucinated_url(self):
        server.CONFIG['base_url'] = 'https://api.deepseek.com'
        fake_hits = [{'title': '参考页', 'url': 'https://example.com/real', 'site_name': '测试站',
                      'date': '2026-08-01', 'authority': 2, 'rerank_score': 1.8, 'summary': '参考价 3000000 元/台'}]
        bad_reply = {'results': [
            {'id': '1', 'found': True, 'price': 3000000, 'unit': '台', 'tax': '含税',
             'source_title': '编造页', 'source_url': 'https://example.com/fake',
             'source_date': '2026-08-01', 'confidence': 95, 'reason': '编造链接'},
        ]}
        with patch.object(server.web_search, 'search', return_value=fake_hits), \
             patch.object(server, 'llm', return_value=bad_reply):
            stats = server._price_web_search_core('test-key')
        self.assertEqual(stats['found'], 0)
        self.assertEqual(server.STATE['price_web_refs'], {})

    def test_saving_api_key_resumes_pending_quantity_and_price_skills(self):
        """填好 API Key 保存后，停在 action=='settings' 的数量评审/价格评审卡片自动推进执行。"""
        for sid in ('review.quantity', 'review.price'):
            server.CONFIG['api_key'] = ''
            server.STATE['messages'] = []
            server.skill_invoke(sid, '', user='admin', inline=True)
            last = server.STATE['messages'][-1]['skill']
            self.assertEqual((last['id'], last['status'], last['action']), (sid, 'needs', 'settings'))
            pid = server.CONFIG.get('profile') or next(iter(server.MODEL_PROFILES))
            server.save_profile({'id': pid, 'api_key': 'sk-test-resume'})
            with patch.object(server, 'skill_job') as run_job, patch.object(server, 'background', side_effect=lambda job: job()):
                server.resume_settings_skill('admin')
            cards = [m['skill'] for m in server.STATE['messages'] if m.get('skill')]
            # 保存配置只恢复到确认环节，不能替用户授权发送。
            self.assertEqual(cards[-1]['action'], 'consent')
            run_job.assert_not_called()
            with patch.object(server, 'skill_job') as approved:
                server.skill_invoke(sid, consent=True, user='admin', inline=True)
                approved.assert_called_once()

    def test_llm_semantic_recall_and_unit_equiv_and_approx_match(self):
        """验证 LLM 类目路由+同义词扩展召回、单体计数单位 1:1 对齐、以及 C 级近似折算匹配。"""
        big_lib = [
            dict(code=f'TILE{i}', name='广场砖', spec='100×100×18mm', unit='块', price=3.6, tax='除税',
                 period='2026-08', region='全省', subcategory='6.1 路面砖', key=f'TILE{i}')
            for i in range(55)
        ] + [
            dict(code='LUG01', name='铜接线端子', spec='DT-150mm²', unit='个', price=21.4, tax='除税',
                 period='2026-08', region='全省', subcategory='18.6 接线端子',
                 key=PL.item_key(dict(name='铜接线端子', spec='DT-150mm²', unit='个'))),
            dict(code='PIPE25', name='刚性阻燃管(PVC电线管)', spec='DN25,中型', unit='米', price=3.2, tax='除税',
                 period='2026-08', region='全省', subcategory='25.1 电线、电缆套管及其管件',
                 key=PL.item_key(dict(name='刚性阻燃管(PVC电线管)', spec='DN25,中型', unit='米'))),
            dict(code='CAB240', name='铜芯交联聚乙烯绝缘钢带铠装聚氯乙烯护套电力电缆', spec='0.6/1KV,YJV22,3×240+1×120mm²',
                 unit='米', price=807.25, tax='除税', period='2026-08', region='全省', subcategory='17.3 电力电缆',
                 notes='折算系数：ZRB1.03',
                 key=PL.item_key(dict(name='铜芯交联聚乙烯绝缘钢带铠装聚氯乙烯护套电力电缆', spec='0.6/1KV,YJV22,3×240+1×120mm²', unit='米'))),
        ]
        sources = [
            {'序号': 1, 'Estimation_Name': '10kV铠装出线开关柜 KYN28-12', '型号及规范': '', 'Estimation_Unit': '台',
             'Estimation_Quantity': '2', 'Estimation_Price': '85000', 'Supply_Type': '甲设', '层级': '10kV配电装置'},
            {'序号': 2, 'Estimation_Name': '铜鼻子\u3000DT-150', '型号及规范': '', 'Estimation_Unit': '套',
             'Estimation_Quantity': '10', 'Estimation_Price': '25', 'Supply_Type': '乙材', '层级': '电缆辅助'},
            {'序号': 3, 'Estimation_Name': 'PVC电线管\u3000PC25 mm', '型号及规范': '', 'Estimation_Unit': 'm',
             'Estimation_Quantity': '100', 'Estimation_Price': '3.5', 'Supply_Type': '乙材', '层级': '照明'},
            {'序号': 4, 'Estimation_Name': '电力电缆\u3000ZR-YJV22 1kV 四芯 240', '型号及规范': '', 'Estimation_Unit': 'km',
             'Estimation_Quantity': '0.5', 'Estimation_Price': '830000', 'Supply_Type': '乙材', '层级': '电力电缆'},
        ]
        server.STATE.update(prices=big_lib, price_picks={}, price_web_refs={},
                            dataset=dict(label='语义召回样例', origin='', warnings=[], targets=[], sources=sources))
        server.price_review()
        llm_replies = [
            # 第1步：LLM 语义召回规划（#1 开关柜判为超范围跳过，#2/#3/#4 给出锁定类目与同义词）
            {'plans': [
                {'id': '1', 'in_scope': False, 'categories': [], 'queries': []},
                {'id': '2', 'in_scope': True, 'categories': ['接线端子'], 'queries': ['铜接线端子', 'DT-150']},
                {'id': '3', 'in_scope': True, 'categories': ['电线、电缆套管及其管件'], 'queries': ['刚性阻燃管', 'PVC电线管', 'DN25']},
                {'id': '4', 'in_scope': True, 'categories': ['电力电缆'], 'queries': ['YJV22', '3×240+1×120']},
            ]},
            # 第2步：LLM 精排匹配（#2 单体计数 1套=1个，#3 精确匹配，#4 阻燃按系数 1.03 作 C 级近似参考）
            {'results': [
                {'id': '2', 'code': 'LUG01', 'match_type': 'exact', 'unit_equiv': True, 'confidence': 93, 'reason': '铜鼻子即铜接线端子DT-150，单只计价'},
                {'id': '3', 'code': 'PIPE25', 'match_type': 'exact', 'unit_equiv': False, 'confidence': 90, 'reason': 'PC25即DN25刚性阻燃PVC电线管'},
                {'id': '4', 'code': 'CAB240', 'match_type': 'approx', 'factor': 1.03, 'unit_equiv': False, 'confidence': 86, 'reason': '普通YJV22乘阻燃系数1.03参考'},
            ]},
        ]
        with patch.object(server, 'llm', side_effect=llm_replies):
            stats = server._price_judge_core('test-key')
        self.assertEqual((stats['out_of_scope'], stats['ready'], stats['picked'], stats['approx']), (1, 3, 3, 1))
        r1, r2, r3, r4 = server.STATE['price_results']
        self.assertEqual(r1['status'], '无对应条目')
        self.assertEqual((r2['status'], r2['grade']), ('已比较', 'A'))
        self.assertIn('单体计数单位 1个=1套', r2['reason'])
        self.assertEqual((r3['status'], r3['grade']), ('已比较', 'A'))
        self.assertEqual((r4['status'], r4['grade']), ('已比较', 'C'))
        self.assertIsNone(r4['audited'])  # C 级近似参考不计核增减


if __name__ == '__main__':
    unittest.main()
