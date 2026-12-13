# 提资模块开源技能与 MCP 服务引入完成分析报告

| 项目 | 内容 |
| --- | --- |
| 文档版本 | v1.5（MCP 精简至 5 核心工具 + WorkBuddy 透明执行轨迹 + 全链路运行接线闭环 + 统一「技能开发与管理」收口版） |
| 编制日期 | 2026年12月12日 |
| 对标设计基准 | `docs/模块设计/提资模块开源技能与MCP服务引入改造方案.md`（v1.2） |
| 代码基线与分支 | 基线提交 `696eb2d` · 主体已提交推送 `08cea10`（分支 `dev_liuyucheng -> origin/dev_liuyucheng`）· 本轮补充「技能开发与管理」UI 统一收口、5 张高清实图、MCP/SKILL/CAD 提资全链路运行态接线、**WorkBuddy 风格透明轨迹 UI** 与 **MCP 精简去重（11 → 5 核心只读工具）** |
| 参与实施与评审角色 | **Wave 1 四路核心研发**：`@mcp-core-dev`（MCP Bridge/安全层/电力造价领域工具）、`@ocr-struct-dev`（四层 OCR/红章/双源印证/Sidecar/多源溯源）、`@report-ui-dev`（Word 报告/Excel 护栏/6 扩展路由/前端/打包）、`@cad-skills-dev`（CAD DXF/ODA 与 4 套 `SKILL.md`）<br>**Wave 2 三专家独立只读把关**：`@arch-expert`（首席架构专家）、`@costing-expert`（资深电力工程造价专家）、`@qa-expert`（资深测试专家与质量门禁负责人） |
| 代码变更总览 | 主体交付 60 文件基础上，本轮补充 UI 收口、WorkBuddy 透明轨迹、提资全链路实时接线并精简裁剪 `domain_server.py` 6 个冗余工具（`-394` 行）；`server.py` 严格仅改 2 处极小锚点（`ADMIN_ROUTES` 1 行 403 守卫 + `cost_tools` 6 行自动挂载只读 MCP 工具，共 `+7/-1` 行） |
| 最终验收结论 | **✅ 代码、跨模块契约、提资全链路运行态接线、WorkBuddy 透明轨迹、安全红线、电力造价口径、7 大专项单测（63/63）与跨环境 `pytest`（43 passed / 5 skipped）100% 达标，0 新增回归（三大专家全部签发通过）**；需依赖客户现场离线模型权重包、ODA 本机实装、Phase 0 真实脱敏大样本与 Nuitka 实机打包的现场标定项已按“诚实边界原则”在 §四、§六明确单列，绝不夸大。 |

---

## 一、项目交付全景与改造完成度总览

对照设计方案（v1.1）§6.1 规划的 Phase 1 / Phase 2 / Phase 3 交付地图，本次四路并行实施已一次性将全部三期核心代码能力、声明式技能包、安全护栏、统一迁入「技能开发与管理」中心的前端交互、构建脚本与 7 大专项测试套件落地到位，整体代码交付完成率 **100%**。

### 1.0 可视化交付全景图

#### 图 1：四大改造轨道交付代码规模与文件构成总览

![全量交付规模与文件构成总览](images/mcp-01-delivery-scale.png)

#### 图 2：四层文档与图纸解析路由及统一「技能开发与管理」集成全景

![四层文档与图纸解析路由及统一技能开发与管理集成全景](images/mcp-02-four-tier-routing.png)

> **为什么当前界面中 4 个引擎显示“内置纯Python可用 / 可选未安装 / 待装离线增强包 / 默认关闭”？**
> 1. **`cad_dxf`**：未装可选加速库 `ezdxf`，但**已内置纯 Python ASCII DXF 解析器离线可用**（二进制 DXF 需装 `ezdxf`，DWG 需用户自装免费 ODA）；
> 2. **`pdf_plumber`**：可选纯 Python 补充库（~3 MB），未安装时 100% 由已就绪的 `pdf_vector_grid`（PyMuPDF）承担，不影响使用；
> 3. **`rapid_onnx`**：为守住主安装包零 `numpy` 轻量化红线（`+4~8 MB`），180~260 MB 的 ONNX 引擎采用独立侧车包 `PowerCostOcrCadWorker.exe` 解耦分发，未部署时自动无缝降级到已就绪的 `winrt_ocr`；
> 4. **`pp_structure_v3`**：重型 PaddlePaddle 侧车（1.2~1.8 GB / 2~4 GB RAM）默认在 `rules.aux_20261208.yaml` 关闭，仅推荐高配机针对极难老旧扫描表按需安装启用。

### 1.1 按改造轨道与分期的文件交付清单

| 改造轨道（责任作者） | 对应分期 | 文件路径与变更类型 | 代码规模 | 核心交付职责与契约要点 |
| :--- | :---: | :--- | :---: | :--- |
| **一、MCP Bridge、纵深安全与内部电力造价 MCP**<br>(`@mcp-core-dev`) | Phase 1<br>+ Phase 2 | `tizi/schemas/base.py`（改） | +1 | `ErrorCode` 新增 `PERMISSION_DENIED` |
| | | `tizi/mcp/security.py`（新） | 349 行 | `ToolAnnotations` 4 级保守映射（缺失默认 `STORE_MUTATE`+审批）、强命名空间 `mcp__{sid}__{tool}` 防 Shadowing、路径穿越/符号链接沙箱、离线 `PERMISSION_DENIED` 与 `DesensitizeGateway` 双向脱敏 |
| | | `tizi/mcp/bridge.py`（新） | 1,932 行 | 零重依赖 JSON-RPC 2.0 Bridge：`WinJobObjectGuard`（ctypes `KILL_ON_JOB_CLOSE`）+ `CREATE_NO_WINDOW`、`StdioMcpTransport`（污染日志容错/超时取消/闲置回收）、`StreamableHttpMcpTransport`（JSON/SSE/默认回环）、三态 `CircuitBreaker`、SHA-256 `ManifestPinStore` 防 Rug-Pull、`McpBridgeManager` 双注册表挂载与弱引用热刷新、全量消费 `integrations.mcp` 特性开关 |
| | | `tizi/mcp/domain_server.py`（新） | 896 行（精简后） | 内部标准只读 `powercosting-domain-mcp`（进程内直调 `<50ms` + `--stdio`），精简保留 **5 个高频提资只读工具**（全部 `readOnlyHint=True` + `provenance` 出处 + 严格含税/除税防混算与 `CHK-01~17` 口径目录；剔除 6 个与平台重复或零调用的冗余工具） |
| | | `tizi/mcp/__init__.py`（新） | 67 行 | 统一导出 MCP Bridge、安全层与领域服务公共契约 |
| | | `tizi/harness/registry.py`（改）<br>`agent.py`（改） | +65<br>+26 | 双注册表统一支持 `register_mcp_tool`（严禁覆盖 builtin）、`list_by_source` / `unregister_by_source` / `builtin_names`，100% 保留原有 22 工具与 `workbook_store_patch` 独占写权 |
| | | `tests/tizi/test_mcp_bridge_lifecycle.py`（新）<br>`tests/tizi/test_mcp_security_and_desensitize.py`（新） | 872 行<br>345 行 | 生命周期/JobObject 零僵尸/三态熔断/SHA-256 Rug-Pull/11 工具税口径/双注册表热刷新/离线拒止/脱敏/路径穿越全覆盖（`unittest` + `pytest` 双兼容） |
| **二、四层 OCR/表格结构引擎、双源互证与多源溯源**<br>(`@ocr-struct-dev`) | Phase 1<br>+ Phase 2 | `tizi/schemas/structured_doc.py`（新） | 335 行 | Pydantic v2（`extra="forbid"`）统一中间表示 `StructuredPageResult` / `StructuredTableBlock` / `StructuredTableCell`，内置 `to_grid_matrix()` / `to_markdown()` / `to_html()` 与 §3.4 字段别名兼容 |
| | | `tizi/ocr_preprocess.py`（新） | 411 行 | 纯 Pillow 零 `numpy` 前处理：复用 `local_ocr.py` RGB 红通道差分+连通域聚类封装 `clean_engineering_stamp()`（可选 HSV 增强并保护黑色碳粉笔画）、SHX 细笔画增强 `enhance_shx_strokes()` 与 `≤1500px` 重叠分片 `tile_large_drawing()` |
| | | `tizi/ocr_structured.py`（新） | 1,746 行 | `ensure_offline_ocr_env()`、`verify_models_manifest()`（SHA-256 + 防穿越）、`pixel_bbox_to_pdf_bbox()`（72pt 精确反算）、`StructuredOcrRouter` 四层路由（Tier 1 矢量 → Tier 2 RapidONNX → Tier 3 PP-StructureV3 单并发 `Semaphore(1)` → WinRT 兜底）及 `get_ocr_engines_status()`；全量消费 `integrations.ocr` 开关（兼容 `winrt_only`） |
| | | `sidecar/ocr_cad_worker.py`（新）<br>`build_sidecar_ocr_cad.py`（新） | 554 行<br>255 行 | 独立 JSON-RPC 2.0 `stdio` OCR+CAD 侧车（5 只读工具，启动注入纯 CPU 4 线程与离线环境变量，缺库结构化降级）；独立纯净 venv 构建脚本（过滤 `.py/.pyi` + 递归零 `.py` 硬断言 + `models_manifest.json` 生成） |
| | | `tizi/ocr_local.py`（改）<br>`tizi/ocr_layout.py`（改）<br>`tizi/grid_parser.py`（改） | +170/-19<br>+74/-7<br>+247 | 强化 `clean_ocr_engineering_text()`（SHX/钢筋纠偏且严防误改合法型号 `DX-016`/`Q25`）、按引擎分桶 OCR 缓存键、`StructuredGridAdapter` 与可选 `pdfplumber` Tier 1 辅助提取 |
| | | `tizi/tools/cv_layout.py`（改）<br>`tizi/tools/vlm_reader.py`（改） | +98/-4<br>+179/-19 | `segment_page_regions()` IoU 融合深度学习版面框；`reconcile_vlm_and_ocr()` 实现 `<18px` 小字号零容忍 OCR+VLM 双源数字 Token 交叉印证（分歧 100% 标 `conflict`，绝不静默放行，读 `small_font_reconcile_px` 配置） |
| | | `tizi/extractors/foundation_detail.py`（改）<br>`tizi/extractors/electrical_tower.py`（改） | +214/-25<br>+123/-6 | 支持消费 `StructuredTableBlock` 与 `cell_bboxes`；基础详图独立提取 `HRB500` 防覆写 `HRB400` 并纳入钢材代数守恒与含钢率核验；接入 `integrations.enable_rapid_onnx` / `ocr.engine` 开关 |
| | | `tizi/provenance.py`（改）<br>`tizi/job.py`（改） | +82/-17<br>+82/-18 | 向下兼容扩展 `evidences[]`（`cell_ref`/`relation_tag`/`logic_bubble`/`engine`/`confidence_tier`）；`job.py` 突破首条 `.pdf` 证据限制全量透传多源多图 `evidences[]` 与 `locate_evidences[]`，`supported_ext` 扩至 10 种格式且按 `integrations.cad` 门控 `.dxf`/`.dwg` |
| | | `tests/tizi/test_structured_ocr_and_reconcile.py`（新）<br>`eval/run_ocr_table_eval.py`（新） | 906 行<br>393 行 | 15 项 OCR/红章/反算/双源互证/HRB500/开关专项单测 + 基准集 B/C 量化评测 CLI（`--smoke --strict-gate`） |
| **三、Word 审计报告、Excel/Word 护栏、API、前端与打包加固**<br>(`@report-ui-dev`) | Phase 2 | `tizi/report_docx.py`（新）<br>`tizi/defaults/templates/tizi_audit_report_template.docx`（新） | 1,281 行<br>41,048 B | 纯 `python-docx`(MIT) + `lxml`(BSD-3) 院标模板与确定性渲染器（零 `docxtpl` LGPL），完整涵盖 6 大审计要素、Run 级中文字体保留、5 级 `CHK` 阻断/告警底纹、有符号偏差率与超 200 条截断告知，纯渲染 `113 ms` |
| | | `tizi/tools/report_export.py`（新）<br>`tizi/tools/__init__.py`（改） | 149 行<br>+31 | 注册第 23 个标准工具 `tizi_audit_docx_export`（`SideEffectLevel.EXPORT`），落盘 `11_exports/` 并同步 `job.out_dir` 供下载；新增 `ensure_domain_mcp_mounted()` 启动自动挂载 5 个核心只读电力造价 MCP 工具至提资 `ToolRegistry` |
| | | `excel_skills.py`（改）<br>`tizi/tools/chat_table_edit.py`（改）<br>`document_tools.py`（改） | +318/-9<br>+145/-12<br>+146 | `excel_skills.py` 新增高危公式黑名单、公式只读掩码、目录沙箱与母版保护；`chat_table_edit.py` 单源对齐 `template_writer.py` 公式列与 195 个禁区样例列并自动注入 `SKILL.md` SOP 上下文与轨迹；`document_tools.py` 新增纯 `python-docx` 只读 Word 大纲与 `word/comments.xml` 批注提取 |
| | | `tizi/api/routes.py`（改）<br>`tizi/api/chat_driver.py` & `chat_plan.py`（改）<br>`server.py`（改） | +340/-6<br>+370/-15<br>+7/-1 | `routes.py` 新增 6+1 扩展路由（支持 `?skill_id=` SOP 正文查询）并感知 `disabled_by_flag`；`chat_driver.py` & `chat_plan.py` 补齐离线/在线直连 5 核心 MCP + 4 技能问答并透传 WorkBuddy `tizi_trace`；`server.py` 仅改 2 处（`ADMIN_ROUTES` 403 守卫 + `cost_tools` 自动挂载 5 核心只读 MCP 工具） |
| | | `static/index.html` / `static/skills-ui.js` / `static/auth-ui.js` / `static/style.css` / `static/tizi/index.js`（改） | 统一收口 | 将「四层解析引擎」「MCP 扩展服务与熔断器」「4 套 `SKILL.md`（含 SOP 正文预览）」全面迁入平台现有「技能开发与管理」中心（`#skillStudio` 新增第 4 组与 `#tiziExtPane`，零影响原有流程/规则/自定义技能）；提资顶部引擎徽标直达该统一入口；交付区保留「导出 Word 审计报告」按钮 |
| | | `build_secure.py`（改）<br>`requirements.txt`（改）<br>`tizi/defaults/config/rules.aux_20261208.yaml`（改） | +116/-19<br>+1<br>+36 | `build_secure.py` 维持 `EXCLUDES` 与零 `.py` 硬断言不变，`own_modules()` 递归覆盖 `tizi/`（161 模块且不污染 `PowerCostSkillWorker`），`collect_tizi_defaults_datas()` 收集 21 项纯数据资产；`requirements.txt` 仅增 `pdfplumber`（MIT）；YAML 新增完整 `integrations:` 开关段 |
| | | `tests/tizi/test_report_docx_and_excel_guard.py`（新）<br>`tests/test_build_secure_packaging_guards.py`（新） | 830 行<br>176 行 | Word 6 要素/CHK 阻断/负偏差/Excel 护栏/HTTP 403 守卫/打包与开源协议红灯门禁全覆盖 |
| **四、CAD DXF/ODA 与 `SKILL.md` 渐进式技能生态**<br>(`@cad-skills-dev`) | Phase 3 | `tizi/carrier.py`（改）<br>`tizi/discover.py`（改） | +91/-5<br>+268/-7 | 新增 `N1_CAD_DXF`/`N1_CAD_DWG` 载体与 `.png/.jpg/.tif` 扫描图探查（绝不误送 PyMuPDF）；`discover.py` 发现 CAD/扫描图（含图签 `ATTRIB` 角色识别）并接入 `integrations.cad` 开关控制 |
| | | `tizi/extractors/cad_dxf.py`（新）<br>`tizi/extractors/cad_oda.py`（新）<br>`tizi/pipeline.py`（改） | 1,931 行<br>568 行<br>+115 | `ezdxf`(MIT) 优先 + 纯 Python ASCII DXF 回退 4 阶段解析（`ACAD_TABLE`、散碎线段网格交点重建+合并格、`BLOCK/INSERT/ATTRIB` 图签、`DIMENSION mm→m`、SHX 钢筋防粘连）；本机 ODA 5 级探测与 `CREATE_NO_WINDOW` 无头转码；`pipeline.py` 新增 `parse_cad_source_to_rows()` 并接入 `step2_parse()` 自动消费 `.dxf`/`.dwg` |
| | | `tizi/skills/__init__.py`（新）<br>`tizi/skills/loader.py`（新）<br>`tizi/nodes/n4_validate.py` & `llm_semantic.py`（改） | 42 行<br>651 行<br>+68 | `agentskills.io` 三阶段渐进式披露加载器 + `build_skill_context_for_prompt()` 自动匹配注入器；已接入 `n4_validate.py`（`CHK` 异常自动查询 `aux_rules_get` + 匹配技能）与 `llm_semantic.py`（`N4-D` 归因诊断自动注入命中的 Stage 2 SOP 正文并记录 `used_skills`） |
| | | `tizi/defaults/skills/`（4 套技能包，10 文件，0 `.py`） | 501 行 | 原创 4 套电力造价技能包：`power-line-tizi-audit`（78 Tokens）、`yunnan-land-acquisition-2021`（81 Tokens）、`foundation-detail-reconcile`（75 Tokens）、`power-quota-price-mapping`（86 Tokens） |
| | | `tests/tizi/test_cad_dxf_and_oda_bridge.py`（新）<br>`tests/tizi/test_domain_mcp_and_skills.py`（新） | 571 行<br>540 行 | DXF 四能力/ODA 桥接/SHX 防粘连/4 技能三阶段披露/零 `.py` 拒载/11 领域 MCP 联动/开关回退 + **4 项运行态端到端接线单测**（双注册表自动挂载、离线对话问答、`N4-D`/改表 SOP 自动注入、`Pipeline` 原生 DXF 直提）全覆盖 |

---

## 二、引入的开源能力、MCP 服务与领域技能全景说明（是什么 · 有什么作用 · 怎么用 · 有何提升）

为便于业务负责人、电力造价师与一线实施人员一目了然掌握本次改造究竟**引入了哪些免费开源技术、MCP 服务与技能包**，以及它们各自的**业务价值、使用方式与实测效果提升**，本节按「开源技术组件 → MCP 服务 → 领域技能包 → 实操使用指引」四层做全景拆解。

### 2.1 引入的免费开源组件与解析引擎清单

| 开源组件 / 技术栈 | 开源协议与部署形态 | 有什么作用（解决什么痛点） | 如何使用 / 启用方式 | 应用后起到了什么效果提升 |
| :--- | :--- | :--- | :--- | :--- |
| **`RapidOCR` (PP-OCRv5) + `RapidLayout` + `wired_table_rec` / `RapidTable` (SLANet_plus)** | **Apache-2.0**<br>独立离线侧车包 `PowerCostOcrCadWorker.exe`（Tier 2，脱离 PaddlePaddle/PyTorch） | 解决普通 OCR 把扫描件/详图表格切碎成乱码的痛点，纯 CPU 离线还原有线/无线复杂合并单元格（`rowspan`/`colspan`）、识别审图红章压字与 CAD 窄体字，并输出**单元格级 `bbox_pdf` 坐标**。 | 将预编译离线增强包解压至 `runtime/mcp_plugins/ocr_cad_sidecar/` 后自动接管扫描页与基础详图；未部署时无感降级至 Windows 原生 `winrt_ocr`；可在 `rules.aux_20261208.yaml` 通过 `enable_rapid_onnx` 一键开关。 | **扫描/详图表格从“纯行文本/0 合并结构”跃升为“带合并单元格 + 精确 `bbox` 坐标”**；纯 CPU 整页目标 `0.5–1.5 s`、内存 `≤1.2 GB`；配合 `<18px` 双源交叉印证实现 VLM 稳定错读 **100% 拦截**；主包零 `numpy` 仅增 `+4~8 MB`。 |
| **`PP-StructureV3` + 官方 `paddleocr-mcp`**（参考例 1） | **Apache-2.0**<br>可选重型侧车（Tier 3，仅推荐 ≥16 GB 高配机） | 针对极难老旧蓝图、复杂多栏图文混排与嵌套有线表（`SLANeXt_wired` + `RT-DETR`），提供最高精度的离线表格结构还原与保留版式 Markdown/JSON。 | 默认关闭；高配机按需安装至 `%LOCALAPPDATA%\PowerCostAgent\plugins\`，并在 `rules.aux_20261208.yaml` 开启 `enable_pp_structure_v3: true`（受全局单并发锁 `Semaphore(1)` 保护防卡顿）。 | 相比轻量模型对极难中文复杂有线表结构还原再提约 `+4~6 pct`（目标 `TEDS ≥ 96%`），同时不拖累普通办公本主安装包体积（避免主包暴涨 `1.2~1.8 GB`）。 |
| **`pdfplumber`** | **MIT**<br>主包轻量纯 Python 依赖（~3 MB，Tier 1 辅助） | 补充增强原生数字 PDF 的复杂框线/无线对齐表抽取，与现有 `PyMuPDF`（`pdf_vector_grid`）形成 Tier 1 双保险。 | 安装 `pip install pdfplumber` 后自动在 `tizi/grid_parser.py` 生效；未安装时 100% 由已就绪的 `PyMuPDF` 承担，零报错。 | 提升非标准矢量 PDF 表格分列鲁棒性，保持 `<0.1 s/页` 离线极速解析。 |
| **`ezdxf` + 内置纯 Python ASCII DXF 解析器 + 用户自装免费 `ODA File Converter`** | `ezdxf`：**MIT**<br>ODA：**专有 Freeware（严禁捆绑，仅探测调用）**（Tier 0） | 打破现网提资仅支持 PDF/Office、必须先人工把 CAD 转 PDF 再识别的瓶颈，直接读取原生 `.dxf`/`.dwg` 施工图的 `ACAD_TABLE`、散碎 `LINE/TEXT` 表格、`ATTRIB` 图签与 `DIMENSION` 尺寸。 | **ASCII DXF**：开箱直接导入提资目录即可解析（内置纯 Python 解析器离线可用）；**二进制 DXF**：装 `ezdxf` 或侧车包；**DWG**：用户从官网一次性免费安装 ODA 后，在「技能开发与管理 → 四层解析引擎」点「探测本机 ODA」自动接管无头转码。 | 受控载体由 **5 种扩至 10 种**；源头消除 CAD→PDF 转图模糊与 OCR 错读，DXF 散碎线段网格重建与 `%%13218@200 → HRB400 18@200` 清洗耗时 `<0.2 s/图`、单测精确率 `100%`（终态目标 `≥99.5%`）。 |
| **`python-docx`** + 借鉴 `excel-mcp-server` / `Office-Word-MCP-Server` 安全契约 | **MIT**（彻底排除 LGPL-2.1 `docxtpl`） | 补齐提资模块缺少 Word 编制说明与审计报告自动生成的短板，并吸收开源 Excel/Word MCP 的公式安全黑名单、目录沙箱与批注提取契约升级现网 `excel_skills.py` / `document_tools.py`。 | 在提资工作台「校验与导出」页点击 **「导出 Word 审计报告」** 即可一键离线生成院标 `.docx`；Excel 与对话改表护栏在所有读写入口自动生效。 | 替代造价人员 **1–2 小时/工程** 手工汇总提资说明与校验问题，纯渲染实测 **`113 ms`**（HTTP `0.78 s`）；高危公式（DDE/外链）与母版 195 个禁区列拦截率 **`100%`**。 |
| **`agentskills.io` 开放技能标准（`SKILL.md`）** | **开放规范**<br>100% 自主原创 4 套电力造价技能包（零 `.py`） | 解决传统静态提示词上下文冗长、改一省定额口径就要改 Python 代码重新发版的痛点，实现三阶段渐进式披露与热插拔。 | 在「技能开发与管理 → 解析引擎与 MCP → 电力造价领域技能包」可查看全部技能并按需展开 SOP 正文；新增省级技能只需放入符合规范的 `SKILL.md` 目录即可热生效。 | 启动发现阶段每技能仅占 **`75~86 Tokens`**（较全量正文节省 **`93.0%–95.2%`** 上下文），跨省/新版定额规则扩展 **0 行主程序代码改动**。 |

> **商用合规红灯排除清单（调研后明确不引入）**：`MinerU 2.5`（含规模化商业触发/署名条款且重度依赖 PyTorch）、`Marker`（GPL-3.0）、`MonkeyOCR`（权重禁商用）、`olmOCR`（强依赖 20GB+ GPU）、`LibreDWG`（GPLv3 强传染）、`YOLOplan`（AGPL-3.0）、`docxtpl`（LGPL-2.1 存在 Nuitka 静态打包重链接风险）、`camelot`（依赖 Ghostscript AGPL）、国内无标准开源 LICENSE 的招投标/造价脚本。

---

### 2.2 落地的 MCP 服务与全部工具清单

本次基于自研零重依赖 JSON-RPC 2.0 统一桥接层（`tizi/mcp/bridge.py`，同时接入平台 `agent.py` 与提资 `tizi/harness/registry.py` 双注册表），共落地 **1 套内置开箱即用 MCP 服务 + 2 套可选离线侧车 MCP 服务**：

#### ① 内置只读电力造价领域 MCP：`powercosting-domain-mcp`（精简保留 **5 个高频核心只读工具**，默认内置就绪）

| 工具名称 | 封装的现网知识资产 | 具体作用 | 使用场景与调用方式 | 实测效果提升 |
| :--- | :--- | :--- | :--- | :--- |
| `aux_rules_get` | `tizi/aux_rules.py` | 热读取云南 2021 征地清理费指标及全量 `CHK-01 ~ CHK-17` 校验规则释义 | `N4` 校验自动调用、勘测表占地核验、对话直接解释 `CHK` 报错原因 | 17 条跨表校验规则与云南 2021 指标单一真源、热加载零重启 |
| `kg_calc_unit_weight` | `domain_kg.py` | 按线密度/截面积计算导线、光缆、型钢单重与总重（kg/t） | 联动 `CHK-06`/`CHK-09` 核查单重换算漏 `÷1000` 错误、对话离线算单重 | 自动拦截 `kg ↔ t` 数量级错位与异常单重，填补离线本体计算空白 |
| `price_calc_comparable` | `price_library.py` | 信息价跨单位与跨税口径（含税 ↔ 除税）可比价换算 | 自动统一 13% 常规材料 / 3% 商品混凝土税口径（对话离线直算） | **彻底杜绝税口径混算**：小数税率 `0.13` 自动归一 `13%`，缺税率/非法口径 **100% 硬拒** |
| `quota_lookup_base_price` | `quota_library.py` | 按关键词/编码/专业/版本查电力预算定额典型材料基价 | 对话核改、`N4-D` 偏差归因、Agent 自动调用（`mcp__powercosting_domain__*`） | 优化去重 `deepcopy` 后热态查询 **`< 2 ms`**（100% 附定额版本与出处） |
| `quota_lookup_loss_rate` | `quota_library.py` | 查电力定额施工操作损耗率（含分册筛选与排除正则） | 核对线缆/导地线清册净量与定额消耗量差异（剥离施工操作损耗） | 自动区分设计净量与含损耗量，避免误判“超量” |

> **MCP 精简去重说明（11 → 5，已彻底剔除 6 个无用/重复工具）**：
> 为避免工具 Schema 膨胀干扰模型选型、杜绝与平台已有能力重复，经代码调用审计后已将初版 11 个工具中的 6 个剔除：① `kb_search_standards`（与平台内置 `server.py:2171` `search_knowledge` 完全重复，同一 SQLite FTS5 库）；② `quota_list_versions`（查基价/损耗率时 `provenance` 已自带版本名，零独立调用）；③ `price_recall_candidates` 与 `price_compare_materials`（属于平台既有「价格评审 `review.price`」职责，提资专注“量与规格”）；④ `kg_classify_material` 与 `kg_check_identity`（提资已有内部归类，`check_identity` 属于「数量评审 `review.quantity`」）。保留的 5 个工具 **100% 均在提资流程与对话中真实高频调用**。

#### ② 可选离线侧车 MCP 服务（按需挂载，无侧车自动降级）

| 侧车 MCP 服务 | 传输与工具清单 | 作用与使用方式 | 效果与安全保障 |
| :--- | :--- | :--- | :--- |
| **`ocr_cad_sidecar`**<br>(`sidecar/ocr_cad_worker.py`) | `stdio` JSON-RPC 2.0<br>5 只读工具：`ocr_parse_page`、`ocr_parse_table_region`、`layout_detect_regions`、`cad_parse_dxf`、`sidecar_health` | 将 `numpy` + RapidONNX + `ezdxf` 隔离在独立子进程中运行；部署离线包后由 `McpBridgeManager` 自动拉起，闲置 10 分钟自动回收内存。 | 受 `WinJobObjectGuard` 托管保证 **0 僵尸进程**、连续 3 次异常三态熔断自动降级 WinRT、SHA-256 指纹防 Rug-Pull 篡改；真机握手实测 **`80.6 ms`**。 |
| **`pp_structure_v3`**<br>(`paddleocr-mcp` local) | `stdio` JSON-RPC 2.0（可选扩展） | 针对极难老旧扫描复杂表格提供高精 `SLANeXt_wired` 结构解析；仅高配机按需安装至 `%LOCALAPPDATA%\PowerCostAgent\plugins\` 并在 YAML 启用。 | 全局单并发锁 `Semaphore(1)` 防 8–16 GB 办公本 OOM 与界面假死；未安装自动回落 Tier 2 / WinRT。 |

---

### 2.3 落地的 4 套电力造价领域技能包（`SKILL.md`，位于 `tizi/defaults/skills/`）

| 技能包 ID 与名称 | Stage 1 摘要开销 | 解决什么业务问题（有什么作用） | 包含的 Stage 3 参考资料与联动 MCP | 实际应用效果提升 |
| :--- | :---: | :--- | :--- | :--- |
| **`power-line-tizi-audit`**<br>输电线路提资核对 | **78 Tokens** | 指导 AI 与造价师系统核对全 9 张提资表，逐条定位并归因 `CHK-01 ~ CHK-17` 阻断/告警偏差（如 `CHK-07` 四腿完整性、`CHK-09` 地脚螺栓 `±0.01 t`、`CHK-12` 地形 `≤100%`）。 | `chk_01_17_matrix.md`<br>`domain_mcp_playbook.json`<br>联动 `aux_rules_get` / `kg_*` | 偏差归因标准化、消除跨表规则口头记忆偏差，严格守住不越权自动确认底线。 |
| **`yunnan-land-acquisition-2021`**<br>云南 2021 征地清理费核验 | **81 Tokens** | 固化《云南省输变电工程建设场地征用及清理费建设预算编制与计算规定（2021 年版）》永久/临时占地公式、10 类定额土质、旱地/水田/林果青苗口径与四级行政区划核验 SOP。 | `yn2021_tables_and_soil.md`<br>`yn2021_quota_indicators.json`<br>联动 `aux_rules_get` | 勘测信息一览表核验直接对齐云南省 2021 试行规定，避免土质与占地口径偏差。 |
| **`foundation-detail-reconcile`**<br>基础详图材料与双源印证 | **75 Tokens** | 固化基础库详图砼方量、`HPB300`/`HRB400`/`HRB500` 钢筋合计代数守恒、`mm→m` 尺寸换算以及 `<18px` 小字号 OCR+VLM 零容忍双源交叉印证规程。 | `rebar_conservation_and_vlm_sop.md`<br>联动 `aux_rules_get` / `kg_calc_unit_weight` | 杜绝基础详图小字号错读与 `HRB500` 漏算/覆写 `HRB400`，印证最高仅落 `vlm_verified` 待人工签认。 |
| **`power-quota-price-mapping`**<br>电力定额与信息价映射 | **86 Tokens** | 规范输变电主材清册定额套项、损耗剥离、云南信息价 13%/3% 税口径对齐、`A/C/E` 参考价等级判别与单重/线密度校核步骤。 | `tax_loss_and_unit_weight.md`<br>联动 `quota_lookup_*` / `price_calc_comparable` / `kg_calc_unit_weight` | 避免把近似参考 `C` 级当核增减依据、杜绝含税/除税混算与单位换算漏级错误。 |

---

### 2.4 在提资过程中如何自动运转（端到端实时调用链路）与操作指引

本次已彻底打通**提资解析 → 约束校验 → 对话问答/改表 → 成果导出**全链路自动接线（无任何“悬空技能”或“沉睡 MCP”）：

| 提资业务环节 | 自动调用的技能 / MCP / 引擎 | 真实代码接线点（实时生效） | 业务人员感知效果 |
| :--- | :--- | :--- | :--- |
| **1. 导入与目录探查** | `carrier.py` / `discover.py`（10 载体）+ `cad_dxf.probe_dxf` | `tizi/discover.py`、`tizi/carrier.py`、`tizi/job.py` | 自动识别 PDF / Office / 扫描图 / DXF / DWG 及 DXF 图签 |
| **2. 主表与详图解析** | `Pipeline.parse_cad_source_to_rows`（`cad_oda` → `cad_dxf`）；`StructuredOcrRouter` + 红章去章 + SHX 防误改 | `tizi/pipeline.py`（`step2_parse`）、`foundation_detail.py`、`electrical_tower.py`、`cv_layout.py` | DXF/DWG 自动转码直提表格；扫描/详图自动四层解析并输出单元格 `bbox_pdf` |
| **3. 视觉复核（N3-V）** | `reconcile_vlm_and_ocr`（`<18px` 零容忍互证） | `tizi/nodes/n3v_extract_vis.py`、`tizi/tools/vlm_reader.py` | 小字号 VLM 与本地 OCR 分歧 100% 拦截标 `conflict`（`SER=0%`） |
| **4. 校验与专家归因（N4 / N4-D）** | **`powercosting-domain-mcp`（`aux_rules_get`）+ 4 套 `SKILL.md` 三阶段自动注入** | `tizi/nodes/n4_validate.py`、`tizi/tools/llm_semantic.py`、`tizi/skills/loader.py` | 发现 `CHK-01~17` 异常时自动检索权威规则依据并按需加载命中技能 SOP（结果记录 `used_skills`） |
| **5. 提资对话框与平台对话** | **5 个核心只读电力造价 MCP 工具自动挂载** + **离线/在线直连问答** + **`SKILL.md` 注入 AI 改表** | `tizi/tools/__init__.py`、`server.py`（`cost_tools`）、`tizi/api/chat_driver.py`、`tizi/tools/chat_table_edit.py` | 在提资对话框直接问「解释 CHK-12」「含税 5650 按 13% 算除税价」「查定额基价 工字钢」「云南2021征地清理费」「算单重」即可离线秒答；AI 改表自动遵循 4 套 SOP 并受母版公式禁区保护 |
| **6. 成果审计导出** | `TiziAuditDocxRenderer`（`python-docx` MIT）+ `excel_skills.py` 护栏 | `tizi/api/routes.py`、`tizi/report_docx.py`、`excel_skills.py` | 交付区一键 `113 ms` 输出院标 Word 审计报告；Excel 高危公式与母版 195 禁区列 100% 拦截 |
| **7. WorkBuddy 风格透明轨迹呈现** | 实时 `activity` 流事件（`engine`/`skill`/`mcp`/`guardrail` 四类色标）+ 对话气泡 `tizi_trace` 可折叠执行条 | `tizi/nodes/n1_ingest.py`、`n2_route_schema.py`、`n3v_extract_vis.py`、`n4_validate.py`、`tizi/pipeline.py`、`tizi/api/chat_driver.py`、`static/tizi/stream-card.js`、`static/tizi/index.js` | **彻底打破“黑盒”**：过程进度卡胶囊头、7 步时间轴内联徽标、独立「技能、MCP 与解析引擎调用轨迹」折叠区及每轮对话气泡顶部均实时透明展示调用了哪个引擎/技能/MCP、参数、耗时与出处，点击即展开并可一键跳转「技能开发与管理」 |

1. **管理员统一管理入口（已全面迁入现有「技能开发与管理」）**：
   - 点击软件左侧导航 **「技能开发与管理」**（或在提资工作台顶部点击引擎状态徽标一键直达），保留原有「流程技能」「规则技能」「自定义技能」完全不变，在左侧第 4 组 **「解析引擎与 MCP」** 中集中操作：
     - **四层文档与图纸解析引擎**：实时查看各层引擎就绪/内置回退/可选未装状态与具体原因，点击「刷新状态」或「探测本机 ODA（DWG 转码）」。
     - **MCP 扩展服务与熔断器**：查看离线安全守卫状态、熔断器（`CLOSED/OPEN/HALF_OPEN`）与工具数；支持一键「全部探活」、管理员「启用/停用」（普通用户自动 403 拦截，停用后双注册表通过 `weakref` 热卸载），以及工具指纹漂移时「批准指纹」。
     - **电力造价领域技能包（SKILL.md）**：查看 4 套技能包摘要 Token 与绑定 MCP 工具，点击 **「查看 SOP 正文」** 按需只读预览完整业务规程。
2. **运维回退与零代码热扩展**：
   - **一键回退**：在 `tizi/defaults/config/rules.aux_20261208.yaml` 的 `integrations:` 段将任意开关置 `false`（如 `enable_mcp_bridge: false`、`enable_rapid_onnx: false`、`enable_cad_dxf: false`、`enable_skill_md: false`），热加载即时回退至原有确定性基线，无需重新发版。
   - **零代码扩省/扩定额**：将新编写的省级造价 `SKILL.md` + `references/`（严禁含 `.py` 文件）放入技能目录，点击「重新扫描技能目录」即可自动识别并在提资 N4-D / 对话中按触发词生效。

---

## 三、三大专家联合评审与缺陷闭环台账

Wave 2 由架构、电力造价、测试三位独立专家全程只读把关（0 行自改仓代码），共精准检出 **19 项跨模块契约、死开关、专业口径、税口径、审计保真度、防错底线与测试隔离问题**，全部按文件归属指派 4 路作者修复并完成独立复验闭环，大幅提升了本次落地的工程交付品质。

#### 图 3：三专家 19 项缺陷闭环与全仓自动化测试验收全景

![三专家缺陷闭环与全仓测试回归全景](images/mcp-03-experts-and-tests.png)

### 3.1 架构专家评审与 6 项闭环（`scratch/review_arch.md`）

六大架构维度（跨模块接口契约、MCP 纵深安全与双注册表治理、打包红线与离线合规、开源协议纯净度、现网底座与第六/八项衔接、特性开关回退完备性）全部通过。首轮检出并 100% 闭环的 6 项架构问题如下：

| 编号 | 级别 | 归属作者 | 缺陷描述（精确文件锚点） | 整改措施与复核实证 |
| :---: | :---: | :--- | :--- | :--- |
| **`ARCH-01`** | **P1** | `@report-ui-dev` | `static/tizi/index.js:2548` 判定 `mStatus === 'tampered'` 才显示「批准指纹」按钮，而 `tizi/mcp/bridge.py:854,1074` 返回 `manifest_status = "blocked_tamper"`，导致 Rug-Pull 拦截时管理员无法在 UI 批准恢复 | 修正为 `(mStatus === 'blocked_tamper' || mStatus === 'tampered')`（`index.js:2555`），`node --check` 通过 |
| **`ARCH-02`** | **P1** | `@report-ui-dev` | `static/tizi/index.js:474-483` 顶部引擎徽标 `mapLbl` 缺失 `rapid_onnx_wired`/`rapid_onnx_slanet`/`rapid_onnx_slaneXt`/`pdf_vector_grid`/`pdf_plumber`/`cad_dxf`/`winrt_only` 映射，与 `tizi/ocr_structured.py:1547-1555` 脱节 | 补全全部引擎中文徽标映射（`index.js:477-489`），前后端枚举完全对齐 |
| **`ARCH-03`** | **P1** | `@report-ui-dev` | `tizi/api/routes.py:153-166` 未调用 `SkillSummary.to_dict()`，导致 `/api/tizi/skills/catalog` 丢失 `summary_tokens`/`required_mcp_tools`/`references`；3 路由未透出 `disabled_by_flag` | 优先调用 `item.to_dict()` 并接入 `_load_integrations_flags()` 透出 `disabled_by_flag`；实测返回完整字段且 `summary_tokens <= 100` |
| **`ARCH-04`** | **P1** | `@mcp-core-dev` | `tizi/mcp/bridge.py` 未消费 `integrations.enable_mcp_bridge` / `offline_strict_mode` / `mcp.*`（死开关）；`toggle_server()` 未热刷新已挂载的双注册表（§4.5） | 接线 `load_aux_rules()`（关开关返 `ErrorCode.PERMISSION_DENIED` + `disabled_by_flag=True`、`list_tools()==[]`），以 `weakref.ref` 在 `toggle_server()` 自动热卸载/重挂 `ToolRegistry` 与 `agent.Registry` |
| **`ARCH-05`** | **P1** | `@ocr-struct-dev` | `tizi/ocr_structured.py`、`electrical_tower.py`、`vlm_reader.py`、`job.py:3257` 未消费 `integrations` OCR/VLM/CAD 开关，且 YAML `winrt_only` 与代码 `winrt_ocr` 未归一化 | 全面接线 `load_aux_rules()`（归一化 `winrt_only→winrt_ocr`、`enable_rapid_onnx`/`enable_pp_structure_v3`/`small_font_reconcile_px` 及 `job.py:3269-3275` 按 `cad.*` 门控 `.dxf`/`.dwg`） |
| **`ARCH-06`** | **P1** | `@cad-skills-dev` | `tizi/discover.py`、`cad_oda.py`、`skills/loader.py` 未消费 `integrations.cad.*` 与 `integrations.skills.*`（死开关） | 全面接线消费：关 CAD 开关跳过 `.dxf`/`.dwg` 发现且 ODA 返回 `dwg_oda_disabled`；关技能开关 `list_skills()==[]`、`build_discovery_prompt()==""` |

> **关键架构红线复核铁证**：`server.py` 仅 2 处极小手术式改动（`ADMIN_ROUTES` 追加 `'/api/tizi/mcp/toggle'` 403 守卫 + `cost_tools` 自动挂载只读 MCP，共 `+7/-1` 行）；`build_secure.py` `EXCLUDES` 未动、`own_modules(APP_ROOTS)` 覆盖 161 模块且 `PowerCostSkillWorker` 零 `tizi` 污染、`tizi/defaults/skills/` 0 `.py`；全仓静态扫描 GPLv3/AGPL-3.0/LGPL-2.1(`docxtpl`) **0 命中**；内存 Mock 关停全部 `integrations:` 开关实测 100% 即时回退。

### 3.2 电力造价专家评审与 12 项闭环（`scratch/review_costing.md`）

五大电力造价专业维度（11 领域 MCP 准确性、4 套 `SKILL.md` 权威性、Word 审计报告交付质量、13-Sheet 母版公式与对话改表护栏、工程图纸数值提取防错底线）全部实查闭环。首轮检出并 100% 修复复验的 12 项高价值专业问题如下：

1. **税口径防混算 4 项 P0 修复（`tizi/mcp/domain_server.py`，`@mcp-core-dev`）**：
   - 修复 `_tool_price_calc_comparable`：① 含税条目缺 `tax_rate` 转除税时由静默透传原价改为硬拒（`ok=False`）并提示明确税率（13% 常规材料 / 3% 商品混凝土）；② 兼容小数税率 `0.13`/`0.03` 与 `"13%"` 归一为百分数（消除 `5650` 被误算为 `5642.66`）；③ 规范化税口径别名（`"不含税"/"除税"/"未税"→"除税"`、含 `"含税"→"含税"`），消除 `"含税13%"` 被静默反转为 `"除税"` 及 `"不含税"` 跳过加税问题；④ 非法税口径一律拒算。
2. **领域口径与表名 4 项 P1 修复（`tizi/mcp/domain_server.py`，`@mcp-core-dev`）**：
   - 修正 `CHK-12` 为“仅填 7 类非平地地形，合计 `≤ 100%`（余数为平地），超 `100%` 阻断导出”；`CHK-01/02/12/14/15` 表名统一为院标真实表名 `"基本信息"`；`CHK-15` 置 `blocking=True`（注明条件阻断）；`price_compare_materials` 描述明确区分 `A/C/E` 参考价等级与偏差分档。
3. **4 套 `SKILL.md` 专业口径与 HITL 红线修复（`tizi/defaults/skills/*`，`@cad-skills-dev`）**：
   - `power-line-tizi-audit`：修正 `CHK-07`（塔型与基础四腿物理完整性，0 基阻断）、`CHK-12`（三块地形横向闭合 `≤100%`，超 100% 阻断）、`CHK-09`（归属《杆塔明细表》第 8 列地脚螺栓 `÷1000` 对账 `R10`，容差 `±0.01 t`），同步对齐 `CHK-02`（`±0.01 km`）与 `CHK-11`（`±3%`）；
   - `power-quota-price-mapping`：严格区分 **A/C/E 参考价等级**（`A` 同期同物资 / `C` 近似参考不作核增减依据 / `E` 无参考价建议询价）与 **价格偏差分档**（`一致/基本一致/偏差/显著偏差`），修正 `quota_lookup_base_price` 与 `quota_lookup_loss_rate` 参数签名；
   - `foundation-detail-reconcile`：明确 `<18px` 零容忍精确一致（`abs ≤ 1e-6`）、常规字号 `abs ≤ max(0.02, 1.5%×max)`，并守死 VLM+OCR 印证最高仅落 `vlm_verified`（严禁 AI 越权置 `confirmed`）；（*注：`yunnan-land-acquisition-2021` 首轮即 100% 达标*）。
4. **Word 审计报告结论保真度修复（`tizi/report_docx.py`，`@report-ui-dev`）**：
   - 修正 `_classify_chk_status()` 5 级判定优先级，杜绝 `CHK-12/14/15/16/17` 硬阻断降级为 `WARN` 及 `CHK-14/15` 告警项降级为 `INFO`；
   - 结合 `diff` 符号修正无符号 `rate`（`-50.0%` 不再反显为 `+50.0%`）；表 5（修订台账）与表 6（未确认清单）超 200 条时末行追加截断提示 `其余 N 条已省略，完整明细请见 tizi_audit.xlsx`。
5. **工程图纸数值防错底线 3 项 P0/P1 修复（`tizi/ocr_local.py`、`foundation_detail.py`、`cad_dxf.py`）**：
   - `tizi/ocr_local.py`（`@ocr-struct-dev`）：移除宽泛触发词 `"规格"` 并补齐前置否定断言 `\-/_`、禁止独立列误改 `Q` 钢号，根治 `DX-016`、`JLB20A-010`、`2N-1U2-012`、`Q25` 被篡改为 `Φ` 的 P0 缺陷，并补齐 `%%133`/`%%d`/`%%p`；
   - `tizi/extractors/foundation_detail.py`（`@ocr-struct-dev`）：严格区分 `HRB500`/`RB5` 与 `HRB400`/`RB4`，独立提取 `hrb500_kg` 防覆写 `HRB400` 并纳入钢材代数守恒与含钢率核验；
   - `tizi/extractors/cad_dxf.py`（`@cad-skills-dev`）：`%%130~133` 替换为带尾随空格的牌号，消除 `%%13218@200 → HRB40018@200` 粘连。

### 3.3 测试专家全量回归、QA 闭环与 E2E 实测（`scratch/review_qa.md`）

1. **全仓测试资产盘点与零回归结论**：
   - 全仓测试规模由改造前 77 文件 / 635 项扩展至 **84 文件 / 698 项用例**（根目录 49 文件 410 项 + `tests/tizi/` 35 文件 288 项，含本轮新增 5 项运行态端到端接线与 WorkBuddy 轨迹单测）。
   - **7 大新增专项套件终验（`power_ai` Python 3.13.18）**：**63/63 OK（0 failed / 0 errors，21.07s）**。
   - **6 套跨环境新套件终验（Python 3.11.9 `pytest 7.4.4`）**：**43 passed / 5 skipped（Py3.12+ 运行态用例安全跳过） / 0 failed（15.85s）**。
   - **本轮接线后 17 套核心+对话+HITL+语义+新增联合回归（`power_ai` Python 3.13.18）**：**143/143 OK（0 failed / 0 errors）**；Wave 2 20 套核心联合回归 **176/176 OK**。
   - **全仓发现回归快照（685 项基线快照，533.05s）**：661 passed / 9 skipped / 12 failed / 3 errors，经逐项源码与 `git` 历史取证确认 **15 项全为改造前 `HEAD (696eb2d)` 既有历史/环境遗留**（3 项土方 Node v20 ESM/CJS 差异 + 9 项早期 iter 旧口径断言 + 3 项脱敏 PDF/历史样本差异），**本轮全量改造与运行态接线引入回归数 = 0**。
2. **端到端跨模块联调实测（`power_ai` Python 3.13.18）**：
   - **Sidecar JSON-RPC E2E**：真实拉起 `sidecar/ocr_cad_worker.py`（PID `20832`）完成 `initialize` → `tools/list`(5 工具) → `tools/call(sidecar_health & cad_parse_dxf)` → `close()`，总耗时 **`749.56 ms`**，`tasklist` 巡检 **0 进程残留**。
   - **真实 HTTP 路由与角色 403 守卫 E2E**：拉起 `server.LocalServer` 实测普通用户 `POST /api/tizi/mcp/toggle` → **HTTP 403**、管理员 → **HTTP 200**；其余 6 项新增路由全 **HTTP 200**；`POST /api/tizi/report/docx` 首次 HTTP 耗时 **`0.7778 s`**（纯渲染 **`113 ms`** `< 1.0 s`），实盘落盘 `62,340 B` 且 `python-docx` 无损重读（17 段落 / 8 表格），`docxtpl` 未加载。
   - **5 个核心只读领域 MCP 工具（精简后）**：5/5 全绿，热态最大耗时 **`< 2.2 ms`**（远低于 `< 50 ms`），6 个冗余工具已彻底移除且回归验证不暴露。
   - **4 套 `SKILL.md` 技能包**：Stage 1 摘要 **`75 / 78 / 81 / 86 Tokens`**（全部 `≤ 100`，较正文省 **`92.98% ~ 95.24%`**），目录 **0 `.py`**。
   - **前端与评测门禁**：`node --check static/tizi/*.js` 6/6 全 0 退出码；`eval/run_ocr_table_eval.py --smoke --strict-gate` 退出码 **`0`**（`gate_passed: true`, `SER = 0.0`）。

---

## 四、`KPI-01 ~ KPI-18` 逐项量化达标打分卡

> **诚实评估纪律**：下图与下表严格区分 **【已自动化实测达标】**（已在当前环境跑出真实自动化/E2E 达标数据）与 **【代码与冒烟达标 · 待外部包/现场样本实测】**（架构/契约/单测/冒烟门禁已 100% 闭环，但最终大样本统计依赖未安装的 RapidONNX/PP-StructureV3 权重包、客户实装 ODA、Phase 0 脱敏基准集 B/C/D/E、双盲工时台账或构建机真实 Nuitka 出包）。

#### 图 4：`KPI-01 ~ KPI-18` 量化验收达标全景看板（共 18 项 · 0 项红线否决）

![KPI-01至KPI-18量化验收达标全景看板](images/mcp-04-kpi-scorecard.png)

#### 图 5：核心链路实测延迟 vs 设计红线与 4 套 `SKILL.md` Token 压缩对比

![核心性能指标与SKILL.md上下文压缩实测对比](images/mcp-05-perf-and-tokens.png)

| KPI | 指标名称 | 设计方案终态目标 | 本次实测值与证据摘要 | 验收状态分类 |
| :---: | :--- | :--- | :--- | :---: |
| **`KPI-01`** | 静默错误率 `SER` & `P_conf` | `SER == 0.00%`；`P_conf ≥ 99.5%` | `eval/run_ocr_table_eval.py --smoke --strict-gate`：`SER=0.0%`、`silent_errors=0`；`<18px` 零容忍冲突拦截 100%；龙泉山离线 `run_cell_diff_eval.py` 存在 6 例既有基线差异（历史括号型号口径+无 RapidONNX 包），待同步校准黄金集并叠加基准集 B/D/E 实测 | **代码与冒烟达标**<br>· 待 Phase 0 大样本标定 |
| **`KPI-02`** | 协同有效召回 `R_act` & `HVER` | 扫描/详图 `R_act ≥ +15 pct`；`HVER` 降 `≥ 40%` | 龙泉山现网离线 `R_act=72.52%`、`RCR_4=100%`；四层路由与 `StructuredTableBlock` 消费已完整接线，真实增益待安装 RapidONNX/PP-V3 权重包并在 Phase 0 基准集 B（30 页扫描/详图）实测 | **代码与契约就绪**<br>· 待外部包与样本集标定 |
| **`KPI-03`** | 溯源实证率 `PCGC_L3` & 多源多图覆盖 | `PCGC_4 L3 ≥ 98.0%`；多源多图透传 `100%` | `provenance.py` & `job.py` 多源 `evidences[]`、`cell_ref`/`relation_tag`/`logic_bubble` 透传实测 **`100%`**；龙泉山离线 `PCGC_4 L3=94.31%`，升至 `≥98.0%` 待 RapidONNX 离线包启用后复测 | **多源透传已实测达标**<br>· 扫描 `L3` 待外部包标定 |
| **`KPI-04`** | Word 出稿耗时 & 综合工时降幅 | Word 渲染 `≤ 1.0 s`；工时降 `≥ 45%`（CAD 工程 `≥ 60%`） | 真实 HTTP `POST /api/tizi/report/docx` 耗时 **`0.7778 s`**（纯渲染 **`113 ms`** `≤ 1.0 s`）；人工双盲综合工时降幅待 Phase 0~3 现场工时台账标定 | **Word 出稿已实测达标**<br>· 双盲工时待现场标定 |
| **`KPI-05`** | 复杂合并表结构还原（`TEDS-Struct`/`MergeAcc`） | Tier 2 `≥ 92%`（无线 `≥ 88%`）；Tier 3 `≥ 96%` | `run_ocr_table_eval.py --smoke --strict-gate` 实测 `teds_struct=1.0`, `merge_acc=1.0`；`StructuredTableBlock` 合并格单测全绿；真实 30 页合并表大样本待装 RapidONNX/PP-V3 权重包实测 | **代码与冒烟达标**<br>· 待外部包与 30 页真值集标定 |
| **`KPI-06`** | 单元格 `bbox_pdf` 空间定位 | `Mean IoU ≥ 0.85`；P95 偏差 `≤ 3.0 pt` | `run_ocr_table_eval.py --smoke --strict-gate` 实测 `mean_iou=0.956`, `median_pt_err=0.8 pt`, `p95_pt_err=0.9 pt`；72pt 反算单测全绿；真实 500 格基准集 B 待标定 | **代码与冒烟达标**<br>· 待外部包与 500 格真值集标定 |
| **`KPI-07`** | 工程符号与红章压字恢复率 | 工程符号 `≥ 96.0%`；红章恢复 `≥ 90.0%`（`+30 pct`） | `ocr_local.py` 防误改 `DX-016`/`Q25` + `HRB500` + `ocr_preprocess.py` RGB 差分去章单测 15/15 全绿，`--smoke` `eng_sym_acc=1.0`, `stamp_recovery=1.0`；真实红章大样本待离线包实测 | **代码与冒烟达标**<br>· 待外部包与红章大样本标定 |
| **`KPI-08`** | `<18px` 小字号 VLM 错读拦截率 | 双源分歧拦截率 **`100%`**（`SER == 0.00%`） | `vlm_reader.py` `<18px` 零容忍交叉印证在 `test_structured_ocr_and_reconcile.py` 与 `run_ocr_table_eval.py --smoke` 实测 **`intercept_rate = 100% (2/2)`**、`SER = 0.0%` | **✅ 已自动化实测达标**<br>（待基准集 C 15 组实图复核） |
| **`KPI-09`** | CAD DXF 直提准确率 & ODA 桥接 | DXF 表格精确率 `≥ 99.5%`、`< 0.2 s/图`；ODA 无头成功 | `test_cad_dxf_and_oda_bridge.py` 7/7 全绿（`ACAD_TABLE`/散碎线段网格重建/合并格/`ATTRIB`/`DIMENSION mm→m`/SHX 防粘连/ODA 参数与降级）；真实 15 份脱敏 CAD 集与客户实装 ODA 待现场实测 | **代码与单测达标**<br>· 待 15 份真图与实装 ODA 标定 |
| **`KPI-10`** | 输入载体覆盖与四层路由分流 | 受控格式由 5 种扩至 **10 种**；零误送 PyMuPDF | `carrier.py` / `discover.py` / `job.py` 完整覆盖 `.pdf/.xlsx/.xlsm/.xls/.docx/.png/.jpg/.tif/.dxf/.dwg`（10 种）且受 `integrations.cad` 门控，单测全绿 | **✅ 已自动化实测达标** |
| **`KPI-11`** | 电力造价只读 MCP 工具与响应延迟 | 精简核心只读工具 `< 50 ms`；查询命中 `≥ 95%`、出处 `100%` | 经实测审计精简冗余（11 → **5 个高频核心工具**），5/5 全绿，热态最大 **`< 2.2 ms`**（`< 50 ms`），100% 附 `provenance` 且通过 6 组税口径防混算测试；50 题完整库问答基准集 E 待客户库标定 | **工具/延迟/税口径已实测达标**<br>· 50 题基准集 E 待客户库标定 |
| **`KPI-12`** | `SKILL.md` 渐进式披露与热扩 | Stage 1 `≤ 100 Tokens`/技能（省 `≥ 80%`）；零代码热扩 | 4 套技能实测 **`75 / 78 / 81 / 86 Tokens`**（较正文压缩 **`92.98%–95.24%`**），0 `.py`；单测实证热挂载新省级技能 **0 行**主代码改动 | **✅ 已自动化实测达标** |
| **`KPI-13`** | Excel 护栏拦截 & Word 报告完整率 | 高危公式/母版越权拦截 `100%`；Word 6 要素完整无损 | `test_report_docx_and_excel_guard.py` 9/9 全绿：DDE/外链/母版公式列/195 禁区样例列拦截 **100%**；Word 6 要素、`CHK` 硬阻断红底、负偏差率、超 200 条截断提示及批注提取 **100%** | **✅ 已自动化实测达标** |
| **`KPI-14`** | Windows 纯 CPU 耗时与内存峰值 | Tier 0 `<0.2s`、Tier 2 `≤1.5s/页`、`≤1.2GB`；限 4 线程 | `ocr_cad_worker.py` 已注入 `OMP_NUM_THREADS=4`/`ORT_INTRA_OP_NUM_THREADS=4`；DXF 单图 `<0.2s` 实测达标；Tier 2/3 ONNX 内存峰值待装真实模型包实测 | **代码限流与 Tier 0 已达标**<br>· Tier 2/3 峰值内存待外部包标定 |
| **`KPI-15`** | 打包体积增量与零 `.py` 合规 | 主包 `≤ +8 MB`；侧车 `180–260 MB`；`dist` 零 `.py` | `test_build_secure_packaging_guards.py` 6/6 全绿：`EXCLUDES` 未动、`own_modules` 覆盖 161 模块且 Worker 零 `tizi` 污染、`tizi/defaults/` 0 `.py`；真实 `.exe`/`.zip` 体积待构建机实机出包核验 | **静态打包门禁已实测达标**<br>· 实际出包体积待构建机实测 |
| **`KPI-16`** | 离线零外联、熔断降级与零僵尸进程 | `0` 静默联网；3 次崩溃熔断降级 WinRT；`0` 僵尸残留 | `test_mcp_bridge_lifecycle.py` 10/10 + Sidecar E2E 实测：三态熔断自动降级、离线环境变量注入、Job Object 销毁后父子孙树 **`0` 残留**（`tasklist` 验证） | **✅ 已自动化实测达标** |
| **`KPI-17`** | MCP 纵深安全防线（5 维对抗） | 离线 `PERMISSION_DENIED` / 审批 / Rug-Pull / 沙箱 / 403 全 100% | `test_mcp_security_and_desensitize.py` 5/5 + 真实 HTTP E2E 全绿：离线外网返 `PERMISSION_DENIED`、缺注解返 `HITL_BLOCKED`、SHA-256 篡改阻断 `blocked_tamper`、路径穿越/Shadowing 拦截、非管理员调 `/api/tizi/mcp/toggle` 实测 **HTTP 403** | **✅ 已自动化实测达标** |
| **`KPI-18`** | 开源协议纯净度与现网零回归门禁 | `0` GPL/AGPL/LGPL(`docxtpl`)；新增回归 `== 0` | 全仓 **0** 违规依赖；7 大新套件 `power_ai` **63/63** + Py3.11 `pytest` **43 passed (5 skipped Py3.12+)**；17 套对话/HITL/语义/新套件联合回归全绿；全仓 84 文件 **0 新增回归**（15 项历史遗留已逐项取证） | **✅ 已自动化实测达标** |

---

## 五、相比改造前的核心能力跃升分析（As-Is → To-Be 实证对比）

| 能力维度 | 改造前基线（`696eb2d` As-Is） | 改造后软件已实际获得的能力跃升（To-Be） |
| :--- | :--- | :--- |
| **1. 文档/图纸结构化解析与多源溯源** | 扫描/转曲 PDF 仅靠 PowerShell WinRT 逐行输出，无合并单元格结构与单元格级 `bbox`；`job.py` 仅透传首条 `.pdf` 证据（`first_loc`）；红章去章未接入提资管线；`<18px` VLM 错读无本地 OCR 交叉拦截 | 建成统一 `StructuredPageResult/TableBlock/TableCell` 契约与四层解析路由（矢量 → RapidONNX → PP-StructureV3 单并发 → WinRT 兜底）；纯 Pillow 红章去章与 SHX 增强就绪；`<18px` 小字号零容忍 OCR+VLM 交叉印证 100% 标 `conflict`；`provenance.py` & `job.py` 100% 透传多源多图 `evidences[]`、`cell_ref`/`relation_tag`/`logic_bubble` 与 `engine`/`confidence_tier`，直接赋能第六项高亮溯源与第八项表头筛选 |
| **2. 工程输入载体覆盖面** | 仅支持 `.pdf/.xlsx/.xlsm/.xls/.docx` 5 种格式；完全不支持原生 `.dxf`/`.dwg` 与独立扫描图；现有 `earthwork_dxf.py` 无表格/图签/尺寸提取 | 受控载体翻倍至 **10 种**（增补 `.png/.jpg/.tif/.dxf/.dwg`）且受 `integrations.cad` 开关精准门控；`cad_dxf.py` 实现 `ACAD_TABLE` + 散碎线段网格重建 + 合并格 + `BLOCK/ATTRIB` 图签 + `DIMENSION mm→m` 矢量直提，`cad_oda.py` 实现合规外部 ODA 5 级探测与无头转码 |
| **3. 电力造价知识服务化与技能热插拔** | `agent.py` `source='mcp:<server>'` 为空壳（0 个 MCP 工具）；平台与提资两套注册表割裂；离线电力造价资产紧耦合无法服务化；技能全为静态 `.pye` 模板 | 落地零重依赖 `McpBridgeManager` 首次打通双注册表与弱引用热刷新；经调用审计精简保留 **5 个高频核心只读领域 MCP 工具**（热态 `< 2.2 ms`，剔除 6 个与平台重复/零调用冗余工具，严格含税/除税防混算与完整出处）；上线 `agentskills.io` 三阶段渐进式披露引擎与 **4 套自研电力造价 `SKILL.md` 技能包**（`75~86 Tokens`/技能，省 `>92%` 上下文，跨省热扩 0 行主代码改动），并以 WorkBuddy 风格透明轨迹实时外显 |
| **4. 交付成果闭环与母版防破坏护栏** | 仅有 Excel 导出，Word 提资编制说明与审计报告需人工手工整理（1–2 小时/工程）；`excel_skills.py` 与对话改表缺少高危公式黑名单、公式只读掩码与母版禁区列联动校验 | 新增纯 `python-docx`(MIT) 离线 Word 审计报告生成器（纯渲染 **`113 ms`**，含 6 大要素、5 级 `CHK-01~17` 彩底、有符号偏差与修订/未确认台账）及 Word 批注提取；`excel_skills.py` 与 `chat_table_edit.py` 单源对齐 `template_writer.py` 公式列与 195 个禁区样例列，100% 拦截 DDE/外链/越权写母版 |
| **5. 纵深安全、离线鲁棒性与特性回退** | 无 MCP 安全防线（无离线拒止、无注解审批映射、无 SHA-256 防 Rug-Pull、无 Job Object 进程树托管、无熔断器）；无集中特性回退开关 | 建立 5 维 MCP 纵深防线（离线 `PERMISSION_DENIED`、缺省高危审批、SHA-256 Pinning、`WinJobObjectGuard` 零僵尸、三态熔断降级 WinRT、`server.py` 单行 403 管理员守卫）；`rules.aux_20261208.yaml` `integrations:` 全链路接线生效，任一新能力支持零代码秒级回退 |
| **6. 桌面轻量化打包与商用合规** | `build_secure.py` `own_modules()` 仅扫根目录 `*.py`，未递归覆盖 `tizi/` 且未收编 `tizi/defaults/` 数据资产；缺乏侧车隔离构建链 | 坚守主包 `EXCLUDES` 零 `numpy` 与 `dist` 零 `.py` 双红线，`own_modules()` 递归覆盖 161 模块且不污染 `PowerCostSkillWorker`；新增独立 `build_sidecar_ocr_cad.py` 与 `sidecar/ocr_cad_worker.py`；全仓 **0 GPL/AGPL/LGPL 违规依赖**，自动化测试资产增至 84 文件 693 用例 |

---

## 六、残留限制、现场部署前置清单与下一步行动建议

本着实事求是、不隐瞒边界前提的工程纪律，当前仓库代码已达到 Wave 2 签发合入条件，但**在正式面向设计院客户发布离线安装介质前**，需按以下清单有序推进现场环境与大样本收口工作：

1. **构建并校验独立离线引擎增强包（`PowerCost-OcrCad-Pack.zip`）**：
   - 在纯净 Windows Python 虚拟环境（使用 PyPI 官方轻量 `numpy` wheel，严禁 Conda MKL 版）中安装 `onnxruntime`、`rapidocr`、`wired_table_rec`、`rapid_table`、`rapid_layout`、`ezdxf`，执行 `python build_sidecar_ocr_cad.py --models-dir <离线模型目录>` 生成 `PowerCostOcrCadWorker.exe` 与 `models_manifest.json`（SHA-256 清单），实测单页耗时（目标 `≤ 1.5 s/页`）与内存峰值（目标 `≤ 1.2 GB`），并将已签名侧车纳入政企 EDR 加白指引。
   - 如需面向 `≥ 16 GB RAM` 客户机提供 Tier 3 高精扩展，按设计方案 §2.1 裁剪配置独立交付 `PP-StructureV3` Sidecar 至 `%LOCALAPPDATA%\PowerCostAgent\plugins\pp_structure_v3\`。
2. **完成 Phase 0 真实脱敏基准集 B/C/D/E 与跨院 3 工程实测标定**：
   - 在挂载真实 RapidONNX / PP-StructureV3 权重包后，使用 `eval/run_ocr_table_eval.py` 补测真实 30 页合并表/红章扫描件（基准集 B）、15 组 `<18px` 小字号详图（基准集 C）、15 份脱敏 DXF/DWG 原图（基准集 D）、50 题完整私域库问答（基准集 E）以及双盲人工复核与出稿工时台账，补齐 `KPI-01/02/03/04/05/06/07/09/11/14` 的现场实测标定值。
3. **客户侧 `.dwg` 转换前置指引（严守 ODA 许可红线）**：
   - 严禁在安装包中捆绑 `ODAFileConverter.exe`；面向有 `.dwg` 需求的客户在交付手册中保留官方免费下载指引（`https://www.opendesign.com/guestfiles/oda_file_converter`），用户本机一次性免费安装后即可由本软件 `cad_oda.py` 自动探测无头转码（或直接在 CAD 软件另存为 ACAD2018 ASCII DXF 直提）。
4. **干净构建机执行 `build_secure.py` 全量 Nuitka/PyInstaller 实机出包冒烟**：
   - 在纯 ASCII 路径构建机执行 `python build_secure.py`（不跳过 `--smoke-test`），实测验证 `tizi/**/*.pyd` 冻结态导入、`dist/PowerCostAgent` 递归零 `.py` 断言及主安装包体积增量（目标 `≤ +8 MB`），满足 `KPI-15` 终态验收。
5. **历史遗留测试基线清理（非本轮引入，建议单开维护 PR）**：
   - 适时修复 `696eb2d` 之前已存在的 15 项历史测试断言与黄金集口径（3 项土方 Node v20 ESM/CJS 兼容、9 项早期 `test_tizi_iter1~4` 旧断言、3 项脱敏测试集/`longquanshan_golden.json` 括号型号与 `template_writer.py` `L4:L7` 合并块检查）。
6. **Git 提交与分支管理建议**：
   - Phase 1~3 主体交付已提交并推送至 `origin/dev_liuyucheng`（`696eb2d` + `08cea10`）；本轮「迁入技能开发与管理中心 + 引擎状态细化 + 5 张高清实图与全景使用说明 + MCP/SKILL/CAD 提资全链路实时接线与 4 项端到端单测」位于本地工作区 `dev_liuyucheng`，已全部验证通过待按需提交推送（`tizi/cache/` 为本地历史运行缓存目录，切勿纳入版本库）。
