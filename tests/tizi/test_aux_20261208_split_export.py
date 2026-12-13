# -*- coding: utf-8 -*-
"""20261208 管线、仓储、校验矩阵（CHK-05/06/08/10/13~17）、分卷导出引擎与 3 个新接口综合单元测试。"""
from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import openpyxl

from tizi.api.routes import dispatch_harness_post
from tizi.job import TiziJob
from tizi.provenance import make_prov
from tizi.store import _MAT_UNIT_OPTIONS, SHEET_SCHEMAS, ProjectTiziStore
from tizi.template_writer import (
    DEFAULT_TEMPLATE_PATH,
    FORBIDDEN_PROTO_DEFAULT_COLS,
    compute_unassigned_struct_suggestions,
    export_workbook_pair,
    split_store_by_project,
)


def _build_full_multi_project_store() -> ProjectTiziStore:
    """构造 220kV + 110kV 双单项工程完整 9 表快照（覆盖全部 6 张剩余表新契约）。"""
    store = ProjectTiziStore()
    store.set_sheet("基本信息", [
        {
            "row_id": "B1",
            "project_id": "proj_1",
            "sub_project_idx": 1,
            "out": {
                "单项工程名称": "220kV甲乙主干线",
                "电压等级": "220kV",
                "设计阶段": "施工图预算",
                "线路段名称": "220kV主干段",
                "回路类型": "单回路",
                "线路亘长（km）": 10.0,
                "导线型号": "JL/G1A-400/35",
                "导线分裂数": "双分裂",
                "地线1型号": "OPGW-24B1-100",
                "地线2型号": "JLB20A-100",
            },
            "prov": {},
        },
        {
            "row_id": "B2",
            "project_id": "proj_2",
            "sub_project_idx": 2,
            "out": {
                "单项工程名称": "110kV丙丁π接线",
                "电压等级": "110kV",
                "设计阶段": "施工图预算",
                "线路段名称": "110kVπ接段",
                "回路类型": "双回路",
                "线路亘长（km）": 2.0,
                "导线型号": "JL/G1A-240/30",
                "导线分裂数": "单分裂",
                "地线1型号": "OPGW-24B1-80",
            },
            "prov": {},
        },
    ])

    store.set_sheet("杆塔明细表", [
        {
            "row_id": "T1",
            "out": {
                "线路段名称": "220kV主干段",
                "杆塔号": "N1",
                "杆塔型号": "2E1-Z1",
                "基数": 1,
                "杆塔类型": "角钢塔",
                "杆塔.全重(t)": 20.0,
                "基础正面根开（m）": 6.0,
                "地脚螺栓（kg）": 300.0,
                "接地装置.常规接地镀锌接地材料重量（t）": 0.45,
            },
            "prov": {"杆塔号": make_prov("extract", status="confirmed", machine_value="N1")},
        },
        {
            "row_id": "T2",
            "out": {
                "线路段名称": "220kV主干段",
                "杆塔号": "N2",
                "杆塔型号": "2E1-J1",
                "基数": 1,
                "杆塔类型": "角钢塔",
                "杆塔.全重(t)": 30.0,
                "基础正面根开（m）": 7.0,
                "地脚螺栓（kg）": 400.0,
                "接地装置.常规接地镀锌接地材料重量（t）": 0.55,
            },
            "prov": {"杆塔号": make_prov("extract", status="confirmed", machine_value="N2")},
        },
        {
            "row_id": "T3",
            "out": {
                "线路段名称": "110kVπ接段",
                "杆塔号": "E1",
                "杆塔型号": "1B2-Z1",
                "基数": 1,
                "杆塔类型": "角钢塔",
                "杆塔.全重(t)": 25.0,
                "基础正面根开（m）": 5.0,
                "地脚螺栓（kg）": 300.0,
                "接地装置.常规接地镀锌接地材料重量（t）": 0.50,
            },
            "prov": {"杆塔号": make_prov("extract", status="confirmed", machine_value="E1")},
        },
    ])

    store.set_sheet("基础明细表", [
        {
            "row_id": "F1",
            "out": {
                "线路段名称": "220kV主干段",
                "杆塔号": "N1",
                "基数": 1,
                "基础型号.A腿": "WK1490(8.5)",
                "基础型号.B腿": "WK1490(8.5)",
                "基础型号.C腿": "WK1490(8.5)",
                "基础型号.D腿": "WK1490(8.5)",
                "本体附加砼.A腿": 0.5,
                "本体附加砼.B腿": 0.5,
                "本体附加砼.C腿": 0.5,
                "本体附加砼.D腿": 0.5,
            },
            "prov": {},
        },
        {
            "row_id": "F2",
            "out": {
                "线路段名称": "220kV主干段",
                "杆塔号": "N2",
                "基数": 1,
                "基础型号.A腿": "TW1000(4.0)",
                "基础型号.B腿": "TW1000(4.0)",
                "基础型号.C腿": "TW1000(4.0)",
                "基础型号.D腿": "TW1000(4.0)",
            },
            "prov": {},
        },
        {
            "row_id": "F3",
            "out": {
                "线路段名称": "110kVπ接段",
                "杆塔号": "E1",
                "基数": 1,
                "基础型号.A腿": "WK1490(6.5)",
                "基础型号.B腿": "WK1490(6.5)",
                "基础型号.C腿": "WK1490(6.5)",
                "基础型号.D腿": "WK1490(6.5)",
            },
            "prov": {},
        },
    ])

    store.set_sheet("基础库", [
        {
            "row_id": "WK1490(8.5)",
            "base_model": "WK1490",
            "out": {
                "基础型号": "WK1490(8.5)",
                "基础类型": "挖孔桩基础",
                "基础.砼量(m³)": 10.0,
                "基础钢筋量（kg）.HRB400": 800.0,
                "基础钢筋量（kg）.HPB300": 200.0,
                "灌注桩.桩直径(m)": 1.2,
                "灌注桩.桩长(m)": 8.5,
                "灌注桩.挤扩支盘桩": "否",
                "混凝土标号": "C30",
                "灌注桩基础.凿桩头总量(个)": 0,
            },
            "prov": {},
        },
        {
            "row_id": "WK1490(6.5)",
            "base_model": "WK1490",
            "out": {
                "基础型号": "WK1490(6.5)",
                "基础类型": "挖孔桩基础",
                "基础.砼量(m³)": 8.0,
                "基础钢筋量（kg）.HRB400": 600.0,
                "基础钢筋量（kg）.HPB300": 150.0,
                "灌注桩.桩直径(m)": 1.2,
                "灌注桩.桩长(m)": 6.5,
                "灌注桩.挤扩支盘桩": "否",
                "混凝土标号": "C25",
                "灌注桩基础.凿桩头总量(个)": 0,
            },
            "prov": {},
        },
        {
            "row_id": "TW1000",
            "base_model": "TW1000",
            "grade_by_project": {"proj_1": "C30", "proj_2": "C25"},
            "out": {
                "基础型号": "TW1000",
                "基础类型": "掏挖基础",
                "基础.砼量(m³)": 7.0,
                "基础钢筋量（kg）.HRB400": 500.0,
                "基础钢筋量（kg）.HPB300": 100.0,
                "原状土.基础全高(m)": 4.0,
                "原状土.基础直径(m)": 1.0,
                "原状土.扩大头高度(m)": 1.2,
                "混凝土标号": "C30",
            },
            "prov": {},
        },
    ], meta={"mode": "auto_extracted", "manual_template_only": False})

    store.set_sheet("串型汇总表", [
        {
            "row_id": "S1",
            "out": {
                "线路段名称": "220kV主干段",
                "导线悬垂串.型号": "2X-1U2",
                "导线悬垂串.类型": "I型双联串",
                "导线悬垂串.串数": 3,
                "悬垂线夹类型": "非预绞丝线夹",
                "悬垂安装方式": "预绞丝",
            },
            "prov": {
                "导线悬垂串.串数": {
                    **make_prov("extract", status="confirmed", machine_value=3),
                    "dual_source": {"elec_tower": 3, "materials": 3, "diff": 0},
                },
            },
        },
        {
            "row_id": "S2",
            "out": {
                "线路段名称": "220kV主干段",
                "导线耐张串.型号": "2N-1U2",
                "导线耐张串.数量(组)": 6,
                "防振锤.型号": "FRY-4/6",
                "防振锤.类型": "导线",
                "防振锤.数量（个）": 24,
                "防振锤.安装方式": "预绞丝",
            },
            "prov": {},
        },
        {
            "row_id": "S3",
            "out": {
                "线路段名称": "110kVπ接段",
                "导线悬垂串.型号": "1X-1U1",
                "导线悬垂串.类型": "I型单联串",
                "导线悬垂串.串数": 6,
                "防振锤.型号": "FRY-2",
                "防振锤.类型": "光缆",
                "防振锤.数量（个）": 12,
                "防振锤.安装方式": "预绞丝",
            },
            "prov": {},
        },
    ])

    store.set_sheet("勘测信息一览表", [
        {
            "row_id": "N1#1",
            "tower_id": "N1",
            "layer_idx": 1,
            "out": {
                "杆塔号": "N1",
                "基础土质.土质类型": "普通土",
                "基础土质.分层深(m)": 0.5,
                "非挂果类林木.种类": "云南松",
                "非挂果类林木.类型": "中胸径",
                "非挂果类林木.占地面积（亩）": 1.2,
                "非挂果类林木.占地类型": "临时",
                "塔基位土地性质": "林地",
                "林地类型": "乔木林地",
                "地点.州（市）": "昆明市",
                "地点.县（市、区）": "晋宁区",
            },
            "prov": {},
        },
        {
            "row_id": "N1#2",
            "tower_id": "N1",
            "layer_idx": 2,
            "out": {
                "杆塔号": "N1",
                "基础土质.土质类型": "松砂石",
                "基础土质.分层深(m)": 2.0,
                "非挂果类林木.种类": "云南松",
                "非挂果类林木.类型": "中胸径",
                "非挂果类林木.占地面积（亩）": 0.12,
                "非挂果类林木.占地类型": "永久",
            },
            "prov": {},
        },
        {
            "row_id": "N2#1",
            "tower_id": "N2",
            "layer_idx": 1,
            "out": {
                "杆塔号": "N2",
                "基础土质.土质类型": "坚土",
                "基础土质.分层深(m)": 3.0,
                "青苗.种类": "玉米",
                "青苗.占地面积（亩）": 1.0,
                "青苗.占地类型": "临时",
                "塔基位土地性质": "耕地-水浇地",
            },
            "prov": {},
        },
        {
            "row_id": "E1#1",
            "tower_id": "E1",
            "layer_idx": 1,
            "out": {
                "杆塔号": "E1",
                "基础土质.土质类型": "普通土",
                "基础土质.分层深(m)": 2.5,
                "挂果类林木.种类": "核桃",
                "挂果类林木.类型": "盛挂果",
                "挂果类林木.占地面积（亩）": 0.8,
                "挂果类林木.占地类型": "临时",
                "塔基位土地性质": "园地",
            },
            "prov": {},
        },
    ])

    # 结构设备材料表：R03/R08/R11 有精确 by_project（unassigned_qty=0），R10 为混编未拆分项（unassigned_qty=1.0）
    store.set_sheet("结构设备材料表", [
        {
            "row_id": "R03",
            "template_row": 3,
            "by_project": {
                "proj_1": {"qty": 50.0, "supplier": "甲供", "trace": "220kV主干角钢塔 50.0 t"},
                "proj_2": {"qty": 25.0, "supplier": "甲供", "trace": "110kVπ接角钢塔 25.0 t"},
            },
            "unassigned_qty": 0.0,
            "out": {"材料名称": "杆塔", "规格": "角钢（含高强钢）", "单位": "t", "数量（不含损耗）": 75.0, "供货方": "甲供"},
            "prov": {"数量（不含损耗）": make_prov("extract", status="confirmed", machine_value=75.0)},
        },
        {
            "row_id": "R07",
            "template_row": 7,
            "by_project": {
                "proj_1": {"qty": 0.4, "supplier": "乙供", "trace": "400kg÷1000=0.4t"},
                "proj_2": {"qty": 0.2, "supplier": "乙供", "trace": "200kg÷1000=0.2t"},
            },
            "unassigned_qty": 0.0,
            "out": {"材料名称": "钢筋", "规格": "基础护板", "单位": "t", "数量（不含损耗）": 0.6, "供货方": "乙供"},
            "prov": {"数量（不含损耗）": make_prov("extract", status="confirmed", machine_value=0.6)},
        },
        {
            "row_id": "R08",
            "template_row": 8,
            "by_project": {
                "proj_1": {"qty": 6.0, "supplier": "甲供", "trace": "6000kg÷1000=6.0t"},
                "proj_2": {"qty": 2.8, "supplier": "甲供", "trace": "2800kg÷1000=2.8t"},
            },
            "unassigned_qty": 0.0,
            "out": {"材料名称": "钢筋", "规格": "基础钢筋", "单位": "t", "数量（不含损耗）": 8.8, "供货方": "甲供"},
            "prov": {"数量（不含损耗）": make_prov("extract", status="confirmed", machine_value=8.8)},
        },
        {
            "row_id": "R10",
            "template_row": 10,
            "by_project": {},
            "unassigned_qty": 1.0,
            "out": {"材料名称": "地脚螺栓", "规格": "综合", "单位": "t", "数量（不含损耗）": 1.0, "供货方": "甲供"},
            "prov": {"数量（不含损耗）": make_prov("extract", status="confirmed", machine_value=1.0)},
        },
        {
            "row_id": "R11",
            "template_row": 11,
            "by_project": {
                "proj_1": {"qty": 70.0, "supplier": "乙供", "trace": "N1(42m³)+N2(28m³)=70m³"},
                "proj_2": {"qty": 32.0, "supplier": "乙供", "trace": "E1(32m³)"},
            },
            "unassigned_qty": 0.0,
            "out": {"材料名称": "混凝土", "规格": "基础本体（含附加）", "单位": "m³", "数量（不含损耗）": 102.0, "供货方": "乙供"},
            "prov": {"数量（不含损耗）": make_prov("extract", status="confirmed", machine_value=102.0)},
        },
    ], meta={
        "angle_tower_t": 75.0,
        "guard_plate_t": 0.6,
        "rebar_body_t": 8.8,
        "anchor_bolt_t": 1.0,
        "concrete_body_m3": 102.0,
    })

    store.set_sheet("电气设备材料表", [
        {
            "row_id": "E1",
            "item_category": "wire",
            "out": {
                "线路段名称": "220kV主干段",
                "材料名称": "钢芯铝绞线",
                "规格型号": "JL/G1A-400/35",
                "单位": "千米",
                "设计用量（不含损耗）": 63.0,
                "供货方": "甲供",
            },
            "prov": {},
        },
        {
            "row_id": "E2",
            "item_category": "damper",
            "out": {
                "线路段名称": "220kV主干段",
                "材料名称": "导线防振锤",
                "规格型号": "FRY-4/6",
                "单位": "付",
                "设计用量（不含损耗）": 24,
                "供货方": "甲供",
            },
            "prov": {},
        },
        {
            "row_id": "E3",
            "item_category": "grounding",
            "out": {
                "线路段名称": "220kV主干段",
                "材料名称": "镀锌圆钢接地体",
                "规格型号": "Φ12",
                "单位": "kg",
                "设计用量（不含损耗）": 1000.0,
                "供货方": "乙供",
            },
            "prov": {},
        },
        {
            "row_id": "E4",
            "item_category": "wire",
            "out": {
                "线路段名称": "110kVπ接段",
                "材料名称": "钢芯铝绞线",
                "规格型号": "JL/G1A-240/30",
                "单位": "千米",
                "设计用量（不含损耗）": 12.5,
                "供货方": "甲供",
            },
            "prov": {},
        },
        {
            "row_id": "E5",
            "item_category": "grounding",
            "out": {
                "线路段名称": "110kVπ接段",
                "材料名称": "镀锌圆钢接地体",
                "规格型号": "Φ12",
                "单位": "吨",
                "设计用量（不含损耗）": 0.50,
                "供货方": "乙供",
            },
            "prov": {},
        },
    ])

    store.set_sheet("光缆设备材料表", [
        {
            "row_id": "O1",
            "item_category": "opgw",
            "out": {
                "线路段名称": "220kV主干段",
                "材料名称": "OPGW光缆",
                "规格型号": "OPGW-24B1-100",
                "单位": "千米",
                "设计用量（不含损耗）": 10.8,
                "供货方": "甲供",
            },
            "prov": {},
        },
        {
            "row_id": "O2",
            "item_category": "lead_in",
            "out": {
                "线路段名称": "220kV主干段",
                "材料名称": "导引光缆",
                "规格型号": "GYTA53-24B1",
                "单位": "千米",
                "设计用量（不含损耗）": 5.0,
                "供货方": "甲供",
            },
            "prov": {},
        },
        {
            "row_id": "O3",
            "item_category": "opgw",
            "out": {
                "线路段名称": "110kVπ接段",
                "材料名称": "OPGW光缆",
                "规格型号": "OPGW-24B1-80",
                "单位": "千米",
                "设计用量（不含损耗）": 2.55,  # 短线路 <3km: 2.55/2.0 = 1.275 <= 1.45 且 +0.55 <= +0.6km
                "供货方": "甲供",
            },
            "prov": {},
        },
        {
            "row_id": "O4",
            "item_category": "damper",
            "out": {
                "线路段名称": "110kVπ接段",
                "材料名称": "光缆防振锤",
                "规格型号": "FRY-2",
                "单位": "套",
                "设计用量（不含损耗）": 12,
                "供货方": "甲供",
            },
            "prov": {},
        },
    ])

    store.sync_project_metadata_and_links()
    from tizi.extractors import foundation as foundation_ext
    foundation_ext.recalc_foundation_links(store)
    return store


def _make_job_with_store(tmp_dir: str, store: ProjectTiziStore) -> TiziJob:
    job = TiziJob(Path(tmp_dir) / "job")
    job._ensure_defaults()
    job.pipe = job._new_pipeline()
    job.pipe.store = store
    job.pipe.workbook_checks = job.pipe.recompute_workbook_checks()
    job.pipe._validated = True
    return job


class TestAux20261208SplitExportAndChecks(unittest.TestCase):
    def test_split_export_9_sheets_by_project_suggestions_dv_and_merges(self):
        """覆盖 5.4(2)#5：220kV+110kV 双工程分卷导出、结构精确拆分量+混编建议、基础库变体优先+回退、4行勘测合并、0 #REF!、单位DV闭合。"""
        store = _build_full_multi_project_store()
        with tempfile.TemporaryDirectory() as td:
            job = _make_job_with_store(td, store)
            out_dir = Path(td) / "exports"
            res = export_workbook_pair(
                store,
                job.pipe.workbook_checks,
                out_dir,
                template_path=DEFAULT_TEMPLATE_PATH,
                split_by_project=True,
                include_aux_sheets=True,
            )

            self.assertEqual(len(res["splits"]), 2)
            sugs = res.get("unassigned_struct_suggestions") or []
            self.assertEqual(len(sugs), 1)
            self.assertEqual(sugs[0]["template_row"], 10)
            self.assertEqual(sugs[0]["unassigned_qty"], 1.0)
            self.assertEqual(sugs[0]["basis"], "tower_weight")
            # proj_1 杆塔重 50t (66.67%) vs proj_2 杆塔重 25t (33.33%)
            by_pid_sug = {x["project_id"]: x for x in sugs[0]["suggestions"]}
            self.assertAlmostEqual(by_pid_sug["proj_1"]["weight_ratio"], 2.0 / 3.0, places=3)
            self.assertAlmostEqual(by_pid_sug["proj_2"]["weight_ratio"], 1.0 / 3.0, places=3)

            # 检查 split_store_by_project 子卷结构与基础库过滤
            splits = split_store_by_project(store)
            self.assertEqual(len(splits), 2)
            p1_key = next(k for k in splits if "220kV" in k)
            p2_key = next(k for k in splits if "110kV" in k)
            sub1, sub2 = splits[p1_key], splits[p2_key]

            # 1) 结构表：R03/R08/R11 精确落位，R10 混编置 None + pending 且含权重建议说明
            s1_by_tr = {r["template_row"]: r for r in sub1.get_sheet("结构设备材料表")["rows"]}
            s2_by_tr = {r["template_row"]: r for r in sub2.get_sheet("结构设备材料表")["rows"]}
            self.assertEqual(s1_by_tr[3]["out"]["数量（不含损耗）"], 50.0)
            self.assertEqual(s2_by_tr[3]["out"]["数量（不含损耗）"], 25.0)
            self.assertEqual(s1_by_tr[11]["out"]["数量（不含损耗）"], 70.0)
            self.assertEqual(s2_by_tr[11]["out"]["数量（不含损耗）"], 32.0)
            self.assertIsNone(s1_by_tr[10]["out"]["数量（不含损耗）"])
            self.assertEqual(s1_by_tr[10]["prov"]["数量（不含损耗）"]["status"], "pending")
            self.assertIn("建议分摊参考", s1_by_tr[10]["prov"]["数量（不含损耗）"]["note"])

            # 2) 基础库：精确括号变体优先 + base_model 回退（P1 有 WK1490(8.5)+TW1000，无 WK1490(6.5)；P2 仅有 WK1490(6.5)）
            lib1_models = {r["out"]["基础型号"] for r in sub1.get_sheet("基础库")["rows"]}
            lib2_models = {r["out"]["基础型号"] for r in sub2.get_sheet("基础库")["rows"]}
            self.assertEqual(lib1_models, {"WK1490(8.5)", "TW1000"})
            self.assertEqual(lib2_models, {"WK1490(6.5)"})

            # 3) 重读导出的所有工作簿：0 #REF!、单位 DV 闭合（含 千米/吨/串/付/套/个/片/块）、勘测表 4 行纵向合并完整
            bad_rx = re.compile(r"(\[\d+\]|#REF!)")
            for p_str in [res["standard"], res["audit"], *res["splits"]]:
                wb = openpyxl.load_workbook(p_str, data_only=False)
                try:
                    for sname in ("串型汇总表", "基础库", "勘测信息一览表", "结构设备材料表", "电气设备材料表", "光缆设备材料表"):
                        ws = wb[sname]
                        for dv in ws.data_validations.dataValidation:
                            self.assertIsNone(bad_rx.search(str(dv.formula1 or "")), f"{p_str} {sname} bad DV")
                            self.assertIsNone(bad_rx.search(str(dv.formula2 or "")), f"{p_str} {sname} bad DV2")
                    # 电气/光缆单位验证区指向 Sheet1!$L$2:$L$... 且包含造价软件认可单位
                    ws_s1 = wb["Sheet1"]
                    s1_units = {str(ws_s1.cell(r, 12).value).strip() for r in range(2, 40) if ws_s1.cell(r, 12).value}
                    for req_u in ("千米", "吨", "串", "付", "套", "个", "片", "块", "km", "kg", "t", "m"):
                        self.assertIn(req_u, s1_units)
                    for m_sheet in ("电气设备材料表", "光缆设备材料表"):
                        ws_m = wb[m_sheet]
                        d_dvs = [str(dv.formula1 or "") for dv in ws_m.data_validations.dataValidation if str(dv.sqref or "") == "D3:D1048576"]
                        self.assertEqual(len(d_dvs), 1)
                        self.assertTrue(d_dvs[0].startswith("Sheet1!$L$2:$L$"))
                    # 勘测信息一览表每基严格保持 4 行纵向合并（A4:A7, P4:P7..AG4:AG7）
                    ws_sv = wb["勘测信息一览表"]
                    merged_strs = {str(rng) for rng in ws_sv.merged_cells.ranges}
                    self.assertIn("A4:A7", merged_strs)
                    self.assertIn("P4:P7", merged_strs)
                    self.assertIn("AG4:AG7", merged_strs)
                    # FORBIDDEN_PROTO_DEFAULT_COLS 护栏：V..AG 未填列绝不盲克隆母版 R4 脏样例
                    for c_idx in range(22, 34):
                        self.assertIsNone(ws_sv.cell(4, c_idx).value)
                finally:
                    wb.close()

            # 4) 复核版《双源校验报告》含未拆分结构材料参考分摊建议行
            wb_a = openpyxl.load_workbook(res["audit"], data_only=True)
            try:
                ws_chk = wb_a["双源校验报告"]
                codes = [ws_chk.cell(r, 1).value for r in range(2, ws_chk.max_row + 1)]
                self.assertIn("SPLIT-S01", codes)
            finally:
                wb_a.close()

    def test_gap_mat_s02_struct_edit_syncs_meta_and_checks(self):
        """回归 GAP-MAT-S02：编辑结构材料表 R03/R08/R11 数量后，meta 基准与 CHK-03/08/10 实时刷新。"""
        store = _build_full_multi_project_store()
        with tempfile.TemporaryDirectory() as td:
            job = _make_job_with_store(td, store)
            # 初始 CHK-03 闭合 (75.0 == 75.0)
            c3_before = next(c for c in job.pipe.workbook_checks if c["code"] == "CHK-03")
            self.assertTrue(c3_before["ok"])
            # 手工将 R03 改为 90.0t -> struct_meta['angle_tower_t'] 应更新为 90.0 且 CHK-03 立即报超差
            job.edit_cell(0, "数量（不含损耗）", 90.0, sheet="结构设备材料表")
            s_meta = job.pipe.store.get_sheet("结构设备材料表")["meta"]
            self.assertEqual(s_meta["angle_tower_t"], 90.0)
            c3_after = next(c for c in job.pipe.workbook_checks if c["code"] == "CHK-03")
            self.assertEqual(c3_after["expect"], 90.0)
            self.assertFalse(c3_after["ok"])

    def test_upgraded_checks_05_06_08_10_and_new_13_to_17(self):
        """验证升级后的 CHK-05/06/08/10 与新增 CHK-13~17 正常闭合及异常拦截逻辑。"""
        store = _build_full_multi_project_store()
        with tempfile.TemporaryDirectory() as td:
            job = _make_job_with_store(td, store)
            by_code = {c["code"]: c for c in job.pipe.workbook_checks}
            for code in ("CHK-05", "CHK-06", "CHK-08", "CHK-10", "CHK-13", "CHK-14", "CHK-15", "CHK-16", "CHK-17"):
                self.assertIn(code, by_code, f"Missing {code}")

            # CHK-05：自动从电气材料表提取接地基准（1000kg + 0.5t = 1.5t），与杆塔明细 0.45+0.55+0.50 = 1.50t 闭合
            self.assertTrue(by_code["CHK-05"]["ok"])
            self.assertEqual(by_code["CHK-05"]["expect"], 1.5)
            self.assertEqual(len(by_code["CHK-05"]["per_project"]), 2)

            # CHK-08：基础库 + 基础明细 L..O 本体附加砼（40+2 + 28 + 32 = 102m³）vs R11(102m³) 100% 闭合
            self.assertTrue(by_code["CHK-08"]["ok"])
            self.assertAlmostEqual(by_code["CHK-08"]["actual"], 102.0, places=2)

            # CHK-10：基础库四腿钢筋合计（4000+2400+3000 = 9400kg = 9.4t）vs R08(8.8t) & R07+R08(9.4t) 双基准精确匹配 R07+R08！
            self.assertTrue(by_code["CHK-10"]["ok"])
            self.assertEqual(by_code["CHK-10"]["dual_benchmark"]["matched_basis"], "R07+R08")
            self.assertIn("护板", by_code["CHK-10"]["note"])

            # CHK-13 / CHK-14 / CHK-15 / CHK-16 / CHK-17 全部闭合
            self.assertTrue(by_code["CHK-13"]["ok"])
            self.assertTrue(by_code["CHK-14"]["ok"])
            self.assertTrue(by_code["CHK-15"]["ok"])  # 含导引光缆被剔除 + 110kV短线<3km容差放宽
            self.assertTrue(by_code["CHK-16"]["ok"])
            self.assertTrue(by_code["CHK-17"]["ok"])

            # --- 注入异常触发边界拦截 ---
            # 1) CHK-13：防振锤 2 倍差告警 + 双联耐张 2 倍差告警
            store.get_sheet("串型汇总表")["rows"][1]["out"]["防振锤.数量（个）"] = 60  # (60+12)/(24+12)=2.0x
            store.get_sheet("串型汇总表")["rows"][1]["out"]["导线耐张串.数量(组)"] = 12  # 2x 理论6组
            # 2) CHK-14：导线漏转 m→km 导致 >1.35 阻断
            store.get_sheet("电气设备材料表")["rows"][0]["out"]["设计用量（不含损耗）"] = 600.0
            # 3) CHK-15：清零 OPGW 阻断导出
            store.get_sheet("光缆设备材料表")["rows"][0]["out"]["设计用量（不含损耗）"] = 0.0
            store.get_sheet("光缆设备材料表")["rows"][2]["out"]["设计用量（不含损耗）"] = 0.0
            # 4) CHK-16：单基占地 80 亩（漏除 666.67）阻断导出 + C/D 同时非空
            store.get_sheet("勘测信息一览表")["rows"][0]["out"]["非挂果类林木.占地面积（亩）"] = 80.0
            store.get_sheet("勘测信息一览表")["rows"][0]["out"]["基础土质.比例（%）"] = 50.0
            # 5) CHK-17：非法供货方 + 基础库三选一尺寸组冲突
            store.get_sheet("结构设备材料表")["rows"][0]["out"]["供货方"] = "甲供/乙供"
            store.get_sheet("基础库")["rows"][0]["out"]["重力式.立柱宽(m)"] = 0.8

            bad_by_code = {c["code"]: c for c in job.pipe.recompute_workbook_checks()}
            self.assertFalse(bad_by_code["CHK-13"]["ok"])
            self.assertTrue(bad_by_code["CHK-13"]["doubling_alert"])
            self.assertFalse(bad_by_code["CHK-14"]["ok"])
            self.assertTrue(bad_by_code["CHK-14"]["required_for_export"])
            self.assertFalse(bad_by_code["CHK-15"]["ok"])
            self.assertTrue(bad_by_code["CHK-15"]["required_for_export"])
            self.assertFalse(bad_by_code["CHK-16"]["ok"])
            self.assertTrue(bad_by_code["CHK-16"]["required_for_export"])
            self.assertFalse(bad_by_code["CHK-17"]["ok"])
            self.assertTrue(bad_by_code["CHK-17"]["required_for_export"])
            self.assertTrue(len(bad_by_code["CHK-17"]["invalid_enums"]) >= 1)
            self.assertTrue(len(bad_by_code["CHK-17"]["dim_mutex_violations"]) >= 1)

    def test_three_new_routes_and_frontend_serialization(self):
        """验证 3 个新增 POST 路由及前端所需序列化字段（dual_source / by_project / unassigned_struct_suggestions）。"""
        store = _build_full_multi_project_store()
        with tempfile.TemporaryDirectory() as td:
            job = _make_job_with_store(td, store)

            # 1) POST /api/tizi/survey/recalc-land（执行真实云南 2021 表2.1/表7.1 重算：220kV 临时=2.56亩，110kV 临时=1.40亩）
            handled, res_recalc = dispatch_harness_post(job, "/api/tizi/survey/recalc-land", {})
            self.assertTrue(handled)
            self.assertTrue(res_recalc["ok"])
            self.assertIn("updated_rows", res_recalc)
            self.assertIn("elapsed_ms", res_recalc)
            self.assertIn("checks", res_recalc)

            # 2) POST /api/tizi/survey/sync-forest-v：将 N1(2.56亩) 与 E1(1.40亩) 临时林木面积同步至 V 列
            handled, res_sync = dispatch_harness_post(job, "/api/tizi/survey/sync-forest-v", {})
            self.assertTrue(handled)
            self.assertTrue(res_sync["ok"])
            self.assertEqual(res_sync["updated_rows"], 2)
            sv_rows = job.pipe.store.get_sheet("勘测信息一览表")["rows"]
            v_by_tid = {r["out"]["杆塔号"]: r["out"].get("临时占地林地面积") for r in sv_rows if r["out"].get("临时占地林地面积") is not None}
            self.assertAlmostEqual(v_by_tid["N1"], 2.56, places=3)
            self.assertAlmostEqual(v_by_tid["E1"], 1.40, places=3)

            # 3) POST /api/tizi/foundation-lib/parse-details（无施工图目录时优雅提示；有施工图时切入 auto_extracted 且保护人工格）
            handled, res_empty = dispatch_harness_post(job, "/api/tizi/foundation-lib/parse-details", {})
            self.assertTrue(handled)
            self.assertTrue(res_empty["ok"])
            self.assertEqual(res_empty["added_rows"], 0)
            self.assertIn("未检出", res_empty["message"])

            fake_pdf = Path(td) / "WK1490.pdf"
            fake_pdf.write_bytes(b"%PDF-1.4\n")
            job.pipe.aux_sources = {"fdn_details": [{"name": "WK1490.pdf", "rel": "fdn/WK1490.pdf", "path": str(fake_pdf)}]}
            # 清空基础库测试按需触发填充
            job.pipe.store.set_sheet("基础库", [], meta={"mode": "manual_template_only", "manual_template_only": True})
            mock_specs = {
                "WK1490(8.5)": {
                    "fdn_type": "挖孔桩基础",
                    "concrete_m3": 10.5,
                    "hrb400_kg": 820.0,
                    "hpb300_kg": 210.0,
                    "concrete_grade": "C30",
                }
            }
            with mock.patch("tizi.extractors.foundation_detail.parse_foundation_detail_pdfs", return_value=mock_specs, create=True):
                handled, res_parsed = dispatch_harness_post(job, "/api/tizi/foundation-lib/parse-details", {})
            self.assertTrue(handled)
            self.assertTrue(res_parsed["ok"])
            self.assertGreaterEqual(res_parsed["added_rows"], 1)
            self.assertEqual(job.pipe.store.get_sheet("基础库")["meta"].get("mode"), "auto_extracted")

            # 4) 前端序列化字段验证
            status = job.status_payload()
            self.assertTrue(len(status["unassigned_struct_suggestions"]) >= 1)
            self.assertIn("unassigned_struct_suggestions", status["sheet_meta"]["结构设备材料表"])
            str_page = job.table_page(sheet="串型汇总表")
            self.assertEqual(str_page["rows"][0]["cells"]["导线悬垂串.串数"]["dual_source"]["diff"], 0)
            st_page = job.table_page(sheet="结构设备材料表")
            self.assertIn("proj_1", st_page["rows"][0]["by_project"])
            self.assertEqual(st_page["rows"][3]["unassigned_qty"], 1.0)
            sv_page = job.table_page(sheet="勘测信息一览表")
            self.assertEqual(sv_page["rows"][0]["tower_id"], "N1")

    def test_store_mat_unit_options_aligned_with_sheet1(self):
        for u in ("千米", "米", "吨", "千克", "串", "付", "套", "个", "片", "块", "km", "kg", "t", "m", "组"):
            self.assertIn(u, _MAT_UNIT_OPTIONS)
        self.assertTrue(SHEET_SCHEMAS["基础库"].get("dual_mode"))

    def test_apply_unassigned_struct_split_route_and_human_protection(self):
        """验证 #9 POST /api/tizi/struct-material/apply-split 一键拆分落位、守恒配平、分卷生效与人工保护。"""
        store = _build_full_multi_project_store()
        with tempfile.TemporaryDirectory() as td:
            job = _make_job_with_store(td, store)
            # 初始存在 R10 未分配余量 1.0t
            sugs_before = compute_unassigned_struct_suggestions(job.pipe.store)
            self.assertEqual([s["template_row"] for s in sugs_before], [10])

            handled, res_split = dispatch_harness_post(
                job, "/api/tizi/struct-material/apply-split", {"session_id": "test_s1"},
            )
            self.assertTrue(handled)
            self.assertTrue(res_split["ok"])
            self.assertEqual(res_split["updated_rows"], 1)
            self.assertEqual(len(res_split["split_items"]), 1)
            self.assertEqual(res_split["split_items"][0]["template_row"], 10)
            self.assertEqual(res_split["unassigned_struct_suggestions"], [])

            r10 = next(r for r in job.pipe.store.get_sheet("结构设备材料表")["rows"] if r.get("template_row") == 10)
            self.assertEqual(r10["unassigned_qty"], 0.0)
            self.assertIn("proj_1", r10["by_project"])
            self.assertIn("proj_2", r10["by_project"])
            self.assertAlmostEqual(
                float(r10["by_project"]["proj_1"]["qty"]) + float(r10["by_project"]["proj_2"]["qty"]),
                1.0,
                places=4,
            )
            self.assertEqual(r10["by_project"]["proj_1"]["status"], "pending")
            self.assertEqual(r10["prov"]["数量（不含损耗）"]["status"], "pending")
            self.assertIn("一键拆分", r10["prov"]["数量（不含损耗）"]["formula_trace"])

            # 分卷后 R10 精确落位到各工程且保留 pending 状态
            splits = split_store_by_project(job.pipe.store)
            p1_r10 = next(r for r in splits["220kV甲乙主干线"].get_sheet("结构设备材料表")["rows"] if r.get("template_row") == 10)
            p2_r10 = next(r for r in splits["110kV丙丁π接线"].get_sheet("结构设备材料表")["rows"] if r.get("template_row") == 10)
            self.assertAlmostEqual(p1_r10["out"]["数量（不含损耗）"] + p2_r10["out"]["数量（不含损耗）"], 1.0, places=4)
            self.assertEqual(p1_r10["prov"]["数量（不含损耗）"]["status"], "pending")

            # 人工写保护测试：若某行数量已被人工锁定，apply-split 必须跳过不覆盖
            store2 = _build_full_multi_project_store()
            r10_h = next(r for r in store2.get_sheet("结构设备材料表")["rows"] if r.get("template_row") == 10)
            r10_h["prov"]["数量（不含损耗）"] = make_prov("manual", status="confirmed", machine_value=1.0)
            job2 = _make_job_with_store(td + "_h", store2)
            handled2, res2 = dispatch_harness_post(job2, "/api/tizi/struct-material/apply-split", {})
            self.assertTrue(handled2)
            self.assertEqual(res2["updated_rows"], 0)
            self.assertEqual(len(res2["skipped_protected"]), 1)
            self.assertEqual(r10_h["unassigned_qty"], 1.0)

    def test_dag_edit_links_ground_wire_survey_and_struct_untaxed_price(self):
        """验证 #3b 地线→防振锤、#3c 勘测青苗/林木/占地类型→单塔重算、#6b 结构含税价→分税率不含税价、#1 括号变体编辑。"""
        store = _build_full_multi_project_store()
        # 给串型汇总表补一条地线防振锤（初始为光缆，对应 220kV主干段 OPGW-24B1-100 + JLB20A-100）
        store.get_sheet("串型汇总表")["rows"].append({
            "row_id": "S4",
            "project_id": "proj_1",
            "string_role": "damp",
            "is_ground_wire_damper": True,
            "out": {
                "线路段名称": "220kV主干段",
                "防振锤.型号": "FR-1",
                "防振锤.类型": "光缆",
                "防振锤.数量（个）": 10,
            },
            "prov": {"防振锤.类型": make_prov("derive", status="confirmed", machine_value="光缆")},
        })
        with tempfile.TemporaryDirectory() as td:
            job = _make_job_with_store(td, store)

            # 1) #3b：将《基本信息》B1 地线1型号由 OPGW-24B1-100 改为 GJ-80 → 串型表 S4 防振锤.类型自动刷新为「避雷线」
            job.edit_cell(0, "地线1型号", "GJ-80", sheet="基本信息")
            s4 = next(r for r in job.pipe.store.get_sheet("串型汇总表")["rows"] if r.get("row_id") == "S4")
            self.assertEqual(s4["out"]["防振锤.类型"], "避雷线")

            # 2) #6b：编辑结构表 E 列含税单价 → R03(角钢13%) 与 R11(砼3%) 自动反算 F 列不含税单价 + pending + formula_trace
            job.edit_cell(0, "合同单价含税（元）", 11300.0, sheet="结构设备材料表")
            r03 = job.pipe.store.get_sheet("结构设备材料表")["rows"][0]
            self.assertAlmostEqual(r03["out"]["合同单价不含税（元）"], 10000.0, places=2)
            self.assertEqual(r03["prov"]["合同单价不含税（元）"]["status"], "pending")
            self.assertTrue(bool(r03["prov"]["合同单价不含税（元）"].get("formula_trace")))

            r11_idx = next(i for i, r in enumerate(job.pipe.store.get_sheet("结构设备材料表")["rows"]) if r.get("template_row") == 11)
            job.edit_cell(r11_idx, "合同单价含税（元）", 515.0, sheet="结构设备材料表")
            r11 = job.pipe.store.get_sheet("结构设备材料表")["rows"][r11_idx]
            self.assertAlmostEqual(r11["out"]["合同单价不含税（元）"], 500.0, places=2)
            self.assertEqual(r11["prov"]["合同单价不含税（元）"]["status"], "pending")

            # F 列人工写保护：手工改写 F 列后再改 E 列，绝不覆盖 F 列
            job.edit_cell(r11_idx, "合同单价不含税（元）", 488.88, sheet="结构设备材料表")
            job.edit_cell(r11_idx, "合同单价含税（元）", 618.0, sheet="结构设备材料表")
            self.assertAlmostEqual(r11["out"]["合同单价不含税（元）"], 488.88, places=2)

            # 3) #3c：编辑勘测信息一览表青苗占地类型触发单塔重算
            with mock.patch("tizi.pipeline._call_recalc_survey_land", wraps=None, return_value={"ok": True, "updated_rows": 1}) as m_rec:
                job.edit_cell(2, "青苗.占地类型", "永久", sheet="勘测信息一览表")
                self.assertTrue(m_rec.called)
                _, kw = m_rec.call_args
                self.assertEqual(kw.get("target_towers"), ["N2"])

            # 4) #1：auto_extracted 模式下编辑基础明细表型号为新括号变体 WK1490(10.5)，基础库保留完整括号变体不截断
            job.edit_cell(0, "基础型号.A腿", "WK1490(10.5)", sheet="基础明细表")
            lib_models = [r["out"].get("基础型号") for r in job.pipe.store.get_sheet("基础库")["rows"]]
            self.assertIn("WK1490(10.5)", lib_models)
            self.assertNotIn("WK1490", lib_models)

    def test_chk13_4dim_chk15_lead_in_and_core_chk16_stage_and_table_passthrough(self):
        """验证 #5b CHK-13 四维分工程、#7 CHK-15 导引光缆与芯数、#4 CHK-16 阶段豁免与 #11 行字段透传。"""
        store = _build_full_multi_project_store()
        # 给电气/光缆行附上 unit_wt_check 用于验证 #11 透传
        store.get_sheet("电气设备材料表")["rows"][0]["unit_wt_check"] = {
            "checked": True, "ok": False, "mode": "km_kg_per_km", "expected": 100.0, "actual": 120.0, "diff_rate": 0.2, "trace": "实算100t vs 标称120t",
        }
        store.get_sheet("光缆设备材料表")["rows"][0]["unit_wt_check"] = {
            "checked": True, "ok": True, "mode": "km_kg_per_km", "diff_rate": 0.005, "trace": "闭合",
        }
        with tempfile.TemporaryDirectory() as td:
            job = _make_job_with_store(td, store)
            by_code = {c["code"]: c for c in job.pipe.workbook_checks}

            # #5b CHK-13 四维分工程明细 + 原有键兼容
            c13 = by_code["CHK-13"]
            self.assertEqual(len(c13["per_project"]), 2)
            p1_13 = c13["per_project"][0]
            self.assertIn("actual", p1_13)
            self.assertIn("expect", p1_13)
            self.assertIn("dimensions", p1_13)
            for dim_k in ("悬垂串", "耐张串", "跳线串", "防振锤"):
                self.assertIn(dim_k, p1_13["dimensions"])
                self.assertIn(dim_k, p1_13)

            # #7 CHK-15：光缆表有导引光缆 O2 但基本信息 AV..AY 为空 → 输出明确导引光缆审阅提示
            c15 = by_code["CHK-15"]
            self.assertTrue(c15["ok"])
            self.assertTrue(len(c15.get("lead_in_hints") or []) >= 1)
            self.assertIn("导引光缆", c15["note"])

            # 注入基本信息 AQ 列芯数=48（与 OPGW-24B1-100 的 24 芯冲突）→ CHK-15 输出芯数不一致告警
            job.pipe.store.get_sheet("基本信息")["rows"][0]["out"]["OPGW架设.全程测量芯数"] = 48
            c15_bad = {c["code"]: c for c in job.pipe.recompute_workbook_checks()}["CHK-15"]
            self.assertFalse(c15_bad["ok"])
            self.assertEqual(c15_bad["kind"], "warn")
            self.assertTrue(len(c15_bad.get("core_count_mismatches") or []) >= 1)
            self.assertIn("芯", c15_bad["note"])

            # #4 CHK-16：可研/初设阶段跳过表7.1施工图逐基公式误报
            store_prelim = _build_full_multi_project_store()
            for br in store_prelim.get_sheet("基本信息")["rows"]:
                br["out"]["设计阶段"] = "初步设计"
            # N1 永久占地设为 0.35 亩（超过施工图公式 (6+1.2+2)^2/666.67=0.127，但 <= 5 亩）
            store_prelim.get_sheet("勘测信息一览表")["rows"][1]["out"]["非挂果类林木.占地面积（亩）"] = 0.35
            store_prelim.sync_project_metadata_and_links()
            job_p = _make_job_with_store(td + "_prelim", store_prelim)
            c16_p = {c["code"]: c for c in job_p.pipe.workbook_checks}["CHK-16"]
            self.assertTrue(c16_p["ok"], f"初设阶段不应误报表7.1永久占地超限：{c16_p['note']}")

            # #11 前端透传 item_category / item_category_label / unit_wt_check
            e_page = job.table_page(sheet="电气设备材料表")
            self.assertEqual(e_page["rows"][0]["item_category"], "wire")
            self.assertEqual(e_page["rows"][0]["item_category_label"], "导地线")
            self.assertFalse(e_page["rows"][0]["unit_wt_check"]["ok"])
            o_page = job.table_page(sheet="光缆设备材料表")
            self.assertEqual(o_page["rows"][0]["item_category"], "opgw")
            self.assertEqual(o_page["rows"][0]["item_category_label"], "光缆")
            self.assertTrue(o_page["rows"][0]["unit_wt_check"]["ok"])

    def test_foundation_lib_vlm_gateway_injection(self):
        """验证 #1 job.parse_foundation_lib_details() 自动注入已配置的 VlmGateway。"""
        store = _build_full_multi_project_store()
        with tempfile.TemporaryDirectory() as td:
            fake_pdf = Path(td) / "WK1490.pdf"
            fake_pdf.write_bytes(b"%PDF-1.4\n")
            job = _make_job_with_store(td, store)
            job.vision_config_fn = lambda: {
                "base_url": "https://example.invalid/v1",
                "model": "qwen-vl-test",
                "api_key": "sk-test-key",
                "allow_env_fallback": False,
            }
            job.pipe.aux_sources = {"fdn_details": [{"name": "WK1490.pdf", "rel": "fdn/WK1490.pdf", "path": str(fake_pdf)}]}
            captured = {}

            def _fake_parse(files, **kwargs):
                captured.update(kwargs)
                return {}

            with mock.patch("tizi.extractors.foundation_detail.parse_foundation_detail_pdfs", side_effect=_fake_parse, create=True):
                res = job.parse_foundation_lib_details()
            self.assertTrue(res["ok"])
            self.assertIsNotNone(captured.get("vlm_gateway"))
            self.assertTrue(getattr(captured["vlm_gateway"], "configured", False))

    def test_dual_mode_auto_extract_in_sync_workbook_sheets(self):
        """验证 #1 sync_workbook_sheets 双模自动提取：有 fdn_details 自动进入 auto_extracted；无详图保持空库免提，且显式传 preserve_bracketed_variants=True。"""
        from tizi.pipeline import Pipeline
        defaults_cfg = str(Path(__file__).resolve().parents[2] / "tizi" / "defaults" / "config")
        with tempfile.TemporaryDirectory() as td:
            pipe = Pipeline(defaults_cfg, data_root=td, out_dir=td)
            pipe.profile = {"files": []}
            pipe.layout = {}

            fake_fdn_pdf = Path(td) / "WK1490.pdf"
            fake_fdn_pdf.write_bytes(b"%PDF-1.4\n")
            captured_fdn_kwargs = {}

            def _fake_build_fdn(**kw):
                captured_fdn_kwargs.update(kw)
                return {
                    "detail_rows": [{
                        "row_id": "F1",
                        "out": {"杆塔号": "N1", "基础型号.A腿": "WK1490(8.5)", "基础型号.B腿": "WK1490(8.5)"},
                        "prov": {},
                    }],
                    "lib_rows": [],
                    "source_files": [],
                    "meta": {},
                }

            mock_specs = {
                "WK1490(8.5)": {
                    "fdn_type": "挖孔桩基础",
                    "concrete_m3": 10.5,
                    "hrb400_kg": 820.0,
                    "hpb300_kg": 210.0,
                    "concrete_grade": "C30",
                }
            }

            # Case A: 有 fdn_details -> 自动触发基础详图提取并切入 auto_extracted 模式
            pipe.rows = [{"out": {"杆塔号": "N1", "杆塔型号": "2E1-Z1"}, "prov": {}}]
            pipe.aux_sources = {"fdn_details": [{"name": "WK1490.pdf", "rel": "WK1490.pdf", "path": str(fake_fdn_pdf)}]}
            with (
                mock.patch("tizi.extractors.tower_v2.build_tower_sheet_v2", return_value={"rows": [], "excluded_gantries": [], "source_files": [], "stats": {}, "rho_records": {}}),
                mock.patch("tizi.extractors.foundation.build_foundation_sheets", side_effect=_fake_build_fdn),
                mock.patch("tizi.extractors.foundation_detail.parse_foundation_detail_pdfs", return_value=mock_specs, create=True),
                mock.patch("tizi.extractors.survey.build_survey_sheet", return_value={"rows": [], "missing_source": "", "source_files": [], "meta": {}}),
            ):
                pipe.sync_workbook_sheets()
            self.assertTrue(captured_fdn_kwargs.get("preserve_bracketed_variants"))
            lib_sd = pipe.store.get_sheet("基础库")
            self.assertEqual(lib_sd["meta"].get("mode"), "auto_extracted")
            self.assertGreaterEqual(len(lib_sd["rows"]), 1)

            # Case B: 无 fdn_details -> 保持空库 manual_template_only 免提
            pipe2 = Pipeline(defaults_cfg, data_root=td, out_dir=td)
            pipe2.profile = {"files": []}
            pipe2.layout = {}
            pipe2.rows = [{"out": {"杆塔号": "N1", "杆塔型号": "2E1-Z1"}, "prov": {}}]
            pipe2.aux_sources = {"fdn_details": []}
            with (
                mock.patch("tizi.extractors.tower_v2.build_tower_sheet_v2", return_value={"rows": [], "excluded_gantries": [], "source_files": [], "stats": {}, "rho_records": {}}),
                mock.patch("tizi.extractors.foundation.build_foundation_sheets", side_effect=_fake_build_fdn),
                mock.patch("tizi.extractors.survey.build_survey_sheet", return_value={"rows": [], "missing_source": "", "source_files": [], "meta": {}}),
            ):
                pipe2.sync_workbook_sheets()
            lib_sd2 = pipe2.store.get_sheet("基础库")
            self.assertEqual(lib_sd2["meta"].get("mode"), "manual_template_only")
            self.assertEqual(len(lib_sd2["rows"]), 0)

    def test_p0_1b_scalar_conflict_candidates_and_meta_batch_confirm(self):
        """回归 P0-1b：标量 conflict_candidates Pydantic/门禁兜底 + __meta__ 批量确认解除正式导出死锁。"""
        from tizi.harness.store import evaluate_export_gate
        from tizi.schemas.hitl import ReviewQueueItem

        # 1) ReviewQueueItem 直接接收标量/混合列表不抛 ValidationError
        rq = ReviewQueueItem(
            item_id="P0-test",
            priority="P0",
            sheet="串型汇总表",
            row_idx=0,
            col_key="导线悬垂串.串数",
            status="conflict",
            conflict_candidates=[2, 4, {"label": "手工", "value": 6}],
        )
        self.assertEqual(
            rq.conflict_candidates,
            [{"label": "2", "value": 2}, {"label": "4", "value": 4}, {"label": "手工", "value": 6}],
        )

        # 2) 旧版 store 含标量 conflict_candidates + 未确认 generator_transfer -> 全线接口正常且 __meta__ 可一键签认
        store = _build_full_multi_project_store()
        store.get_sheet("串型汇总表")["rows"][0]["prov"]["导线悬垂串.串数"] = {
            **make_prov("extract", status="conflict", machine_value=3),
            "conflict_candidates": [2, 4],
            "note": "双源冲突测试",
        }
        store.get_sheet("基本信息")["meta"]["generator_transfer"] = {
            "vehicle_items": [{"qty": 12, "price_wan": None}],
            "diesel_items": [],
            "vehicle_total_qty": 12,
            "human_confirmed": False,
            "prov": {"vehicle_qty": make_prov("extract", status="pending", machine_value=12)},
        }
        with tempfile.TemporaryDirectory() as td:
            job = _make_job_with_store(td, store)
            gate = evaluate_export_gate(store, checks=job.pipe.workbook_checks, include_aux_sheets=True)
            self.assertFalse(gate.allowed)
            str_p0 = next(it for it in gate.p0_blocking if it.sheet == "串型汇总表" and it.col_key == "导线悬垂串.串数")
            self.assertEqual(str_p0.conflict_candidates, [{"label": "2", "value": 2}, {"label": "4", "value": 4}])
            self.assertTrue(any(it.col_key == "__meta__:generator_transfer" for it in gate.p1_unconfirmed))

            # status / review-queue 均不崩溃，且规范化候选项
            st = job.status_payload()
            self.assertTrue(st["ok"])
            rq_res = job.get_review_queue()
            self.assertTrue(rq_res["ok"])
            self.assertGreaterEqual(rq_res["review_queue"]["p0_count"], 1)

            # batch_confirm_column 自动路由 __meta__:generator_transfer，不再报「字段不存在」
            mc_res = job.batch_confirm_column("基本信息", "__meta__:generator_transfer")
            self.assertTrue(mc_res["ok"])
            self.assertEqual(mc_res["confirmed"], 1)
            self.assertTrue(job.pipe.store.get_sheet("基本信息")["meta"]["generator_transfer"]["human_confirmed"])
            gate_after = evaluate_export_gate(job.pipe.store, checks=job.pipe.workbook_checks, include_aux_sheets=True)
            self.assertFalse(any(it.col_key == "__meta__:generator_transfer" for it in gate_after.p1_unconfirmed))

            # edit_meta 亦正常返回 hitl_review 不崩溃
            em_res = job.edit_meta("基本信息", "generator_transfer", action="confirm")
            self.assertTrue(em_res["ok"])
            self.assertIn("hitl_review", em_res)

    def test_p0_2_p1_13b_p2_4_export_defaults_terrain_shift_and_province_strip(self):
        """回归 P0-2 / P1-13b / P2-4：全 9 表导出与分卷默认统一、多段地形块动态下移与省份去尾空格匹配。"""
        import inspect
        from tizi.template_writer import export_single_workbook, normalize_enum_value

        # 1) job.export_files 与 job.resume_hitl 默认值均为 split_by_project=True, include_aux_sheets=True
        sig_exp = inspect.signature(TiziJob.export_files).parameters
        self.assertIs(sig_exp["split_by_project"].default, True)
        self.assertIs(sig_exp["include_aux_sheets"].default, True)
        sig_res = inspect.signature(TiziJob.resume_hitl).parameters
        self.assertIs(sig_res["split_by_project"].default, True)
        self.assertIs(sig_res["include_aux_sheets"].default, True)

        # 2) 省份去尾空格与全角括号匹配母版词条
        ok_yn, canon_yn, _ = normalize_enum_value("基本信息", "省份和地区", "云南")
        self.assertTrue(ok_yn)
        self.assertEqual(canon_yn.strip(), "云南")
        ok_gz, canon_gz, _ = normalize_enum_value("基本信息", "省份和地区", "广东（广州）")
        self.assertTrue(ok_gz)
        self.assertEqual(canon_gz.strip(), "广东(广州)")

        # 3) 合并总表 8 行线路段时，地形块动态下移至 R12+ 不与 R8 线路段同行重叠
        store = _build_full_multi_project_store()
        basic_rows = []
        for i in range(8):
            basic_rows.append({
                "row_id": f"B{i + 1}",
                "project_id": f"proj_{(i // 2) + 1}",
                "sub_project_idx": (i // 2) + 1,
                "out": {
                    "单项工程名称": f"工程{(i // 2) + 1}",
                    "电压等级": "220kV" if i < 6 else "110kV",
                    "设计阶段": "施工图预算",
                    "线路段名称": f"线路段{i + 1}",
                    "回路类型": "单回路",
                    "线路亘长（km）": 5.0,
                    "省份和地区": "云南",
                },
                "prov": {},
            })
        store.set_sheet(
            "基本信息",
            basic_rows,
            meta={
                "terrain_blocks": {
                    "架线地形": {"丘陵（%）": 30.0, "一般山地（%）": 70.0},
                    "运输地形": {"丘陵（%）": 25.0, "一般山地（%）": 75.0},
                    "杆塔地形": {"丘陵（%）": 20.0, "一般山地（%）": 80.0},
                }
            },
        )
        with tempfile.TemporaryDirectory() as td:
            std_path = export_single_workbook(store, [], td, audit_mode=False, include_aux_sheets=True)
            wb = openpyxl.load_workbook(std_path, data_only=False)
            try:
                ws_b = wb["基本信息"]
                # 8 个线路段占 R4..R11，地形块应动态下移至 R12/R16/R20，R8 的 L 列必须为空
                self.assertIsNone(ws_b["L8"].value)
                self.assertEqual(ws_b["L12"].value, "架线地形")
                self.assertEqual(ws_b["L16"].value, "运输地形")
                self.assertEqual(ws_b["L20"].value, "杆塔地形")
                self.assertEqual(ws_b["M12"].value, 30.0)
                self.assertEqual(ws_b["M16"].value, 25.0)
                self.assertEqual(ws_b["M20"].value, 20.0)
                # 省份 "云南" 成功匹配写入
                self.assertEqual(str(ws_b["T4"].value or "").strip(), "云南")
            finally:
                wb.close()

    def test_p0_3a_foundation_lib_dict_args_47_cols_and_no_silent_swallow(self):
        """回归 P0-3a：parse_foundation_details_on_demand 传 dict[str,list]+models_with_wall+legend_map 保留几何尺寸与溯源。"""
        store = _build_full_multi_project_store()
        store.set_sheet("基础库", [], meta={"mode": "manual_template_only", "manual_template_only": True})
        store.get_sheet("基础明细表")["rows"][0]["out"]["有筋护壁砼.A腿"] = 2.5
        with tempfile.TemporaryDirectory() as td:
            fake_pdf = Path(td) / "WK1490.pdf"
            fake_pdf.write_bytes(b"%PDF-1.4\n")
            job = _make_job_with_store(td, store)
            job.pipe.aux_sources = {"fdn_details": [{"name": "WK1490.pdf", "rel": "fdn/WK1490.pdf", "path": str(fake_pdf)}]}
            mock_specs = {
                "WK1490(8.5)": {
                    "fdn_type": "挖孔桩基础",
                    "concrete_m3": 10.5,
                    "hrb400_kg": 820.0,
                    "hpb300_kg": 210.0,
                    "concrete_grade": "C30",
                    "pile_diameter_m": 1.4,
                    "pile_length_m": 8.5,
                    "rel": "fdn/WK1490.pdf",
                    "page": 1,
                    "bbox": [10.0, 20.0, 100.0, 40.0],
                }
            }
            captured_args = {}
            from tizi.extractors import foundation as fdn_ext
            real_build = fdn_ext.build_foundation_library_rows

            def _spy_build(**kw):
                captured_args.update(kw)
                return real_build(**kw)

            with (
                mock.patch("tizi.extractors.foundation_detail.parse_foundation_detail_pdfs", return_value=mock_specs, create=True),
                mock.patch("tizi.extractors.foundation.build_foundation_library_rows", side_effect=_spy_build),
            ):
                res = job.parse_foundation_lib_details()
            self.assertTrue(res["ok"])
            self.assertIsInstance(captured_args.get("unique_models"), dict)
            self.assertIn("WK1490(8.5)", captured_args.get("models_with_wall") or set())
            self.assertIsInstance(captured_args.get("legend_map"), dict)
            lib_rows = job.pipe.store.get_sheet("基础库")["rows"]
            wk = next(r for r in lib_rows if r["out"].get("基础型号") == "WK1490(8.5)")
            self.assertEqual(wk["out"].get("灌注桩.桩直径(m)"), 1.4)
            self.assertEqual(wk["out"].get("灌注桩.桩长(m)"), 8.5)
            self.assertTrue(bool((wk.get("prov") or {}).get("基础.砼量(m³)", {}).get("evidences")))
            self.assertGreater(job.pipe.store.get_sheet("基础库")["meta"].get("unique_models", 0), 0)

    def test_p1_1b_p1_2b_deterministic_only_and_harness_run_gate(self):
        """回归 P1-1b & P1-2b：deterministic_only 放行 + /api/tizi/harness/run 补齐 require_model 门禁。"""
        from tizi.api.chat_driver import handle_tizi_chat
        from tizi.harness.gateway import VlmGateway

        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "drawings"
            folder.mkdir()
            job = TiziJob(Path(td) / "job")
            job.open_folder(str(folder))
            job.vision_config_fn = lambda: {"allow_env_fallback": False}

            # 1) 默认模式未配模型 -> /api/tizi/harness/run 被门禁拦截
            with mock.patch.dict("os.environ", {"TIZI_LLM_MODE": "llm_hybrid"}, clear=False):
                handled, res_blk = dispatch_harness_post(job, "/api/tizi/harness/run", {"sync": True})
                self.assertTrue(handled)
                self.assertFalse(res_blk["ok"])
                self.assertEqual(res_blk["intent"], "need_model")

            # 2) TIZI_LLM_MODE=deterministic_only -> chat_driver 与 /api/tizi/harness/run 均放行
            with (
                mock.patch.dict("os.environ", {"TIZI_LLM_MODE": "deterministic_only"}, clear=False),
                mock.patch.object(job, "run_harness_graph", return_value={"ok": True, "started": True}) as m_run,
            ):
                msgs = []
                chat_res = handle_tizi_chat(
                    job,
                    "开始提资",
                    message_cb=lambda *a, **kw: msgs.append(a),
                    persist_cb=lambda: None,
                    sync_state_cb=lambda _s: None,
                    require_model=True,
                )
                self.assertTrue(chat_res["ok"])
                self.assertEqual(chat_res["intent"], "start_harness")
                self.assertTrue(m_run.called)

                handled2, res_ok = dispatch_harness_post(job, "/api/tizi/harness/run", {"sync": False})
                self.assertTrue(handled2)
                self.assertTrue(res_ok["ok"])

    def test_p1_3_n5_plan_revisit_prefilters_docs_by_expected_role(self):
        """回归 P1-3：n5_plan_revisit 按 expected_role 预过滤 detail_docs，查找塔型绝不扫基础详图。"""
        from tizi.harness.workspace import TiziWorkspace
        from tizi.nodes import NodeContext
        from tizi.nodes.n5_plan_revisit import make_n5_plan_revisit

        with tempfile.TemporaryDirectory() as td:
            ws = TiziWorkspace(Path(td) / "ws", session_id="s_n5")
            ws.write_json("06_constraints/chk_round_0.json", {
                "revisitable_gaps": [
                    {"sheet": "杆塔明细表", "row_idx": 0, "entity_id": "NA1", "model_code": "2E2Y6-J4", "missing_fields": ["杆塔.全高（m）"]},
                ]
            })
            ws.write_json("01_catalog/visual_index.json", {"entities": {}, "docs": []})
            ws.write_json("01_catalog/catalog.json", {
                "detail_docs": [
                    {"rel": "fdn/WK1490.pdf", "name": "WK1490.pdf", "doc_role": "foundation_detail", "path": str(Path(td) / "wk.pdf")},
                    {"rel": "fdn/GZZ24140.pdf", "name": "GZZ24140.pdf", "doc_role": "foundation_detail", "path": str(Path(td) / "gzz.pdf")},
                    {"rel": "tower/全线杆塔型式一览图.pdf", "name": "全线杆塔型式一览图.pdf", "doc_role": "tower_profile", "path": str(Path(td) / "ov.pdf")},
                ]
            })
            fake_gw = mock.MagicMock(configured=True)
            ctx = NodeContext(workspace=ws, folder=td, store=ProjectTiziStore(), gateway=fake_gw, registry=mock.MagicMock())
            seen_docs = []

            def _fake_vis_idx(docs, targets, **kw):
                seen_docs.extend(docs)
                return {"entities": {}, "docs": docs}

            node_fn = make_n5_plan_revisit(ctx)
            with mock.patch("tizi.nodes.n5_plan_revisit.build_visual_index_for_targets", side_effect=_fake_vis_idx):
                node_fn({"revisit_round": 0, "max_vlm_crops": 12, "tried_crops": []})

            self.assertEqual(len(seen_docs), 1)
            self.assertEqual(seen_docs[0]["doc_role"], "tower_profile")

    def test_p1_3_n5_skips_known_missing_detail_and_prechecks_foundation_pdfs(self):
        """回归 #201 P1-3：已知 missing_detail_models 直接跳过并记 trace、PyMuPDF 文本层廉价预检与耗时护栏。"""
        import pymupdf as fitz  # type: ignore
        import time as _time
        from tizi.harness.tracer import TraceWriter
        from tizi.harness.workspace import TiziWorkspace
        from tizi.nodes import NodeContext
        from tizi.nodes.n5_plan_revisit import make_n5_plan_revisit
        from tizi.tools.cv_layout import build_visual_index_for_targets

        with tempfile.TemporaryDirectory() as td:
            ws = TiziWorkspace(Path(td) / "ws", session_id="s_n5_201")
            tracer = TraceWriter(ws, run_id="r_201")
            ov_pdf = Path(td) / "全线杆塔型式一览图.pdf"
            doc_ov = fitz.open()
            pg_ov = doc_ov.new_page()
            pg_ov.insert_text((40, 40), "2E2Y6-J4 全高 36.5m")
            doc_ov.save(str(ov_pdf))
            doc_ov.close()

            ws.write_json("06_constraints/chk_round_0.json", {
                "revisitable_gaps": [
                    {"sheet": "基础库", "chk_code": "CHK-08", "row_idx": 0, "entity_id": "WK1055", "model_code": "WK1055", "missing_fields": ["基础.砼量(m³)"]},
                    {"sheet": "基础库", "chk_code": "CHK-08", "row_idx": 1, "entity_id": "WK1055(4.9)", "model_code": "WK1055(4.9)", "missing_fields": ["基础.砼量(m³)"]},
                    {"sheet": "基础库", "chk_code": "CHK-08", "row_idx": 2, "entity_id": "WK1055(5.0)", "model_code": "WK1055(5.0)", "missing_fields": ["基础.砼量(m³)"]},
                    {"sheet": "杆塔明细表", "chk_code": "CHK-04", "row_idx": 0, "entity_id": "NA1", "model_code": "2E2Y6-J4", "missing_fields": ["杆塔.全高（m）"]},
                ]
            })
            ws.write_json("01_catalog/visual_index.json", {"entities": {}, "docs": []})
            ws.write_json("01_catalog/catalog.json", {
                "detail_docs": [
                    {"rel": "fdn/基础施工图A.pdf", "name": "基础施工图A.pdf", "doc_role": "foundation_detail", "path": str(Path(td) / "a.pdf")},
                    {"rel": "tower/全线杆塔型式一览图.pdf", "name": "全线杆塔型式一览图.pdf", "doc_role": "tower_profile", "path": str(ov_pdf)},
                ]
            })
            store = ProjectTiziStore()
            store.set_sheet(
                "基础库",
                [
                    {"row_id": "F1", "out": {"基础型号": "WK1055"}, "prov": {}},
                    {"row_id": "F2", "out": {"基础型号": "WK1055(4.9)"}, "prov": {}},
                    {"row_id": "F3", "out": {"基础型号": "WK1055(5.0)"}, "prov": {}},
                ],
                meta={"mode": "auto_extracted", "missing_detail_models": ["WK1055", "WK1055(4.9)"]},
            )
            fake_gw = mock.MagicMock(configured=True)
            ctx = NodeContext(workspace=ws, folder=td, store=store, tracer=tracer, gateway=fake_gw, registry=mock.MagicMock())
            called_roles = []

            def _fake_vis_idx(docs, targets, **kw):
                called_roles.append((sorted(targets), [d["doc_role"] for d in docs]))
                return {
                    "entities": {
                        "2E2Y6-J4": [{
                            "doc_rel": "tower/全线杆塔型式一览图.pdf",
                            "doc_path": str(ov_pdf),
                            "doc_role": "tower_profile",
                            "page": 0,
                            "bbox": [0, 0, 100, 100],
                        }]
                    },
                    "docs": docs,
                    "timed_out": False,
                }

            node_fn = make_n5_plan_revisit(ctx)
            with mock.patch("tizi.nodes.n5_plan_revisit.build_visual_index_for_targets", side_effect=_fake_vis_idx):
                out_n5 = node_fn({"revisit_round": 0, "max_vlm_crops": 12, "tried_crops": []})

            # 仅对塔型调用一次索引，基础库 WK1055* 全部直接跳过不扫详图
            self.assertEqual(len(called_roles), 1)
            self.assertEqual(called_roles[0][0], ["2E2Y6-J4"])
            self.assertEqual(called_roles[0][1], ["tower_profile"])
            # 塔型缺口仍正常规划重访任务
            self.assertEqual(len(out_n5["revisit_tasks"]), 1)
            self.assertEqual(out_n5["revisit_tasks"][0]["model_code"], "2E2Y6-J4")
            # trace 记录“已知无详图，转 N7 人工”
            traces = ws.read_jsonl("10_traces/trace.jsonl")
            skip_ev = next((r for r in traces if r.get("node") == "n5_plan_revisit" and r.get("phase") == "skip_missing_detail"), None)
            self.assertIsNotNone(skip_ev)
            self.assertIn("已知无详图，转 N7 人工", skip_ev.get("note", ""))
            self.assertEqual(set(skip_ev.get("skipped_models") or []), {"WK1055", "WK1055(4.9)", "WK1055(5.0)"})

            # 2) build_visual_index_for_targets：foundation_detail PyMuPDF 文本层廉价预检
            p_no = Path(td) / "基础施工图_无目标.pdf"
            d1 = fitz.open()
            d1.new_page().insert_text((30, 30), "WZ1490 混凝土 12.5m3")
            d1.save(str(p_no))
            d1.close()

            p_yes = Path(td) / "基础施工图_含目标.pdf"
            d2 = fitz.open()
            d2.new_page().insert_text((30, 30), "WK9988 基础详图 混凝土 8.2m3")
            d2.save(str(p_yes))
            d2.close()

            indexed_paths = []

            def _fake_for_docs(docs_arg, **kw):
                for dd in docs_arg:
                    indexed_paths.append(dd["rel"])
                return {"entities": {"WK9988": [{"doc_rel": docs_arg[0]["rel"], "page": 0, "bbox": [0, 0, 10, 10]}]}, "timed_out": False}

            fdn_docs = [
                {"rel": "fdn/基础施工图_无目标.pdf", "name": "基础施工图_无目标.pdf", "doc_role": "foundation_detail", "path": str(p_no)},
                {"rel": "fdn/基础施工图_含目标.pdf", "name": "基础施工图_含目标.pdf", "doc_role": "foundation_detail", "path": str(p_yes)},
            ]
            with mock.patch("tizi.tools.cv_layout.build_visual_index_for_docs", side_effect=_fake_for_docs):
                res_idx = build_visual_index_for_targets(fdn_docs, {"WK9988(4.5)"}, max_seconds=15.0)
            self.assertEqual(indexed_paths, ["fdn/基础施工图_含目标.pdf"])
            self.assertEqual(res_idx["precheck_skipped_docs"], 1)
            self.assertFalse(res_idx["timed_out"])

            # 3) build_visual_index_for_targets：整轮总耗时护栏（超 max_seconds 提前终止）
            def _slow_for_docs(docs_arg, **kw):
                _time.sleep(0.04)
                return {"entities": {}, "timed_out": False}

            three_docs = [
                {"rel": f"fdn/WK9988_{i}.pdf", "name": f"WK9988_{i}.pdf", "doc_role": "foundation_detail", "path": str(p_yes)}
                for i in range(3)
            ]
            with mock.patch("tizi.tools.cv_layout.build_visual_index_for_docs", side_effect=_slow_for_docs):
                res_to = build_visual_index_for_targets(three_docs, {"WK9988"}, max_seconds=0.02)
            self.assertTrue(res_to["timed_out"])
            self.assertLess(res_to["indexed_docs_count"], 3)

    def test_p1_chk01_03_05_08_14_15_calibrations(self):
        """回归 P1-5/6/7b/9/10b：CHK-01 塔基数基准、CHK-03 偏高可签批、CHK-05 剔非镀锌与生态塔、CHK-08 锯齿砼、CHK-14/15 排地线与混架不翻倍。"""
        store = _build_full_multi_project_store()
        # 1) CHK-01：注入说明书塔基数基准 total_towers=3, per_project_towers={proj_1:2, proj_2:1}
        b_meta = store.get_sheet("基本信息").setdefault("meta", {})
        b_meta["total_towers"] = 3
        b_meta["per_project_towers"] = {"proj_1": 2, "proj_2": 1}
        b_meta["tower_count_source"] = "说明书第11页"

        # 2) CHK-03：全角钢塔均已取重且偏高 +6%（79.5 vs 75.0） -> 降级可签批，不硬死锁导出
        store.get_sheet("杆塔明细表")["rows"][0]["out"]["杆塔.全重(t)"] = 24.5  # 24.5+30+25 = 79.5 (+6.0%)

        # 3) CHK-05：向电气材料表混入柔性接地模块/生态接地/复合阳极/接地刀闸 + 增加 1 基生态接地塔
        e_rows = store.get_sheet("电气设备材料表")["rows"]
        e_rows.extend([
            {"row_id": "E_MOD", "project_id": "proj_1", "item_category": "grounding", "out": {"线路段名称": "220kV主干段", "材料名称": "柔性接地模块", "规格型号": "FM-1", "单位": "吨", "设计用量（不含损耗）": 22.0}, "prov": {}},
            {"row_id": "E_ECO", "project_id": "proj_1", "item_category": "grounding", "out": {"线路段名称": "220kV主干段", "材料名称": "生态成套接地装置", "规格型号": "ST-1", "单位": "吨", "设计用量（不含损耗）": 1.65}, "prov": {}},
            {"row_id": "E_SW", "project_id": "proj_1", "item_category": "grounding", "out": {"线路段名称": "220kV主干段", "材料名称": "35kV接地刀闸", "规格型号": "GW4", "单位": "吨", "设计用量（不含损耗）": 0.38}, "prov": {}},
            # 4) CHK-14：加入铝包钢绞线 JLB20A-120 普通地线（不应计入导线长度！）
            {"row_id": "E_JLB", "project_id": "proj_1", "item_category": "wire", "out": {"线路段名称": "220kV主干段", "材料名称": "铝包钢绞线", "规格型号": "JLB20A-120", "单位": "km", "设计用量（不含损耗）": 50.0}, "prov": {}},
        ])
        # 加入 1 基生态接地塔（无常规镀锌重，仅生态型号）
        store.get_sheet("杆塔明细表")["rows"].append({
            "row_id": "T_ECO",
            "project_id": "proj_1",
            "out": {"线路段名称": "220kV主干段", "杆塔号": "N3", "杆塔型号": "2E1-Z1", "基数": 1, "杆塔类型": "角钢塔", "杆塔.全重(t)": 0.0, "地脚螺栓（kg）": 0.0, "接地装置.型号": "生态成套接地装置"},
            "prov": {},
        })
        b_meta["total_towers"] = 4
        b_meta["per_project_towers"] = {"proj_1": 3, "proj_2": 1}

        # 5) CHK-08：R11 含 10 m³ 锯齿砼且 sawtooth_excluded_from_r11=False -> 自动扣减后闭合
        s_meta = store.get_sheet("结构设备材料表")["meta"]
        s_meta["concrete_body_m3"] = 112.0
        s_meta["sawtooth_m3"] = 10.0
        s_meta["sawtooth_excluded_from_r11"] = False

        with tempfile.TemporaryDirectory() as td:
            job = _make_job_with_store(td, store)
            by_code = {c["code"]: c for c in job.pipe.workbook_checks}

            # CHK-01 闭合且非 missing_baseline
            self.assertTrue(by_code["CHK-01"]["ok"])
            self.assertEqual(by_code["CHK-01"]["kind"], "normal")
            self.assertEqual(by_code["CHK-01"]["expect"], 4.0)

            # CHK-03 偏高 +6% 无缺重 -> 不阻断正式导出
            self.assertFalse(by_code["CHK-03"]["ok"])
            self.assertFalse(by_code["CHK-03"]["required_for_export"])
            self.assertTrue(by_code["CHK-03"]["signoff_advisory"])
            self.assertIn("型式一览图最长腿重偏高提示", by_code["CHK-03"]["note"])

            # CHK-05 剔除柔性模块/生态/刀闸 + 生态塔单列分母 -> 精确闭合 1.5t == 1.5t
            self.assertTrue(by_code["CHK-05"]["ok"])
            self.assertEqual(by_code["CHK-05"]["expect"], 1.5)
            self.assertEqual(by_code["CHK-05"]["eco_ground_towers"], 1)

            # CHK-08 扣除未剥离锯齿砼 10m³ 后 102 == 102 闭合；若已剥离则不二次扣减
            self.assertTrue(by_code["CHK-08"]["ok"])
            self.assertAlmostEqual(by_code["CHK-08"]["expect"], 102.0, places=2)
            s_meta["concrete_body_m3"] = 102.0
            s_meta["sawtooth_excluded_from_r11"] = True
            c8_excl = {c["code"]: c for c in job.pipe.recompute_workbook_checks()}["CHK-08"]
            self.assertTrue(c8_excl["ok"])
            self.assertAlmostEqual(c8_excl["expect"], 102.0, places=2)

            # CHK-14 排除 JLB20A-120 后 proj_1 仍精确闭合 (63 / 60 = 1.05)
            self.assertTrue(by_code["CHK-14"]["ok"])

        # 6) CHK-14/15 混架共塔双回段（circuit_codes=['E','F']）不重复翻倍
        store_mix = ProjectTiziStore()
        store_mix.set_sheet("基本信息", [
            {
                "row_id": "M1", "project_id": "proj_3", "circuit_codes": ["E", "F"],
                "out": {
                    "单项工程名称": "红早线110kV", "电压等级": "110kV", "线路段名称": "红早双回段",
                    "回路类型": "同时架设双回路", "导线型号": "JL/LB20A-240/30", "导线分裂数": None,
                    "地线1型号": "OPGW-80", "地线2型号": "OPGW-80", "线路亘长（km）": 2.837,
                },
                "prov": {"线路亘长（km）": make_prov("extract", note="由清册混架公式 2×2.837+1.353km 拆出同塔双回段")},
            },
            {
                "row_id": "M2", "project_id": "proj_3", "circuit_codes": ["E", "F"],
                "out": {
                    "单项工程名称": "红早线110kV", "电压等级": "110kV", "线路段名称": "红早单回段",
                    "回路类型": "单回路", "导线型号": "JL/LB20A-240/30", "导线分裂数": None,
                    "地线1型号": "OPGW-80", "地线2型号": "OPGW-80", "线路亘长（km）": 1.353,
                },
                "prov": {},
            },
        ])
        store_mix.set_sheet("杆塔明细表", [{"row_id": "TM1", "project_id": "proj_3", "out": {"线路段名称": "红早双回段", "杆塔号": "T1", "基数": 1}, "prov": {}}])
        store_mix.set_sheet("电气设备材料表", [{
            "row_id": "EM1", "project_id": "proj_3", "item_category": "wire",
            "out": {"线路段名称": "红早双回段", "材料名称": "铝包钢芯铝绞线", "规格型号": "JL/LB20A-240/30", "单位": "km", "设计用量（不含损耗）": 13.324},
            "prov": {},
        }])
        store_mix.set_sheet("光缆设备材料表", [{
            "row_id": "OM1", "project_id": "proj_3", "item_category": "opgw",
            "out": {"线路段名称": "红早双回段", "材料名称": "OPGW-48B1-79", "规格型号": "OPGW-48B1-79", "单位": "km", "设计用量（不含损耗）": 7.412},
            "prov": {},
        }])
        store_mix.sync_project_metadata_and_links()
        with tempfile.TemporaryDirectory() as td:
            job_m = _make_job_with_store(td, store_mix)
            m_chks = {c["code"]: c for c in job_m.pipe.workbook_checks}
            self.assertTrue(m_chks["CHK-14"]["ok"])
            self.assertAlmostEqual(m_chks["CHK-14"]["expect"], 12.57, places=2)
            self.assertTrue(m_chks["CHK-15"]["ok"])

    def test_p1_11_12b_p2_3b_5b_perf_short_circuit_category_counts_and_derived_cells(self):
        """回归 P1-11/12b & P2-3b/5b：job.json 瘦身+紧凑 workbook_v2.json、0变更短路、分类/异常计数、单位集补基与 derived_cells。"""
        import json as _json
        from tizi.harness.store import save_store_to_workspace

        # 1) 单位集包含「基」
        self.assertIn("基", _MAT_UNIT_OPTIONS)

        store = _build_full_multi_project_store()
        store.get_sheet("电气设备材料表")["rows"][0]["unit_wt_check"] = {"checked": True, "ok": False}
        with tempfile.TemporaryDirectory() as td:
            job = _make_job_with_store(td, store)

            # 2) 紧凑 workbook_v2.json + job.json 瘦身仅存 store_uri，重启无损加载
            save_store_to_workspace(job.pipe.store, job.workspace)
            job._save()
            wb_txt = job.workspace.resolve_safe("08_store/workbook_v2.json").read_text(encoding="utf-8")
            self.assertNotIn("\n  ", wb_txt[:200])
            job_raw = _json.loads(job.job_file.read_text(encoding="utf-8"))
            self.assertEqual(job_raw.get("store_uri"), "08_store/workbook_v2.json")
            self.assertNotIn("store", job_raw.get("pipeline") or {})
            reloaded = TiziJob(Path(td) / "job")
            self.assertEqual(len(reloaded.pipe.store.get_sheet("杆塔明细表")["rows"]), 3)

            # 3) 0 变更短路：sync-forest-v 二次调用与 apply-split 无未分配项均短路不触发 _save
            r_sync1 = job.sync_survey_forest_v()
            self.assertEqual(r_sync1["updated_rows"], 2)
            with mock.patch.object(job, "_save", side_effect=AssertionError("0变更不应落盘")):
                r_sync2 = job.sync_survey_forest_v()
                self.assertEqual(r_sync2["updated_rows"], 0)
                self.assertTrue(r_sync2.get("short_circuited"))

            r_sp1 = job.apply_unassigned_struct_split()
            self.assertEqual(r_sp1["updated_rows"], 1)
            with mock.patch.object(job, "_save", side_effect=AssertionError("0变更不应落盘")):
                r_sp2 = job.apply_unassigned_struct_split()
                self.assertEqual(r_sp2["updated_rows"], 0)
                self.assertTrue(r_sp2.get("short_circuited"))

            # 4) 服务端材料大类筛选、单重异常筛选与跨页全表 category_counts / unit_wt_anomaly_count
            p_lim1 = job.table_page(sheet="电气设备材料表", limit=1)
            self.assertEqual(len(p_lim1["rows"]), 1)
            self.assertEqual(sum(p_lim1["category_counts"].values()), 5)
            self.assertEqual(p_lim1["unit_wt_anomaly_count"], 1)
            p_wt = job.table_page(sheet="电气设备材料表", unit_wt_anomaly=True)
            self.assertEqual(p_wt["filtered_total"], 1)
            self.assertEqual(p_wt["unit_wt_anomaly_count"], 1)
            p_cat = job.table_page(sheet="电气设备材料表", category="wire")
            self.assertEqual(p_cat["filtered_total"], 2)

            # 5) 结构表 E→F 派生返回 derived_cells
            ed_res = job.edit_cell(0, "合同单价含税（元）", 11300.0, sheet="结构设备材料表")
            self.assertTrue(ed_res["ok"])
            d_cells = ed_res.get("derived_cells") or []
            self.assertEqual(len(d_cells), 1)
            self.assertEqual(d_cells[0]["column"], "合同单价不含税（元）")
            self.assertAlmostEqual(d_cells[0]["value"], 10000.0, places=2)


if __name__ == "__main__":
    unittest.main()
