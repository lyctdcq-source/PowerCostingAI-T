"""提资对话的语义规划、目录交接和导出授权回归。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from tizi.api.chat_driver import handle_tizi_chat
from tizi.api.chat_plan import plan_chat
from tizi.harness.gateway import VlmGateway
from tizi.harness.workspace import TiziWorkspace
from tizi.tools.excel_export import DRAFT_FILE, FORMAL_FILES


class ChatWorkflowTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name) / "图纸"
        self.folder.mkdir()
        workspace = TiziWorkspace(Path(temporary.name) / "job")
        self.job = SimpleNamespace(folder=str(self.folder), pipe=None, running=False, status="idle", workspace=workspace,
                                   summary_state=Mock(return_value={"status": "ready"}), run_harness_graph=Mock(),
                                   export_files=Mock(), get_review_queue=Mock(return_value={}), open_folder=Mock())
        self.messages = []
        self.synced = []

    def chat(self, text, model=None, **callbacks):
        return handle_tizi_chat(
            self.job, text, message_cb=lambda content, role="assistant", **extra:
            self.messages.append({"text": content, "role": role, **extra}),
            sync_state_cb=self.synced.append, persist_cb=lambda: None, model=model, **callbacks,
        )

    def test_model_can_open_shared_folder_selector_without_using_model_paths(self):
        self.job.folder = ""
        model = Mock(return_value={"action": "bind_folder", "folder": r"D:\generated"})
        result = self.chat("我想换一套图纸做", model, recent=[{"role": "user", "text": r'打开 "E:\private"'}])
        self.assertEqual(result["intent"], "choose_folder")
        self.assertEqual(result["planned_by"], "model")
        self.assertEqual(self.messages[-1]["tizi_actions"][0]["kind"], "choose_folder")
        self.assertNotIn("private", model.call_args.args[0])
        self.job.open_folder.assert_not_called()

    def test_binding_explicit_directory_uses_selected_session(self):
        new_job = SimpleNamespace(open_folder=Mock(return_value={"folder": str(self.folder)}))
        activate = Mock(return_value=new_job)
        model = Mock(side_effect=AssertionError("明确的本地路径无需发送给模型"))
        result = self.chat(f'打开图纸目录 "{self.folder}"', model, folder_job_cb=activate)
        self.assertEqual(result["intent"], "bind_folder")
        activate.assert_called_once_with(str(self.folder))
        new_job.open_folder.assert_called_once_with(str(self.folder))
        self.job.open_folder.assert_not_called()

    def test_model_can_start_existing_graph_with_natural_language(self):
        model = Mock(return_value={"action": "start"})
        self.job.run_harness_graph.return_value = {"run_id": "extract-01"}
        result = self.chat("用这套施工图把工程量提出来", model)
        self.assertEqual(result["intent"], "start_harness")
        self.assertTrue(result["stream"])
        self.assertEqual(result["planned_by"], "model")
        self.assertTrue(self.job.run_harness_graph.call_args.kwargs["hitl_required"])

    def _with_results(self):
        store = SimpleNamespace(
            get_sheet=lambda name: {"rows": [{}]},
            sheet_summaries=lambda: [{"name": "杆塔明细表", "rows": 1}],
        )
        self.job.pipe = SimpleNamespace(store=store)

    def test_model_export_draft_attaches_only_draft_download(self):
        self._with_results()
        self.job.export_files.return_value = {"ok": True, "exports": [
            {"name": DRAFT_FILE, "display_name": "工作草稿.xlsx"},
            {"name": FORMAL_FILES[0], "display_name": "标准版.xlsx"},
        ]}
        result = self.chat("发我一个可以先核对的版本", Mock(return_value={"action": "export_draft"}))
        self.job.export_files.assert_called_once_with(mode="draft")
        self.assertEqual(result["intent"], "export_draft")
        self.assertEqual(self.messages[-1]["tizi_actions"],
                         [{"kind": "download", "file": DRAFT_FILE, "label": "工作草稿.xlsx"}])

    def test_approval_is_explicit_and_questions_do_not_export(self):
        self._with_results()
        self.job.status = "paused_hitl"
        self.job.resume_hitl = Mock(return_value={"graph": {"status": "done"}, "exports": []})
        forced = Mock(return_value={"action": "export_formal", "approve_export": True})
        self.assertEqual(self.chat("正式提资单怎么用？", forced)["intent"], "help")
        self.assertEqual(self.chat("不要先导出正式版", forced)["intent"], "reply")
        self.assertEqual(self.chat("把审过的正式提资单给我", forced)["intent"], "need_approval")
        self.assertEqual(self.chat("有个结果要处理", Mock(return_value={"action": "approve"}))["intent"], "help")
        self.job.export_files.assert_not_called()
        self.job.resume_hitl.assert_not_called()
        self.assertEqual(self.chat("确认并导出", forced)["intent"], "resume_hitl")
        self.assertTrue(self.job.resume_hitl.call_args.kwargs["approve_export"])

    def test_folder_and_extract_in_one_request_and_offline_next_step(self):
        context = {"running": False, "status": "idle", "has_folder": False, "has_results": False}
        plan = plan_chat("选一下图纸目录，然后开始提资", context,
                         model=lambda _: {"action": "choose_folder", "start_after_folder": True})
        self.assertTrue(plan.start_after_folder)
        self.assertEqual(plan_chat("继续", context).action, "choose_folder")
        context["has_folder"] = True
        self.assertEqual(plan_chat("继续", context).action, "start")

    def test_shared_text_model_settings_do_not_enable_unconfigured_vision(self):
        gateway = VlmGateway.from_settings({"llm_endpoint": "https://example.invalid/v1", "llm_model": "shared-model",
                                            "llm_api_key": "example", "model": "vision-model"})
        self.assertEqual(gateway.llm_model, "shared-model")
        self.assertTrue(gateway.text_configured)
        self.assertFalse(gateway.configured)
        self.assertEqual(gateway.model, "")

    def test_dialog_model_settings_strictly_follow_selected_profile_without_env_or_placeholder_leak(self):
        import os
        from unittest.mock import patch
        import server as app

        orig_config = dict(app.CONFIG)
        orig_vision = dict(app.VISION)
        orig_profiles = {k: dict(v) for k, v in app.MODEL_PROFILES.items()}
        try:
            app.VISION.update(base_url="", model="qwen3.8-max", api_key="")
            for prof in app.MODEL_PROFILES.values():
                prof["api_key"] = ""
            app.CONFIG.update(profile="deepseek", base_url="https://api.deepseek.com", model="deepseek-flash", api_key="")

            with patch.dict(os.environ, {
                "TIZI_VLM_ENDPOINT": "https://api.deepseek.com/chat/completions",
                "TIZI_VLM_MODEL": "deepseek-flash",
                "TIZI_VLM_API_KEY": "env-leak-key",
                "TIZI_LLM_ENDPOINT": "https://api.deepseek.com/chat/completions",
                "TIZI_LLM_MODEL": "deepseek-flash",
                "TIZI_LLM_API_KEY": "env-leak-key",
            }):
                # 1) 对话框未设置密钥时，绝不偷读 .env/环境变量，也不透传默认占位名 qwen3.8-max
                gw_unconf = VlmGateway.from_settings(app.tizi_model_settings())
                self.assertFalse(gw_unconf.configured)
                self.assertFalse(gw_unconf.text_configured)
                self.assertEqual(gw_unconf.model, "")
                self.assertEqual(gw_unconf.llm_model, "")

                # 2) 在默认 deepseek 无密钥时，给 Kimi-K3 保存 API Key 应自动切换并激活 Kimi-K3
                app.save_profile({"id": "kimi", "api_key": "sk-dialog-kimi"})
                gw_auto = VlmGateway.from_settings(app.tizi_model_settings())
                ms_auto = app.tizi_model_settings()
                gw_auto = VlmGateway.from_settings(ms_auto)
                self.assertTrue(gw_auto.text_configured)
                # Kimi-K3 属原生多模态模型：默认复用开启时自动复用其视觉通道
                self.assertTrue(gw_auto.configured)
                self.assertEqual(ms_auto.get("vision_source"), "active_multimodal")
                self.assertEqual(gw_auto.model, "kimi-k3")
                self.assertEqual(app.CONFIG.get("profile"), "kimi")
                self.assertEqual(gw_auto.llm_model, "kimi-k3")
                self.assertEqual(gw_auto.llm_label, "Kimi-K3")

                # 3) 再给 DeepSeek-V4.1-Flash 填密钥并显式切换后，立即切回 deepseek-flash（原生多模态，默认复用 VLM）
                app.save_profile({"id": "deepseek", "api_key": "sk-dialog-ds"})
                app.select_profile("deepseek")
                ms_ds = app.tizi_model_settings()
                gw_ds = VlmGateway.from_settings(ms_ds)
                self.assertTrue(gw_ds.text_configured)
                self.assertTrue(gw_ds.configured)
                self.assertEqual(ms_ds.get("vision_source"), "active_multimodal")
                self.assertEqual(gw_ds.llm_model, "deepseek-flash")
                self.assertEqual(gw_ds.llm_label, "DeepSeek-V4.1-Flash")
                self.assertEqual(gw_ds.model, "deepseek-flash")

                # 3b) 关闭复用开关后，不再自动启用 VLM
                app.VISION["reuse_active_multimodal"] = False
                gw_ds_off = VlmGateway.from_settings(app.tizi_model_settings())
                self.assertTrue(gw_ds_off.text_configured)
                self.assertFalse(gw_ds_off.configured)
                self.assertEqual(gw_ds_off.model, "")
                app.VISION["reuse_active_multimodal"] = True

                # 4) 仅当独立视觉模型完整配置后才启用 VLM
                app.VISION.update(base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
                                  model="qwen-vl-max", api_key="sk-vis")
                gw_vis = VlmGateway.from_settings(app.tizi_model_settings())
                self.assertTrue(gw_vis.configured)
                self.assertEqual(gw_vis.model, "qwen-vl-max")
                self.assertEqual(gw_vis.llm_model, "deepseek-flash")
        finally:
            app.CONFIG.clear()
            app.CONFIG.update(orig_config)
            app.VISION.clear()
            app.VISION.update(orig_vision)
            for k, v in orig_profiles.items():
                app.MODEL_PROFILES[k].clear()
                app.MODEL_PROFILES[k].update(v)

    def test_require_model_gate_blocks_start_until_dialog_model_configured(self):
        self.job.model_gateway = Mock(return_value=VlmGateway(allow_env_fallback=False))
        res_blocked = handle_tizi_chat(
            self.job, "开始提资",
            message_cb=lambda content, role="assistant", **extra: self.messages.append({"text": content, "role": role, **extra}),
            sync_state_cb=self.synced.append,
            persist_cb=lambda: None,
            require_model=True,
        )
        self.assertFalse(res_blocked["ok"])
        self.assertEqual(res_blocked["intent"], "need_model")
        self.assertEqual(self.messages[-1]["tizi_actions"], [{"kind": "open_model_settings"}])
        self.job.run_harness_graph.assert_not_called()

        # 配置对话框模型后放行启动，并播报当前对话框模型名
        self.job.model_gateway = Mock(return_value=VlmGateway(
            llm_endpoint="https://api.deepseek.com",
            llm_model="deepseek-flash",
            llm_api_key="sk-ok",
            llm_label="DeepSeek-V4.1-Flash",
            allow_env_fallback=False,
        ))
        self.job.run_harness_graph.return_value = {"run_id": "extract-02"}
        res_ok = handle_tizi_chat(
            self.job, "开始提资",
            message_cb=lambda content, role="assistant", **extra: self.messages.append({"text": content, "role": role, **extra}),
            sync_state_cb=self.synced.append,
            persist_cb=lambda: None,
            require_model=True,
        )
        self.assertTrue(res_ok["ok"])
        self.assertEqual(res_ok["intent"], "start_harness")
        self.assertIn("DeepSeek-V4.1-Flash", self.messages[-1]["text"])
        self.job.run_harness_graph.assert_called_once()

    def test_vlm_schema_falls_back_to_dialog_text_model_and_http_400_does_not_retry(self):
        import pymupdf
        from unittest.mock import patch
        from tizi.tools.vlm_schema import vlm_learn_layout_schema

        with TemporaryDirectory() as td:
            pdf_p = Path(td) / "alien_table.pdf"
            doc = pymupdf.open()
            pg = doc.new_page(width=700, height=500)
            xs = [40, 140, 260, 380, 500, 620]
            ys = [40, 70, 100, 130, 160, 190]
            for y in ys:
                pg.draw_line((xs[0], y), (xs[-1], y))
            for x in xs:
                pg.draw_line((x, ys[0]), (x, ys[-1]))
            rows = [
                ["编号", "异院杆标", "型式代号", "呼高标称", "单基耗钢"],
                ["1", "J1", "2E1Y7-J2", "30", "16.5"],
                ["2", "J2", "2E1Y7-J4", "33", "19.2"],
                ["3", "Z1", "2E1Y7-Z2", "36", "14.8"],
                ["4", "Z2", "2E1Y7-Z3", "39", "15.6"],
            ]
            for r_i, row in enumerate(rows):
                for c_i, val in enumerate(row):
                    pg.insert_text((xs[c_i] + 6, ys[r_i] + 20), val, fontsize=10, fontname="china-s")
            doc.save(str(pdf_p))
            doc.close()

            text_calls = []

            def _mock_text(ver, sys_p, usr_p):
                text_calls.append(ver)
                return {
                    "institute_hint": "异院测试",
                    "column_mapping": {"1": "杆塔号", "2": "杆塔型号", "3": "呼称高", "4": "全重"},
                    "confidence": 0.92,
                }

            gw = VlmGateway(
                allow_env_fallback=False,
                text_mock_handler=_mock_text,
            )
            self.assertFalse(gw.configured)
            self.assertTrue(gw.text_configured)
            res = vlm_learn_layout_schema(
                pdf_path=str(pdf_p),
                doc_id="struct",
                target_sheet="杆塔明细表",
                page=0,
                gateway=gw,
            )
            self.assertTrue(res.ok, res.summary)
            self.assertEqual(text_calls, ["llm_layout_schema_v1"])

            # HTTP 400 为非可重试客户端错误：只调用 1 次即中止，不再无意义重试 3 次
            gw_bad = VlmGateway(
                endpoint="https://example.invalid/v1",
                model="bad-model",
                api_key="sk-x",
                allow_env_fallback=False,
                max_retries=2,
            )
            img_p = Path(td) / "tiny.png"
            from PIL import Image
            Image.new("RGB", (16, 16), (255, 255, 255)).save(img_p)
            calls = []

            def _raise_400(*args, **kwargs):
                calls.append(1)
                raise ValueError("模型接口返回 HTTP 400，请检查模型名称、接口地址和账户状态。")

            with patch("llm_client.request_json", side_effect=_raise_400):
                with self.assertRaises(RuntimeError):
                    gw_bad.call_vision_json(
                        system_prompt="sys", user_prompt="usr", image_paths=[img_p], prompt_version="t"
                    )
            self.assertEqual(len(calls), 1)
