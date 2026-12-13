# -*- coding: utf-8 -*-
"""KPI-11 / KPI-12：agentskills.io SKILL.md 三阶段渐进式披露、零 .py 守卫、热加载新增省级技能
以及与内部只读 powercosting-domain-mcp（11 工具）专业联动专项测试。
"""
from __future__ import annotations

import json
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

# 兼容 Python 3.11 精简测试环境（Python 3.13 power_ai 环境走原生导入）
if "pymupdf" not in sys.modules:
    try:
        import pymupdf as _pymupdf  # noqa: F401
    except ModuleNotFoundError:
        try:
            import fitz as _fitz
            sys.modules.setdefault("pymupdf", _fitz)
        except ModuleNotFoundError:
            pass
if "tizi" not in sys.modules:
    try:
        import tizi as _tizi_pkg  # noqa: F401
    except (ModuleNotFoundError, SyntaxError):
        _pkg = types.ModuleType("tizi")
        _pkg.__path__ = [str(_REPO_ROOT / "tizi")]
        _pkg.__package__ = "tizi"
        sys.modules["tizi"] = _pkg

from tizi.mcp.domain_server import DomainMcpServer, get_domain_mcp_server
from tizi.skills import (
    DEFAULT_SKILLS_DIR,
    MAX_STAGE1_TOKENS,
    SkillCatalog,
    SkillSecurityError,
    audit_skills_dir_no_py,
    estimate_tokens,
    get_skill_catalog,
)

EXPECTED_BUILTIN_SKILLS = {
    "power-drawing-classifier",
    "power-cross-source-reconcile",
    "power-tower-weight",
    "power-foundation-variant",
    "power-material-reconcile",
    "power-string-assembly",
    "power-geological-survey",
    "power-cable-design",
    "power-line-tizi-audit",
    "yunnan-land-acquisition-2021",
    "foundation-detail-reconcile",
    "power-quota-price-mapping",
}


class TestDomainMcpAndSkills(unittest.TestCase):
    """覆盖 12 套电力造价 SKILL.md 三阶段披露、零 .py 守卫、热加载及与 domain_server 联动。"""

    def test_builtin_4_skills_stage1_discovery_and_token_budget(self):
        """验证 12 套内置技能全部通过 Stage 1 发现、零 .py 守卫且单技能摘要严格 <= 100 Tokens。"""
        self.assertEqual(
            audit_skills_dir_no_py(DEFAULT_SKILLS_DIR),
            [],
            "内置 tizi/defaults/skills/ 严禁存在任何 .py/.pyi 文件",
        )

        cat = get_skill_catalog()
        self.assertEqual(cat.rejected_skills, {}, f"内置技能不应出现拒载：{cat.rejected_skills}")

        skills = cat.list_skills()
        ids = {s.id for s in skills}
        self.assertEqual(ids, EXPECTED_BUILTIN_SKILLS)

        total_stage1_tokens = 0
        total_body_tokens = 0
        for sk in skills:
            self.assertLessEqual(
                sk.summary_tokens,
                MAX_STAGE1_TOKENS,
                f"技能 {sk.id} Stage 1 摘要超 100 Tokens 预算：{sk.summary_tokens}",
            )
            self.assertTrue(sk.triggers, f"技能 {sk.id} 缺少 triggers")
            self.assertTrue(sk.applicable_sheets, f"技能 {sk.id} 缺少 applicable_sheets")
            self.assertTrue(sk.required_mcp_tools, f"技能 {sk.id} 缺少 required_mcp_tools")
            total_stage1_tokens += sk.summary_tokens
            total_body_tokens += estimate_tokens(cat.load_skill_body(sk.id))

        # KPI-12：渐进式披露较全量正文注入节省 >= 80% 上下文 Token
        saving_ratio = 1.0 - (total_stage1_tokens / max(total_body_tokens, 1))
        self.assertGreaterEqual(
            saving_ratio,
            0.80,
            f"渐进式披露压缩率不足 80%：stage1={total_stage1_tokens}, body={total_body_tokens}",
        )

        # 确定性意图路由
        m_yn = cat.match_skills("核验 220kV 云南2021 永久占地与土质分类", sheet="勘测信息一览表")
        self.assertEqual(m_yn[0].id, "yunnan-land-acquisition-2021")

        m_fdn = cat.match_skills("基础库 钢筋守恒 含钢率与双源印证", sheet="基础库")
        self.assertEqual(m_fdn[0].id, "foundation-detail-reconcile")

        m_audit = cat.match_skills("CHK-13 串型汇总 偏差归因")
        self.assertEqual(m_audit[0].id, "power-line-tizi-audit")

        m_price = cat.match_skills("云南信息价 税率 定额损耗 单重校核", sheet="结构设备材料表")
        self.assertEqual(m_price[0].id, "power-quota-price-mapping")

    def test_stage2_body_and_stage3_lazy_references_and_traversal_guard(self):
        """验证 Stage 2 按需加载 SOP 正文、Stage 3 懒加载参考文档与路径防穿越守卫。"""
        cat = get_skill_catalog()

        # Stage 2 专业口径关键内容核查
        body_audit = cat.load_skill_body("power-line-tizi-audit")
        self.assertIn("CHK-13", body_audit)
        self.assertIn("workbook_store_patch", body_audit)

        body_yn = cat.load_skill_body("yunnan-land-acquisition-2021")
        self.assertIn("666.67", body_yn)
        self.assertIn("旱地", body_yn)

        body_fdn = cat.load_skill_body("foundation-detail-reconcile")
        self.assertIn("HPB300", body_fdn)
        self.assertIn("HRB400", body_fdn)
        self.assertIn("HRB500", body_fdn)
        self.assertIn("18px", body_fdn)

        body_price = cat.load_skill_body("power-quota-price-mapping")
        self.assertIn("13%", body_price)
        self.assertIn("3%", body_price)

        # Stage 3 懒加载参考文档（.md 与 .json）
        yn_json_raw = cat.load_reference("yunnan-land-acquisition-2021", "yn2021_quota_indicators.json")
        yn_json = json.loads(yn_json_raw)
        self.assertAlmostEqual(yn_json["sq_m_per_mu"], 666.67, places=2)
        self.assertAlmostEqual(yn_json["table_2_1_temp_mu"]["220kV"], 2.56, places=2)
        self.assertEqual(len(yn_json["soil_10_classes"]), 10)

        playbook_raw = cat.load_reference("power-line-tizi-audit", "domain_mcp_playbook.json")
        playbook = json.loads(playbook_raw)
        self.assertEqual(playbook["mcp_server"], "powercosting_domain")
        self.assertGreaterEqual(len(playbook["playbooks"]), 3)

        fdn_ref = cat.load_reference("foundation-detail-reconcile", "rebar_conservation_and_vlm_sop.md")
        self.assertIn("WZ1060(5.5)", fdn_ref)

        # 路径防穿越安全对抗
        for bad_ref in (
            "../SKILL.md",
            "../../power-line-tizi-audit/SKILL.md",
            "..\\..\\aux_rules.py",
            "/etc/passwd",
            "C:\\Windows\\win.ini",
            "evil.py",
            "",
        ):
            with self.assertRaises(SkillSecurityError, msg=f"应拦截非法参考路径：{bad_ref}"):
                cat.load_reference("yunnan-land-acquisition-2021", bad_ref)

    def test_zero_py_hard_guard_rejects_polluted_skill(self):
        """验证零 .py 硬守卫：含 .py 或 .pyi 的技能目录会被立即拒载并报警。"""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # 1) 正常技能
            ok_dir = root / "clean-skill"
            ok_dir.mkdir()
            (ok_dir / "SKILL.md").write_text(
                "---\n"
                "id: clean-skill\n"
                "name: 洁净测试技能\n"
                "version: '1.0.0'\n"
                "description: 纯文本合规技能\n"
                "triggers: [测试]\n"
                "applicable_sheets: [基本信息]\n"
                "required_mcp_tools: [mcp__powercosting_domain__aux_rules_get]\n"
                "---\n正文 SOP\n",
                encoding="utf-8",
            )

            # 2) 含违禁 .py 脚本的污染技能
            bad_py = root / "polluted-py-skill"
            (bad_py / "scripts").mkdir(parents=True)
            (bad_py / "SKILL.md").write_text(
                "---\n"
                "id: polluted-py-skill\n"
                "name: 含脚本违禁技能\n"
                "version: '1.0.0'\n"
                "description: 应被零py守卫拒载\n"
                "---\n不应被加载\n",
                encoding="utf-8",
            )
            (bad_py / "scripts" / "calc.py").write_text("print('forbidden')\n", encoding="utf-8")

            # 3) 含违禁 .pyi 文件的污染技能
            bad_pyi = root / "polluted-pyi-skill"
            (bad_pyi / "references").mkdir(parents=True)
            (bad_pyi / "SKILL.md").write_text(
                "---\n"
                "id: polluted-pyi-skill\n"
                "name: 含pyi违禁技能\n"
                "version: '1.0.0'\n"
                "description: 应被零py守卫拒载\n"
                "---\n不应被加载\n",
                encoding="utf-8",
            )
            (bad_pyi / "references" / "stub.pyi").write_text("x: int\n", encoding="utf-8")

            cat = SkillCatalog(skills_dir=root)
            loaded_ids = [s.id for s in cat.list_skills()]
            self.assertEqual(loaded_ids, ["clean-skill"])
            self.assertIn("polluted-py-skill", cat.rejected_skills)
            self.assertEqual(cat.rejected_skills["polluted-py-skill"]["reason"], "forbidden_py_file")
            self.assertIn("polluted-pyi-skill", cat.rejected_skills)
            self.assertEqual(cat.rejected_skills["polluted-pyi-skill"]["reason"], "forbidden_py_file")

            with self.assertRaises(SkillSecurityError):
                cat.load_skill_body("polluted-py-skill")

    def test_stage1_token_budget_guard_and_hot_reload_provincial_skill(self):
        """验证 Stage 1 >100 Token 拦截守卫，以及热加载新增省级技能 0 行主代码改动。"""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)

            # 1) 超 Token 预算技能被拒载
            bloated = root / "bloated-skill"
            bloated.mkdir()
            long_desc = "输变电工程造价定额核验规范详细描述" * 12  # > 180 tokens
            (bloated / "SKILL.md").write_text(
                "---\n"
                "id: bloated-skill\n"
                "name: 超预算技能\n"
                "version: '1.0.0'\n"
                f"description: {long_desc}\n"
                "---\n正文\n",
                encoding="utf-8",
            )

            cat = SkillCatalog(skills_dir=DEFAULT_SKILLS_DIR, extra_dirs=[root], auto_reload=True)
            self.assertIn("bloated-skill", cat.rejected_skills)
            self.assertEqual(cat.rejected_skills["bloated-skill"]["reason"], "stage1_token_budget_exceeded")
            self.assertEqual(len(cat.list_skills()), 12)

            # 2) 运行期动态落盘新增省级技能（0 行主代码改动），自动热加载生效
            gd_dir = root / "guangdong-land-2025"
            (gd_dir / "references").mkdir(parents=True)
            (gd_dir / "SKILL.md").write_text(
                "---\n"
                "id: guangdong-land-2025\n"
                "name: 广东2025征地清理核验\n"
                "version: '2025.1'\n"
                "description: 广东省2025版输变电征地青赔与林地复绿核验SOP\n"
                "triggers: [广东2025, 征地青赔]\n"
                "applicable_sheets: [勘测信息一览表]\n"
                "required_mcp_tools: [mcp__powercosting_domain__aux_rules_get]\n"
                "---\n# 广东 2025 征地 SOP\n- 严格按广东省最新青赔标准执行。\n",
                encoding="utf-8",
            )
            (gd_dir / "references" / "gd2025_rates.json").write_text(
                json.dumps({"province": "广东", "edition": "2025"}, ensure_ascii=False),
                encoding="utf-8",
            )

            # 无需改代码、无需重启对象，直接发现新技能
            ids_after = {s.id for s in cat.list_skills()}
            self.assertIn("guangdong-land-2025", ids_after)
            self.assertIn("广东省最新青赔标准", cat.load_skill_body("guangdong-land-2025"))
            gd_ref = json.loads(cat.load_reference("guangdong-land-2025", "gd2025_rates.json"))
            self.assertEqual(gd_ref["province"], "广东")

    def test_skills_integrated_with_domain_mcp_server_queries(self):
        """验证 12 套技能声明的 required_mcp_tools 与 tizi.mcp.domain_server 13 只读工具 100% 闭环联动。"""
        cat = get_skill_catalog()
        srv: DomainMcpServer = get_domain_mcp_server()
        tools = srv.list_tools()
        self.assertEqual(len(tools), 13)
        tool_names = {t["name"] for t in tools}

        # 全部 13 工具必须为严格只读注解
        for t in tools:
            ann = t.get("annotations") or {}
            self.assertTrue(ann.get("readOnlyHint"), f"工具 {t['name']} 必须 readOnlyHint=True")
            self.assertFalse(ann.get("destructiveHint", True), f"工具 {t['name']} 必须 destructiveHint=False")
            self.assertFalse(ann.get("openWorldHint", True), f"工具 {t['name']} 必须 openWorldHint=False")

        # 校验 12 套 SKILL.md 声明的 required_mcp_tools 100% 对应真实注册工具
        prefix = "mcp__powercosting_domain__"
        for sk in cat.list_skills():
            for qname in sk.required_mcp_tools:
                self.assertTrue(qname.startswith(prefix), f"{sk.id} 工具前缀异常：{qname}")
                raw_name = qname[len(prefix):]
                self.assertIn(raw_name, tool_names, f"{sk.id} 引用了不存在的领域 MCP 工具：{raw_name}")

        # 场景联动 1：yunnan-land-acquisition-2021 与 aux_rules_get 数据一致性核验（<50ms）
        yn_skill_ref = json.loads(
            cat.load_reference("yunnan-land-acquisition-2021", "yn2021_quota_indicators.json")
        )
        t0 = time.perf_counter()
        yn_mcp = srv.call_tool("aux_rules_get", {"section": "yunnan_2021", "voltage_level": "220kV"})
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        self.assertLess(elapsed_ms, 50.0, f"进程内直调耗时超 50ms：{elapsed_ms:.2f}ms")
        self.assertAlmostEqual(
            yn_mcp["rules"]["filtered_voltage"]["table_2_1_temp_mu"],
            yn_skill_ref["table_2_1_temp_mu"]["220kV"],
            places=2,
        )
        self.assertTrue(yn_mcp.get("provenance"))

        # 场景联动 2：power-line-tizi-audit 查 CHK-13 校验口径
        chk13 = srv.call_tool("aux_rules_get", {"chk_code": "CHK-13"})
        self.assertTrue(chk13.get("found"))
        self.assertEqual(chk13["rules"]["code"], "CHK-13")
        self.assertTrue(chk13.get("provenance"))

        # 场景联动 3：power-quota-price-mapping 查定额基价、损耗率、税口径与线密度单重
        bp_res = srv.call_tool("quota_lookup_base_price", {"keyword": "工字钢"})
        self.assertTrue(bp_res.get("provenance"))
        loss_res = srv.call_tool("quota_lookup_loss_rate", {"material_type": "导线"})
        self.assertTrue(loss_res.get("provenance"))
        tax_res = srv.call_tool(
            "price_calc_comparable",
            {"entry": {"price": 5650, "tax": "含税", "tax_rate": 13, "unit": "t"}, "cost_unit": "t", "cost_tax": "除税"},
        )
        self.assertTrue(tax_res.get("ok"))
        self.assertTrue(tax_res.get("provenance"))

        kg_wt = srv.call_tool(
            "kg_calc_unit_weight",
            {"name": "钢芯铝绞线", "spec": "JL/G1A-240/30", "qty": 10.0, "unit": "km"},
        )
        self.assertTrue(kg_wt.get("provenance"))

    def test_integration_feature_flags_control_skills_and_token_budget(self):
        """验证 rules.aux_20261208.yaml integrations.skills 特性开关与 Token 上限配置真实生效。"""
        from tizi import aux_rules

        cat = SkillCatalog(skills_dir=DEFAULT_SKILLS_DIR)
        self.assertEqual(len(cat.list_skills()), 12)

        # 1) enable_skill_md=False -> list_skills() 返回 []，build_discovery_prompt() 返回 ""
        rules_off_1 = {"integrations": {"enable_skill_md": False, "skills": {"enabled": True, "max_discovery_tokens_per_skill": 100}}}
        with mock.patch.object(aux_rules, "load_aux_rules", return_value=rules_off_1):
            self.assertEqual(cat.list_skills(), [])
            self.assertEqual(cat.build_discovery_prompt(), "")
            self.assertEqual(cat.match_skills("云南2021 永久占地"), [])

        # 2) skills.enabled=False -> 同样关闭
        rules_off_2 = {"integrations": {"enable_skill_md": True, "skills": {"enabled": False, "max_discovery_tokens_per_skill": 100}}}
        with mock.patch.object(aux_rules, "load_aux_rules", return_value=rules_off_2):
            self.assertEqual(cat.list_skills(), [])
            self.assertEqual(cat.build_discovery_prompt(), "")

        # 3) 动态收紧单技能预算至最大摘要数 - 1 -> 超预算技能自动拒载
        tight_cap = max(s.summary_tokens for s in cat.list_skills()) - 1
        rules_tight = {"integrations": {"enable_skill_md": True, "skills": {"enabled": True, "max_discovery_tokens_per_skill": tight_cap}}}
        with mock.patch.object(aux_rules, "load_aux_rules", return_value=rules_tight):
            tight_skills = cat.list_skills()
            self.assertTrue(all(s.summary_tokens <= tight_cap for s in tight_skills))
            self.assertLess(len(tight_skills), 12)
            self.assertTrue(
                any(v.get("reason") == "stage1_token_budget_exceeded" for v in cat.rejected_skills.values())
            )

        # 恢复默认开关后自动恢复全量 12 套技能
        self.assertEqual(len(cat.list_skills()), 12)

    def test_runtime_auto_mount_domain_mcp_to_tizi_and_server_registries(self):
        """验证 13 个电力造价只读 MCP 工具已自动挂载至提资 ToolRegistry 与平台 server.cost_tools Agent Registry。"""
        if sys.version_info < (3, 12):
            self.skipTest("全量导入 tizi.tools / server 需 Python 3.12+ 完整运行环境")
        import server as app
        from tizi.tools import list_registered_tools

        tizi_tools = list_registered_tools()
        tizi_names = {t["name"] for t in tizi_tools}
        domain_in_tizi = {n for n in tizi_names if n.startswith("mcp__powercosting_domain__")}
        self.assertEqual(len(domain_in_tizi), 13)
        self.assertIn("mcp__powercosting_domain__aux_rules_get", domain_in_tizi)
        self.assertIn("mcp__powercosting_domain__price_calc_comparable", domain_in_tizi)

        ctx = {
            "question": "查定额",
            "dataset": None,
            "rows": [],
            "refs": [],
            "previous": None,
            "project": "",
            "covers": {},
            "read": [],
            "cited": {},
            "web": [],
            "kb": {},
            "qa": None,
            "kinds": set(),
            "searches": 0,
            "fetched": 0,
            "admin": True,
            "user": "admin",
            "notes": [],
            "edits": [],
            "undone": [],
            "files": [],
            "open": None,
        }
        reg = app.cost_tools(ctx, {"api_key": "", "web_search": False})
        mcp_agent_tools = [t for t in reg.tools() if t.source == "mcp:powercosting_domain"]
        self.assertEqual(len(mcp_agent_tools), 13)
        self.assertTrue(all(t.read_only for t in mcp_agent_tools))

    def test_runtime_tizi_chat_driver_domain_mcp_and_skill_queries_offline(self):
        """验证提资对话框在完全离线状态下即可直连 13 个只读 MCP 工具与 12 套 SKILL.md 响应造价问答。"""
        if sys.version_info < (3, 12):
            self.skipTest("导入 tizi.api.chat_driver 需 Python 3.12+ 完整运行环境")
        from tizi.api.chat_driver import _try_answer_with_domain_mcp_and_skills

        r_cat = _try_answer_with_domain_mcp_and_skills("有哪些领域技能和 MCP 工具")
        self.assertIsNotNone(r_cat)
        self.assertIn("power-line-tizi-audit", r_cat["answer"])
        self.assertIn("13 工具", r_cat["answer"])

        r_chk = _try_answer_with_domain_mcp_and_skills("解释一下 CHK-12 为什么阻断导出")
        self.assertIsNotNone(r_chk)
        self.assertIn("≤ 100%", r_chk["answer"])
        self.assertIn("aux_rules_get", r_chk["used_mcp"])

        r_tax_ok = _try_answer_with_domain_mcp_and_skills("含税 5650 按 13% 算除税价")
        self.assertIsNotNone(r_tax_ok)
        self.assertIn("5000", r_tax_ok["answer"])

        r_tax_blk = _try_answer_with_domain_mcp_and_skills("含税 5650 转除税")
        self.assertIsNotNone(r_tax_blk)
        self.assertIn("防混算拦截", r_tax_blk["answer"])

        r_quota = _try_answer_with_domain_mcp_and_skills("查定额基价 工字钢")
        self.assertIsNotNone(r_quota)
        self.assertIn("定额基价查询", r_quota["answer"])

        r_yn = _try_answer_with_domain_mcp_and_skills("云南2021征地清理费怎么算")
        self.assertIsNotNone(r_yn)
        self.assertIn("yunnan-land-acquisition-2021", r_yn["used_skills"])

        # 端到端走完整 handle_tizi_chat（经 plan_chat 意图路由），确认“含税 5650 按 13% 换算除税价”不被误判为 edit
        from tizi.api.chat_driver import handle_tizi_chat

        class _DummyJob:
            folder = ""
            running = False
            status = "idle"
            pipe = None

        msgs: list[tuple[str, str]] = []
        res_e2e = handle_tizi_chat(
            _DummyJob(),
            "含税 5650 按 13% 换算除税价",
            message_cb=lambda txt, role="assistant", **_kw: msgs.append((role, txt)),
            persist_cb=lambda: None,
            sync_state_cb=lambda _s: None,
        )
        self.assertTrue(res_e2e.get("ok"))
        self.assertEqual(res_e2e.get("intent"), "domain_mcp_tax")
        self.assertIn("5000", res_e2e.get("answer") or "")

    def test_runtime_skill_context_auto_injected_into_llm_diagnose_and_chat_edit(self):
        """验证 N4-D 归因诊断与 AI 对话改表均自动注入 SKILL.md Stage 1 索引 + 命中 Stage 2 SOP 正文。"""
        if sys.version_info < (3, 12):
            self.skipTest("导入 llm_semantic / chat_table_edit 需 Python 3.12+ 完整运行环境")
        from tizi.skills.loader import build_skill_context_for_prompt
        from tizi.store import ProjectTiziStore
        from tizi.tools.chat_table_edit import llm_plan_table_edit
        from tizi.tools.llm_semantic import llm_diagnose_discrepancies

        sk_ctx = build_skill_context_for_prompt("请核对基础库 HRB500 钢筋守恒", sheet_name="基础库", chk_codes=["CHK-08"])
        self.assertEqual(sk_ctx["stage1_count"], 12)
        self.assertIn("foundation-detail-reconcile", sk_ctx["matched_skill_ids"])
        self.assertIn("已激活领域技能 SOP", sk_ctx["prompt_block"])

        captured_prompts: list[str] = []

        class _StubGateway:
            text_configured = True

            def call_text_json(self, *, system_prompt, user_prompt, **kwargs):
                captured_prompts.append(system_prompt)
                if "llm_chk_diagnose" in str(kwargs.get("prompt_version") or ""):
                    return ({"overall_summary": "测试归因", "diagnoses": []}, {"total_tokens": 10})
                return ({"op": "clarify", "clarify_question": "测试澄清"}, {"total_tokens": 10})

        gw = _StubGateway()
        d_res = llm_diagnose_discrepancies(
            checks=[{"code": "CHK-12", "name": "地形比例横向闭合校验", "ok": False}],
            context={},
            gateway=gw,
        )
        self.assertTrue(d_res.ok)
        self.assertIn("power-line-tizi-audit", d_res.data.get("used_skills") or [])
        self.assertIn("已激活领域技能 SOP", captured_prompts[-1])

        store = ProjectTiziStore()
        e_res = llm_plan_table_edit(
            user_text="按云南2021征地清理费口径检查勘测信息一览表永久占地",
            ui_context={"active_sheet": "勘测信息一览表"},
            store=store,
            gateway=gw,
        )
        self.assertTrue(e_res.ok)
        self.assertIn("yunnan-land-acquisition-2021", captured_prompts[-1])

    def test_runtime_pipeline_parse_cad_source_to_rows_native_dxf(self):
        """验证 Pipeline.parse_cad_source_to_rows 可直接消费原生 ASCII DXF 散碎线段表输出标准行。"""
        if sys.version_info < (3, 12):
            self.skipTest("导入 tizi.pipeline 需 Python 3.12+ 完整运行环境")
        from tizi.pipeline import Pipeline

        sample_dxf = "\n".join([
            "0", "SECTION", "2", "ENTITIES",
            "0", "LINE", "8", "T", "10", "0", "20", "0", "11", "200", "21", "0",
            "0", "LINE", "8", "T", "10", "0", "20", "20", "11", "200", "21", "20",
            "0", "LINE", "8", "T", "10", "0", "20", "40", "11", "200", "21", "40",
            "0", "LINE", "8", "T", "10", "0", "20", "0", "11", "0", "21", "40",
            "0", "LINE", "8", "T", "10", "100", "20", "0", "11", "100", "21", "40",
            "0", "LINE", "8", "T", "10", "200", "20", "0", "11", "200", "21", "40",
            "0", "TEXT", "8", "T", "10", "10", "20", "28", "40", "3.5", "1", "塔号",
            "0", "TEXT", "8", "T", "10", "110", "20", "28", "40", "3.5", "1", "钢筋型号",
            "0", "TEXT", "8", "T", "10", "10", "20", "8", "40", "3.5", "1", "N1",
            "0", "TEXT", "8", "T", "10", "110", "20", "8", "40", "3.5", "1", "%%13218@200",
            "0", "ENDSEC", "0", "EOF",
        ])
        with tempfile.TemporaryDirectory() as td:
            dxf_path = Path(td) / "tower_cad.dxf"
            dxf_path.write_text(sample_dxf, encoding="utf-8")
            layout = {"columns": [{"key": "塔号"}, {"key": "钢筋型号"}]}
            rows = Pipeline.parse_cad_source_to_rows(dxf_path, layout)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["cells"]["塔号"], "N1")
            self.assertEqual(rows[0]["cells"]["钢筋型号"], "HRB400 18@200")
            self.assertEqual(rows[0]["engine"], "cad_dxf")

    def test_runtime_workbuddy_activity_trace_in_chat_and_n4_validate(self):
        """验证 WorkBuddy 风格透明执行轨迹：对话气泡透传 tizi_trace 且 N4 校验发出实时 MCP/SKILL activity 事件。"""
        if sys.version_info < (3, 12):
            self.skipTest("导入 tizi.api.chat_driver / n4_validate 需 Python 3.12+ 完整运行环境")
        from tizi.api.chat_driver import handle_tizi_chat
        from tizi.harness.workspace import TiziWorkspace
        from tizi.nodes import NodeContext
        from tizi.nodes.n4_validate import make_n4_validate
        from tizi.store import ProjectTiziStore

        class _DummyJob:
            folder = ""
            running = False
            status = "idle"
            pipe = None

        captured_msgs: list[dict] = []

        def _msg_cb(txt, role="assistant", **extra):
            captured_msgs.append({"role": role, "text": txt, **extra})

        res = handle_tizi_chat(
            _DummyJob(),
            "解释一下 CHK-12 为什么阻断导出",
            message_cb=_msg_cb,
            persist_cb=lambda: None,
            sync_state_cb=lambda _s: None,
        )
        self.assertTrue(res.get("ok"))
        traces = res.get("tizi_trace") or []
        self.assertGreaterEqual(len(traces), 2)
        cats = {t.get("category") for t in traces}
        self.assertIn("mcp", cats)
        self.assertIn("skill", cats)
        assistant_msg = [m for m in captured_msgs if m["role"] == "assistant"][-1]
        self.assertEqual(len(assistant_msg.get("tizi_trace") or []), len(traces))

        # 验证 N4 节点遇到异常 CHK 时真实向前端流发出 mcp + skill 两类 activity 轨迹事件
        emitted: list[tuple[str, dict]] = []
        with tempfile.TemporaryDirectory() as td:
            ws = TiziWorkspace(td, session_id="wb_trace_test")
            store = ProjectTiziStore()

            class _FakePipe:
                def __init__(self):
                    self.store = store
                    self.workbook_checks = [
                        {"code": "CHK-12", "name": "地形比例横向闭合校验", "ok": False, "kind": "normal"},
                    ]

                def step5_validate(self):
                    return self.workbook_checks

                def recompute_workbook_checks(self):
                    return self.workbook_checks

            ctx = NodeContext(
                workspace=ws,
                folder=td,
                pipeline=_FakePipe(),
                store=store,
                emit_cb=lambda kind, payload: emitted.append((kind, payload)),
            )
            node_fn = make_n4_validate(ctx)
            node_fn({"revisit_round": 0})
            act_evs = [p for k, p in emitted if k == "activity"]
            act_cats = {p.get("category") for p in act_evs}
            self.assertIn("mcp", act_cats)
            self.assertIn("skill", act_cats)
            self.assertTrue(any(p.get("target") == "aux_rules_get" for p in act_evs))

        # 确认前端 WorkBuddy 轨迹渲染器钩子完整
        repo_root = Path(__file__).resolve().parents[2]
        idx_js = (repo_root / "static" / "tizi" / "index.js").read_text(encoding="utf-8")
        sc_js = (repo_root / "static" / "tizi" / "stream-card.js").read_text(encoding="utf-8")
        self.assertIn("renderWorkBuddyChatTrace", idx_js)
        self.assertIn("tizi_trace", idx_js)
        self.assertIn("kind === 'activity'", sc_js)
        self.assertIn("技能、MCP 与解析引擎调用轨迹", sc_js)


if __name__ == "__main__":
    unittest.main()
