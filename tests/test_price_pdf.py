"""云南省材料与设备价格信息凭据 PDF：按页面坐标对齐名称、规格、单位与两行价格。

文本流里价格行会排到名称行之前，按行读会把相邻条目的价格配错，所以用坐标归属；斜向水印的大外接框要丢掉。
~/Downloads/data 下有凭据原件时再整本解析回归（约一分钟）。
"""
import sys
from pathlib import Path
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import unittest

import price_pdf

REGION_X = dict(zip(price_pdf.REGIONS, range(391, 391 + 45 * 16, 45)))


def run(x, y, text, width=20):
    return (x - width / 2, y - 5, x + width / 2, y + 5, text)


def header():
    items = [run(47, 714, '序号'), run(113, 714, '产品名称'), run(210, 714, '规格型号'), run(280, 714, '单位'),
             run(336, 714, '价格类型'), run(1128, 714, '发布时间')]
    return items + [run(x, 714, name) for name, x in REGION_X.items()]


def item(seq, y, name, spec, unit, market, info):
    """一条物资：序号行居中，名称规格折两行，市场参考价在上、除税信息价在下。"""
    out = [run(47, y, str(seq)), run(111, y + 5, name[:8]), run(111, y - 7, name[8:]),
           run(208, y + 5, spec[:10]), run(208, y - 7, spec[10:]), run(280, y, unit),
           run(336, y + 13, '市场参考价'), run(336, y - 15, '除税信息价'),
           run(1128, y + 13, '2026-08-01'), run(1128, y - 15, '2026-08-01')]
    for index, x in enumerate(REGION_X.values()):
        out.append(run(x, y + 13, f'{market + index * 10:.2f}'))
        out.append(run(x, y - 15, f'{info + index * 10:.2f}'))
    return out


class LayoutTests(unittest.TestCase):
    def setUp(self):
        self.items = header() + [run(400, 690, '十七、电缆及光纤光缆>>>17.1 裸电线', 300)] \
            + item(1, 668, '钢芯铝绞线JL/GIA钢芯铝绞线', 'LGJ-150/20,7/1.85,24/2.78', 't', 20180, 18210) \
            + item(2, 611, '钢芯铝绞线JL/GIA钢芯铝绞线', 'LGJ-150/25,7/2.10,26/2.70', 't', 19780, 17890)
        self.cols = price_pdf.layout(self.items)

    def test_header_gives_region_columns(self):
        self.assertEqual(list(self.cols['regions']), list(price_pdf.REGIONS))

    def test_prices_follow_coordinates_not_text_order(self):
        # 打乱顺序：价格行排到名称前面，结果不变
        records, category = price_pdf.page_rows(list(reversed(self.items)), self.cols, '')
        second = next(r for r in records if r['seq'] == 2)
        self.assertEqual(price_pdf.joined(second['spec']), 'LGJ-150/25,7/2.10,26/2.70')
        self.assertEqual(second['info']['昆明'], 17890)
        self.assertEqual(second['market']['昆明'], 19780)
        self.assertEqual(second['info']['迪庆'], 17890 + 150)
        self.assertEqual(second['published'], '2026-08-01')
        self.assertEqual(category, '十七、电缆及光纤光缆>>>17.1 裸电线')
        self.assertEqual(second['category'], category)

    def test_full_width_wrapped_note_does_not_spill_into_unit(self):
        # 跨列备注折行（不以“说明”开头）应归入上方条目的备注，不能落进单位列
        note = (35.0, 640.0, 500.0, 650.0, 'LED功率:5W;换气:30W;控制线:5根')
        records, _ = price_pdf.page_rows(self.items + [note], self.cols, '')
        first = next(r for r in records if r['seq'] == 1)
        self.assertEqual(price_pdf.joined(first['unit']), 't')
        self.assertIn('LED功率:5W', '；'.join(first['notes']))


class RegionalAndMergeTests(unittest.TestCase):
    def test_regional_layout_and_aggregation(self):
        head = [
            (45.4, 476.6, 65.1, 486.5, '序号'), (148.8, 476.6, 188.5, 486.4, '产品名称'),
            (334.5, 476.6, 374.2, 486.4, '规格型号'), (466.4, 476.6, 486.1, 486.4, '单位'),
            (521.3, 476.5, 570.5, 486.4, '除税信息价'), (603.2, 476.5, 652.7, 486.5, '市场参考价'),
            (684.5, 476.6, 724.3, 486.4, '发布区域'), (755.4, 476.6, 794.7, 486.4, '发布时间'),
        ]
        row1 = [
            (53.0, 449.6, 57.6, 457.4, '1'), (82.3, 448.2, 162.0, 458.1, '商品混凝土'),
            (266.9, 449.4, 284.2, 457.4, 'C25'), (470.4, 449.6, 482.4, 457.3, 'm³'),
            (530.3, 449.4, 561.1, 457.4, '220.00'), (612.5, 449.4, 643.3, 457.4, '245.00'),
            (680.2, 448.2, 728.9, 458.0, '昆明五华区'), (748.0, 449.4, 802.4, 457.4, '2026-08-01'),
        ]
        row2 = [
            (53.0, 421.2, 57.6, 429.0, '2'), (82.3, 419.8, 162.0, 429.7, '商品混凝土'),
            (266.9, 421.1, 284.2, 429.1, 'C25'), (470.4, 421.2, 482.4, 429.0, 'm³'),
            (530.3, 421.1, 561.1, 429.1, '260.00'), (612.5, 421.1, 643.3, 429.1, '290.00'),
            (680.2, 419.9, 728.9, 429.7, '普洱镇沅县'), (748.0, 421.1, 802.4, 429.1, '2026-08-01'),
        ]
        cols = price_pdf.layout(head)
        self.assertEqual(cols['mode'], 'regional')
        records, _ = price_pdf.page_rows(head + row1 + row2, cols, '')
        for r in records:
            r['page'] = 18
        result = dict(file='地区材料.pdf', path='地区材料.pdf', period='2026-08', tax='除税', tax_rate=0.0,
                      composition=1.0, region='全省', basis='', blocks=[], items=[], duplicates=[], rejected=[],
                      warnings=[], price_type=price_pdf.INFO)
        price_pdf._finalize_regional(records, Path('地区材料.pdf'), '2026-08', {}, result)
        self.assertEqual(len(result['items']), 1)
        it = result['items'][0]
        self.assertEqual((it['name'], it['spec'], it['unit']), ('商品混凝土', 'C25', '立方米'))
        self.assertEqual((it['price'], it['price_min'], it['price_max']), (240.0, 220.0, 260.0))
        self.assertEqual(it['regions'], {'昆明五华区': 220.0, '普洱镇沅县': 260.0})

    def test_merge_deduplicates_same_price_and_renumbers_codes(self):
        a = dict(file='a.pdf', period='2026-08', tax='除税', tax_rate=0.0, composition=1.0, region='全省', basis='',
                 items=[dict(code='P001N001', key='K1', name='角钢', spec='50×5', unit='吨', price=4000.0,
                             block=1, block_label='型钢', category='金属', page=1, row=1, notes='')],
                 blocks=[], rejected=[], warnings=[])
        b = dict(file='b.pdf', period='2026-08', tax='除税', tax_rate=0.0, composition=1.0, region='全省', basis='',
                 items=[dict(code='P001N001', key='K1', name='角钢', spec='50×5', unit='吨', price=4000.0,
                             block=1, block_label='型钢', category='金属', page=1, row=1, notes=''),
                        dict(code='P001N002', key='K2', name='扁钢', spec='50×5', unit='吨', price=4100.0,
                             block=1, block_label='型钢', category='金属', page=1, row=2, notes='')],
                 blocks=[], rejected=[], warnings=[])
        merged = price_pdf.merge([a, b], label='云南2026-08')
        self.assertEqual(len(merged['items']), 2)
        self.assertEqual(len({i['code'] for i in merged['items']}), 2)
        self.assertEqual(len(merged['blocks']), 1)
        self.assertEqual(merged['blocks'][0]['count'], 2)


PDF = Path.home() / 'Downloads' / 'data' / '电气设备与线缆安装工程云南2026-08.pdf'


@unittest.skipUnless(PDF.is_file(), '价格信息凭据不在本机')
class RealPdfTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = price_pdf.parse(PDF)

    def test_whole_book(self):
        result = self.result
        self.assertEqual((result['period'], result['tax'], result['region']), ('2026-08', '除税', '全省'))
        self.assertGreater(len(result['items']), 3300)
        self.assertFalse(result['rejected'])
        self.assertTrue(all(len(i['regions']) == 16 and len(i['market']) == 16 for i in result['items']))
        self.assertFalse([i for i in result['items'] if '产品名称' in i['name'] + i['spec']])   # 水印框没混进来

    def test_conductor_row_reads_its_own_prices(self):
        found = [i for i in self.result['items'] if i['spec'].startswith('LGJ-150/25,')]
        self.assertEqual(len(found), 1)
        entry = found[0]
        self.assertEqual((entry['regions']['昆明'], entry['market']['昆明'], entry['unit']), (17890, 19780, '吨'))
        self.assertEqual((entry['price_min'], entry['price_max']), (17890, 17960))
        self.assertEqual(entry['block_label'], '17.1 裸电线')


if __name__ == '__main__':
    unittest.main()
