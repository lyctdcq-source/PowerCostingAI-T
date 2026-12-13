"""按属性判同与近似、全省区间定档、甲供含税口径：信息价比对的本机规则。"""
import sys
from pathlib import Path
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import unittest

import price_attrs as A
import price_library as PL


def attrs(name, spec=''):
    return A.parse(dict(name=name, spec=spec))


def entry(code, name, spec, unit, price, low=None, high=None, regions=None):
    record = dict(code=code, name=name, spec=spec, unit=unit, price=price, price_min=low or price,
                  price_max=high or price, regions=regions or {}, tax='除税', tax_rate=0.0, composition=1.0,
                  period='2026-08', region='全省', block=1, block_label='', source='云南.pdf', row=1, notes='')
    record['key'] = PL.item_key(record)
    return record


class ParseTests(unittest.TestCase):
    def test_same_cable_written_two_ways(self):
        left = attrs('阻燃交联乙烯绝缘钢带铠装聚氯乙烯护套电力电缆　ZR-YJV22 1kV 四芯 16')
        right = attrs('铜芯交联聚乙烯绝缘钢带铠装聚氯乙烯护套电力电缆', '0.6/1KV,YJV22,16mm²,4芯')
        self.assertEqual(left['near'], right['near'])
        self.assertNotEqual(left['same'], right['same'])           # 阻燃与非阻燃只算近似

    def test_conductor_structure_and_section(self):
        lb = attrs('导线 JL/LB20A-150/25-26/7')
        g1a = attrs('钢芯铝绞线JL/GIA钢芯铝绞线', 'LGJ-150/25,7/2.10,26/2.70')
        self.assertEqual((lb['same'], g1a['same']), (('铝包钢芯铝绞线', (150, 25)), ('钢芯铝绞线', (150, 25))))
        self.assertEqual(lb['near'], g1a['near'])

    def test_steel_profiles(self):
        self.assertEqual(attrs('热镀锌扁钢　—50×5')['same'], attrs('热轧扁钢（热镀锌', 'Q235、50×5-1-GB/T702')['same'])
        self.assertEqual(attrs('镀锌钢管　φ25')['same'], attrs('热镀锌钢管', 'Q195-215DN25×3.25')['same'])
        self.assertEqual(attrs('角钢（E-4-350，（60*6支架=0.60m））')['label'], '角钢 6×60')
        cold, hot = attrs('冷轧普通钢板　δ=3.5（用于封堵）'), attrs('热轧薄钢板（板卷', 'Q235B、3.5×1500×C')
        self.assertNotEqual(cold['same'], hot['same'])
        self.assertEqual(cold['near'], hot['near'])

    def test_products_are_not_taken_for_materials(self):
        self.assertIsNone(attrs('35kV动力箱　带百页窗钢底座，不锈钢外壳，含铜排'))
        self.assertIsNone(attrs('10kV冷缩式户外电缆终端', '3×300～3×400'))
        self.assertIsNone(attrs('电缆桥架侧向抗震支吊架', 'DQ-800'))

    def test_near_matches_rank_known_sizes_first(self):
        index = A.build([dict(name='TMY硬铜母线', spec='6.3×50', unit='米'), dict(name='紫铜排', spec='', unit='公斤'),
                         dict(name='热镀锡紫铜排', spec='T2,50×5', unit='公斤')])
        found, _, near = A.lookup(dict(name='紫铜　—50×5', spec=''), index)
        self.assertFalse(found)
        # 镀层相同的排前面（镀锌、镀锡对价格的影响大于规格差），规格未注明的排最后；
        # 比价时再把单位能换算的提到前面
        self.assertEqual([e['spec'] for e, _ in near], ['6.3×50', 'T2,50×5', ''])


class CompareTests(unittest.TestCase):
    def compare(self, items, prices):
        return PL.compare(items, prices, dict(threshold=15))

    def test_attribute_match_settles_a_different_spelling(self):
        info = entry('P1', '铜芯交联聚乙烯绝缘钢带铠装聚氯乙烯护套电力电缆', '0.6/1KV,YJV22,16mm²,4芯', '米', 60.0,
                     58.0, 63.0, dict(昆明=60.0, 迪庆=63.0, 曲靖=58.0))
        cost = dict(name='交联聚乙烯绝缘电力电缆　YJV22 1kV 四芯 16', spec='', unit='km', price=59000,
                    supply='乙材', source_id='1', loose=True)
        record = self.compare([cost], [info])[0]
        self.assertEqual(record['status'], '已比较')
        self.assertIn('属性一致：YJV22 1kV 4芯 16', record['reason'])
        self.assertEqual(record['band'], '一致')
        self.assertIn('落在全省各州市区间 58,000～63,000 内', record['reason'])

    def test_outside_province_range_is_banded_from_the_edge(self):
        info = entry('P1', '热轧扁钢（热镀锌', 'Q235、50×5-1-GB/T702', '吨', 3820, 3800, 3900,
                     dict(昆明=3820, 迪庆=3900, 曲靖=3800))
        cost = dict(name='热镀锌扁钢　—50×5', spec='', unit='t', price=4300, supply='乙材', source_id='1', loose=True)
        record = self.compare([cost], [info])[0]
        self.assertAlmostEqual(record['delta'], (4300 - 3900) / 3900 * 100)
        self.assertEqual((record['band'], record['direction'], record['group']), ('显著偏差', '偏高', '大宗金属材料'))
        self.assertIn('最高价在迪庆', record['reason'])

    def test_supplied_by_owner_compares_tax_inclusive(self):
        info = entry('P1', '钢芯铝绞线', 'LGJ-150/25', '吨', 17895)
        cost = dict(name='导线 JL/G1A-150/25-26/7', spec='', unit='t', price=20000, supply='甲材', source_id='1',
                    cost_tax='含税', loose=True)
        record = self.compare([cost], [info])[0]
        self.assertIn('×(1+13%) 得含税价 20,221.35', record['conversion'])
        self.assertAlmostEqual(record['delta'], (20000 - 17895 * 1.13) / (17895 * 1.13) * 100)

    def test_near_material_is_reference_only(self):
        info = entry('P1', '钢芯铝绞线', 'LGJ-150/25', '吨', 17895)
        cost = dict(name='导线 JL/LB20A-150/25-26/7', spec='', unit='t', price=21287, supply='甲材', source_id='1',
                    cost_tax='含税', loose=True)
        record = self.compare([cost], [info])[0]
        self.assertEqual((record['status'], record['delta']), ('近似物资', None))
        self.assertIn('铝包钢芯铝绞线 150/25 / 信息价 钢芯铝绞线 150/25', record['reason'])
        self.assertAlmostEqual(record['candidates'][0]['comparable'], 17895 * 1.13)

    def test_category_bands(self):
        info = entry('P1', '热轧扁钢（热镀锌', 'Q235、50×5-1-GB/T702', '吨', 3820)
        cost = dict(name='热镀锌扁钢　—50×5', spec='', unit='t', price=3820 * 1.07, supply='乙材', source_id='1',
                    loose=True)
        metal = PL.compare([cost], [info], dict(threshold=15),
                           lambda d, limit, group: 'X' if group == '大宗金属材料' else 'Y')[0]
        self.assertEqual(metal['band'], 'X')

    def test_grades_and_adjustment(self):
        info = entry('P1', '热轧扁钢（热镀锌', 'Q235、50×5-1-GB/T702', '吨', 3820, 3710, 3890)
        cost = dict(name='热镀锌扁钢　—50×5', spec='', unit='t', price=5520, market_price=5520, supply='乙材',
                    source_id='1', quantity='4.71', loose=True)
        other = dict(name='故障判别装置', spec='', unit='套', price=91000, supply='甲设', source_id='2', loose=True)
        first, second = self.compare([cost, other], [info])
        self.assertEqual((first['grade'], first['audited'], first['inquiry']), ('A', 3890, False))
        self.assertAlmostEqual(first['adjust'], (3890 - 5520) * 4.71)            # 核减取全省最高价
        self.assertEqual((second['grade'], second['inquiry'], second['adjust']), ('E', True, None))

    def test_pending_basis_is_not_adjusted(self):
        info = entry('P1', '热轧扁钢（热镀锌', 'Q235、50×5-1-GB/T702', '吨', 3820)
        cost = dict(name='热镀锌扁钢　—50×5', spec='', unit='t', price=5520, supply='乙材', source_id='1',
                    quantity='1', loose=True)                                     # 不在价差表：基准待确认
        record = self.compare([cost], [info])[0]
        self.assertEqual((record['grade'], record['audited'], record['adjust']), ('A', None, None))
        self.assertIn('暂不计核增减', record['reason'])

    def test_near_material_picked_with_a_coefficient(self):
        info = entry('P1', '钢芯铝绞线', 'LGJ-150/25', '吨', 17895)
        cost = dict(name='导线 JL/LB20A-150/25-26/7', spec='', unit='t', price=25000, supply='甲材', source_id='1',
                    cost_tax='含税', quantity='27.621', loose=True)
        record = PL.compare([cost], [info], dict(threshold=15, picks={'1': dict(code='P1', by='人工', approx=True,
                                                                               factor=1.05, confidence=100)}))[0]
        self.assertEqual((record['status'], record['grade'], record['audited'], record['adjust']), ('已比较', 'C', None, None))
        self.assertIn('×近似系数 1.05', record['conversion'])
        self.assertAlmostEqual(record['ref_value'], round(17895 * 1.13 * 1.05, 2))


if __name__ == '__main__':
    unittest.main()
