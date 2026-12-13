"""价格评审·规则复核：估算书价格表的算术、损耗率、预算价、价差与税口径，不依赖信息价。

合成工作簿覆盖每条规则的判定；~/Downloads/data 存在时再用两本真实估算书回归（2022 年按旧版定额编制）。
"""
import sys
import tempfile
from pathlib import Path
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import unittest

import openpyxl

import price_checks

MATERIAL = [
    ['安装乙供装置性材料汇总表'],
    ['编号', '材料名称', '单位', '设计用量', '损耗率(%)', '价格(不含税)', None, '重量'],
    [None, None, None, None, None, '单价', '合价', '单重'],
    [None, '安装工程'],
    [None, '镀锌钢管 φ25', 't', 2.0, None, 5100, 10200],               # 漏计损耗（金属管材 3%）
    [None, '角钢 L50×5', 't', 1.0, 3, 5170, 5325.1],                   # 损耗率 3% ≠ 2025 版型钢 5%
    [None, '铜母线 TMY-50×5', 't', 1.0, 2.3, 42379, 40000],              # 合价算错
    [None, 'ZR-YJV 电力电缆 4×16', 'km', 0.051, 1, 41806.61, 2132.14],
    [None, '铜母线 TMY-50×5', 't', 0.5, 2.3, 45000, 23017.5],           # 同物资两种单价
    ['', '小计：', None, None, None, None, 90000],
]
DIFF = [
    ['安装甲供装置性材料价差汇总表'],
    ['编号', '材料名称', '单位', '设计用量', '损耗率(%)', '单价(不含税)', None, '合价(不含税)'],
    [None, None, None, None, None, '预算价', '市场价', '预算价', '市场价', '价差'],
    [None, '复合防火板', 'm²', 10, 3, 60, 885, 618, 9115.5, 8497.5],      # 比值 14.75；甲供却写不含税
    [None, '10kV冷缩式户外电缆终端', '套', 4, 2, 400, 450, 1632, 1836, 100],  # 价差算错
]
BUILDING = [
    ['建筑乙供材料价差汇总表'],
    ['编号', '材料名称', '单位', '数量', '单价（不含税）', None, '合价（不含税）'],
    [None, None, None, None, '预算价', '市场价', '预算价', '市场价', '价差'],
    [None, '建筑工程'],
    ['C10010101', '中砂', 'm³', 100, 106, 120, 10600, 12000, 1400],
    ['C10020103', '碎石 40', 'm³', 100, 87.38, 96, 8738, 9600, 862],
    ['C10070101', '标准砖 240×115×53', '千块', 10, 407.08, 450, 4070.8, 4500, 429.2],
    ['C09010101', '普通硅酸盐水泥 32.5', 't', 10, 378.568, 400, 3785.68, 4000, 214.32],
    ['C21010101', '水', 't', 100, 4.37, 5, 437, 500, 63],
    ['C01020712', '钢筋 φ10以下', 'kg', 1000, 3.5, 5, 3500, 5000, 1500],   # 2025 版基准价 3.819
]


def workbook(path, sheets):
    book = openpyxl.Workbook()
    book.remove(book.active)
    for title, rows in sheets:
        sheet = book.create_sheet(title)
        for row in rows:
            sheet.append(row)
    book.save(path)


class SyntheticBookTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = Path(tempfile.mkdtemp(prefix='price-checks-'))
        cls.path = cls.folder / '35kV变电站工程-可研.xlsx'
        workbook(cls.path, [('封面', [['35kV变电站工程'], ['2025年6月']]), ('安装乙供主材汇总表', MATERIAL),
                            ('安装甲供主材价差汇总表', DIFF), ('建筑乙供材料价差汇总表', BUILDING)])
        cls.result = price_checks.review([(cls.path.name, cls.path)])

    def found(self, rule, name):
        return [f for f in self.result['findings'] if f['rule'] == rule and name in f['name']]

    def test_baseline_reads_stage_date_and_2025_version(self):
        book = self.result['books'][0]
        self.assertEqual(book['stage'], '可研估算')
        self.assertEqual(book['compiled'], '2025-06')
        self.assertEqual(book['discipline'], '电气')
        self.assertEqual(book['version']['version'], '2025')

    def test_total_that_does_not_add_up(self):
        bad = self.found('R1', '铜母线')
        self.assertEqual(len(bad), 1)
        self.assertEqual(bad[0]['level'], '问题')
        self.assertAlmostEqual(bad[0]['impact'], 40000 - 42379 * 1.023, places=1)

    def test_quantity_rounded_to_three_decimals_is_not_an_error(self):
        self.assertFalse(self.found('R1', 'ZR-YJV'))

    def test_missing_loss_is_a_problem_and_other_rate_a_hint(self):
        pipe = self.found('R2', '镀锌钢管')
        self.assertEqual((pipe[0]['level'], pipe[0]['expected']), ('问题', 3.0))
        self.assertAlmostEqual(pipe[0]['impact'], 2.0 * 0.03 * 5100)
        angle = self.found('R2', '角钢')
        self.assertEqual((angle[0]['level'], angle[0]['expected']), ('提示', 5.0))
        self.assertFalse(self.found('R2', '铜母线'))      # 硬母线 2.3% 一致

    def test_budget_price_differs_from_2025_base(self):
        rebar = self.found('R3', '钢筋')
        self.assertEqual(rebar[0]['level'], '问题')
        self.assertAlmostEqual(rebar[0]['impact'], (3.5 - 3.819) * 1000, places=2)
        self.assertEqual(len([f for f in self.result['findings'] if f['rule'] == 'R3']), 1)

    def test_price_difference_arithmetic_and_ratio(self):
        self.assertEqual(len(self.found('R4', '电缆终端')), 1)
        ratio = self.found('R5', '复合防火板')
        self.assertEqual(ratio[0]['ratio'], 14.75)

    def test_same_material_with_two_prices(self):
        self.assertEqual(self.found('R6', '铜母线')[0]['occurrences'], 2)

    def test_tax_caliber_written_the_wrong_way(self):
        tax = [f for f in self.result['findings'] if f['rule'] == 'R8']
        self.assertEqual(len(tax), 1)
        self.assertIn('甲供材料应按含税价', tax[0]['detail'])

    def test_summary_counts_problem_impact_only(self):
        problems = [f for f in self.result['findings'] if f['level'] == '问题']
        self.assertEqual(self.result['problems'], len(problems))
        self.assertAlmostEqual(self.result['impact'], round(sum(f['impact'] or 0 for f in problems), 2), places=1)


EQUIPMENT = [
    ['安装甲供设备汇总表'],
    ['编码', '设备名称', '单位', '概算'],
    [None, None, None, '数量', '单价', None, None, '合价'],
    [None, None, None, None, '市场价', '运杂费', '合计', '市场价', '运杂费', '合计'],
    [None, '安装工程'],
    [None, '主变压器 SZ11-8000/35', '台', 1, 865800, 2597.4, 868397.4, 865800, 2597.4, 868397.4],   # 0.3% 对
    [None, '主变10kV侧断路器端子箱', '台', 2, 9000, 63, 9063, 18000, 126, 18126],                     # 附属设备 0.7%
    [None, '故障判别装置', '套', 1, 91000, None, 91000, 91000, None, 91000],                          # 未计
]


class FreightTests(unittest.TestCase):
    def setUp(self):
        folder = Path(tempfile.mkdtemp(prefix='price-freight-'))
        self.path = folder / '变电站工程-可研.xlsx'
        workbook(self.path, [('安装甲供设备汇总表', EQUIPMENT)])

    def review(self, **kwargs):
        return [f for f in price_checks.review([(self.path.name, self.path)], **kwargs)['findings'] if f['rule'] == 'R7']

    def test_direct_delivery_rates(self):
        found = {f['name'][:6]: f for f in self.review()}
        self.assertNotIn('主变压器 S', found)                                    # 主设备 0.3% 正确
        accessory = next(f for f in found.values() if '其他设备' in f['name'])
        self.assertEqual((accessory['level'], accessory['expected'], accessory['occurrences']), ('提示', 0.5, 1))
        missing = found['故障判别装置']
        self.assertEqual(missing['level'], '问题')
        self.assertAlmostEqual(missing['impact'], 91000 * 0.005)

    def test_transport_rates(self):
        rules = price_checks.load_rules()
        self.assertAlmostEqual(price_checks.freight_rate(rules, True, dict(rail_km=230, road_km=120)), 1.5 + 3 * 0.08 + 1.06 + 2 * 0.35)
        self.assertAlmostEqual(price_checks.freight_rate(rules, False, dict(road_km=40)), 3.8 + 1.06)


class LossRuleTests(unittest.TestCase):
    def setUp(self):
        self.rules = price_checks.load_rules()['loss_rates']['2025']

    def rule(self, book, text):
        found = price_checks.loss_rule(text, self.rules[book]['items'])
        return found and found['category']

    def test_line_fittings_are_not_taken_for_conductors(self):
        self.assertIn('金具', self.rule('架空线路', '地线 防振锤 FDNJ-2/G'))
        self.assertIn('防坠落', self.rule('架空线路', '防坠落装置 钢绞线（钢丝绳）式防坠落装置'))
        self.assertIn('裸软导线', self.rule('架空线路', '导线 JL/LB20A-150/25-26/7'))
        self.assertIn('钢筋（加工制作）', self.rule('架空线路', '钢筋笼'))
        self.assertIn('不含地脚螺栓', self.rule('架空线路', '螺栓 M16'))
        self.assertIn('成品', self.rule('架空线路', '地脚螺栓'))

    def test_station_categories(self):
        self.assertEqual(self.rule('电气', '10kV冷缩式户外电缆终端 3×300'), '电缆终端')
        self.assertEqual(self.rule('电气', '阻燃交联聚乙烯电力电缆 ZR-YJV22'), '电力电缆')
        self.assertEqual(self.rule('电气', '聚氯乙烯绝缘电线 BV 2.5'), '绝缘导线')
        self.assertIsNone(self.rule('电气', '母线绝缘护套'))


DATA = Path.home() / 'Downloads' / 'data'
LINE = '2.线路部分/1、电子版/35kV输变电工程35kV线路部分估算书.xlsx'
STATION = '1.变电部分/2、电子版/35kV变电站工程-可研12.26.xlsx'


@unittest.skipUnless((DATA / LINE).is_file() and (DATA / STATION).is_file(), '真实估算书不在本机')
class RealEstimateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = price_checks.review([(LINE, DATA / LINE), (STATION, DATA / STATION)])

    def test_both_books_are_recognised_as_old_quota_version(self):
        line, station = self.result['books']
        self.assertEqual((line['discipline'], station['discipline']), ('架空线路', '电气'))
        self.assertEqual(station['compiled'], '2022-12')
        self.assertEqual((line['version']['version'], station['version']['version']), ('', ''))
        self.assertIn('2018', station['version']['note'])

    def test_no_false_arithmetic_errors(self):
        self.assertFalse([f for f in self.result['findings'] if f['rule'] in ('R1', 'R4', 'R8')])

    def test_known_findings(self):
        def has(rule, name, level):
            return any(f['rule'] == rule and name in f['name'] and f['level'] == level for f in self.result['findings'])
        self.assertTrue(has('R2', '镀锌钢管 φ25', '问题'))
        self.assertTrue(has('R2', '冷缩式户外电缆终端', '提示'))
        self.assertTrue(has('R2', '钢筋笼', '提示'))
        self.assertTrue(has('R5', '预绞式耐张线夹', '提示'))
        self.assertTrue(has('R5', '复合防火板', '提示'))
        self.assertTrue(has('R3', '中砂', '提示'))
        self.assertFalse(any(f['rule'] == 'R2' and '防振锤' in f['name'] for f in self.result['findings']))
        self.assertTrue(has('R7', '故障判别装置', '问题'))                # 线路甲供设备未计运杂费
        self.assertTrue(has('R7', '动力箱', '问题'))                      # 填了费率、金额为空
        freight = [f for f in self.result['findings'] if f['rule'] == 'R7' and f['level'] == '提示']
        self.assertTrue(any(f.get('occurrences', 0) > 100 for f in freight))   # 同表同费率合成一条


if __name__ == '__main__':
    unittest.main()
