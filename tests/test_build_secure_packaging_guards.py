# -*- coding: utf-8 -*-
"""build_secure.py 打包合规守卫与开源协议红灯门禁单元测试（覆盖 KPI-12/15/18）。
同时兼容 unittest (power_ai Python 3.13) 与 pytest (Python 3.11)。
"""
from __future__ import annotations

import ast
import re
import sys
import unittest
from pathlib import Path

import yaml

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import build_secure

# 商用闭源软件绝对禁止的 GPLv3 / AGPL-3.0 / LGPL-2.1(主包) / 非商用权重红灯依赖
FORBIDDEN_RED_LIGHT_PACKAGES = {
    "docxtpl",
    "python-docx-template",
    "libredwg",
    "pylibredwg",
    "yoloplan",
    "ultralytics",
    "marker",
    "marker-pdf",
    "camelot",
    "camelot-py",
    "ghostscript",
    "monkeyocr",
    "mineru",
    "magic-pdf",
}


class TestBuildSecurePackagingGuards(unittest.TestCase):
    def test_build_secure_excludes_unmodified_and_zero_py_assertions_intact(self):
        self.assertEqual(build_secure.EXCLUDES, ["pandas", "numpy", "matplotlib", "scipy"])

        src = (_REPO_ROOT / "build_secure.py").read_text(encoding="utf-8")
        self.assertIn("not entry[0].lower().endswith(('.py', '.pyi'))", src)
        self.assertIn("other_py = sorted(str(p.relative_to(app)) for p in app.rglob('*.py'))", src)
        self.assertIn("if other_py:", src)

    def test_build_secure_own_modules_covers_tizi_recursively_without_polluting_worker(self):
        mods = build_secure.own_modules(build_secure.APP_ROOTS)
        for expected in ("desktop", "server", "tizi", "tizi.report_docx", "tizi.api.routes", "tizi.tools.report_export", "tizi.store"):
            self.assertIn(expected, mods)

        for m in mods:
            self.assertNotIn("__pycache__", m)
            self.assertNotIn(".defaults.", m)
            self.assertFalse(m.split(".")[-1].startswith("test_"))

        worker_mods = build_secure.own_modules(["custom_skills.py"])
        self.assertIn("custom_skills", worker_mods)
        self.assertFalse(any(m == "tizi" or m.startswith("tizi.") for m in worker_mods))

    def test_build_secure_tizi_defaults_datas_includes_assets_and_zero_py_files(self):
        datas = build_secure.collect_tizi_defaults_datas()
        self.assertGreater(len(datas), 0)
        src_paths = [Path(src) for src, _dest in datas]
        names = {p.name for p in src_paths}

        self.assertIn("tizi_audit_report_template.docx", names)
        self.assertIn("line_tizi_template.xlsx", names)
        self.assertIn("rules.aux_20261208.yaml", names)

        for p in src_paths:
            self.assertNotIn(p.suffix.lower(), (".py", ".pyi", ".pyc", ".pyo"), f"发现违规源码混入 datas: {p}")

    def test_tizi_defaults_and_skills_directory_contain_zero_py_files(self):
        defaults_dir = _REPO_ROOT / "tizi" / "defaults"
        self.assertTrue(defaults_dir.is_dir())
        bad_files = [
            str(p.relative_to(_REPO_ROOT))
            for p in defaults_dir.rglob("*")
            if p.is_file() and p.suffix.lower() in (".py", ".pyi", ".pyc", ".pyo")
        ]
        self.assertEqual(bad_files, [], f"tizi/defaults/ 下严禁存在任何 Python 源码/字节码文件：{bad_files}")

        skills_dir = defaults_dir / "skills"
        if skills_dir.is_dir():
            bad_skill_py = [
                str(p.relative_to(_REPO_ROOT))
                for p in skills_dir.rglob("*")
                if p.is_file() and p.suffix.lower() in (".py", ".pyi", ".pyc", ".pyo")
            ]
            self.assertEqual(bad_skill_py, [], f"tizi/defaults/skills/ 必须严格零 .py 文件：{bad_skill_py}")

    def test_requirements_and_source_imports_pass_open_source_license_red_light_gate(self):
        req_path = _REPO_ROOT / "requirements.txt"
        req_text = req_path.read_text(encoding="utf-8")
        pkg_names = []
        for raw_line in req_text.splitlines():
            line = raw_line.split("#", 1)[0].strip()
            if not line:
                continue
            m = re.match(r"^([A-Za-z0-9_.-]+)", line)
            if m:
                pkg_names.append(m.group(1).lower())

        self.assertIn("pdfplumber", pkg_names, "requirements.txt 缺少 pdfplumber>=0.11,<1")
        violations = sorted(set(pkg_names) & FORBIDDEN_RED_LIGHT_PACKAGES)
        self.assertEqual(violations, [], f"requirements.txt 命中开源协议红灯依赖：{violations}")

        forbidden_import_roots = {
            "docxtpl", "libredwg", "pylibredwg", "yoloplan",
            "ultralytics", "camelot", "marker", "monkeyocr", "mineru",
        }
        import_violations = []
        scan_files = list(_REPO_ROOT.glob("*.py")) + list((_REPO_ROOT / "tizi").rglob("*.py"))
        for fp in scan_files:
            if "__pycache__" in fp.parts or "cache" in fp.parts or fp.name.startswith("test_"):
                continue
            try:
                tree = ast.parse(fp.read_text(encoding="utf-8"))
            except SyntaxError:
                continue
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        root_mod = alias.name.split(".")[0].lower()
                        if root_mod in forbidden_import_roots:
                            import_violations.append(f"{fp.relative_to(_REPO_ROOT)}:{node.lineno} import {alias.name}")
                elif isinstance(node, ast.ImportFrom) and node.module:
                    root_mod = node.module.split(".")[0].lower()
                    if root_mod in forbidden_import_roots:
                        import_violations.append(f"{fp.relative_to(_REPO_ROOT)}:{node.lineno} from {node.module}")
        self.assertEqual(import_violations, [], f"源码命中开源协议红灯导入：{import_violations}")

    def test_rules_yaml_integrations_feature_flags_and_static_ui_hooks(self):
        yaml_path = _REPO_ROOT / "tizi" / "defaults" / "config" / "rules.aux_20261208.yaml"
        cfg = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
        integ = cfg.get("integrations")
        self.assertIsInstance(integ, dict, "rules.aux_20261208.yaml 缺少 integrations 特性开关段")
        for flag in (
            "enable_mcp_bridge",
            "enable_rapid_onnx",
            "enable_pp_structure_v3",
            "enable_cad_dxf",
            "enable_skill_md",
            "offline_strict_mode",
        ):
            self.assertIn(flag, integ, f"integrations 缺少开关：{flag}")
            self.assertIsInstance(integ[flag], bool)
        self.assertTrue(integ["offline_strict_mode"])

        idx_js = (_REPO_ROOT / "static" / "tizi" / "index.js").read_text(encoding="utf-8")
        grid_js = (_REPO_ROOT / "static" / "tizi" / "sheet-grid.js").read_text(encoding="utf-8")
        skills_js = (_REPO_ROOT / "static" / "skills-ui.js").read_text(encoding="utf-8")
        index_html = (_REPO_ROOT / "static" / "index.html").read_text(encoding="utf-8")
        for token in (
            "engines/status",
            "mcp/servers",
            "report/docx",
            "skills/catalog",
            "tiziEngineStatusBadge",
            "openSkillStudio('tizi_ext'",
            "rapid_onnx_wired",
            "rapid_onnx_slanet",
            "rapid_onnx_slaneXt",
            "pdf_vector_grid",
            "pdf_plumber",
            "cad_dxf",
        ):
            self.assertIn(token, idx_js, f"static/tizi/index.js 缺少增量交互标识：{token}")
        for token in (
            "engines/status",
            "mcp/servers",
            "mcp/health",
            "mcp/toggle",
            "skills/catalog",
            "cad/detect-oda",
            "blocked_tamper",
            "tiziExtPane",
            "tiziExtNavList",
        ):
            self.assertIn(token, skills_js, f"static/skills-ui.js 缺少统一迁移交互标识：{token}")
        self.assertIn("id=\"tiziExtNavList\"", index_html)
        self.assertIn("id=\"tiziExtPane\"", index_html)
        self.assertIn("tiziExportWordAuditBtn", grid_js)


if __name__ == "__main__":
    unittest.main(verbosity=2)
