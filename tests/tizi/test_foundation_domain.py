# -*- coding: utf-8 -*-
"""《基础明细表》领域提取、纠偏、条件默认值与空基础库静默重算单元测试。"""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

_REPO = Path(__file__).resolve().parents[2]
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))

from tizi.extractors.foundation import (  # noqa: E402
    _infer_code_dims,
    build_foundation_conditional_defaults,
    build_foundation_sheets,
    parse_aux_length_m,
    parse_small_platform_earthwork_m3,
    recalc_foundation_links,
)
from tizi.extractors.foundation_detail import (  # noqa: E402
    _infer_dimensions_from_code,
    parse_acoustic_test_rules,
    parse_retaining_wall_pdf,
)
from tizi.extractors.tower_v2 import detect_tower_kind  # noqa: E402
from tizi.grid_parser import GridCellExtractor  # noqa: E402
from tizi.store import ProjectTiziStore  # noqa: E402

_TEST_DATA_DIR = Path(os.environ.get("TIZI_REAL_PDF_DIR") or _REPO.parent / "线路部分-测试资料") / "三、结构部分" / "第一卷 杆塔及基础配置明细表"
_STRUCT_PDF = _TEST_DATA_DIR / "杆塔及基础配置明细表.pdf"
_NOTES_PDF = _TEST_DATA_DIR / "杆塔及基础配置明细表编制说明.pdf"


def _make_tower_row(
    tid: str,
    *,
    seg: str = "220kV主干段A回",
    proj_id: str = "P01",
    proj_name: str = "220kV主干送出工程",
    t_kind: str = "角钢塔",
    legs: tuple[str, str, str, str] = ("WK1280", "WK1280", "WK1280", "WK1280"),
    remark: str = "",
    page: int = 1,
) -> dict:
    return {
        "project_id": proj_id,
        "page": page,
        "bbox": [10.0, 20.0, 500.0, 35.0],
        "cells": {
            "fdn_a": legs[0],
            "fdn_b": legs[1],
            "fdn_c": legs[2],
            "fdn_d": legs[3],
            "remark": remark,
        },
        "out": {
            "单项工程名称": proj_name,
            "线路段名称": seg,
            "杆塔号": tid,
            "杆塔类型": t_kind,
            "基数": 1,
        },
        "prov": {},
    }


_DEFAULT_LAYOUT = {
    "columns": [
        {"key": "fdn_a", "label": "基础型号A"},
        {"key": "fdn_b", "label": "基础型号B"},
        {"key": "fdn_c", "label": "基础型号C"},
        {"key": "fdn_d", "label": "基础型号D"},
        {"key": "remark", "label": "备注"},
    ],
}


class FoundationDomainUnitTests(unittest.TestCase):
    def test_retaining_wall_total_and_multi_segment_sum(self):
        # NA36: 长度6米，共12米 -> 12.0
        ok36, len36, segs36 = parse_aux_length_m("A、B腿下方分别修建挡土墙，高2米，长度6米，共12米。", "挡土墙")
        self.assertTrue(ok36)
        self.assertEqual(len36, 12.0)
        self.assertEqual(segs36, [12.0])

        # NA53: 长度3米，共6米 -> 6.0
        ok53, len53, _ = parse_aux_length_m("A、C腿下方分别修建挡土墙，高1.5米，长度3米，共6米。", "挡土墙")
        self.assertTrue(ok53)
        self.assertEqual(len53, 6.0)

        # NA3: 多段挡土墙 12 + 8 = 20.0，且不串入小平台高度2米
        rem_na3 = "A腿开小平台，高度2米，方量5方；B、C腿下方修建挡土墙，高度3米，长12米；D腿下方修建挡土墙，高度5米，长8米。"
        ok3, len3, segs3 = parse_aux_length_m(rem_na3, "挡土墙")
        self.assertTrue(ok3)
        self.assertEqual(len3, 20.0)
        self.assertEqual(segs3, [12.0, 8.0])

        # NA32: 三段挡土墙 6 + 6 + 6 = 18.0
        rem_na32 = "C腿开小平台，高度1.5米，方量10方，并修建挡土墙高1.5米，长6米；A腿下方修建挡土墙，高度3米，长6米；D腿下方修建挡土墙，高度3米，长6米。"
        ok32, len32, segs32 = parse_aux_length_m(rem_na32, "挡土墙")
        self.assertTrue(ok32)
        self.assertEqual(len32, 18.0)
        self.assertEqual(segs32, [6.0, 6.0, 6.0])

        # NA99: 同行同时含挡土墙 + 排水沟
        rem_na99 = "D腿下方修建挡土墙，高1.5米，长度8米；并在塔位上方修建排水沟，长度30米。"
        self.assertEqual(parse_aux_length_m(rem_na99, "挡土墙")[:2], (True, 8.0))
        self.assertEqual(parse_aux_length_m(rem_na99, "排水沟")[:2], (True, 30.0))

        # 护坡多段求和与共X米
        self.assertEqual(parse_aux_length_m("A腿护坡长5米，共10米；C腿护坡长6米。", "护坡")[:2], (True, 16.0))

    def test_small_platform_earthwork_parsing(self):
        cases = [
            ("A腿开小平台，高度2米，方量5方；B、C腿下方修建挡土墙，高度3米，长12米。", 5),
            ("C腿开小平台，高度1.5米，方量10方，并修建挡土墙高1.5米，长6米。", 10),
            ("A、B腿开小平台，高度1米，合计方量4方。", 4),
            ("D腿开小平台，方量0.5方。", 0.5),
            ("D腿开小平台，方量1方；本杆塔基础分坑示意图详见编制说明。", 1),
        ]
        for rem, expected in cases:
            has_p, vol, _ = parse_small_platform_earthwork_m3(rem)
            self.assertTrue(has_p, rem)
            self.assertEqual(vol, expected, rem)

    def test_lh_joint_foundation_height_goes_to_grav_d_and_recovers_exposure(self):
        for code, exp_l, exp_d in (
            ("LH10030", 10.0, 3.0),
            ("LH14035", 14.0, 3.5),
            ("LH16036", 16.0, 3.6),
        ):
            d1 = _infer_code_dims(code)
            d2 = _infer_dimensions_from_code(code, "阶梯式")
            for dims in (d1, d2):
                self.assertEqual(dims["grav_l"], exp_l)
                self.assertEqual(dims["grav_d"], exp_d)
                self.assertIsNone(dims["grav_w"])

        # LH10030(2.5) 落在 C 腿时归位至 A 腿，并恢复 0.5m 外露高度且 confirmed
        t_rows = [
            _make_tower_row("NA106", legs=("", "", "LH10030(2.5)", "")),
            _make_tower_row("NA109", legs=("", "", "LH14035(3.0)", "")),
            _make_tower_row("NA112", legs=("", "", "LH16036(3.1)", "")),
        ]
        fres = build_foundation_sheets(
            tower_v2_rows=t_rows,
            layout=_DEFAULT_LAYOUT,
            struct_rel="struct.pdf",
            default_outcrop_m=0.2,
        )
        for row, exp_code in zip(fres["detail_rows"], ("LH10030", "LH14035", "LH16036")):
            o = row["out"]
            self.assertEqual(o["基础型号.A腿"], exp_code)
            self.assertIsNone(o["基础型号.B腿"])
            self.assertIsNone(o["基础型号.C腿"])
            self.assertIsNone(o["基础型号.D腿"])
            self.assertEqual(o["露头高度.A腿"], 0.5)
            self.assertEqual(row["prov"]["露头高度.A腿"]["status"], "confirmed")

    def test_merged_single_leg_steel_pole_normalizes_to_leg_a_and_keeps_fill_note(self):
        t_rows = [
            _make_tower_row(
                "NA114",
                t_kind="钢管杆",
                legs=("", "", "GZZ24138(12.0)", ""),
                remark="工业园区后期填土,高度1.3米。",
            ),
            _make_tower_row(
                "NA115",
                t_kind="钢管杆",
                legs=("", "", "GZZ24130", ""),
                remark="工业园区后期挖方,高度0.8米。",
            ),
        ]
        fres = build_foundation_sheets(
            tower_v2_rows=t_rows,
            layout=_DEFAULT_LAYOUT,
            struct_rel="struct.pdf",
            default_outcrop_m=0.2,
            acoustic_test_rules={"steel_pole_acoustic": True, "page": 6, "rel": "编制说明.pdf", "raw_text": "钢管杆桩基础：声波透射法检测"},
        )
        r114, r115 = fres["detail_rows"]
        # 合并单腿归位 A 腿
        self.assertEqual(r114["out"]["基础型号.A腿"], "GZZ24138")
        self.assertIsNone(r114["out"]["基础型号.C腿"])
        self.assertEqual(r115["out"]["基础型号.A腿"], "GZZ24130")
        self.assertIsNone(r115["out"]["基础型号.C腿"])
        # CL 声波透射 = 是
        self.assertEqual(r114["out"]["桩基检测.A腿是否声波透射"], "是")
        self.assertIsNone(r114["out"]["桩基检测.B腿是否声波透射"])
        self.assertEqual(r115["out"]["桩基检测.A腿是否声波透射"], "是")
        # 填土/挖方备注保留在 provenance note
        self.assertIn("填土", r114["prov"]["杆塔号"]["note"])
        self.assertIn("挖方", r115["prov"]["杆塔号"]["note"])
        # NA114 露头 13.8 - 12.0 = 1.8m (>1.0m 加高/填土露头保持 pending)
        self.assertEqual(r114["out"]["露头高度.A腿"], 1.8)
        self.assertEqual(r114["prov"]["露头高度.A腿"]["status"], "pending")

    def test_zero_wall_lining_cleaned_to_none_and_ak_al_empty(self):
        t_rows = [
            _make_tower_row("NA63", legs=("L5448(4.5)", "L5448(4.5)", "L5448(4.5)", "L5448(4.5)")),
            _make_tower_row("NA1", legs=("WK16118", "WK16118", "WK16118", "WK16118")),
        ]
        walls = {
            "NA63": {"wall_h": [0.0, 0.0, 0.0, 0.0], "wall_conc": [0.0, 0.0, 0.0, 0.0], "wall_rebar": [0.0, 0.0, 0.0, 0.0], "wall_conc_sum": 0.0, "wall_rebar_sum": 0.0},
            "NA1": {"wall_h": [5.0, 5.0, 5.0, 5.0], "wall_conc": [4.2, 4.2, 4.2, 4.2], "wall_rebar": [180.0, 180.0, 180.0, 180.0], "wall_conc_sum": 16.8, "wall_rebar_sum": 720.0},
        }
        fres = build_foundation_sheets(
            tower_v2_rows=t_rows,
            layout=_DEFAULT_LAYOUT,
            struct_rel="struct.pdf",
            retaining_walls=walls,
            default_outcrop_m=0.2,
        )
        r63, r1 = fres["detail_rows"]
        # NA63 0.0 清洗为 None，且 AK:AL 护壁默认值留空
        for leg in ("A", "B", "C", "D"):
            self.assertIsNone(r63["out"][f"有筋护壁砼.{leg}腿"])
            self.assertIsNone(r63["out"][f"有筋护壁钢筋.{leg}腿"])
            self.assertIsNone(r63["out"][f"有筋护壁高.{leg}腿"])
        self.assertIsNone(r63["out"]["护壁.标号"])
        self.assertIsNone(r63["out"]["护壁.最上端单边厚度（m）"])
        # NA63 为 L5448 大开挖基础 -> BU:CK 垫层填充
        self.assertEqual(r63["out"]["基础垫层.A腿垫层.类型"], "素混凝土")
        self.assertEqual(r63["out"]["基础垫层.单边垫层增宽(m)"], 0.1)

        # NA1 有护壁 > 0 -> AK:AL 填充，且 WK 挖孔桩无垫层 -> BU:CK 留空
        self.assertEqual(r1["out"]["有筋护壁砼.A腿"], 4.2)
        self.assertEqual(r1["out"]["护壁.标号"], "C25")
        self.assertEqual(r1["out"]["护壁.最上端单边厚度（m）"], 0.15)
        self.assertIsNone(r1["out"]["基础垫层.A腿垫层.类型"])
        self.assertIsNone(r1["out"]["基础垫层.单边垫层增宽(m)"])
        self.assertEqual(fres["meta"]["retaining_wall_towers"], 1)

    def test_exposure_denoise_confirmed_vs_raised_and_nonstandard_pending(self):
        t_rows = [
            _make_tower_row("NA2", legs=("WK1490(8.5)", "WZ1060(5.4)", "WK12100(8.5)", "XYZ999(5.0)")),
        ]
        fres = build_foundation_sheets(
            tower_v2_rows=t_rows,
            layout=_DEFAULT_LAYOUT,
            struct_rel="struct.pdf",
            default_outcrop_m=0.2,
        )
        r = fres["detail_rows"][0]
        # A 腿 WK1490(8.5) -> 0.5m confirmed
        self.assertEqual(r["out"]["露头高度.A腿"], 0.5)
        self.assertEqual(r["prov"]["露头高度.A腿"]["status"], "confirmed")
        # B 腿 WZ1060(5.4) -> 0.6m confirmed
        self.assertEqual(r["out"]["露头高度.B腿"], 0.6)
        self.assertEqual(r["prov"]["露头高度.B腿"]["status"], "confirmed")
        # C 腿 WK12100(8.5) -> 1.5m (>1.0m 加高露头) pending
        self.assertEqual(r["out"]["露头高度.C腿"], 1.5)
        self.assertEqual(r["prov"]["露头高度.C腿"]["status"], "pending")
        # D 腿非标编码 XYZ999(5.0) -> None pending
        self.assertIsNone(r["out"]["露头高度.D腿"])
        self.assertEqual(r["prov"]["露头高度.D腿"]["status"], "pending")

    def test_conditional_defaults_leave_non_applicable_cols_none(self):
        # 1) 普通角钢塔 WK 基础，无护壁/排水沟/挡土墙/护坡/小平台
        vals, _provs = build_foundation_conditional_defaults(
            t_kind="角钢塔",
            leg_models=["WK1280", "WK1280", "WK1280", "WK1280"],
            has_wall_lining=False,
        )
        self.assertEqual(vals["保护帽.用量（m³/腿）"], 0.15)
        self.assertEqual(vals["保护帽.标号"], "C25")
        self.assertEqual(vals["基础参数.马道(个/坑)"], 0)
        self.assertEqual(vals["基础参数.机械在垫板上作业"], "否")
        # 非适用组全部为 None
        for k in (
            "护壁.标号", "护壁.最上端单边厚度（m）",
            "排水沟.回填方式", "排水沟.砌筑方式",
            "尖峰及施工基面.挖土方量(m³)", "尖峰及施工基面.回填方式",
            "挡土墙.类型", "挡土墙.砌筑方式",
            "护坡.类型", "护坡.砌筑方式",
            "基础垫层.A腿垫层.类型", "基础垫层.单边垫层增宽(m)",
            "桩基检测.A腿是否声波透射",
        ):
            self.assertIsNone(vals[k], f"{k} should be None")
        # 70+ 可选工程杂项列（BN:BT, CR:EO）绝不写入
        for opt_k in ("喷射型护坡.挂网（t）", "固沙.固沙方式", "索道设施运输、安装.荷载", "基础防护.混凝土基础防腐.防腐材料"):
            self.assertIsNone(vals.get(opt_k))

        # 2) 钢管杆 GZZ 桩基 + P6 声波透射规则：无保护帽、无垫层、CL=是
        vals_pole, _ = build_foundation_conditional_defaults(
            t_kind="钢管杆",
            leg_models=["GZZ26130", None, None, None],
            acoustic_test_steel_pole=True,
        )
        self.assertIsNone(vals_pole["保护帽.用量（m³/腿）"])
        self.assertIsNone(vals_pole["保护帽.标号"])
        self.assertEqual(vals_pole["桩基检测.A腿是否声波透射"], "是")
        self.assertIsNone(vals_pole["桩基检测.B腿是否声波透射"])

    def test_inheritance_skip_library_and_silent_empty_recalc_with_manual_reactivation(self):
        t_rows = [
            _make_tower_row(
                "NA3",
                seg="220kV主干段A回",
                proj_id="PROJ_220_A",
                proj_name="220kV甲乙线路工程",
                legs=("WK1280", "WK1280", "WK1280", "WK1280"),
                remark="A腿开小平台，高度2米，方量5方；B、C腿下方修建挡土墙，高度3米，长12米；D腿下方修建挡土墙，高度5米，长8米。",
            ),
        ]
        # 默认 skip_foundation_library=True 返回 lib_rows=[]
        fres = build_foundation_sheets(
            tower_v2_rows=t_rows,
            layout=_DEFAULT_LAYOUT,
            struct_rel="struct.pdf",
            default_outcrop_m=0.2,
        )
        self.assertEqual(fres["lib_rows"], [])
        self.assertTrue(fres["meta"]["skip_foundation_library"])
        d0 = fres["detail_rows"][0]
        # 直接继承 project_id / 单项工程名称 / 线路段名称
        self.assertEqual(d0["project_id"], "PROJ_220_A")
        self.assertEqual(d0["out"]["单项工程名称"], "220kV甲乙线路工程")
        self.assertEqual(d0["out"]["线路段名称"], "220kV主干段A回")
        self.assertEqual(d0["out"]["尖峰及施工基面.挖土方量(m³)"], 5)
        self.assertEqual(d0["out"]["挡土墙.规格说明"], 20.0)

        # recalc_foundation_links 在空基础库下产生 0 pending（status="empty"）
        store = ProjectTiziStore()
        store.set_sheet("杆塔明细表", t_rows)
        store.set_sheet("基础明细表", fres["detail_rows"])
        store.set_sheet("基础库", fres["lib_rows"])
        recalc_foundation_links(store)
        row_after = store.get_sheet("基础明细表")["rows"][0]
        self.assertIsNone(row_after["out"]["基础总砼量(参考m³)"])
        self.assertIsNone(row_after["out"]["基础总钢筋(参考kg)"])
        self.assertEqual(row_after["prov"]["基础总砼量(参考m³)"]["status"], "empty")
        self.assertEqual(row_after["prov"]["基础总钢筋(参考kg)"]["status"], "empty")

        # 人工补录一条基础库型号后，recalc_foundation_links 自动恢复计算
        store.set_sheet("基础库", [{
            "row_id": "WK1280",
            "out": {
                "基础型号": "WK1280",
                "基础.砼量(m³)": 10.5,
                "基础钢筋量（kg）.HRB400": 600.0,
                "基础钢筋量（kg）.HPB300": 50.0,
            },
            "prov": {},
        }])
        recalc_foundation_links(store)
        row_manual = store.get_sheet("基础明细表")["rows"][0]
        self.assertEqual(row_manual["out"]["基础总砼量(参考m³)"], 42.0)
        self.assertEqual(row_manual["out"]["基础总钢筋(参考kg)"], 2600.0)
        self.assertEqual(row_manual["prov"]["基础总砼量(参考m³)"]["status"], "confirmed")
        self.assertEqual(row_manual["prov"]["基础总钢筋(参考kg)"]["status"], "confirmed")

    @unittest.skipUnless(_STRUCT_PDF.is_file() and _NOTES_PDF.is_file(), "测试工程PDF不存在")
    def test_real_pdf_grid_remarks_walls_acoustic_and_merged_legs(self):
        # 1) 编制说明 P6 声波透射条款 + P11-P15 178 基护壁清洗
        ac = parse_acoustic_test_rules(str(_NOTES_PDF))
        self.assertTrue(ac["steel_pole_acoustic"])
        self.assertEqual(ac["page"], 6)

        walls = parse_retaining_wall_pdf(str(_NOTES_PDF))
        self.assertEqual(len(walls), 178)
        for tid, w in walls.items():
            for v in (*w["wall_h"], *w["wall_conc"], *w["wall_rebar"]):
                if v is not None:
                    self.assertGreater(v, 0.0, f"{tid} should not have <=0 wall value")

        # 2) 用 GridCellExtractor 直提全线 214 基检验零截断多行备注、合并单腿、8 处小平台、11 基声波透射
        import pymupdf
        with pymupdf.open(str(_STRUCT_PDF)) as doc:
            n_pages = len(doc)
        t_rows = []
        for pno in range(n_pages):
            g = GridCellExtractor.extract_page(str(_STRUCT_PDF), pno)
            for r in g["rows"]:
                if r.get("kind") != "row":
                    continue
                txts = r.get("texts") or []
                if not txts:
                    continue
                tid = txts[0].strip().upper()
                if not tid.startswith("N") or tid.startswith("AN"):
                    continue
                ttype = txts[1].strip()
                t_rows.append({
                    "project_id": f"P_{tid[1]}",
                    "page": pno + 1,
                    "bbox": r.get("bbox"),
                    "cells": {},
                    "out": {
                        "单项工程名称": f"工程{tid[1]}",
                        "线路段名称": f"{tid[1]}回",
                        "杆塔号": tid,
                        "杆塔型号": ttype,
                        "杆塔类型": detect_tower_kind(ttype),
                        "基数": 1,
                    },
                    "prov": {},
                })

        fres = build_foundation_sheets(
            tower_v2_rows=t_rows,
            layout={"columns": []},
            struct_rel=os.path.basename(str(_STRUCT_PDF)),
            struct_pdf_path=str(_STRUCT_PDF),
            notes_pdf_path=str(_NOTES_PDF),
        )
        self.assertEqual(len(fres["detail_rows"]), 214)
        self.assertEqual(fres["lib_rows"], [])
        self.assertEqual(fres["meta"]["retaining_wall_towers"], 178)
        self.assertEqual(fres["meta"]["small_platform_towers"], 8)
        self.assertEqual(fres["meta"]["acoustic_test_towers"], 11)

        by_tid = {r["out"]["杆塔号"]: r for r in fres["detail_rows"]}
        # NA3 / NA32 / NA36 / NA53 / NA99 / NA124 零截断与求和
        self.assertEqual(by_tid["NA3"]["out"]["挡土墙.规格说明"], 20.0)
        self.assertEqual(by_tid["NA3"]["out"]["尖峰及施工基面.挖土方量(m³)"], 5)
        self.assertEqual(by_tid["NA32"]["out"]["挡土墙.规格说明"], 18.0)
        self.assertEqual(by_tid["NA32"]["out"]["尖峰及施工基面.挖土方量(m³)"], 10)
        self.assertEqual(by_tid["NA36"]["out"]["挡土墙.规格说明"], 12.0)
        self.assertEqual(by_tid["NA53"]["out"]["挡土墙.规格说明"], 6.0)
        self.assertEqual(by_tid["NA99"]["out"]["挡土墙.规格说明"], 8.0)
        self.assertEqual(by_tid["NA99"]["out"]["排水沟.长度（m）"], 30.0)
        self.assertEqual(by_tid["NA124"]["out"]["挡土墙.规格说明"], 7.5)
        # NA106~NA112 (7 LH) 合并归位 A 腿且 0.5m 露头高
        for i in range(106, 113):
            row_lh = by_tid[f"NA{i}"]
            self.assertTrue(str(row_lh["out"]["基础型号.A腿"]).startswith("LH"))
            self.assertIsNone(row_lh["out"]["基础型号.C腿"])
            self.assertEqual(row_lh["out"]["露头高度.A腿"], 0.5)
            self.assertEqual(row_lh["prov"]["露头高度.A腿"]["status"], "confirmed")
            self.assertEqual(row_lh["out"]["基础垫层.A腿垫层.类型"], "素混凝土")
        # NA113~NA123 (11 钢管杆独桩) 归位 A 腿且 CL=是、无保护帽
        for i in range(113, 124):
            row_sp = by_tid[f"NA{i}"]
            self.assertTrue(str(row_sp["out"]["基础型号.A腿"]).startswith("GZZ"))
            self.assertIsNone(row_sp["out"]["基础型号.C腿"])
            self.assertEqual(row_sp["out"]["桩基检测.A腿是否声波透射"], "是")
            self.assertIsNone(row_sp["out"]["保护帽.用量（m³/腿）"])


if __name__ == "__main__":
    unittest.main()
