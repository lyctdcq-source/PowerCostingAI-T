"""土石方数智化算量 · 场平后建构筑物三维建模（含地下）、最小必选 PDF 清单、跨项目自动识别与参数编辑测试。"""
import sys
from pathlib import Path
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

import pypdfium2 as pdfium

import earthwork_preview
import earthwork_structures

SAMPLE_DIR = Path(r'D:\场平标高三维比选\data\220kV输变电工程施工图_已脱敏')


class EarthworkStructuresTests(unittest.TestCase):
    def test_no_builtin_structures_when_only_earthwork_model_loaded(self):
        """未导入建构筑物施工图且未手动录入时，严禁自动加载内置或模板建构筑物数据（即使场平尺寸为 223.5×161.0m）。"""
        self.assertFalse(hasattr(earthwork_structures, 'DEFAULT_DRAWING_DIR'))
        self.assertFalse(hasattr(earthwork_structures, 'default_structures'))
        self.assertFalse(hasattr(earthwork_structures, '_adaptive_template_for_size'))

        with tempfile.TemporaryDirectory() as tmp:
            # 模拟仅含土石方三维建模数据的项目目录（无任何施工图 PDF）
            ew_only = Path(tmp)
            model_220 = {'platform': [[0, 0], [223.5, 0], [223.5, -161.0], [0, -161.0]]}
            payload = earthwork_structures.get_payload('', workspace=str(ew_only), model=model_220, ew_mem={})
            self.assertFalse(payload['found'])
            self.assertEqual(payload['total_files'], 0)
            self.assertEqual(payload['structures'], [])
            self.assertEqual(payload['station_size'], [223.5, 161.0])

            # 即使什么目录也不传，也绝不回退到本机硬编码目录或虚构模板
            payload_empty = earthwork_structures.get_payload('', workspace='', model=model_220, ew_mem={})
            self.assertFalse(payload_empty['found'])
            self.assertEqual(payload_empty['structures'], [])

            with self.assertRaises(ValueError):
                earthwork_structures.auto_extract_structures(str(ew_only), model=model_220, use_ocr=False)

    def test_scan_desensitized_drawings_folder_streamlined_core(self):
        """验证单页拆图项目被精简为 ~25 份真正刚需的必选核心图，非必须详图归入 aux 折叠。"""
        if not SAMPLE_DIR.is_dir():
            self.skipTest('脱敏施工图目录不在本机')
        res = earthwork_structures.scan_drawings(SAMPLE_DIR)
        self.assertTrue(res['found'])
        # 必选核心图精简在 18~30 份之间，而不再是 115 份
        self.assertGreaterEqual(res['total_files'], 18)
        self.assertLessEqual(res['total_files'], 30)
        self.assertGreaterEqual(res['aux_total'], 80)

        by_gid = {g['id']: g for g in res['groups']}
        for gid in ('site_plan', 'buildings', 'main_trans', 'outdoor_110', 'outdoor_220', 'trenches_wall'):
            self.assertGreater(by_gid[gid]['count'], 0, f'{gid} 应识别到必选核心施工图')

        core_paths = ' | '.join(f['rel_path'] for g in res['groups'] for f in g['files'] if f['tier'] == 'core')
        self.assertNotIn('线路部分', core_paths)
        self.assertNotIn('T0501', core_paths)
        self.assertIn('02-站区土建总平面及竖向布置图.pdf', core_paths)
        self.assertIn('220kV变电站工程土建专业总说明书.pdf', core_paths)
        self.assertIn('02-主变压器基础及油坑施工图.pdf', core_paths)
        self.assertIn('05 10kV I、II、III段配电装置室基础图.Pdf', core_paths)
        self.assertIn('BD-S0102站内室外给排水06.pdf', core_paths)
        self.assertIn('BD-S0104生活污水处理装置05.pdf', core_paths)
        self.assertNotIn('BD-S0102站内室外给排水04N.pdf', core_paths)
        self.assertNotIn('土方平衡图', core_paths)
        all_names = {f['name'] for g in res['groups'] for f in g['files']}
        self.assertNotIn('BD-S0104生活污水处理装置01.pdf', all_names)
        self.assertNotIn('BD-S0102站内室外给排水01.pdf', all_names)
        # 若传入父目录 data，应自动优先进入 `_已脱敏` 子目录，且前端预览尺寸必须落在 earthwork_preview.SIDES 白名单中
        parent_res = earthwork_structures.scan_drawings(SAMPLE_DIR.parent)
        self.assertTrue(parent_res['folder'].endswith('_已脱敏'))
        js_src = Path('static/earthwork/structures.js').read_text(encoding='utf-8')
        self.assertNotIn('side=1800', js_src)
        for s in earthwork_preview.SIDES:
            self.assertIn(str(s), js_src)

    def test_combined_multipage_volume_pdfs_other_project(self):
        """验证其他设计院“一册一个多页合并 PDF”的 110kV 新项目也能精准识别核心图并自动生成适配新场平的模型。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vol_dir = root / '变电土建'
            vol_dir.mkdir()
            for name in ('G01 主控综合楼结构施工图.pdf', 'J02 110kV构支架及设备基础施工图.pdf'):
                doc = pdfium.PdfDocument.new()
                for _ in range(5):
                    doc.new_page(841, 595)
                doc.save(str(vol_dir / name))
                doc.close()

            scan = earthwork_structures.scan_drawings(root)
            self.assertTrue(scan['found'])
            self.assertEqual(scan['total_files'], 2)

            # 模拟一个 98m × 72m 的 110kV 新变电站场平多边形：仅有结构施工图而未保存/未提取时，不自动伪造建构筑物
            new_model = {'platform': [[0, 0], [98, 0], [98, -72], [0, -72]]}
            ew_mem = {}
            payload = earthwork_structures.get_payload(str(root), workspace=str(root), model=new_model, ew_mem=ew_mem)
            self.assertEqual(payload['station_size'], [98.0, 72.0])
            self.assertEqual(payload['structures'], [])

            # 验证参数编辑、新增与重排柱网持久化及清空
            edited = [
                {'id': 'ctrl_bldg', 'name': '主控通信楼', 'category': 'building', 'x0': 8.0, 'x1': 32.0, 'y0': 10.0, 'y1': 24.0, 'embed_d': 3.5, 'sub_mode': 'footings', 'need_bearing': True, '_regen': True},
                {'id': 'trans_1', 'name': '1#主变基础及油坑', 'category': 'transformer', 'x0': 42.0, 'x1': 58.0, 'y0': 14.0, 'y1': 25.0, 'embed_d': 1.85, 'sub_mode': 'raft', 'need_bearing': True, '_regen': True},
                {'id': 'oil_pit', 'name': '地下事故油池', 'category': 'water_pit', 'x0': 62.0, 'x1': 68.0, 'y0': 16.0, 'y1': 22.0, 'embed_d': 4.0, 'sub_mode': 'raft', 'need_bearing': True, '_regen': True},
            ]
            earthwork_structures.save_structures_data(edited, [98.0, 72.0], workspace=str(root), ew_mem=ew_mem)
            reloaded = earthwork_structures.get_payload(str(root), workspace=str(root), model=new_model, ew_mem=ew_mem)
            self.assertEqual(len(reloaded['structures']), 3)
            self.assertEqual(reloaded['structures'][0]['embed_d'], 3.5)
            self.assertTrue(all(8.0 <= f[0] <= 32.0 and f[4] == 3.5 for f in reloaded['structures'][0]['footings']))

            # 清空后重新获取应回到空列表
            earthwork_structures.save_structures_data([], [98.0, 72.0], workspace=str(root), ew_mem=ew_mem)
            cleared = earthwork_structures.get_payload(str(root), workspace=str(root), model=new_model, ew_mem=ew_mem)
            self.assertEqual(cleared['structures'], [])

    def test_node_secondary_excavation_and_elevation_linkage(self):
        """验证前端 structures_calc.js 二次开挖与 C20 超深换填计算引擎：空列表安全、标高联动及编辑重排微元。"""
        sample_structs = earthwork_structures.normalize_structures([
            {'id': 'ctrl_bldg', 'name': '主控通信楼', 'category': 'building', 'x0': 4.0, 'x1': 24.0, 'y0': 54.0, 'y1': 90.0, 'above_h': 4.5, 'embed_d': 2.9, 'sub_mode': 'footings', 'need_bearing': True, '_regen': True},
            {'id': 'trans_1', 'name': '1#主变基础及油坑', 'category': 'transformer', 'x0': 157.0, 'x1': 175.0, 'y0': 63.0, 'y1': 74.0, 'above_h': 7.2, 'embed_d': 1.85, 'sub_mode': 'raft', 'need_bearing': True, '_regen': True},
            {'id': 'oil_pit', 'name': '地下事故油池', 'category': 'water_pit', 'x0': 126.0, 'x1': 132.0, 'y0': 69.0, 'y1': 75.0, 'above_h': 0.45, 'embed_d': 4.2, 'sub_mode': 'raft', 'need_bearing': True, '_regen': True},
            {'id': 'outdoor_220', 'name': '220kV构支架基础区', 'category': 'gantry_220', 'x0': 68.0, 'x1': 185.0, 'y0': 89.0, 'y1': 155.0, 'above_h': 16.0, 'embed_d': 3.4, 'sub_mode': 'footings', 'need_bearing': True, '_regen': True},
        ])
        structures_json = json.dumps(sample_structs, ensure_ascii=False)
        js_code = f"""
import {{ readFileSync }} from 'node:fs';
import {{ createEngine }} from './static/earthwork/engine.js';
import {{ computeStructures, regenStructureSubElements }} from './static/earthwork/structures_calc.js';

const D = JSON.parse(readFileSync('./earthwork_data/demo/model.json', 'utf-8'));
const engine = createEngine(D);
const structs = {structures_json};
const d = engine.drawingDesign();
const empty = computeStructures(engine, [], d);
const base = computeStructures(engine, structs, d);
const high = computeStructures(engine, structs, {{ ...d, H: d.H + 1.0 }});
const low  = computeStructures(engine, structs, {{ ...d, H: d.H - 1.0 }});
const custom = regenStructureSubElements({{ id: 'new_gis', name: 'GIS配电楼', category: 'building', x0: 10, x1: 45, y0: 20, y1: 36, embed_d: 3.2, sub_mode: 'footings', need_bearing: true }});
console.log(JSON.stringify({{
  emptyRows: empty.rows.length,
  emptyCost: Math.round(empty.subTotalCost),
  pitCut: Math.round(base.totals.pitCut),
  rubbleBase: Math.round(base.totals.rubbleVol),
  rubbleHigh: Math.round(high.totals.rubbleVol),
  rubbleLow:  Math.round(low.totals.rubbleVol),
  w4:         Math.round(base.totals.w4),
  w4Low:      Math.round(low.totals.w4),
  customFootings: custom.footings.length
}}));
"""
        proc = subprocess.run(['node', '--input-type=module', '-e', js_code], capture_output=True, text=True, check=True, encoding='utf-8')
        out = json.loads(proc.stdout.strip())
        self.assertEqual(out['emptyRows'], 0)
        self.assertEqual(out['emptyCost'], 0)
        self.assertGreater(out['pitCut'], 2000)
        self.assertGreater(out['rubbleBase'], 100)
        self.assertGreater(out['rubbleHigh'], out['rubbleBase'])
        self.assertLess(out['rubbleLow'], out['rubbleBase'])
        self.assertGreater(out['w4Low'], out['w4'])
        self.assertGreaterEqual(out['customFootings'], 12)

    def test_classify_pdf_reorganized_core_folder_and_renamed_water_drawings(self):
        """验证重命名后的水工图纸在含“主变”字样的目录中不被误伤，且消防小室等附属图不被遗漏。"""
        hit_oil1 = earthwork_structures._classify_pdf(
            '03_主变基础_深基坑油池与电容器/BD-S0102-06 事故油池结构图一.pdf',
            'BD-S0102-06 事故油池结构图一.pdf',
        )
        self.assertIsNotNone(hit_oil1)
        self.assertEqual((hit_oil1[0], hit_oil1[2], hit_oil1[3]), ('main_trans', 'oil_pit', 'core'))

        hit_oil2 = earthwork_structures._classify_pdf(
            '03_主变基础_深基坑油池与电容器/BD-S0102-07 事故油池结构图二.pdf',
            'BD-S0102-07 事故油池结构图二.pdf',
        )
        self.assertIsNotNone(hit_oil2)
        self.assertEqual((hit_oil2[0], hit_oil2[2], hit_oil2[3]), ('main_trans', 'oil_pit', 'aux'))

        hit_sew = earthwork_structures._classify_pdf(
            '03_主变基础_深基坑油池与电容器/BD-S0104-05 污水处理装置基础布置图.pdf',
            'BD-S0104-05 污水处理装置基础布置图.pdf',
        )
        self.assertIsNotNone(hit_sew)
        self.assertEqual((hit_sew[0], hit_sew[2], hit_sew[3]), ('main_trans', 'sewage_pool', 'core'))

        hit_fire = earthwork_structures._classify_pdf(
            '02_站内建筑物_基础图+剖面图/08-消防小室结构图.pdf',
            '08-消防小室结构图.pdf',
        )
        self.assertIsNotNone(hit_fire)
        self.assertEqual((hit_fire[0], hit_fire[3]), ('trenches_wall', 'aux'))

        core_dir = Path(r'D:\workspace\建构筑物建模_必选核心图')
        if core_dir.is_dir():
            res = earthwork_structures.scan_drawings(core_dir)
            self.assertTrue(res['found'])
            self.assertEqual(res['total_files'] + res['aux_total'], 30)
            by_gid = {g['id']: g for g in res['groups']}
            for gid in ('site_plan', 'buildings', 'main_trans', 'outdoor_110', 'outdoor_220', 'trenches_wall'):
                self.assertGreater(by_gid[gid]['count'], 0, f'{gid} 应识别到必选核心施工图')


if __name__ == '__main__':
    unittest.main()
