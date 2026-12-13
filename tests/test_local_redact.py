"""本地脱敏工具单元测试：整份 PDF 敏感项识别、真正删除与复核、自然语言二次脱敏与本机模型地址校验。"""
import sys
from pathlib import Path
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import ctypes
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pypdfium2 as pdfium
import pypdfium2.raw as R

import local_redact


SAMPLE_CAD = Path('')


def _make_text_pdf(path, pages_lines):
    """用 pypdfium2 创建多页 A4 测试 PDF（纯 ASCII + 编号/邮箱/手机号），不依赖外部字体。"""
    doc = pdfium.PdfDocument.new()
    for lines in pages_lines:
        page = doc.new_page(595, 842)
        y = 810.0
        for text, y_override in lines:
            y_pos = y_override if y_override is not None else y
            obj = R.FPDFPageObj_NewTextObj(doc.raw, b'Helvetica', 11.0)
            raw = (text + '\x00').encode('utf-16-le')
            buf = (ctypes.c_ushort * (len(raw) // 2)).from_buffer_copy(raw)
            R.FPDFText_SetText(obj, buf)
            R.FPDFPageObj_Transform(obj, 1, 0, 0, 1, 50, y_pos)
            R.FPDFPage_InsertObject(page.raw, obj)
            y -= 24.0
        R.FPDFPage_GenerateContent(page.raw)
        page.close()
    doc.save(str(path))
    doc.close()


class LocalRedactTests(unittest.TestCase):
    def test_verify_reads_delivered_files_and_reports_incomplete_coverage(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            clean = root / 'clean.pdf'
            _make_text_pdf(clean, [[('ordinary drawing notes', None)]])
            suspect = root / 'other.pdf'
            _make_text_pdf(suspect, [[], [('contact: tester@example.com', None)]])
            (root / 'invalid.pdf').write_bytes(b'broken')
            batch = {'output_dir': folder, 'files': [{'dst': str(clean)}]}
            summary = local_redact.verify_batch_outputs(batch)
            self.assertEqual((summary['total'], summary['flagged'], summary['sparse'], summary['errors']),
                             (3, 1, 1, 1))
            row = next(row for row in summary['details'] if row['path'] == suspect.name)
            self.assertEqual(row['sparse_pages'], [1])
            self.assertIn('第 2 页：联系方式/证件', row['findings'])
            self.assertNotIn('tester@example.com', str(row))
            batch['mode'] = 'file'
            self.assertEqual(local_redact.verify_batch_outputs(batch)['details'], [])
            with patch.object(local_redact.local_ocr, 'ocr_pdf_pages',
                              return_value=({1: [{'text': 'tester@example.com'}]}, {})):
                result = local_redact.verify_batch_outputs(batch, include_ocr=True)
            self.assertEqual(result['details'][0]['findings'], ['第 1 页图面：联系方式/证件'])
            with patch.object(local_redact.local_ocr, 'ocr_pdf_pages', return_value=({}, {})):
                result = local_redact.verify_batch_outputs(batch, include_ocr=True)
            self.assertEqual(result['ocr_unread'], 1)
            self.assertEqual(result['details'][0]['ocr_unread_pages'], [1])

    def test_local_llm_url_guard(self):
        self.assertEqual(local_redact.validate_local_llm_url('http://127.0.0.1:11434/v1'), 'http://127.0.0.1:11434/v1')
        self.assertEqual(local_redact.validate_local_llm_url('http://localhost:1234/v1'), 'http://localhost:1234/v1')
        with self.assertRaises(ValueError):
            local_redact.validate_local_llm_url('https://api.deepseek.com/v1')
        with self.assertRaises(ValueError):
            local_redact.validate_local_llm_url('http://192.168.1.10:11434/v1')

    def test_split_drawing_code_keeps_original_coordinates(self):
        text = "图号 DEMO- A2 8 2S- Z0 1 0 2"
        hits = local_redact._classify_text_spans(text, [])
        self.assertEqual([text[a:b] for a,b,cat,_ in hits if cat == "code"], [text[3:]])
        self.assertFalse(local_redact._classify_text_spans(text, [], in_spec_context=True))

    def test_text_classification_and_nl_rules(self):
        hits = local_redact._classify_text('某省电力送变电设计有限公司 220kV示范山输变电工程 审核：张明 13800138000 DEMO-A282S-Z0201-01', ['绝密'])
        cats = {c for c, _ in hits}
        self.assertTrue({'org', 'project', 'person', 'contact', 'code'}.issubset(cats))

        # 工程技术术语绝不能误识别为人名或工程名
        for safe_line in (
            '3.图中标高均为土方场平标高，未包含铺设的100mm碎石厚度，低于场地设计标高100mm。',
            '详见建筑结构设计说明、岩土工程勘察报告及概算编制依据。',
            '本期扩建工程开挖土石比9:1，复核结果满足规范要求。',
        ):
            self.assertEqual(local_redact._classify_text(safe_line, []), [], safe_line)

        # 政府机关、含括号公司名、省市区抬头、小写 kv 工程名、勘察证书号与真实签字人名精确提取
        self.assertEqual(local_redact._classify_text('弃土场为清河区政府指定弃土场', []), [('org', '清河区政府')])
        self.assertEqual(local_redact._classify_text('某省工程勘测设计（院）股份有限公司', []), [('org', '某省工程勘测设计（院）股份有限公司')])
        self.assertIn(('org', '示例省 示例市 清河区'), local_redact._classify_text('示例省 示例市 清河区', []))
        # 严格执行“只删地名专名，保留 220kV输变电工程 等通用工程词”
        self.assertEqual(local_redact._classify_text('220kv示范山输变电工程', []), [('project', '示范山')])
        self.assertEqual(local_redact._classify_text('10kV~500kV 交流输变电工程估概预算编制', []), [])
        self.assertEqual(local_redact._classify_text('应调查编制期市场设备材料价格水平，合理确定单价区间', []), [])
        self.assertIn(('code', 'B 1 5 3 0 0 1 4 6 1'), local_redact._classify_text('勘察证书号：B 1 5 3 0 0 1 4 6 1', []))
        self.assertEqual(local_redact._classify_text('设计：李华  校核：王强', []), [('person', '李华'), ('person', '王强')])
        self.assertEqual(local_redact._classify_text('法 人 代 表 ： 张 国 良', []), [('person', '张 国 良')])
        self.assertEqual(local_redact._classify_text('经       理 ： 陈 建 平', []), [('person', '陈 建 平')])
        self.assertEqual(local_redact._classify_text('主 任 工 程 师 ： 赵 志 远', []), [('person', '赵 志 远')])

        # 语义类别指令：“公司名称也要去掉”绝不能把“公司名称”当成字面词，而应定位页面上的真实单位行
        cover_state = {
            'page_count': 2,
            'pages': [
                {'page': 1, 'cjk_chars': 0, 'snippets': [], 'ocr_lines': [
                    {'text': '某省工程勘测设计（院）股份有限公司', 'box': [0.26, 0.84, 0.74, 0.87],
                     'words': [{'t': '某省工程勘测设计（院）股份有限公司', 'b': [0.26, 0.84, 0.74, 0.87]}]},
                ]},
                {'page': 2, 'cjk_chars': 0, 'snippets': [], 'ocr_lines': []},
            ],
            'items': [{'id': 's1', 'page': 1, 'category': 'red_stamp', 'category_name': '红色印章',
                       'label': '扫描版公章/印章 #1', 'detail': '', 'box': [0.39, 0.72, 0.62, 0.89], 'enabled': True, 'source': 'auto', 'kind': 'ocr_text'}],
            'keywords': [],
        }
        rep_sem, _, app_sem = local_redact.execute_nl_instruction(cover_state, '公司名称也要去掉', 1, {'enabled': False})
        self.assertEqual(app_sem, 1, rep_sem)
        self.assertNotIn('公司名称', cover_state['keywords'])
        self.assertTrue(any(it['category'] == 'org' and '勘测设计' in it['label'] for it in cover_state['items']))

        # 引号指明的 3 字词（“清河区”也要删除）：即使某字因单线字笔画粘连被认偏（如“青河区”），仍须走精准关键词切框而非臆造随机区域框
        cad_note_state = {
            'page_count': 1,
            'pages': [{
                'page': 1, 'cjk_chars': 0,
                'snippets': [{'text': f'+1843.{i:02d}', 'box': [0.1, 0.1, 0.15, 0.12], 'src': 'ocr'} for i in range(30)],
                'ocr_lines': [{
                    'text': '弃土场为青河区政府指定弃土场',
                    'box': [0.76, 0.72, 0.94, 0.74],
                    'words': [
                        {'t': c, 'b': [round(0.76 + i * 0.012, 4), 0.72, round(0.76 + (i + 1) * 0.012, 4), 0.74]}
                        for i, c in enumerate('弃土场为青河区政府指定弃土场')
                    ],
                }],
            }],
            'items': [],
            'keywords': [],
        }
        r_q1, _, a_q1 = local_redact.execute_nl_instruction(cad_note_state, '“清河区”也要删除', 1, {'enabled': False})
        self.assertEqual(a_q1, 1, r_q1)
        self.assertEqual(cad_note_state['items'][0]['category'], 'keyword')
        self.assertNotEqual(cad_note_state['items'][0]['category'], 'manual')

        state = {
            'page_count': 3,
            'pages': [{'page': 1, 'snippets': [{'text': '220kV示范山工程概况', 'box': [0.1, 0.1, 0.4, 0.14]}]},
                      {'page': 2, 'snippets': []}, {'page': 3, 'snippets': []}],
            'items': [{'id': 't1', 'page': 1, 'category': 'title_block', 'category_name': '图签区域',
                       'label': '图签', 'detail': '', 'box': [0.68, 0.87, 1.0, 1.0], 'enabled': True, 'source': 'auto', 'kind': 'region'}],
            'keywords': [],
        }
        reply, by, applied = local_redact.execute_nl_instruction(state, '把“示范山”全部脱敏', 1, {'enabled': False})
        self.assertEqual(by, 'local_rules')
        self.assertGreaterEqual(applied, 1)
        self.assertIn('示范山', state['keywords'])
        self.assertTrue(any(it['category'] == 'keyword' for it in state['items']))

        _, _, applied2 = local_redact.execute_nl_instruction(state, '把右下角往左扩大10%', 1, {'enabled': False})
        self.assertGreaterEqual(applied2, 1)
        self.assertLess(state['items'][0]['box'][0], 0.60)

        _, _, applied3 = local_redact.execute_nl_instruction(state, '删除第2页左上角', 1, {'enabled': False})
        self.assertEqual(applied3, 1)
        self.assertTrue(any(it['page'] == 2 and it['source'] == 'nl' for it in state['items']))

        before_len = len(state['items'])
        _, _, applied4 = local_redact.execute_nl_instruction(state, '撤销上一步', 1, {'enabled': False})
        self.assertEqual(applied4, 1)
        self.assertEqual(len(state['items']), before_len - 1)

    def test_multipage_text_pdf_scan_and_redact(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / 'report.pdf'
            dst = Path(tmp) / 'report_已脱敏.pdf'
            _make_text_pdf(src, [
                [('CONFIDENTIAL-HEADER-DEMO', 815.0), ('Contact: test@example.com 13812345678', 700.0), ('Drawing DEMO-A282S-Z0201-01', 660.0), ('Safe engineering data 123.45 m3', 600.0)],
                [('CONFIDENTIAL-HEADER-DEMO', 815.0), ('Page 2 safe body text', 700.0)],
            ])
            scanned = local_redact.scan_pdf(src)
            self.assertEqual(scanned['page_count'], 2)
            cats = {it['category'] for it in scanned['items']}
            # A4 文本报告不应盲目切右下角图签，但应识别联系方式、图号和跨页重复页眉
            self.assertNotIn('title_block', cats)
            self.assertIn('contact', cats)
            self.assertIn('code', cats)
            self.assertIn('header_footer', cats)

            report = local_redact.apply_redaction(src, dst, scanned['items'], scanned['keywords'])
            self.assertTrue(dst.is_file())
            self.assertEqual(report['leaked_meta'], {})
            doc = pdfium.PdfDocument(str(dst))
            try:
                p1 = doc[0].get_textpage().get_text_bounded()
                p2 = doc[1].get_textpage().get_text_bounded()
            finally:
                doc.close()
            self.assertNotIn('test@example.com', p1)
            self.assertNotIn('DEMO-A282S-Z0201-01', p1)
            self.assertNotIn('CONFIDENTIAL-HEADER-DEMO', p1)
            self.assertNotIn('CONFIDENTIAL-HEADER-DEMO', p2)
            self.assertIn('Safe engineering data', p1)

    def test_scanned_cover_seal_detection_and_burn_in(self):
        import io
        from PIL import Image, ImageDraw
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / 'scanned_cover.pdf'
            dst = Path(tmp) / 'scanned_cover_已脱敏.pdf'
            # 模拟 2 页扫描件 PDF（验证多页批量 OCR 不因 PowerShell 数组拆包失败），第 1 页带浅绿封皮公章，第 2 页带图号
            doc = pdfium.PdfDocument.new()
            for p_idx in (1, 2):
                im = Image.new('RGB', (1190, 1684), (189, 232, 222) if p_idx == 1 else (255, 255, 255))
                draw = ImageDraw.Draw(im)
                if p_idx == 1:
                    draw.ellipse([440, 1220, 740, 1520], outline=(168, 96, 98), width=12)
                    draw.ellipse([560, 1340, 620, 1400], fill=(172, 92, 94))
                else:
                    draw.text((120, 200), 'XYZS-A282S-K0101', fill=(20, 20, 20), font_size=48)
                page = doc.new_page(595, 842)
                bio = io.BytesIO()
                im.save(bio, format='JPEG', quality=92); bio.seek(0)
                pimg = pdfium.PdfImage.new(doc)
                pimg.load_jpeg(bio)
                pimg.set_matrix(pdfium.PdfMatrix().scale(595, 842).translate(0, 0))
                page.insert_obj(pimg); page.gen_content(); page.close()
            doc.save(str(src)); doc.close()

            steps = []
            scanned = local_redact.scan_pdf(src, on_progress=lambda stage, c, t, m: steps.append((stage, c, t)))
            self.assertTrue(any(s[0] == 'ocr_run' for s in steps), steps)
            stamps = [it for it in scanned['items'] if it['category'] == 'red_stamp']
            self.assertEqual(len(stamps), 1)
            # 第 2 页也必须通过多页流式 OCR 识别出图号 DEMO-A282S-K0101
            self.assertTrue(any(it['page'] == 2 and it['category'] == 'code' for it in scanned['items']), scanned['items'])
            rep_steps = []
            local_redact.apply_redaction(src, dst, scanned['items'], [], on_progress=lambda s, c, t, m: rep_steps.append((s, c, t)))
            self.assertTrue(any(s[0] == 'redact' for s in rep_steps))
            rescanned = local_redact.scan_pdf(dst)
            self.assertEqual([it for it in rescanned['items'] if it['category'] == 'red_stamp'], [])

    def test_batch_nested_folders_and_filename_desensitization(self):
        with tempfile.TemporaryDirectory() as tmp:
            src_root = Path(tmp) / '收口版资料'
            dst_root = Path(tmp) / '收口版资料_已脱敏'

            # 构造多层嵌套文件夹结构（含空子文件夹）
            (src_root / '线路部分' / '杆塔明细').mkdir(parents=True)
            files_to_make = [
                ('变电部分/总图及场平部分/Z0201 场平部分', 'DEMO-A282S-Z0201-01-变电站护坡挡墙布置图.pdf'),
                ('复杂岩土', '2026.10.09-220kV 示范山输变电工程变电站部分施工图设计阶段岩土工程勘察报告-复杂岩土评审修改.pdf'),
                ('意见回复', '某省工程勘测设计（院）股份有限公司意见回复.pdf'),
                ('意见回复', '云南省示例市清河区示范山专家评审意见回复.pdf'),
                ('厂家回函', '甲电力设备股份有限公司回函.pdf'),
                ('厂家回函', '乙电气装备股份有限公司回函.pdf'),
            ]
            for rel_dir, fname in files_to_make:
                p = src_root / rel_dir / fname
                p.parent.mkdir(parents=True, exist_ok=True)
                _make_text_pdf(p, [[('Contact: test@example.com', 700.0), ('Safe data 100 m3', 650.0)]])

            # 禁止输出目录等于源目录或在源目录内部
            with self.assertRaises(ValueError):
                local_redact.plan_batch_folder(src_root, src_root)
            with self.assertRaises(ValueError):
                local_redact.plan_batch_folder(src_root, src_root / 'sub_out')

            plan = local_redact.plan_batch_folder(src_root, dst_root)
            self.assertEqual(plan['total'], 6)
            self.assertIn('示范山', plan['shared_keywords'])

            by_src = {e['src_name']: e for e in plan['files']}
            # 1. 文件夹与多层子文件夹名称原样保留、完全一致
            self.assertEqual(
                Path(by_src['DEMO-A282S-Z0201-01-变电站护坡挡墙布置图.pdf']['rel_dir']),
                Path('变电部分/总图及场平部分/Z0201 场平部分'),
            )
            # 2. 文件名已脱敏（保留图序与通用工程名，剥离图号前缀、站名地名、公司名，且站区等通用词不误删）
            self.assertEqual(by_src['DEMO-A282S-Z0201-01-变电站护坡挡墙布置图.pdf']['dst_name'], '01-变电站护坡挡墙布置图.pdf')
            self.assertEqual(
                by_src['2026.10.09-220kV 示范山输变电工程变电站部分施工图设计阶段岩土工程勘察报告-复杂岩土评审修改.pdf']['dst_name'],
                '2026.10.09-220kV输变电工程变电站部分施工图设计阶段岩土工程勘察报告-复杂岩土评审修改.pdf',
            )
            self.assertEqual(by_src['某省工程勘测设计（院）股份有限公司意见回复.pdf']['dst_name'], '意见回复.pdf')
            self.assertEqual(by_src['云南省示例市清河区示范山专家评审意见回复.pdf']['dst_name'], '专家评审意见回复.pdf')
            # 3. 同文件夹重名自动防冲突
            reply_names = {by_src['甲电力设备股份有限公司回函.pdf']['dst_name'], by_src['乙电气装备股份有限公司回函.pdf']['dst_name']}
            self.assertEqual(reply_names, {'回函.pdf', '回函_2.pdf'})
            # 4. 校验“站区”不被当成行政“区”误删
            self.assertEqual(local_redact.desensitize_filename('DEMO-A282S-Z0201-03-站区挡墙纵剖面图.pdf'), '03-站区挡墙纵剖面图.pdf')

            # 5. 支持关闭文件名脱敏及单文件目录树规划
            plan_keep = local_redact.plan_batch_folder(src_root, Path(tmp) / '保留文件名_已脱敏', desensitize_filenames=False)
            self.assertTrue(all(e['checked'] is True for e in plan_keep['files']))
            self.assertEqual(plan_keep['root_name'], '收口版资料')
            self.assertEqual(plan_keep['out_root_name'], '保留文件名_已脱敏')
            self.assertEqual(
                next(e['dst_name'] for e in plan_keep['files'] if e['src_name'].startswith('DEMO-')),
                'DEMO-A282S-Z0201-01-变电站护坡挡墙布置图.pdf',
            )
            single_plan = local_redact.plan_single_file(src_root / '复杂岩土' / '2026.10.09-220kV 示范山输变电工程变电站部分施工图设计阶段岩土工程勘察报告-复杂岩土评审修改.pdf')
            self.assertEqual(single_plan['mode'], 'file')
            self.assertEqual(single_plan['total'], 1)
            self.assertEqual(single_plan['root_name'], '复杂岩土')
            self.assertEqual(single_plan['out_root_name'], '复杂岩土_已脱敏')
            self.assertEqual(single_plan['files'][0]['dst_name'], '2026.10.09-220kV输变电工程变电站部分施工图设计阶段岩土工程勘察报告-复杂岩土评审修改.pdf')

            # 6. 执行逐个文件脱敏并复核新目录结构与内容
            for sub in plan['subdirs']:
                (dst_root / sub).mkdir(parents=True, exist_ok=True)
            for entry in plan['files']:
                sc = local_redact.scan_pdf(entry['src'], keywords=plan['shared_keywords'])
                local_redact.apply_redaction(entry['src'], entry['dst'], sc['items'], sc['keywords'])
                self.assertTrue(Path(entry['dst']).is_file())
            self.assertTrue((dst_root / '线路部分' / '杆塔明细').is_dir())

    def test_single_char_word_pdf_and_cover_logo_redaction(self):
        """验证 Word/WPS 导出的单字符拆分型 FPDF_PAGEOBJ_TEXT 文档能跨对象重组行并精准删除敏感字符、封面 Logo 与签署图。"""
        import io
        from PIL import Image
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / 'A171S-BD-Z0102 spec.pdf'
            dst = Path(tmp) / 'spec_已脱敏.pdf'
            doc = pdfium.PdfDocument.new()
            # 第 1 页：封面顶部 Logo 图 + 每个字符一个独立 FPDF_PAGEOBJ_TEXT 对象
            p1 = doc.new_page(595, 842)
            im = Image.new('RGB', (120, 48), (30, 80, 180))
            bio = io.BytesIO(); im.save(bio, format='JPEG'); bio.seek(0)
            pimg = pdfium.PdfImage.new(doc); pimg.load_jpeg(bio)
            pimg.set_matrix(pdfium.PdfMatrix().scale(80, 32).translate(80, 725))
            p1.insert_obj(pimg)
            for idx, ch in enumerate('CODE: DEMO-A282S-Z0102'):
                obj = R.FPDFPageObj_NewTextObj(doc.raw, b'Helvetica', 12.0)
                raw = (ch + '\x00').encode('utf-16-le')
                buf = (ctypes.c_ushort * (len(raw) // 2)).from_buffer_copy(raw)
                R.FPDFText_SetText(obj, buf)
                R.FPDFPageObj_Transform(obj, 1, 0, 0, 1, 180 + idx * 8.5, 730)
                R.FPDFPage_InsertObject(p1.raw, obj)
            for idx, ch in enumerate('SAFE CIVIL SPEC 2026'):
                obj = R.FPDFPageObj_NewTextObj(doc.raw, b'Helvetica', 12.0)
                raw = (ch + '\x00').encode('utf-16-le')
                buf = (ctypes.c_ushort * (len(raw) // 2)).from_buffer_copy(raw)
                R.FPDFText_SetText(obj, buf)
                R.FPDFPageObj_Transform(obj, 1, 0, 0, 1, 180 + idx * 8.5, 650)
                R.FPDFPage_InsertObject(p1.raw, obj)
            R.FPDFPage_GenerateContent(p1.raw)
            p1.close()
            doc.save(str(src)); doc.close()

            self.assertEqual(local_redact.desensitize_filename('A171S-BD-Z0102 220kV示范山变电站工程土建专业总说明书.pdf'), '220kV变电站工程土建专业总说明书.pdf')
            sc = local_redact.scan_pdf(src)
            # 封面顶部 Logo 图与逐字符拆分的图号均应自动识别并默认勾选
            self.assertTrue(any(it['category'] == 'image' and it['enabled'] for it in sc['items']))
            self.assertTrue(any(it['category'] == 'code' and it['enabled'] for it in sc['items']))

            local_redact.apply_redaction(src, dst, sc['items'], sc['keywords'])
            out_doc = pdfium.PdfDocument(str(dst))
            try:
                out_txt = out_doc[0].get_textpage().get_text_bounded()
            finally:
                out_doc.close()
            compact_out = ''.join(out_txt.split())
            self.assertNotIn('DEMO-A282S-Z0102', compact_out)
            self.assertIn('SAFECIVILSPEC2026', compact_out)

    def test_cad_drawing_scan_and_redact(self):
        if not SAMPLE_CAD.is_file():
            self.skipTest('sample CAD PDF not present')
        with tempfile.TemporaryDirectory() as tmp:
            dst = Path(tmp) / 'cad_已脱敏.pdf'
            scanned = local_redact.scan_pdf(SAMPLE_CAD)
            cats = {it['category'] for it in scanned['items']}
            self.assertIn('title_block', cats)
            self.assertIn('stamp_meta', cats)
            self.assertIn('annot', cats)
            report = local_redact.apply_redaction(SAMPLE_CAD, dst, scanned['items'], scanned['keywords'])
            self.assertGreater(report['totals']['objects'], 5000)
            self.assertEqual(report['totals']['annots'], 831)
            self.assertEqual(report['leaked_meta'], {})

    def test_diagonal_watermark_and_alias_propagation_preserve_table_100pct(self):
        """复刻带 45° 斜向水印的信息价 PDF：全称派生简称全擦除、通用词零误伤、底层表格数据 100% 完好保留。"""
        import pymupdf
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / '南方电网公司2022年第四季度电网工程主要设备材料信息价.pdf'
            self.assertEqual(
                local_redact.desensitize_filename(src.name),
                '2022年第四季度电网工程主要设备材料信息价.pdf',
            )
            fdoc = pymupdf.open()
            # 第 1 页：编制说明（全称 + 简称 + 通用电压范围 + “编制期市场”）
            p1 = fdoc.new_page(width=595, height=842)
            p1.insert_text((250, 70), '编制说明', fontname='china-s', fontsize=14)
            p1.insert_text((70, 110), '为推进南方电网公司造价精益管理，中国南方电网有限责任公司电力建设定额站组织', fontname='china-s', fontsize=11)
            p1.insert_text((70, 140), '编制了《南方电网公司 2022 年第四季度电网工程主要设备材料信息价》，', fontname='china-s', fontsize=11)
            p1.insert_text((70, 170), '范围包括 10kV~500kV 交流输变电工程所使用的主要设备材料。', fontname='china-s', fontsize=11)
            p1.insert_text((70, 200), '3. 设计单位在编制概算时，应调查编制期市场设备材料价格水平及单价区间。', fontname='china-s', fontsize=11)

            # 第 2 页：变压器信息价表格 + 整行表头 + 穿过表格中央的 45° 斜向大水印
            p2 = fdoc.new_page(width=595, height=842)
            p2.insert_text((90, 75), '南方电网公司2022 年第四季度电网工程主要设备材料信息价（主网设备）', fontname='china-s', fontsize=11)
            p2.insert_text((70, 110), '序号  设备名称  规格型号  单位  含税价  备注', fontname='china-s', fontsize=10)
            table_rows = [
                '4  500kV 单相油浸式电力变压器  ODFS-250000/500  台  784  单相自耦，无励磁',
                '5  220kV 组合式三相三绕组变压器  S(F)SZ-240000/220  台  1120  组合式，有载',
                '6  110kV 线路保护装置  PCS-931A-G-D  套  18.5  双重化配置',
            ]
            for idx_r, row_txt in enumerate(table_rows):
                p2.insert_text((70, 240 + idx_r * 45), row_txt, fontname='china-s', fontsize=10)
            # 写入 45° 斜向旋转水印对象（与表格坐标完全重叠）
            p2.insert_text(
                (130, 380),
                '中国南方电网有限责任公司电力建设定额站',
                fontname='china-s',
                fontsize=24,
                color=(0.5, 0.5, 0.5),
                morph=(pymupdf.Point(130, 380), pymupdf.Matrix(45)),
            )
            fdoc.save(str(src))
            fdoc.close()

            dst = Path(tmp) / '2022年第四季度电网工程主要设备材料信息价.pdf'
            scanned = local_redact.scan_file(src)
            self.assertIn('南方电网公司', scanned['derived_aliases'])
            # 斜向水印必须识别为 watermark_text，绝不能产生覆盖半页的普通 text 大框
            self.assertTrue(any(it.get('kind') == 'watermark_text' for it in scanned['items']))
            self.assertTrue(len(scanned['clusters']) >= 1)

            local_redact.apply_redaction(src, dst, scanned['items'], scanned['keywords'])
            with pymupdf.open(str(dst)) as out_doc:
                t1 = out_doc[0].get_text()
                t2 = out_doc[1].get_text()

            for secret in ('南方电网', '定额站'):
                self.assertNotIn(secret, t1)
                self.assertNotIn(secret, t2)
            # 非敏感业务术语与表格型号/价格必须 100% 完好无损
            self.assertIn('10kV~500kV', t1)
            self.assertIn('交流输变电工程', t1)
            self.assertIn('调查编制期市场', t1)
            self.assertIn('单价区间', t1)
            self.assertIn('2022 年第四季度电网工程主要设备材料信息价（主网设备）', t2)
            for must_keep in ('500kV 单相油浸式电力变压器', 'ODFS-250000/500', '784', 'S(F)SZ-240000/220', '1120', 'PCS-931A-G-D', '18.5'):
                self.assertIn(must_keep, t2)

            v_res = local_redact.verify_output(dst, dst.name, scanned['keywords'])
            self.assertEqual(v_res['findings'], [])

    def test_excel_and_docx_lossless_redaction_and_batch_sharing(self):
        """验证 Excel (.xlsx) 保公式/清签字相邻格/清隐藏属性 与 Word (.docx) 跨 Run 切片/文本框/页眉脱敏。"""
        import openpyxl
        import docx as _docx
        from docx.oxml import OxmlElement

        with tempfile.TemporaryDirectory() as tmp:
            src_dir = Path(tmp) / '物资评审项目'
            dst_dir = Path(tmp) / '物资评审项目_已脱敏'
            src_dir.mkdir()

            # 1. 构造含封面、签字审批、跨表公式及隐藏属性 lastModifiedBy 的 Excel 工作簿
            xlsx_src = src_dir / '35kV玉溪变电站工程-可研12.26.xlsx'
            wb = openpyxl.Workbook()
            wb.properties.creator = 'yndw'
            wb.properties.lastModifiedBy = '许林艳'
            ws_cov = wb.active
            ws_cov.title = '封面'
            ws_cov['A1'] = '检  索  号'
            ws_cov['B1'] = 'YN-2026-K019'
            ws_cov['A3'] = '35kV玉溪变电站工程'
            ws_cov['A5'] = '中国能源建设集团云南省电力设计院有限公司'

            ws_sign = wb.create_sheet('签字审批')
            ws_sign['A1'] = '35kV玉溪变电站工程'
            ws_sign['A3'], ws_sign['B3'] = '批准：', '张国良'
            ws_sign['A4'], ws_sign['B4'] = '校核：', '李华'
            ws_sign['A5'], ws_sign['B5'] = '编制：', '许林艳'

            ws_data = wb.create_sheet('35kV玉溪变一次')
            ws_data['A1'] = '35kV玉溪输变电工程一次设备材料清册'
            ws_data.append(['序号', '设备材料名称', '型号及规范', '单位', '数量', '单价', '合价', '备注'])
            ws_data.append([1, '主变压器', 'SZ11-10000/35', '台', 1, 87.21, '=E3*F3', '云南省电力设计院核定'])
            ws_data.append([2, '线路保护测控装置', 'PCS-931A-G-D', '套', 2, 12.50, '=E4*F4', '常规采购'])

            ws_sum = wb.create_sheet('总表')
            ws_sum['A1'] = "='35kV玉溪变一次'!G3+'35kV玉溪变一次'!G4"
            wb.save(str(xlsx_src))
            wb.close()

            # 2. 构造含跨 Run 单位名、页眉、签署表格与浮动文本框的 Word 文档
            docx_src = src_dir / '35kV玉溪输变电工程可研报告.docx'
            wdoc = _docx.Document()
            wdoc.core_properties.author = '许林艳'
            wdoc.core_properties.last_modified_by = '张国良'
            wdoc.sections[0].header.paragraphs[0].text = '云南省电力设计院  35kV玉溪输变电工程'
            p = wdoc.add_paragraph('建设单位为')
            p.add_run('中国南方')
            p.add_run('电网有限责任')
            p.add_run('公司，适用于10kV~500kV交流输变电工程，应调查编制期市场价格。')
            tbl = wdoc.add_table(rows=2, cols=2)
            tbl.cell(0, 0).text = '法定代表人：'
            tbl.cell(0, 1).text = '王建国'
            tbl.cell(1, 0).text = '主变容量'
            tbl.cell(1, 1).text = '1×10MVA'
            # 插入一个浮动文本框 <w:txbxContent>
            txbx = OxmlElement('w:txbxContent')
            tp_el = OxmlElement('w:p')
            tr_el = OxmlElement('w:r')
            tt_el = OxmlElement('w:t')
            tt_el.text = '封面文本框：南方电网公司 35kV玉溪变电站新建工程'
            tr_el.append(tt_el); tp_el.append(tr_el); txbx.append(tp_el)
            wdoc.paragraphs[0]._p.append(txbx)
            wdoc.save(str(docx_src))

            # 3. 文件夹批量规划与执行
            batch = local_redact.plan_batch_folder(src_dir, dst_dir)
            self.assertEqual(batch['total'], 2)
            dst_names = {e['src_name']: e['dst_name'] for e in batch['files']}
            self.assertEqual(dst_names['35kV玉溪变电站工程-可研12.26.xlsx'], '35kV变电站工程-可研12.26.xlsx')
            self.assertEqual(dst_names['35kV玉溪输变电工程可研报告.docx'], '35kV输变电工程可研报告.docx')

            for entry in batch['files']:
                sc = local_redact.scan_file(entry['src'], keywords=batch['shared_keywords'])
                local_redact.apply_redaction(entry['src'], entry['dst'], sc['items'], sc['keywords'])

            # 4. 校验脱敏后的 Excel
            out_xlsx = dst_dir / '35kV变电站工程-可研12.26.xlsx'
            wb_out = openpyxl.load_workbook(str(out_xlsx), data_only=False)
            self.assertFalse(wb_out.properties.lastModifiedBy)
            self.assertFalse(wb_out.properties.creator)
            self.assertIn(wb_out['封面']['B1'].value, (None, ''))
            self.assertEqual(wb_out['封面']['A3'].value, '35kV变电站工程')
            self.assertIn(wb_out['签字审批']['B3'].value, (None, ''))
            self.assertIn(wb_out['签字审批']['B5'].value, (None, ''))
            self.assertIn('35kV变一次', wb_out.sheetnames)
            ws_d = wb_out['35kV变一次']
            self.assertEqual(ws_d['A1'].value, '35kV输变电工程一次设备材料清册')
            self.assertEqual(ws_d['C3'].value, 'SZ11-10000/35')
            self.assertEqual(ws_d['C4'].value, 'PCS-931A-G-D')
            self.assertEqual(ws_d['F3'].value, 87.21)
            self.assertEqual(ws_d['G3'].value, '=E3*F3')
            self.assertIn("'35kV变一次'!G3", wb_out['总表']['A1'].value)
            wb_out.close()

            # 5. 校验脱敏后的 Word
            out_docx = dst_dir / '35kV输变电工程可研报告.docx'
            doc_out = _docx.Document(str(out_docx))
            self.assertEqual(doc_out.core_properties.author, '')
            self.assertEqual(doc_out.core_properties.last_modified_by, '')
            self.assertNotIn('玉溪', doc_out.sections[0].header.paragraphs[0].text)
            self.assertNotIn('云南省电力设计院', doc_out.sections[0].header.paragraphs[0].text)
            self.assertIn('35kV输变电工程', doc_out.sections[0].header.paragraphs[0].text)
            body_p = doc_out.paragraphs[0].text
            self.assertNotIn('南方电网', body_p)
            self.assertIn('10kV~500kV交流输变电工程', body_p)
            self.assertIn('调查编制期市场', body_p)
            self.assertEqual(doc_out.tables[0].cell(0, 1).text.strip(), '')
            self.assertEqual(doc_out.tables[0].cell(1, 1).text.strip(), '1×10MVA')
            all_xml = doc_out.element.xml
            self.assertNotIn('南方电网', all_xml)
            self.assertNotIn('玉溪', all_xml)
            self.assertIn('35kV变电站新建工程', all_xml)

            # 6. 整批成果校验 0 残留
            v_batch = local_redact.verify_batch_outputs(batch)
            self.assertEqual((v_batch['flagged'], v_batch['errors']), (0, 0), v_batch)

    def test_golden_benchmark_accuracy_above_98_percent(self):
        """电力造价领域黄金基准评测：敏感实体召回率与非敏感工程术语完好率均须 >= 98%。"""
        # 正样本：(输入文本, 必须捕获的敏感片段)
        positive_cases = [
            ('中国南方电网有限责任公司电力建设定额站组织编制', '中国南方电网有限责任公司电力建设定额站'),
            ('适用于南方电网公司投资建设的项目', '南方电网公司'),
            ('参照《中国南方电网公司标准设计与典型造价》', '中国南方电网公司'),
            ('国家电网有限公司及国网江苏电力统一标准', '国家电网有限公司'),
            ('设计单位：中国能源建设集团广东省电力设计研究院有限公司', '中国能源建设集团广东省电力设计研究院有限公司'),
            ('建设单位：云南电网有限责任公司昆明供电局', '云南电网有限责任公司昆明供电局'),
            ('监理单位：贵州电力工程建设监理公司', '贵州电力工程建设监理公司'),
            ('弃土场为清河区政府指定弃土场', '清河区政府'),
            ('报送玉溪市发展和改革委员会备案', '玉溪市发展和改革委员会'),
            ('位于云南省昆明市呈贡区境内', '云南省昆明市呈贡区'),
            ('项目地处广东省佛山市顺德区', '广东省佛山市顺德区'),
            ('站址位于曲靖市麒麟区', '曲靖市麒麟区'),
            ('本期新建220kV玉溪输变电工程', '玉溪'),
            ('扩建500kV昆北变电站间隔', '昆北'),
            ('对侧110kV瑞丽变扩建工程', '瑞丽'),
            ('（通信）35kV鲁纳变设备材料清册', '鲁纳'),
            ('接入220kV示范山智能变电站新建工程', '示范山'),
            ('批准：张国良  审定：李建华', '张国良'),
            ('校核：王志强  编制：许林艳', '许林艳'),
            ('法 人 代 表 ： 赵 志 远', '赵 志 远'),
            ('联系电话：13888123456', '13888123456'),
            ('座机：0871-63123456', '0871-63123456'),
            ('电子邮箱：cost_dept@csg.cn', 'cost_dept@csg.cn'),
            ('身份证号：53010219880615231X', '53010219880615231X'),
            ('统一社会信用代码：91440000710931085Y', '91440000710931085Y'),
            ('图纸编号：DEMO-A282S-Z0201-01', 'DEMO-A282S-Z0201-01'),
            ('勘察证书号：B153001461', 'B153001461'),
            ('检索号：YN-2026-C088', 'YN-2026-C088'),
            ('厂家北京四方继保自动化股份有限公司供货', '北京四方继保自动化股份有限公司'),
            ('采用南瑞继保成套保护装置', '南瑞继保'),
        ]
        # 负样本：绝不能触发任何脱敏误删的电力工程/造价/表格非敏感语句
        negative_cases = [
            '范围包括 10kV~500kV 交流输变电工程所使用的主要设备材料',
            '35kV及以上变电工程与10kV及以下配电网工程主要设备信息价',
            '适用于 35kV~220kV 智能变电站新建工程与配网改造工程',
            '35kV变电站工程可研估算书及设备材料清册',
            '设计单位在编制概算时，应调查编制期市场设备材料价格水平',
            '综合考虑市场价格波动与调整系数区间，合理确定设备购置费',
            '500kV 三相油浸式电力变压器 OSFPS-1000000/500 台 2650 三相自耦，无励磁',
            '500kV 单相油浸式电力变压器 ODFS-250000/500 台 784 单相自耦，无励磁',
            '220kV 组合式三相三绕组油浸式电力变压器 S(F)SZ-240000/220 台 1120',
            '110kV 线路光纤差动保护装置 PCS-931A-G-D 套 18.50',
            '10kV 户内金属铠装移开式开关柜 KYN28A-12/1250-31.5 面 4.80',
            '电力电缆 YJV22-8.7/15-3×300 km 32.60',
            '光纤复合架空地线 OPGW-24B1-100 km 1.45',
            '10kV 站用变压器及 35kV 接地变压器成套装置',
            '110kV 主变压器室与配电装置区、主变区、站区围墙、挖方区及填方区',
            '场地位于抗震设防区及季节性冻土区，无湿陷区与采空区不良地质',
            '本工程由设计单位负责施工图编制，评审单位根据市场情况评审',
            '电力设计公司 2022年12月26日 建筑工程汇总估算表(取费)',
            '执行 GB 50545-2010 及 DL/T 5218-2012 规范标准要求',
            '3.图中标高均为土方场平标高，低于场地设计标高100mm',
            '本期扩建工程开挖土石比9:1，复核结果满足规范要求',
            '市政道路破除与恢复、市民广场绿化及农村低压台区改造',
            '主控通信楼建筑面积 860.5 m2，混凝土强度等级 C30',
            '增值税税率 13%，编制基准期价差计入总估算表',
            '主变 110kV 侧有载调压，35kV 侧无载调压',
            '铜母排 TMY-125×10，配绝缘护套及相色标识 m 15',
            '10kV 氧化锌避雷器 YH5WZ-17/45，附数字化泄漏电流监测仪',
            '双套配置主机/操作员工作站，采用 DL/T 860 标准的通信规约',
            '同塔双回 220kV 架空送电线路工程及电缆沟道工程',
            '按全市统一标准计取城乡维护建设税与教育费附加',
            '各单位工程汇总表、甲供主材汇总表与乙供设备汇总表',
        ]

        tp = 0
        fn = 0
        for text, expected in positive_cases:
            hits = local_redact._classify_text(text, [])
            if any(expected in snip or snip in expected for _, snip in hits):
                tp += 1
            else:
                fn += 1

        tn = 0
        fp = 0
        fp_details = []
        for safe_text in negative_cases:
            hits = local_redact._classify_text(safe_text, [], in_spec_context=True)
            if not hits:
                tn += 1
            else:
                fp += 1
                fp_details.append((safe_text, hits))

        recall = tp / len(positive_cases)
        precision = tp / max(1, tp + fp)
        accuracy = (tp + tn) / (len(positive_cases) + len(negative_cases))
        f1 = 2 * precision * recall / max(1e-6, precision + recall)

        self.assertGreaterEqual(recall, 0.98, f'Recall={recall:.2%} (<98%), missed={fn}')
        self.assertGreaterEqual(precision, 0.98, f'Precision={precision:.2%} (<98%), false_positives={fp_details}')
        self.assertGreaterEqual(accuracy, 0.98, f'Accuracy={accuracy:.2%} (<98%)')
        self.assertGreaterEqual(f1, 0.98, f'F1={f1:.2%} (<98%)')

    def test_landscape_cover_red_seal_and_non_admin_quxian(self):
        """横向封面页大尺寸红色公章应自动识别并物理移除，同时“129个区县”不误杀。"""
        import io
        import pymupdf
        from PIL import Image, ImageDraw
        import local_ocr

        # 构造一张独立红色圆形公章图片（红环 + 中央红星）
        seal = Image.new('RGB', (220, 220), (255, 255, 255))
        dr = ImageDraw.Draw(seal)
        dr.ellipse((12, 12, 208, 208), outline=(210, 28, 28), width=8)
        dr.ellipse((32, 32, 188, 188), outline=(210, 28, 28), width=3)
        dr.polygon([(110, 68), (122, 102), (156, 102), (128, 122), (138, 154), (110, 134), (82, 154), (92, 122), (64, 102), (98, 102)], fill=(215, 25, 25))
        self.assertTrue(local_ocr.is_stamp_image(seal))

        buf = io.BytesIO()
        seal.save(buf, format='PNG')
        seal_bytes = buf.getvalue()

        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / '地区材料云南2026-08.pdf'
            dst = Path(tmp) / '地区材料2026-08.pdf'
            fdoc = pymupdf.open()
            # 横向 A4 (842 x 595)，公章高度占 41%（约 245pt），模拟真实信息价封面
            p1 = fdoc.new_page(width=842, height=595)
            p1.insert_text((180, 120), '云南省工程建设材料与设备价格信息', fontname='china-s', fontsize=18)
            p1.insert_text((180, 220), '发布区域：云南省16个州市所辖129个区县', fontname='china-s', fontsize=12)
            p1.insert_text((180, 380), '编制机构：昆明行列科技有限公司', fontname='china-s', fontsize=12)
            p1.insert_image(pymupdf.Rect(240, 310, 485, 555), stream=seal_bytes)
            fdoc.save(str(src))
            fdoc.close()

            sc = local_redact.scan_pdf(src)
            red_stamps = [it for it in sc['items'] if it['category'] == 'red_stamp' and it['enabled']]
            self.assertTrue(red_stamps, f'未自动识别横向封面红色公章: {sc["items"]}')
            # “个区县” / “个州市”不应被误判为敏感单位
            org_snips = [str(it.get('snippet') or '') for it in sc['items'] if it['category'] == 'org']
            self.assertFalse(any('区县' in s or '州市' in s for s in org_snips), f'误杀通用行政数量词: {org_snips}')

            local_redact.apply_redaction(src, dst, sc['items'], sc['keywords'])
            out = pymupdf.open(str(dst))
            try:
                out_txt = out[0].get_text('text')
                # 公章区域应已物理擦除（裁剪输出页原公章位置不再有红色公章特征）
                pix = out[0].get_pixmap(clip=pymupdf.Rect(240, 310, 485, 555), dpi=120)
                out_crop = Image.frombytes('RGB', [pix.width, pix.height], pix.samples)
                self.assertFalse(local_ocr.is_stamp_image(out_crop))
            finally:
                out.close()
            self.assertNotIn('昆明行列科技有限公司', out_txt)
            self.assertIn('129个区县', out_txt)

    def test_pdf_delete_pages_direct_and_nl(self):
        """验证 PDF 指定删页（直接传参 + 自然语言指令）能物理删除对应页面并保留剩余页面脱敏成果。"""
        import pymupdf
        self.assertEqual(local_redact.parse_page_spec('1, 2-3, 99', 4), [1, 2, 3])
        self.assertEqual(local_redact.parse_page_spec('第1到2页、第4页', 4), [1, 2, 4])

        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / 'multi_page.pdf'
            dst = Path(tmp) / 'multi_page_已脱敏.pdf'
            fdoc = pymupdf.open()
            for idx in range(1, 5):
                pg = fdoc.new_page(width=595, height=842)
                pg.insert_text((72, 100), f'PAGE_MARKER_{idx}', fontsize=14)
                pg.insert_text((72, 140), '编制单位：昆明行列科技有限公司', fontname='china-s', fontsize=12)
            fdoc.save(str(src))
            fdoc.close()

            sc = local_redact.scan_pdf(src)
            report = local_redact.apply_redaction(src, dst, sc['items'], sc['keywords'], deleted_pages=[1, 3])
            self.assertEqual(report['deleted_pages'], [1, 3])
            out = pymupdf.open(str(dst))
            try:
                self.assertEqual(len(out), 2)
                t0 = out[0].get_text('text')
                t1 = out[1].get_text('text')
            finally:
                out.close()
            self.assertIn('PAGE_MARKER_2', t0)
            self.assertIn('PAGE_MARKER_4', t1)
            self.assertNotIn('昆明行列科技有限公司', t0 + t1)

            # 不允许删光所有页面
            with self.assertRaises(ValueError):
                local_redact.apply_redaction(src, dst, sc['items'], sc['keywords'], deleted_pages=[1, 2, 3, 4])

            # 自然语言删页与恢复
            reply1, _, cnt1 = local_redact.execute_nl_instruction(sc, '把第1到2页删掉', 1, {'enabled': False})
            self.assertGreater(cnt1, 0)
            self.assertEqual(sc['deleted_pages'], [1, 2])
            self.assertIn('删除', reply1)

            reply2, _, cnt2 = local_redact.execute_nl_instruction(sc, '恢复第1页', 1, {'enabled': False})
            self.assertGreater(cnt2, 0)
            self.assertEqual(sc['deleted_pages'], [2])
            self.assertIn('恢复', reply2)

    def test_qr_code_watermark_url_and_province_redaction(self):
        """验证省级行政区名、网址 URL、溯源编码、斜向文字水印及右上角/居中二维码水印全部清除且不伤底层表格。"""
        import io
        import pymupdf
        from PIL import Image, ImageDraw
        import local_ocr

        # 构造典型 21x21 QR 码图像（含 3 个 7x7 定位回字角 + 内部高频数据块）
        def _make_qr_img(dark_rgb=(15, 15, 15), bg_rgb=(255, 255, 255)):
            n = 21
            cell = 8
            pad = 16
            im = Image.new('RGB', (n * cell + pad * 2, n * cell + pad * 2), bg_rgb)
            dr = ImageDraw.Draw(im)

            def _finder(gx, gy):
                for dy in range(7):
                    for dx in range(7):
                        on = (dx in (0, 6) or dy in (0, 6) or (2 <= dx <= 4 and 2 <= dy <= 4))
                        if on:
                            x0, y0 = pad + (gx + dx) * cell, pad + (gy + dy) * cell
                            dr.rectangle((x0, y0, x0 + cell - 1, y0 + cell - 1), fill=dark_rgb)

            _finder(0, 0)
            _finder(14, 0)
            _finder(0, 14)
            for y in range(n):
                for x in range(n):
                    if (x < 8 and y < 8) or (x >= 13 and y < 8) or (x < 8 and y >= 13):
                        continue
                    if ((x * 5 + y * 7 + x * y + (x // 2)) % 3) == 0:
                        x0, y0 = pad + x * cell, pad + y * cell
                        dr.rectangle((x0, y0, x0 + cell - 1, y0 + cell - 1), fill=dark_rgb)
            return im

        qr_dark = _make_qr_img((15, 15, 15), (255, 255, 255))
        qr_faint = _make_qr_img((205, 205, 205), (255, 255, 255))
        solid_box = Image.new('RGB', (160, 160), (240, 240, 240))
        self.assertTrue(local_ocr.is_qr_code_image(qr_dark))
        self.assertTrue(local_ocr.is_qr_code_image(qr_faint))
        self.assertFalse(local_ocr.is_qr_code_image(solid_box))

        bio_qr = io.BytesIO()
        qr_dark.save(bio_qr, format='PNG')
        qr_bytes = bio_qr.getvalue()
        bio_wm = io.BytesIO()
        qr_faint.save(bio_wm, format='PNG')
        wm_bytes = bio_wm.getvalue()

        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / 'price_table.pdf'
            dst = Path(tmp) / 'price_table_out.pdf'
            fdoc = pymupdf.open()
            pg = fdoc.new_page(width=842, height=595)
            pg.insert_text((220, 65), '云南省工程建设材料与设备价格信息 - 地区材料', fontname='china-s', fontsize=15)
            pg.insert_text((45, 92), '价格单位：元    溯源编码：8c0ca8e77a8bdbd0', fontname='china-s', fontsize=10)
            pg.insert_text((60, 220), '1  山砂  基建一级  m3  105.00  106.00  2026-08-01', fontname='china-s', fontsize=11)
            pg.insert_text((60, 260), '2  粗砂  综合      m3  116.00  117.00  2026-08-01', fontname='china-s', fontsize=11)
            pg.insert_text((60, 545), '在云南省工程建设材料与设备价格信息在线服务平台（https://www.HL880.com）生成', fontname='china-s', fontsize=10)
            # 斜向水印（省份 + 网址）
            pg.insert_text((180, 380), '云南省工程建设材料与设备价格信息在线服务平台', fontname='china-s', fontsize=18, color=(0.75, 0.75, 0.75), morph=(pymupdf.Point(180, 380), pymupdf.Matrix(45)))
            pg.insert_text((220, 410), 'https://www.HL880.com', fontsize=16, color=(0.75, 0.75, 0.75), morph=(pymupdf.Point(220, 410), pymupdf.Matrix(45)))
            # 右上角小二维码 + 居中大二维码水印
            pg.insert_image(pymupdf.Rect(728, 25, 785, 82), stream=qr_bytes)
            pg.insert_image(pymupdf.Rect(279, 156, 563, 440), stream=wm_bytes)
            fdoc.save(str(src))
            fdoc.close()

            sc = local_redact.scan_pdf(src)
            local_redact.apply_redaction(src, dst, sc['items'], sc['keywords'])

            out = pymupdf.open(str(dst))
            try:
                txt = out[0].get_text('text')
                rot = [s for b in out[0].get_text('dict')['blocks'] if b['type'] == 0
                       for l in b['lines'] for s in l['spans'] if abs(l['dir'][1]) > 0.1]
                imgs = out[0].get_images(full=True)
            finally:
                out.close()

            self.assertNotIn('云南省', txt)
            self.assertNotIn('HL880', txt)
            self.assertNotIn('8c0ca8e77a8bdbd0', txt)
            self.assertEqual(len(rot), 0)
            self.assertEqual(len(imgs), 0)
            # 底层价格表数据完整保留
            self.assertIn('山砂', txt)
            self.assertIn('105.00', txt)
            self.assertIn('粗砂', txt)
            self.assertIn('116.00', txt)
            self.assertIn('价格单位：元', txt)


if __name__ == '__main__':
    unittest.main()
