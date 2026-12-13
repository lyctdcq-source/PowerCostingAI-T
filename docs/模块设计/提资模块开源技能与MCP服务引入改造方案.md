# 提资模块开源技能与 MCP 服务引入改造方案

| 项目 | 内容 |
| --- | --- |
| 文档版本 | v1.2（实施落地同步版：UI 收口至「技能开发与管理」、WorkBuddy 透明执行轨迹、MCP 精简至 5 核心只读工具、`server.py` 两处微改与运行态接线闭环） |
| 编制日期 | 2026年12月11日（2026年12月12日 实施同步） |
| 最终北极星目标摘要 | 严守 **`SER == 0.00%`**（零静默错误）与现网 **635+ 单测零回归**底线；实现：① 扫描/转曲复杂合并表还原 `TEDS-Struct ≥ 92%`（Tier 3 可选 `≥ 96%`）、单元格 `bbox_pdf` P95 偏差 `≤ 3.0 pt`（`Mean IoU ≥ 0.85`）、`PCGC_4 L3 ≥ 98.0%`、多源多图透传 `100%` 及 `<18px` 小字号 OCR+VLM 分歧 `100%` 拦截；② 受控输入载体由 **5 种扩至 10 种**（增补独立扫描图与原生 `.dxf/.dwg`，DXF 表格精确率 `≥ 99.5%`）；③ 五大电力造价私域库封装为 **11 个只读 MCP 工具**（查询命中率 `≥ 95%`、出处引用 `100%`）并上线 **4 套 `SKILL.md` 技能包**（发现阶段 `≤ 100 Tokens/技能`、跨省热扩 `0` 行主代码改动）；④ 纯 `python-docx`(MIT) **`≤ 1.0 s`** 离线出院标 Word 审计报告，综合人工复核与出稿工时降 **`≥ 45%`**（含 CAD 原图工程 **`≥ 60%`**）；⑤ 纯 CPU 桌面主包增量 **`≤ +8 MB`**、`dist` 零 `.py`、`0` GPL/AGPL/LGPL 依赖、`0` 静默联网、`0` 僵尸子进程 |
| 需求依据 | `docs/现场沟通记录/2026年12月11日下午沟通记录.md`（第七项为主体，深度衔接第六项“高亮查询数量来源重新设计”与第八项“提资表头过滤排序改造”） |
| 现网代码基线 | 当前工作分支 `dev_liuyucheng`（*注：仓库 `AGENTS.md` 约定本机日常开发分支为 `dev_ludongai`，后续编码实施前须按约定核对并切换分支，严禁直接修改或推送 `main`*）；自动化测试基线 **77 个测试文件 / 635 项 `def test_` 用例**（平台 48 文件 399 项 + 提资 29 文件 236 项）；黄金评测基线 `eval/datasets/longquanshan_golden.json`、`eval/run_golden_eval.py` 与 `eval/run_cell_diff_eval.py --strict-gate` |
| 适用模块 | 提资核心模块（`tizi/`）、平台智能体与技能底座（`agent.py`、`skill_runtime.py`、`pipeline_skills.py`、`custom_skills.py`、`workflow_skills.py`、`skill_templates/`、`server.py`）、文档/报表/CAD/知识库底座（`document_tools.py`、`excel_skills.py`、`earthwork_dxf.py`、`quota_library.py`、`price_library.py`、`knowledge.py`、`domain_kg.py`）及打包构建链（`build_secure.py`） |
| 约束红线 | ① Windows 10/11 WebView2（`gui='edgechromium'`）桌面端；② Python 3.11+（开发机含 3.13）；③ 离线优先、**纯 CPU 无本地 GPU**（`skills.json` 声明 `gpu: false`）；④ `build_secure.py` 的 `EXCLUDES = ['pandas', 'numpy', 'matplotlib', 'scipy']`（L32）与 **`dist/PowerCostAgent` 零 `.py` 硬断言**（L133, L204-206）；⑤ 商用闭源软件开源协议严禁强传染（GPLv3 / AGPL-3.0）、静态编译 LGPL-2.1 风险及无 LICENSE 源码直接复用；⑥ 严禁外部工具绕过 `DesensitizeGateway` 脱敏、`workbook_store_patch` 唯一底稿写守卫及 `tizi/template_writer.py` 13-Sheet 院标母版保护 |
| 对标范式 | 复用 `local_llm_runtime.py`（`llama-server.exe` 本地侧车）与 `tizi/api/routes.py` 扩展路由分发模式（免改 `server.py` 主干分发逻辑，仅在 `server.py` `ADMIN_ROUTES` 追加 403 守卫并在 `cost_tools` 自动挂载只读 MCP 工具）；管理 UI 统一收口至平台现有「技能开发与管理」（`#skillStudio` 第 4 组）；详细验收实证见 `docs/模块设计/提资模块开源技能与MCP服务引入完成分析报告.md` |

---

## 一、改造背景、现网技能实现盘点与核心痛点

### 1.1 业务诉求与 `20261211` 沟通第六/七/八项联动定位

依据《2026年12月11日下午沟通记录.md》（L39-63），本次迭代并非孤立接入外部插件，而是围绕**第六项（高亮溯源重设计）—第七项（开源技能/MCP 引入）—第八项（类 Excel 表头过滤排序）**构成的工程铁三角协同演进，同时衔接第一项第 5 点“数据表置信度区分颜色”：

| 沟通记录项 | 原始业务诉求（`2026年12月11日下午沟通记录.md`） | 与本轮开源技能 / MCP 改造的架构衔接点 |
| :--- | :--- | :--- |
| **第六项：高亮查询数量来源重新设计**（L39-45） | 现有定位不准确、很多地方没有；要求：① 单一数据来源标记框选展示，有逻辑则旁挂气泡说明；② 多数据源合理多图展示、呈现多图对应关系并附气泡注释 | 现网 `tizi/ocr_local.py` / `tizi/ocr_layout.py` 仅输出整行文本，缺少单元格级物理坐标；且 `tizi/job.py:1090, 1167-1177, 1464-1476` 仅取 `evidences[]` 首条 `.pdf` 证据（`first_loc`）。引入带 **`cell_bboxes` 单元格级坐标** 的离线表格还原引擎与带矢量实体坐标的 **`ezdxf`** 后，须将统一中间表示 `StructuredTableCell` 写入 `tizi/provenance.py` 的 `evidences[]`（扩展 `relation_tag`、`logic_bubble` 字段），为前端单源精确框选与多图气泡溯源提供真值底座 |
| **第七项：免费开源技能或 MCP 服务引入**（L47-61） | 调研免费开源的、与电力技术/电力工程/工程造价、图纸识别、报表编辑相关的技能或 MCP 服务集成到提资模块；明确给出两大参考例：① **PP-StructureV3**（保留表头、单位、合并单元格、单元格级坐标的可控无大模型流水线）；② 头条文章《开源 OCR 神器：把 PDF 和图片变成 AI 能吃的数据》 | **本方案核心正文**：建立统一 `MCP Client Bridge` 与 `agentskills.io` `SKILL.md` 融合底座，分层集成：① 离线纯 CPU 文档解析与合并单元格还原引擎；② DXF/DWG 工程图纸解析通道；③ 电力造价与规范知识库内部 MCP Server；④ Word 提资审计报告与 Excel 安全增强技能，全链路严守商用合规、脱敏、审批与 `build_secure.py` 打包红线 |
| **第八项：提资表头参考 Excel 过滤、排序改造**（L62）与第一项第 5 点（L9-13） | 提资明细表头增加类 Excel 过滤、排序实用功能；按直接提取、预设规则、多步 AI 思考、无预设兜底区分置信度颜色 | 后端 `/api/tizi/table`（`server.py:2637-2663` & `tizi/job.py:1117-1198`）目前仅支持固定 `flt`/`q`/`category`/`unit_wt_anomaly` 参数。本方案在 `prov` 字典中标准化写入 `engine`（如 `rapid_onnx`/`pp_structure_v3`/`cad_dxf`/`mcp_price`）与 `confidence_tier` 四级枚举，使第八项前端多列筛选/排序与四色置信度染色开箱即用 |

### 1.2 现网已完成底座 vs 本轮升级核心目标对照表

为严守“复用稳定底座、杜绝推倒重来”的架构纪律，下表基于源码审计精确划定现网已有资产与本轮改造增量边界：

| 能力域 | 现网已完成底座（经源码核实，直接复用） | 本轮升级核心目标（增量改造与扩展） |
| :--- | :--- | :--- |
| **平台 Agent 与 4 套技能体系** | ① `agent.py`（214 行）：`Tool(source='builtin'\|'mcp:<服务器名>')`（L18-28）、`Registry`（L31-57）、`NAME = ^[A-Za-z0-9_-]{1,64}$`（L13）、JSON Schema 子集校验 `check()`（L60-101）、双向脱敏循环 `run()`（L149-214）；<br>② `skill_runtime.py`（177 行，9 个规则技能受限 AST + 10,000 步/1s 预算）；<br>③ `pipeline_skills.py`（392 行，15 个流程技能 `PipelineContext` + 17 个允许标准库）；<br>④ `custom_skills.py`（112 行，`PowerCostSkillWorker.exe` 独立子进程 5s 超时）；<br>⑤ `workflow_skills.py`（216 行，11 个对话流程技能）；`skill_templates/` 共 24 个 `.py` 模板（打包加密 `.pye`）；<br>⑥ `server.py`：`cost_tools`（L2134-2198）、写审批闸门 `edit_gate()`（L1761-1774）+ `request_approval()`（L1722-1745，`APPROVAL_TIMEOUT=900`）+ `POST /api/approval`（L4872-4873） | ① 新增零重依赖 `MCPBridgeManager` 首次真正激活 `agent.py` 预留的 `source='mcp:<server>'` 能力；<br>② 打通平台 `agent.Registry` 与提资 `tizi.harness.registry.ToolRegistry` 双注册表，共享 `edit_gate` 审批、脱敏与审计日志；<br>③ 在不破坏 24 个现有加密 `.pye` 模板的前提下，新增 `agentskills.io` `SKILL.md` 三阶段渐进式披露加载器，沉淀版本化电力造价技能包 |
| **提资编排、底稿与校验底座** | ① `tizi/harness/registry.py`（184 行）：`ToolRegistry` + `@register_tool`，已注册 **14 模块 22 个工具**（`READ_ONLY` 4、`ARTIFACT_WRITE` 16、`STORE_MUTATE` 1 即 `workbook_store_patch`、`EXPORT` 1 即 `tizi_excel_export`）；<br>② `tizi/harness/workspace.py`（180 行）：12 个沙箱子目录 + `externalize_if_large()`（`>2048 B` 或 `>20 条` 自动外置）；<br>③ `tizi/harness/graph.py`（288 行）：`TiziGraphRunner` LangGraph `N1~N9` 状态图 + `SqliteSaver` 检查点 + `N7 HITL` 中断恢复；<br>④ `tizi/harness/gateway.py`（459 行）：`DesensitizeGateway`（L32-110）+ `VlmGateway`（L195-459，并发上限 4、裁图上限 3、1568px 缩放、指纹缓存）；<br>⑤ `tizi/harness/grounding.py`（14 项物理值域 + 引文定位）、`tizi/harness/store.py`（`is_human_protected`/`patch_store_cell`/`evaluate_export_gate`）、`tizi/harness/memory.py`（`EnterpriseMemory`）；<br>⑥ `tizi/pipeline.py`（4494 行）：7 步确定性管线与 **`CHK-01~17`** 全量跨表校验（L2199-4192）；<br>⑦ `tizi/store.py`（5327 行）9 张业务表 + `tizi/provenance.py`（185 行）`make_prov`/`evidences[]`/`revisions[]` | ① 为 22 个内置工具补齐 Pydantic `input_schema` 映射并允许 MCP 工具以 `mcp__<server>__<tool>` 注册进 `ToolRegistry`，强制落实 `ToolAnnotations → SideEffectLevel` 映射与 `>2048 B` 外置；<br>② 严守 `workbook_store_patch`（`tizi/tools/store_patch.py:23-78`）唯一底稿写入口不变；<br>③ 升级 `tizi/schemas/` 新增 `StructuredPageResult`/`StructuredTableBlock`/`StructuredTableCell`（`extra="forbid"`）契约；<br>④ 升级 `tizi/tools/vlm_reader.py:43-103` `reconcile_vlm_and_ocr()` 实现本地 OCR 数字 Token 与 VLM 交叉印证；<br>⑤ 扩展 `tizi/job.py` 突破首条证据限制，支撑多图多源气泡溯源 |
| **OCR、版面、载体与提取底座** | ① `tizi/ocr_local.py`（220 行）：`clean_ocr_engineering_text()`（L27-38）、`ocr_pdf_region()`（L129-220）三级回退（**已预留 `rapidocr_onnxruntime` 导入分支 L153** → `pytesseract` → `_WinRtOcrWorker` 常驻 PowerShell L44-126）；<br>② `tizi/ocr_layout.py`（453 行）：`OCR_LAYOUT_VERSION = "winrt-layout-v1"`（L21），强耦合 WinRT 批量识图；<br>③ 根目录 `local_ocr.py`（467 行）：含 **RGB 红通道差分（`r-g`/`r-b`）+ 网格连通域聚类 + 周边纸张底色替换** 红章检测去章 `detect_and_clean_stamps()`（L92-236）；<br>④ `tizi/grid_parser.py`（399 行）：`GridCellExtractor` + `BandClusterExtractor` + `HeaderTreeBuilder`；<br>⑤ `tizi/carrier.py`（93 行）：`N0_NATIVE / T0~T3 / T2+T0 / T2+T3`；<br>⑥ `tizi/job.py:3210` & `tizi/discover.py:725-727` 支持 `.pdf/.xlsx/.xlsm/.xls/.docx`；<br>⑦ `tizi/extractors/foundation_detail.py`（1753 行）与 `electrical_tower.py`（732 行） | ① 落地 **四层分级解析路由**：Tier 0 CAD 矢量直通 + Tier 1 `PyMuPDF`/`pdfplumber` 矢量 PDF + Tier 2 **RapidAI 纯 ONNX 主力栈**（`RapidOCR` PP-OCRv5 + `RapidLayout` + `wired_table_rec` / `RapidTable SLANet_plus`）+ Tier 3 可选 `PP-StructureV3`（`paddleocr-mcp`）与 `SLANeXt_wired` 高精侧车；<br>② 复用 `local_ocr.py:92-236` RGB 红通道差分与连通域红章去章（并可按需叠加 HSV 高饱和红/洋红通道增强）+ 300–400 DPI SHX 细笔画增强作为扫描图统一前处理；<br>③ `tizi/carrier.py` 新增 `N1_CAD_DXF` / `N1_CAD_DWG`，`tizi/extractors/cad_dxf.py` 基于 `ezdxf` + 用户自装 ODA File Converter 实现矢量网格重建，彻底免除 CAD 转图 OCR 误差 |
| **报表、Word 与 CAD 底座** | ① `tizi/template_writer.py`（2446 行）：13-Sheet 院标母版回填、`ALLOWED_PROTO_FORMULA_COLS`（L76-81）、`FORBIDDEN_PROTO_DEFAULT_COLS`（L84-95）、`_sanitize_data_validations`（L176-245+）、`_sync_material_unit_range`（L139-173）、双轨及按工程/电压分卷导出；<br>② `excel_skills.py`（171 行）：基于 `openpyxl`/`xlrd` 无 Excel 读写；<br>③ `document_tools.py`（359 行）：文档抽取（拒 `.dwg`）、通用 Word 报告（`write_report` L265-359）；<br>④ `earthwork_dxf.py`（278 行）：纯 Python ASCII DXF 9 类实体读写，拒二进制 DXF/DWG，不支持 `ACAD_TABLE`/`BLOCK`/`ATTRIB`/`DIMENSION` | ① 坚守 `tizi/template_writer.py` 独占 13-Sheet 院标母版写权，绝不允许通用 Excel MCP 裸写母版；<br>② 借鉴 `haris-musa/excel-mcp-server` 升级 `excel_skills.py` 补齐元数据/公式只读掩码、公式安全黑名单与目录白名单沙箱；<br>③ 基于 **`python-docx`（MIT，零 LGPL 风险）** 新增 `tizi/report_docx.py` 确定性生成《输变电施工图提资编制说明与校验审计报告.docx》，并在 `document_tools.py` 补齐 Word 结构/批注只读提取；<br>④ 保留 `earthwork_dxf.py` 不动，提资新增独立 `tizi/extractors/cad_dxf.py` |
| **电力造价与知识资产底座** | ① `quota_library.py`（242 行，`QuotaStore` + `domain_knowledge/price_rules.json`）；<br>② `price_library.py`（700 行，BM 召回 + 含除税可比价 + A/C/E 分级）；<br>③ `knowledge.py`（142 行，SQLite FTS5 BM25 规范/自定义规则检索）；<br>④ `domain_kg.py`（750 行，`DomainKnowledge` 分类/线密度/单重/一致性校验）；<br>⑤ `tizi/aux_rules.py`（137 行，`rules.aux_20261208.yaml` `st_mtime_ns` 热加载） | 封装为内部标准只读 MCP Server **`powercosting-domain-mcp`**（`tizi/mcp/domain_server.py`，默认进程内直调 + 可选 `stdio` 暴露），统一服务平台对话 Agent 与提资 `N4/N4-D/chat_driver`，填补开源社区在国网/南网定额与地方规则上的结构性空白 |
| **桌面端打包、路由与侧车模式** | ① `desktop.py`（200 行）WebView2 + `server.LocalServer` + `protected.guard()`；<br>② `tizi/api/routes.py`（206 行）兜底分发扩展路由（无需改 `server.py` 主干路由）；<br>③ `build_secure.py`（261 行）：Nuitka 2.7 + PyInstaller、`EXCLUDES`（L32）、`PowerCostSkillWorker.exe`（L184-190）、`local_llm/` 侧车条件打包（L172-174）、`dist/PowerCostAgent` 零 `.py` 断言（L133, L204-206） | ① 新增 6 个 `/api/tizi/*` 扩展路由分发全落 `tizi/api/routes.py`（免改 `handle_tizi_get/post` 主干逻辑，仅在 `server.py:293` 的 `ADMIN_ROUTES` 增量追加 `'/api/tizi/mcp/toggle'` 1 行配置实现管理员 403 硬守卫）；<br>② 沿用 `local_llm_runtime.py` + `PowerCostSkillWorker.exe` 先例，以预编译 `.exe`/`.pyd` 侧车与 `%LOCALAPPDATA%\PowerCostAgent\plugins\` 目录彻底破解 `EXCLUDES` 与零 `.py` 硬断言 |

### 1.3 核心差距与痛点编号表（`GAP-SKL-01` ~ `GAP-SKL-08`）

| 差距编号 | 精确代码锚点 | 现网现状与工程痛点 | 影响范围 |
| :--- | :--- | :--- | :--- |
| **`GAP-SKL-01`** | `agent.py:18, 31-57`<br>`server.py:2134-2198`<br>`tizi/harness/registry.py:29-184` | 存在平台 `agent.Registry` 与提资 `ToolRegistry` 两套割裂注册表；`agent.py` 虽预留 `source='mcp:<server>'` 但现网零实现、无 MCP Client Bridge；提资 22 个内置工具均未填 `input_schema`，无法以统一 JSON Schema 暴露或对接 MCP 生态 | 平台 Agent 与提资工作台无法消费任何外部或内部标准 MCP 服务 |
| **`GAP-SKL-02`** | `tizi/ocr_local.py:129-220`<br>`tizi/ocr_layout.py:21, 303-413`<br>`requirements.txt:1-13` | `tizi/ocr_local.py:153` 虽预留 `rapidocr_onnxruntime` 导入但未入依赖，Windows 现网实际全部落到 PowerShell WinRT `OcrEngine`；无版面切分、无合并单元格 `rowspan`/`colspan` 还原、无单元格级物理 `bbox` | 扫描件/转曲 PDF 杆塔明细表错行粘连；直接阻塞沟通记录第六项“单元格框选高亮与多图气泡溯源” |
| **`GAP-SKL-03`** | `tizi/grid_parser.py:90-353`<br>`tizi/extractors/foundation_detail.py:777-1195`<br>`tizi/extractors/electrical_tower.py:394-680`<br>`tizi/tools/vlm_reader.py:43-103` | `GridCellExtractor` 仅对有矢量文字层且框线完整的 PDF 生效；遇到无文字层 CAD 转曲 PDF、红章遮挡、密集合并表或 `<18px` 小字号基础详图时，WinRT 逐行拼列易丢塔（触发 `<95%` 回退清册），单靠 VLM 又存在小字号数字（`0/8/6/9`）稳定错读且缺少高 DPI 本地 OCR 数字 Token 强制交叉印证 | 基础库与电气杆塔明细表人工复核工作量大，高成本 VLM 预算消耗快 |
| **`GAP-SKL-04`** | `tizi/carrier.py:21-93`<br>`tizi/job.py:2144, 3210`<br>`tizi/discover.py:725-727, 1123`<br>`earthwork_dxf.py:8, 78-81` | 提资输入白名单仅含 `.pdf/.xlsx/.xlsm/.xls/.docx`，完全不支持 `.dxf`/`.dwg` 施工图源文件；现有 `earthwork_dxf.py` 拒绝二进制 DXF/DWG 且缺失 `ACAD_TABLE`/`BLOCK`/`ATTRIB`/`DIMENSION`，无法解析设计院原生 CAD 图纸 | 拥有原版 CAD 施工图时被迫先转 PDF 再光栅 OCR，凭空引入识别误差与耗时 |
| **`GAP-SKL-05`** | `quota_library.py:145-242`<br>`price_library.py:236-700`<br>`knowledge.py:30-142`<br>`domain_kg.py:179-701`<br>`tizi/aux_rules.py:111-137` | 现网已沉淀极具护城河价值的定额、信息价、规范 FTS5 检索、构件知识图谱与云南 2021 热加载规则，但均为紧耦合 Python 模块调用，未按标准只读工具契约统一暴露给提资 Agent（`N4-D` 偏差诊断、`chat_driver` 对话改表）与外部生态 | 造价专家知识未能贯穿提资全过程（如自动核验单重异常、引用规范条文解释 `CHK` 冲突） |
| **`GAP-SKL-06`** | `skill_templates/`（24 文件）<br>`skill_runtime.py:16-26`<br>`pipeline_skills.py:26-60` | 现有技能全部以 Python 代码模板静态固化，缺乏面向领域专家的声明式 `SKILL.md` 规范与三阶段渐进式披露机制，无法在不改主代码、不撑爆 LLM 上下文的情况下按地区/定额版本（如 2018 vs 2025 定额、云南 vs 外省征地规程）热插拔知识包 | 新省份规则或新版定额迭代周期长，多技能同时注入 prompt 导致 Token 膨胀 |
| **`GAP-SKL-07`** | `document_tools.py:265-359`<br>`excel_skills.py:1-171`<br>`tizi/tools/chat_table_edit.py:550-604` | 提资导出仅有 `tizi_standard.xlsx` 与 `tizi_audit.xlsx`，缺少面向设计评审与造价交底的 Word《提资编制说明与校验审计报告》；同时 `excel_skills.py` 缺少公式只读掩码、高危公式黑名单与目录白名单沙箱，对话改表与临时表分析存在误改风险 | 审计交底仍需造价员手工整理 Word 说明；通用 Excel 辅助能力存在越权与公式注入隐患 |
| **`GAP-SKL-08`** | `build_secure.py:32, 48-63, 133, 172-190, 204-206` | `EXCLUDES` 硬排除 `numpy` 与所有现代 ONNX/CAD 引擎（`onnxruntime`/`rapidocr`/`ezdxf`）冲突；`finish_app()` L204-206 严禁 `dist/PowerCostAgent` 存在任何 `.py` 文件；且 `own_modules()` 仅扫根目录 `*.py` 尚未覆盖 `tizi/` 与可选插件侧车体系 | 若无架构级隔离方案，直接 `pip install` 开源工具将导致打包彻底失败或安装包体积失控至 2GB+ |

### 1.4 最终实现目标与“现状 vs 改造后”量化提升全景对比

#### ① 四大最终实现目标（终态建设定位）

本次改造在“不推倒现网稳定底座、严守 Windows 纯 CPU 离线轻量化与商用合规”的前提下，最终要实现的系统终态收敛为以下**四大建设目标**：

1. **终态目标一：表格与版面解析智能化（赋能第六项高精度高亮溯源与第八项表头筛选）**
   - 打破现网扫描件/转曲图依赖 PowerShell WinRT 逐行拼列、无合并单元格结构与无单元格级坐标的瓶颈；
   - 建成 **“Tier 1 矢量极速（`PyMuPDF` + `pdfplumber`）→ Tier 2 纯 CPU 离线 ONNX 主力（`RapidOCR` PP-OCRv5 + `RapidLayout` + `wired_table_rec` / `SLANet_plus`）→ Tier 3 可选高精（`PP-StructureV3` / `SLANeXt_wired`）”** 分级解析引擎，实现复杂合并表结构还原、P95 偏差 `≤ 3.0 pt` 的单元格级 `bbox_pdf` 精确溯源、`tizi/job.py` 多源多图坐标全量透传，以及 `<18px` 小字号高 DPI OCR + VLM 双源强制交叉印证（死守 `SER == 0.00%`）。
2. **终态目标二：工程载体全覆盖与双源互证源头降损**
   - 将受控输入格式从现网 5 种（`.pdf/.xlsx/.xlsm/.xls/.docx`）扩展至 **10 种**（增补 `.png/.jpg/.tif` 独立扫描图与 `.dxf/.dwg` 原生 CAD 施工图）；
   - 针对国内电力设计院习惯用散碎 `LINE/LWPOLYLINE + TEXT/MTEXT` 拼表的实战痛点，基于 `ezdxf`（MIT）实现矢量网格交点重建与图签/`DIMENSION` 直提（并探测用户本地免费 ODA File Converter 无头转 DWG），从源头消除“CAD → PDF → 光栅 OCR”引入的错字与工时损耗。
3. **终态目标三：电力造价领域知识 MCP / Skill 资产化与热插拔复用**
   - 以约 300 行零重依赖 `McpBridgeManager` 首次激活 `agent.py` 预留的 `source='mcp:<server>'` 能力，打通平台 `agent.Registry` 与提资 `ToolRegistry` 双注册表；
   - 将现网五大私有护城河资产（`quota_library`、`price_library`、`knowledge` FTS5、`domain_kg`、`tizi/aux_rules`）封装为内部标准只读 **`powercosting-domain-mcp`（11 个只读工具）** 贯穿 `N4-D` 偏差诊断与对话核改，并叠加 `agentskills.io` `SKILL.md` 三阶段渐进式披露引擎与首批 4 套 100% 自研电力造价技能包，实现跨省/新版定额零代码热扩展。
4. **终态目标四：桌面轻量合规、双成果交付闭环与零回归质量底线**
   - 采用“核心主包 0 `numpy` + 独立预编译侧车 `PowerCostOcrCadWorker.exe`”架构，保证核心安装包增量 `≤ +8 MB`、`dist/PowerCostAgent` 零 `.py` 文件、0 GPL/AGPL/LGPL 违规依赖、0 静默联网、0 僵尸进程残留与 100% 熔断降级；
   - 在坚守 `tizi/template_writer.py`（13-Sheet 院标母版）与 `workbook_store_patch` 双独占写保护的前提下，新增纯 `python-docx`（MIT）**≤ 1.0 秒**离线生成院标《提资编制说明与校验审计报告.docx》及 `excel_skills.py` 公式/沙箱安全护栏，形成“识图 → 校核 → 溯源 → Excel + Word 双交付”完整闭环。

#### ② 现状（As-Is）vs 改造后（To-Be）六大维度真实提升对照表

> **基线诚实性标注约定**：
> - **`[实测/代码已核实]`**：经现网源码、`docs/审查报告/五维专项审提升改造报告.md`、`05-真实测试集实测与量化评测专项报告.md` 及 `vision_probe/notes.md` 实测验证的客观数据；
> - **`[Phase 0 待标定]`**：现网尚无对应专项评测集或双盲工时统计的基线，须在 Phase 0（2~3 人日）使用统一脱敏专项基准集跑出现网真实对照值，严禁凭空编造假基线。

| 能力维度 | 现网现状（As-Is，经代码与实测核实） | 改造后终态（To-Be）带来的可感知真实提升 | 核心收益落点分期 |
| :--- | :--- | :--- | :---: |
| **维度一：文档/图纸识别质量与结构还原** | ① **`[代码已核实]`** `tizi/ocr_local.py:153` 预留 `rapidocr_onnxruntime` 但未入依赖，现网 Windows 100% 落至 WinRT `OcrEngine`（`ocr_layout.py:21` `"winrt-layout-v1"`），仅输出行文本，**合并单元格还原率 `0%`**、**扫描件自动单元格 `bbox` 覆盖率 `0%`**；<br>② **`[实测已核实]`** 龙泉山 117 份 PDF（633 页）中 **183 页（28.91%）为 SHX 转曲无文字层图**、**25 页（3.95%）为纯扫描位图**，WinRT 对 SHX 窄体字频现 `Φ18→018`、`3.27→丑27`、`333.21→5J3·21` 错识；根目录 `local_ocr.py:92-236` 已有 RGB 红通道差分去章但**未接入提资 OCR 管线**；<br>③ **`[实测已核实]`** 龙泉山四表溯源 `PCGC_4` 在线实测 `L1=100% / L2=99.68% / L3=94.90%`（离线 `94.64%`），但 `tizi/job.py:1090` 仅返回 `first_loc` 首条 `.pdf` 证据（**多源多图透传率 `0%`**）；<br>④ **`[实测已核实]`** `vision_probe/notes.md` 实测 VLM 在 `~18px`（0.85×）时精确率跌至 **95%** 且 **5 次 100% 稳定错读**（`13.9-28.7t → 13.0-25.7t`），现有“重跑一致”**拦截率为 `0%`**；`vlm_reader.py:43-103` 底层 OCR 弱导致高频回退 `vlm_only`。 | ① **合并表结构从无到有**：Tier 2 RapidONNX 还原有线合并表 `TEDS-Struct` / `MergeAcc` 达 **≥ 92%**（无线表 ≥ 88%），Phase 2 可选 `PP-StructureV3`/`SLANeXt_wired` 达 **≥ 96%**；<br>② **直接解锁第六项高亮溯源**：产出 P95 `≤ 3.0 pt` 偏差、`Mean IoU ≥ 0.85` 的单元格级 `bbox_pdf`，龙泉山 `PCGC_4 L3` 由 `94.90%` 升至 **≥ 98.0%**，`job.py` 多源多图坐标与逻辑气泡透传率由 `0%` 升至 **100%**；<br>③ **特种符号与红章抗干扰**：复用 RGB 差分（可选叠加 HSV）去章 + 300–400 DPI SHX 细笔画增强 + 上下文纠偏，工程符号准确率达 **≥ 96.0%**，红章压盖文字恢复率 **≥ 90.0%**（较不去章提升 `≥ +30 pct`）；<br>④ **根治 VLM 小字号静默错读**：高 DPI RapidOCR 数字 Token 与 VLM 交叉印证，`<18px` 双源分歧 **100%** 检出标 `conflict`，因单边 VLM 错读导致的 `SER` 死守 **`0.00%`**。 | **Phase 1（主力）**<br>+ Phase 2（高精侧车） |
| **维度二：载体与工程场景覆盖面** | ① **`[代码已核实]`** `tizi/job.py:3210` 与 `tizi/discover.py:725-727` 仅支持 **5 种**格式（`.pdf/.xlsx/.xlsm/.xls/.docx`），完全拒绝 `.dxf`/`.dwg`/独立扫描图；<br>② **`[代码已核实]`** `earthwork_dxf.py:78-81` 仅读 ASCII DXF 9 类基础实体，显式拒绝二进制 DXF/DWG，不支持 `ACAD_TABLE`/`BLOCK`/`ATTRIB`/`DIMENSION`；<br>③ **`[代码已核实]`** 遇到扫描续页、无线/三线异形表或红章老旧图，只能回退人工框选或消耗 VLM 预算。 | ① **输入载体翻倍（5 → 10 种）**：Phase 1 增补 `.png/.jpg/.tif` 扫描图及扫描续页/无线表结构化解析；Phase 3 新增 `N1_CAD_DXF` 与 `N1_CAD_DWG`；<br>② **源头消灭转图 OCR 误差**：原生 DXF 经 `ezdxf` 直读图签、`ACAD_TABLE`、`DIMENSION` 及国内设计院散碎线段网格重建，单元格提取准确率 **≥ 99.5%**、耗时 **`< 0.2 s/图`**；探测用户本地免费 ODA 无头转 DWG，覆盖主流 R2000–R2018 施工图源文件。 | **Phase 1**（扫描/无线/图片）<br>+ **Phase 3**（DXF/DWG） |
| **维度三：业务作业效能与人工复核工作量** | ① **`[实测已核实]`** 龙泉山 117 PDF 基准现网全链路耗时：离线 `T_cold = 48.29 s` / `T_warm = 20.48 s`，在线 `65.68 s`（12 次调用）；四表 `HRLR = 4.54%`（446 格）、全 9 表 `HRLR = 4.15%`（669 格）、在线 `HVER = 3.73%`；<br>② **`[实测已核实]`** 龙泉山基础库 65 型中仍有 **20 款**因 OCR 修复/守恒未过等原因留 `pending/ocr_pending` 需人工核图；<br>③ **`[代码已核实]`** **Word《提资编制说明与校验审计报告》自动生成能力为 `0`**，交底评审前需造价员手工整理（常规约 1–2 小时/工程）；<br>④ **`[代码已核实]`** `excel_skills.py` 缺公式只读掩码与高危公式黑名单，对话核改与临时分析表易误伤公式；<br>⑤ **`[Phase 0 待标定]`** 含扫描件/详图工程人工复核总工时基线。 | ① **大幅压降扫描件与详图人工改值**：扫描/详图专项集离线有效召回 `R_act` 较 WinRT 基线提升 **`≥ +15 pct`**（达 ≥ 85%～90%），人工实质改值率 `HVER` 较基线降 **`≥ 40%`**；叠加精确单元格框选与多图气泡，单格溯源核对耗时显著下降；<br>② **Word 审计报告秒级自动出稿**：`tizi/report_docx.py`（纯 `python-docx` MIT）**`≤ 1.0 s`** 离线渲染含 9 表汇总、`CHK-01~17` 彩底、修订台账与未确认清单的院标 `.docx`，将 1–2 小时手工排版压缩为秒级出初稿 + 5–10 分钟人工微调；<br>③ **安全对话制表与核改**：`excel_skills.py` 注入公式禁区掩码与黑名单，对话核改零误伤公式，支持安全输出比价/差异分析草稿表；<br>④ **综合工时降幅**：Phase 2 复核 + 报告编写综合工时较 Phase 0 基线降 **`≥ 45%`**；Phase 3 有 DXF/DWG 原图工程降 **`≥ 60%`**。 | **Phase 1**（减复核）<br>+ **Phase 2**（秒出 Word + Excel 护栏）<br>+ **Phase 3**（CAD 免抄录） |
| **维度四：电力造价专业闭环与技能复用度** | ① **`[代码已核实]`** `agent.py:18` 虽预留 `source='mcp:<server>'` 但现网 **0 个 MCP 工具、无 Bridge**；平台 `agent.Registry` 与提资 `ToolRegistry`（22 工具均缺 `input_schema`）割裂；<br>② **`[代码已核实]`** 现网 5 大离线专业资产（`quota_library`、`price_library`、`knowledge` FTS5、`domain_kg`、`aux_rules`）未服务化，提资 `N4-D` 偏差诊断与对话改表无法直接检索定额损耗、信息价与规范条文；<br>③ **`[代码已核实]`** 现有 24 套 `skill_templates/` 全为加密 `.pye` 代码，无声明式 `SKILL.md`，新省份/新版定额更新需改代码发版。 | ① **双注册表贯通 + MCP 从 0 到 1**：零重依赖 `McpBridgeManager` 统一纳管内置与外部 MCP，补齐 22 个提资工具 JSON Schema；<br>② **五大私域知识库贯通提资全链路**：`powercosting-domain-mcp` 提供 **11 个标准只读工具**（进程内直调 **`< 50 ms`**），50 题电力造价查询基准命中率 **`≥ 95%`**、带规范/库出处率 **`100%`**，`N4-D` 归因有据可查；<br>③ **声明式技能热插拔与上下文瘦身**：落地 `agentskills.io` `SKILL.md` 三阶段渐进式披露与 **4 套 100% 自研电力技能包**，启动阶段单技能仅占 **`≤ 100 Tokens`**（较全量注入降耗 **`≥ 80%`**），新增省级/新版定额技能 **`0` 行主代码改动**。 | **Phase 1**（Bridge）<br>+ **Phase 2**（11 领域 MCP）<br>+ **Phase 3**（`SKILL.md` 生态） |
| **维度五：纯 CPU 性能、打包体积与离线鲁棒性** | ① **`[代码已核实]`** `requirements.txt` 13 个轻量包，`build_secure.py:32` 硬排除 `numpy`/`pandas`/`matplotlib`/`scipy`，`finish_app()` L204-206 硬断言 `dist` 零 `.py`；<br>② **`[代码已核实]`** `own_modules()`（L48-63）仅扫根目录 `*.py`，`tizi/` 未递归编译且 `tizi/defaults/` 未自动收编；<br>③ **`[代码已核实]`** 现网无本地 Sidecar 进程树托管、无三态熔断自动降级、无强制离线模型防外联环境变量。 | ① **极致轻量打包解耦**：核心主安装包增量仅 **`+4 ~ 8 MB`**（主包 `EXCLUDES` 100% 保持不动），标准离线侧车包 `PowerCost-OcrCad-Pack.zip` 仅 **180 ~ 260 MB**（约为 Docling/PP-StructureV3 全栈的 1/6～1/8）；同时修复 `build_secure.py` 递归编译 `tizi/` 并死守 `dist` **`.py == 0`**；<br>② **可控纯 CPU 性能预算**：Tier 0 `< 0.2 s/图`、Tier 1 `< 0.1 s/页`、Tier 2 RapidONNX 扫描页 **`≤ 1.5 s/页`**、内存峰值 **`≤ 1.2 GB`**（闲置 10 min 自动退出归零内存），预留 50% CPU 防 WebView2 卡顿；<br>③ **企业级离线鲁棒性**：强制离线环境变量确保 **`0` 静默联网**；断网/删侧车/连续 3 次崩溃 **`100%`** 触发 `OPEN` 熔断无缝降级 WinRT（`0` 个 500 报错）；ctypes Windows Job Object 确保主进程强杀后 **`0` 个僵尸子进程残留**。 | **Phase 1（核心）**<br>+ Phase 2（打包闭环 + PP-V3 侧车）<br>+ Phase 3（ODA 托管） |
| **维度六：安全、合规与零回归质量门禁** | ① **`[代码已核实]`** 已有 `DesensitizeGateway`、`edit_gate`、`ADMIN_ROUTES`、`workbook_store_patch` 唯一底稿写守卫与 `template_writer.py` 13-Sheet 独占；<br>② **`[实测/代码已核实]`** 自动化测试基线 **77 文件 / 635 项 `def test_`**（平台 399 + 提资 236）；龙泉山 `run_cell_diff_eval.py --strict-gate` 已达 `SER=0.00%`、`SOR_4=0.00%`、`P_conf=100%`、`RCR_4=100%`、`Layer A=12/12 (100%)`、`KPI-1=100%`；<br>③ **`[代码已核实]`** 尚无 MCP Tool Poisoning 防御、`ToolAnnotations` 强制映射、`PERMISSION_DENIED` 离线拒止与开源 LICENSE 自动黑名单门禁。 | ① **MCP 纵深防御从 0 到 100%**：离线模式硬拒 `openWorldHint=True`（返回 `ErrorCode.PERMISSION_DENIED`）；外发/联机参数 100% 双向脱敏（**`0` 明文泄漏**）；缺省/破坏性注解 100% 强制审批；Manifest SHA-256 Pinning 100% 阻断 Rug-Pull；`/api/tizi/mcp/toggle` 纳入 `ADMIN_ROUTES` 强制非管理员 **403**；<br>② **开源合规 100% 洁净**：全选 MIT/Apache-2.0/BSD-3，彻底排除 `LibreDWG`(GPLv3)、`Marker`(GPL-3.0)、`YOLOplan`/Ghostscript(AGPL-3.0)、`docxtpl`(LGPL-2.1)、`MonkeyOCR`/`MinerU`/无证源码（**`0` 违规依赖**），ODA 严格外部探测不捆绑；<br>③ **零回归铁律**：每期合入强制 **635+ 既有单测 + 新增 7 大专项套件 100% 全绿**，龙泉山 `--strict-gate` **`SER == 0.00%` & Layer A `12/12`** 零退化。 | **Phase 1（安全基座）**<br>+ **Phase 2（403/Word/Excel 门禁）**<br>+ **全分期 CI 强守** |

#### ③ 目标达成边界前提与技术天花板独立审视

> [!IMPORTANT]
> **目标合理性与刚性边界声明（杜绝夸大承诺）**：本方案选型务实且量化指标均可工程落地，但在内部评审与对客承诺中，**必须如实标明以下 6 项硬件、协议、算法与数据天花板**，严禁将任何阶段目标包装为“100% 无人值守全自动”。

| 边界编号 | 约束领域 | 客观事实依据 | 合理预期与兜底策略 |
| :---: | :--- | :--- | :--- |
| **`BND-01`** | **HITL 人工签认红线** | 倾斜老旧蓝图、重度污染红章、手写变更与 SHX 严重断笔存在不可归零的长尾误差；`vision_probe/notes.md` 亦实证 VLM 在小字号下会“100% 一致地稳定错读”。 | 严守“宁可留空标待核，绝不静默填错（`SER == 0.00%`）”铁律：未过表内 + 跨表双守恒的视觉提取格一律落 `ocr_pending`/`vlm_pending`/`conflict` 交 `N7 HITL` 人工签认；本轮提升的是**一次命中率、结构保真度与溯源复核效率**，而非取消造价工程师签字把关。 |
| **`BND-02`** | **`.dwg` 许可与代理实体边界** | ODA Community User Agreement 严禁商业软件捆绑再分发 `ODAFileConverter.exe`；`LibreDWG` 为 GPLv3 强传染禁入；国内天正/博超未分解加密代理实体可能丢失自定义文本。 | 原生 `.dxf` 开箱直提；`.dwg` 须用户自行免费安装一次 ODA（或设计院另存 DXF）由本软件静默探测调用；未分解代理实体残缺由 `CHK-01~17` 守恒校核与人工复核兜底。 |
| **`BND-03`** | **纯 CPU 物理算力天花板** | 4C8T / 8–16 GB RAM 无 GPU 办公本上，`PP-StructureV3` 全管线需 `1–3.7 s+/页` 与 `2–4 GB RAM`，`PaddleOCR-VL-0.9B` GGUF 达 **`15–30 s+/页`**。 | 整册默认主力严格锁定 Tier 2 RapidONNX（`≤ 1.5 s/页`、`≤ 1.2 GB`）；`PP-StructureV3` 仅作 `≥ 16 GB` 内存机器局部高难页的可选单并发 Sidecar；`PaddleOCR-VL` 仅限单页手动触发并显式提示耗时。 |
| **`BND-04`** | **私域造价数据完备度约束** | `powercosting-domain-mcp` 底层为客户本地离线库（`quota_library`/`price_library`/`knowledge`），MCP 协议解决的是只读标准契约与可追溯召回，而非凭空生成最新外部定额。 | 若客户内网未导入最新 2025 版定额或当期省级信息价，工具将诚实返回“库中未命中/版本偏旧提示”，其专业上限随客户本地数据资产积累线性增长。 |
| **`BND-05`** | **光栅剖面图与 SLD 视觉算量边界** | `YOLOplan`(AGPL-3.0) 禁入，`eDOCr2` 无标准协议且偏英文机械图，SAFE-YOLO 缺国网/南网 GB/T 4728 公开权重，均未达零误差商用替代水准。 | 坚持 **“以图纸附带材料表/钢筋表及 DXF `BLOCK`/`ATTRIB`/`DIMENSION` 为主真相源，光栅剖面标注仅作交叉核验辅助”**，不承诺从纯光栅剖面图反推钢筋下料长度与根数。 |
| **`BND-06`** | **单工程外推限制与内网 EDR 拦截** | 现网 `longquanshan_golden.json` 仅 29 行 136 格（占全簿 0.84%）且为单家设计院；政企 EDR 存在误杀拦截独立 `.exe` 侧车的可能。 | ① 跨院泛化必须以 Phase 0 专项集与 Phase 3 `≥ 3` 家设计院实测验收为准；② EDR 拦截侧车时系统保证 100% 熔断降级至内置 WinRT 零崩溃，但此时 Tier 2 增益暂失效，须客户 IT 将已签名侧车加白恢复。 |

---

## 二、全球开源技术调研与最优方案选型

### 2.1 复杂文档解析 / OCR / 表格结构还原深度比选

#### ① 参考例 1 深度剖析：`PP-StructureV3`（PaddleOCR 3.x）与官方 `paddleocr-mcp`

1. **核心架构与能力验证**（`PaddlePaddle/PaddleOCR`，**Apache-2.0**，底层 PaddlePaddle 3.0–3.2 已提供 Windows `cp313` wheel）：
   - **非大模型可控多阶段流水线**：依次串联文档预处理（`PP-LCNet_x1_0_doc_ori` 页方向、`UVDoc` 曲面展平、`PP-LCNet_x1_0_textline_ori` 行方向）→ 版面分析（基于 RT-DETR 的 `PP-DocLayout` / `PP-DocLayout_plus-L`）→ 文本识别（`PP-OCRv5`：Mobile `det` 4.7 MB + `rec` 16 MB；Server `det` 84.3 MB + `rec` 81 MB）→ 表格结构还原（有线专用 `SLANeXt_wired` 351 MB、无线专用 `SLANeXt_wireless`、`SLANet_plus` 6.9 MB + `RT-DETR-L` 单元格检测）→ 专项模块（`PP-FormulaNet` 公式、`PP-Chart2Table` 图表、印章识别）。
   - **表格精度与单元格级 `bbox`**：在高难度中文表格评测集上，`SLANeXt` 达 **69.65%**（较 `SLANet_plus` 63.69% 提升约 6 个百分点，较早期 `SLANet` 59.52% 提升超 10 个百分点）；其 JSON 输出的 `table_res_list` 原生提供 `pred_html`（完整保留 `rowspan`/`colspan`）与 `cell_box_list`（每个单元格物理像素坐标数组），直接满足 PowerCostingAI 高亮溯源刚需（*注意：纯 Markdown 输出会丢弃单元格坐标，工程落地必须持久化消费其 JSON 结构*）。
2. **Windows 纯 CPU 桌面端痛点评估**：
   - **体量与打包**：`paddlepaddle` CPU wheel 约 150–220 MB，解压含 MKL/C++ 动态库占 **300–600 MB+**，全套默认 Server 模型总计 **1–2 GB**（单 `SLANeXt_wired` 即占 351 MB）；动态算子极多，Nuitka + PyInstaller 极易出现 DLL 丢失或打包失败。
   - **纯 CPU 耗时与内存**：全管线常驻内存 **2–4 GB+**，参考多核 x86 CPU 复杂单页约 **1–3.74 秒/页**（单表 `SLANeXt_wired` 高性能模式约 **501.66 ms/表**），若在普通办公本开启全部子模块将显著拖慢整册清册解析。
   - **纯 CPU 轻量化裁剪基线配置**（部署于独立 Sidecar 时必须关闭非必需模块并限线程）：
     ```python
     from paddlex import create_pipeline

     pipeline = create_pipeline(
         pipeline="PP-StructureV3",
         device="cpu",
         use_doc_orientation_classify=False,
         use_doc_unwarping=False,
         use_textline_orientation=False,
         use_formula_recognition=False,
         use_chart_recognition=False,
         use_seal_recognition=False,     # 前置复用 local_ocr.py RGB红通道差分去章（可叠加HSV增强）替代
         use_table_recognition=True,     # 输变电提资核心刚需
         use_region_detection=True,
     )
     output = pipeline.predict(input="tower_schedule.png", cpu_threads=4)
     ```
3. **官方 `paddleocr-mcp` 核验**：
   - 位于 `PaddlePaddle/PaddleOCR` 仓库 `mcp_server/`，支持 `stdio`（默认，适配桌面子进程）与 Streamable HTTP（`--http --host 127.0.0.1 --port 8000`）；核心参数为 `--model`/`PADDLEOCR_MCP_MODEL`、`--ppocr_source`/`PADDLEOCR_MCP_PPOCR_SOURCE`（默认 `"local"`）、`--pipeline_config`/`PADDLEOCR_MCP_PIPELINE_CONFIG`；暴露 `OCR` 与 `PP-StructureV3` 工具。
   - **已知工程局限**：部分版本 `local` `stdio` 模式对多页 PDF 默认仅处理首页或需外部分页循环调用，且大体积 Base64 PDF 传参受限——因此 PowerCostingAI 调用时须**由宿主按页切分/传本地沙箱文件路径**并显式注入轻量化裁剪 YAML 配置。

#### ② 参考例 2 深度剖析：头条《开源 OCR 神器》生态与 RapidAI 纯 ONNX / 传统轻量工具

针对头条参考文章覆盖的 2025–2026 全球开源文档解析生态（PaddleOCR 3.x / PaddleOCR-VL / MinerU 2.5 / Docling / MonkeyOCR / olmOCR / Marker），结合 RapidAI 纯 ONNX 生态及传统轻量工具，逐项核验结论如下：

- **RapidAI 纯 ONNX 生态（主力首选，全部 Apache-2.0）**：
  - `RapidOCR`（`rapidocr` v3.9+，**原生支持 Python 3.13**，运行 `PP-OCRv5` Mobile ONNX：`det` 4.7 MB + `rec` 16 MB，Windows CPU 单裁切块约 **0.05–0.15 s**）；
  - `RapidLayout`（`PP-DocLayout` ONNX，精准切出表格/图签/正文 `bbox`）；
  - `TableStructureRec`（阿里读光 `wired_table_rec` Cycle-CenterNet 有线表 ONNX + `table_cls` 分类器 + `lineless_table_rec` LORE 无线表 ONNX，`wired_table_rec` 支持 `rotated_fix=True` 与 `enhance_box_line=True`，专治工程密集有线合并表，*须控制输入图长边 ≤1500 px 避免 CPU 耗时激增*）；
  - `RapidTable`（`SLANet_plus` ONNX 6.9 MB，与 `RapidOCR` 联动直接输出 `pred_html` + `cell_bboxes` + `logic_points`，可选加载 `SLANeXt` 权重）；
  - `RapidOCR-json`（`hiroi-sora/RapidOCR-json`，独立 C++ `.exe` 侧车，启动 `<0.1 s`，零 Python `numpy` 入侵，可作极简文字识别兜底）。
  - **体量优势**：彻底脱离 PaddlePaddle 3.x 与 PyTorch，整套 `onnxruntime` + 轻量模型与依赖仅 **150–250 MB**（约为 PP-StructureV3 / Docling 的 1/6～1/8），整页纯 CPU 约 **0.5–1.5 s**，稳态内存 **0.4–1.0 GB**。
- **VLM 端到端路线评估（受限于无 GPU 纯 CPU 桌面端）**：
  - **`PaddleOCR-VL`（0.9B，Apache-2.0）**：两阶段架构（`PP-DocLayout` + 0.9B VLM OTSL），OmniDocBench >97%；虽已提供 `GGUF` + `mmproj.gguf` 可由 `llama-server.exe` 在纯 CPU 运行，但实测纯 CPU 延迟达 **15–30 秒+/页**，且表格内部由自回归生成序列，**不如专用单元格检测器产出稳定的物理像素 `cell_bboxes`**。定位：**仅作极难单页异步可选插件，严禁作整册清册默认引擎**。
  - **`MinerU 2.5 / 4.x`（OpenDataLab）**：定制协议 **MinerU Open Source License**（基于 Apache-2.0 修改，附加商业触发条款：**MAU > 1 亿或月营收 > 2000 万美元须购商授**，且在线服务强制显著署名），在国网/南网及设计院合规审查中不如纯 MIT/Apache-2.0 干净；且 VLM 模式强依赖 GPU + PyTorch 重栈（GB 级），桌面端不推荐。
  - **`Docling`（IBM，MIT）**：`TableFormer` 简单表 TEDS ~98.5%、复杂合并表 ~95%，输出精确单元格 `bbox` 且默认接 RapidOCR 支持中文；但硬依赖 **PyTorch（~1.3 GB）+ 模型（~550 MB）≈ 1.8 GB+**，纯 CPU 数字页约 3.1 s/页（TableFormer 1.74 s/表），适合服务端而非轻量化桌面安装器。
  - **`MonkeyOCR`（华中科大）**：模型权重仅限**非商用研究（Non-Commercial Research Only）**，商业软件**一票否决**。
  - **`olmOCR`（Allen AI，Apache-2.0）**：7B 参数 VLM 需 20 GB+ GPU 显存与 Linux `vLLM`，Windows 无 GPU 桌面端不可用。
  - **`Marker`（Datalab）**：代码 **GPL-3.0 强传染** + 权重受限（CC-BY-NC-SA-4.0 / 营收分层），商业闭源软件**一票否决**。
- **传统轻量工具**：
  - **`pdfplumber`（MIT）**：纯 Python（<10 MB），数字矢量 PDF 提取 `<0.1 s/页` 且具备精确浮点字符/单元格 `bbox`，与现有 `PyMuPDF` 互补作为 **Tier 1 矢量极速通道**（但无法处理扫描件与 SHX 转曲字）。
  - **`img2table`（MIT）**：OpenCV 形态学检测，硬依赖 `pandas`/`polars` 与 `build_secure.py` 冲突，且断线/红章鲁棒性不及 `wired_table_rec`，被上位替代。
  - **`camelot`（MIT）**：仅限原生文本 PDF 且外部强依赖 **Ghostscript（AGPLv3/商业双授权）**，存在明显合规与安装摩擦，排除。
  - **`MarkItDown`（MIT）**：原生输出丢失单元格与文字级 `bbox` 坐标且扫描表还原弱，不满足高亮溯源刚需，仅作非表格参考。

#### ③ 多维度量化对比矩阵（Windows 纯 CPU 桌面端视角）

| 候选引擎 / 生态 | 中文工程符号与红章抗干扰 | 复杂合并单元格（TEDS / 结构） | 单元格级 `bbox` 溯源 | Windows 纯 CPU 耗时与内存 | 依赖体量 & Nuitka 打包兼容性 | 开源协议与选型结论 |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **RapidAI 纯 ONNX 栈**<br>(`RapidOCR` PP-OCRv5 + `RapidLayout` + `wired_table_rec` / `RapidTable`) | **优**（PP-OCRv5 中文第一梯队 + 复用 RGB 差分/HSV 红章去章 + 钢筋正则） | **优**（`wired_table_rec` 专治密集有线合并表；`SLANet_plus` 63.69% / 可选 `SLANeXt` 69.65%） | **原生完善**（`cell_bboxes` + `logic_points` + `pred_html`） | **极佳**：裁切 0.05–0.15s；整页 **0.5–1.5s**；RAM **0.4–1.0 GB** *(组件实测区间估算)* | **优**：`onnxruntime` + 轻量模型 **~150–250 MB**；需 `numpy`（无 Torch/Paddle/Pandas）；适合独立侧车或轻量主包 | **Apache-2.0（绿灯，主力离线默认引擎）** |
| **PP-StructureV3 + `paddleocr-mcp`**<br>（PaddleOCR 3.x） | **优+**（PP-OCRv5 Server 可选 + 内置印章模块） | **极优**（`SLANeXt_wired`/`wireless` 69.65% 高难中文表 + RT-DETR 单元格检测） | **原生完善**（`table_res_list` / `cell_box_list`） | **中**：单表 `SLANeXt` ~0.5s；全管线 **1–3.74s+/页**；RAM **2–4 GB+** | **差**：PaddlePaddle 3.x 解压 300–600 MB+，全模型 1–2 GB；动态算子多，Nuitka 打包极难 | **Apache-2.0（绿灯，按需下载的独立可选 Sidecar）** |
| **PaddleOCR-VL**<br>（0.9B VLM + `llama.cpp` GGUF） | **优+**（多模态语义抗模糊/倾斜） | **极优**（OmniDocBench >97%，OTSL 表征） | **中弱**（有版面块 `bbox`，缺稳定像素级 `cell_bboxes`） | **极差（CPU）**：**15–30s+/页**；RAM 1.5–2.5 GB | **中**：复用独立 `llama-server.exe` + GGUF 权重（~0.6–1.2 GB），零 Python 入侵 | **Apache-2.0（绿灯，仅作极难单页可选兜底插件）** |
| **Docling**（IBM） | **良**（默认接 RapidOCR） | **优**（TableFormer 简单表 ~98.5% / 复杂表 ~95% TEDS） | **原生完善**（行/列/单元格精确 `bbox`） | **中偏慢**：数字页 ~3.1s（TableFormer 1.74s/表）；RAM 1.5–3 GB | **差**：强绑 PyTorch ~1.3 GB + 模型 ~550 MB ≈ **1.8 GB+** | **MIT（绿灯，桌面包过重，不选）** |
| **MinerU 2.5 / 4.x** | **优**（中文与复杂跨页表强） | **优+**（VLM 模式强） | **良**（JSON 块/表坐标） | **差（CPU）**：VLM 回退吞吐断崖下降；RAM 3–6 GB+ | **差**：PyTorch 重栈 GB 级 | **定制协议（MAU>1亿/月营收>$20M 商授 + 署名，黄灯不选）** |
| **MonkeyOCR** | 良–优 | 优（1.2B–3B） | 中 | 差（偏 Linux GPU） | 差 | **红灯禁入（权重仅限非商用研究）** |
| **olmOCR** | 中（偏英文学术） | 优（7B VLM） | 弱 | **不可用**（需 20GB+ 显存 + Linux vLLM） | **不可用** | Apache-2.0（硬件不匹配，不选） |
| **Marker** | 中–良 | 良–优 | 中 | 中 | 中–差（PyTorch） | **红灯禁入（GPL-3.0 代码 + 受限权重）** |
| **`pdfplumber`** | 仅原生文本 | 良（原生有线矢量表） | **极优**（精确浮点坐标） | **极速**：**<0.1s/页**；RAM <100 MB | **极简**：纯 Python <10 MB | **MIT（绿灯，必选作 Tier 1 数字 PDF 通道）** |
| **`img2table`** | 依赖外接 OCR | 中–良（断线/红章易退化） | **原生完善** | **快**：~0.1–0.3s/页 | **中**：硬依赖 `pandas`/`polars`，与 `EXCLUDES` 冲突 | **MIT（被 `wired_table_rec` 上位替代）** |
| **`camelot`** | 仅原生文本 | 良 | 良 | 快 | **差**：外部依赖 Ghostscript | **MIT + Ghostscript AGPL/商授风险（排除）** |
| **`MarkItDown`** | 弱 | 差 | **无**（原生丢坐标） | 极速 | 极简 | **MIT（不满足坐标溯源刚需，排除）** |

#### ④ 四层分级路由最优结论（Offline-First & Pure CPU）

1. **Tier 0（CAD 矢量直通层）**：`.dxf` 走 `ezdxf`（MIT）直读实体与线段网格重建；`.dwg` 探测用户本地免费 `ODA File Converter` 静默转 DXF 后入 `ezdxf`，精度近 100%、耗时毫秒级。
2. **Tier 1（数字 PDF 极速层）**：沿用 `tizi/carrier.py` 判定有效可复制文本层（非空且 SHX 乱码率 `<0.25`），由现有 `PyMuPDF` + `GridCellExtractor` 协同新增 `pdfplumber`（MIT）提取矢量表格与精确 `bbox`（`<0.1 s/页`）。
3. **Tier 2（纯 CPU 离线视觉解析主力层）**：针对扫描件（`T0`）、SHX 转曲图（`T3`/`T2+T0`）与无框线复杂表，前置执行 **300–400 DPI 渲染（SHX 1px 细笔画轻度膨胀）+ 复用 `local_ocr.py:92-236` RGB 红通道差分与连通域红章去章（可按需叠加 HSV 高饱和红/洋红通道增强）** → `RapidLayout`（`PP-DocLayout` ONNX）切分表/图签区 → `table_cls` 分流 `wired_table_rec`（有线密集表）或 `RapidTable`（`SLANet_plus` 无线/三线表）→ `RapidOCR`（`PP-OCRv5` Mobile ONNX）→ `clean_ocr_engineering_text()` 领域后处理与原页坐标反算 → 输出统一 `StructuredTableBlock`。若 ONNX 扩展未安装，无缝回退 `tizi/ocr_local.py` 现有 WinRT `OcrEngine` 零阻断降级。
4. **Tier 3（按需扩展高精兜底层，不打入默认主安装包）**：
   - **扩展包 A**：按需下载 `SLANeXt_wired`（351 MB，CPU ~0.5 s/表）升级极端复杂有线合并表；
   - **扩展包 B**：用户自选部署轻量化裁剪版 **`PP-StructureV3`（`paddleocr-mcp` local `stdio` 侧车）**，应对多栏混排/高难度扫描清册；
   - **扩展包 C**：单页极难模糊图支持已配置云端 `VlmGateway`（带高 DPI OCR 数字 Token 交叉印证），或远期可选复用 `llama-server.exe` 加载 `PaddleOCR-VL-0.9B` GGUF（界面明确提示纯 CPU 15–30 s/页）。

---

### 2.2 工程图纸与 CAD（DWG / DXF / 电气与结构详图）比选

1. **DXF 解析引擎：`ezdxf`（MIT，绝对首选）**：
   - 支持 DXF **R12 至 R2018**，完整读取 `LINE`、`LWPOLYLINE`、`CIRCLE`、`ARC`、`HATCH`、`TEXT`、`MTEXT`（含多行格式剥离）、`BLOCK`/`INSERT`/`ATTRIB`（设计院图签栏、基础型号、塔号/设备属性高频载体）、`ACAD_TABLE` 与 `DIMENSION`（基础详图尺寸标注）。
   - 针对中国电力设计院（天正、道亨、博超、AutoCAD/中望二次开发）习惯用**数百条散碎 `LINE`/`LWPOLYLINE` 拼表格 + 散落 `TEXT`/`MTEXT`** 而非原生 `ACAD_TABLE` 的实战痛点，基于 `ezdxf` 坐标执行水平/垂直线段求交重建网格拓扑与文字质心落格，精度近 **100%** 且自带矢量 `bbox` 与图层 `layer` 溯源，远优于转图 OCR。
2. **DWG 兼容策略与法务红线**：
   - **合规落地方案**：引导最终用户自行从 Open Design Alliance 官网免费下载安装 **ODA File Converter**（Freeware），PowerCostingAI 运行时自动探测安装路径并以 `CREATE_NO_WINDOW` 子进程静默调用其 Windows 无头批处理 CLI 转 `ACAD2018` DXF：
     ```cmd
     "C:\Program Files\ODA\ODAFileConverter\ODAFileConverter.exe" "C:\InputDir" "C:\OutputDir" "ACAD2018" "DXF" "0" "1" "*.dwg"
     ```
   - **严禁捆绑再分发**：ODA Community User Agreement **严格禁止**将 `ODAFileConverter.exe` 及其 DLL 随商业软件安装包分发；本软件仅提供探测、配置与官方指引链接（未来若需内置无外部依赖的商业 DWG 内核，须另购 ODA 商业 SDK 授权）。
   - **严禁 `LibreDWG`（GPLv3 强传染）**：任何链接、绑定或随包分发 `LibreDWG` 均触发 GPLv3 强传染风险，且其长期 Beta 对国内电力/结构天正代理实体兼容性显著弱于 ODA，商业桌面软件彻底排除。
3. **CAD MCP 生态与图纸视觉符号检测（`eDOCr2` / `YOLOplan`）务实边界**：
   - **CAD MCP 参考**：`Codemod3/cad-mcp`（Python + `ezdxf` + 外部 ODA 本地 `stdio`）与 `dimitrovakulenko/dwg-mcp-server`（只读图层过滤/分块摘要/按视口渲染）架构与本软件高度同构，值得直接吸收其只读 Tool Schema；`bimwright/dwg-mcp` 与 `U-C4N/Autocad-MCP` 依赖本机活体正版 AutoCAD，不适合通用离线造价端。
   - **视觉符号检测红线与现实边界**：
     - **`DynMEP/YOLOplan`**：仓库及底层 Ultralytics YOLO11 均为 **AGPL-3.0 强传染协议**，商业闭源软件**严禁引入**。
     - **`javvi51/eDOCr2`**：未声明标准 MIT/Apache 代码协议，且专攻英文机械加工 GD&T 零件图、依赖 7B GPU VLM / 云端 GPT-4o；**仅借鉴其“先切图签与材料表框，再分块解析”的分治架构思想，不复用其代码**。
     - **SAFE-YOLO / SOLD 等电气单线图（SLD）前沿论文**：缺乏中国国网/南网 GB/T 4728 统一预训练公开权重，设计院非标图例繁多，无私域标注数据微调前绝不可直接替代造价人工计数。

| 输变电图纸类型与提资对象 | 工程立即可用最优路径（95%+ 可靠度） | 开源纯视觉 CV（YOLO / eDOCr2）现实边界 |
| :--- | :--- | :--- |
| 杆塔明细表、基础材料表、设备清册（DWG/DXF） | `ezdxf` + 几何交点网格重建（+ 用户自装 ODA 转 DXF） | 无需视觉 CV，矢量直提精度近 100% |
| 杆塔/基础材料表（矢量 PDF / 扫描 PDF） | 矢量走 `PyMuPDF`/`pdfplumber`；扫描走 `RapidLayout` + `wired_table_rec` + `RapidOCR` PP-OCRv5（+ 可选 `PP-StructureV3`） | 成熟落地，配合红章滤波与钢筋正则可稳定输出单元格级 `bbox` |
| 基础施工详图（配筋剖面、大样尺寸、标号） | 优先读 DXF `DIMENSION` + 材料表；光栅蓝图采用“图签+说明+材料表切分 + 高 DPI OCR + VLM 交叉印证” | 开源 CV 无法零误差从光栅剖面图反推钢筋下料与根数；**必须以“材料表/钢筋表”为主真相源，剖面标注仅作交叉核验** |
| 变电站电气主接线图（SLD）设备计数 | DXF 按 `BLOCK`/`INSERT` 图块名与文字标签归类统计 | 纯光栅 SLD 符号检测在无私域数据自训 Apache-2.0 检测器（如 RT-DETR）前仅能做“待核验候选提示”，不可直接自动定案 |

---

### 2.3 电力技术、电力工程与工程造价垂直领域技能 / MCP 比选

1. **电力仿真类开源工具与 MCP（`pandapower` / `PowerMCP`）定位边界**：
   - `e2nIEE/pandapower`（**BSD-3-Clause**，合规）与哈佛 SEAS `Power-Agent/PowerMCP`（**MIT**，合规，内置 PowerIO 跨仿真器 IR 与 `PowerSkills`）均面向电网潮流、短路电流、N-1 静态/暂态安全仿真。
   - **实事求是评估**：与 PowerCostingAI 当前“输变电施工图提资与工程造价算量”任务匹配度 **<15%**，且深度强绑 `pandas`/`numpy`/`scipy`（体量 >150 MB），与桌面端轻量化打包严重冲突。**结论**：严禁打入主包；仅定位为 **Phase 3 之后的 P3 远期可选外部 Sidecar**（用于初设阶段导线载流量/短路热稳定辅助校核），当前仅借鉴 `PowerSkills` 的技能组织范式。
2. **国内工程造价 / 招投标开源项目排查与行业空白论证**：
   - `handaas/bidding-mcp-server`（旷湖大数据，7 个招投标工具）、`weihaoyang/BidRadar`（在线爬虫聚合）、`BruceLee1024/cost-data`（V0.1 预览）、`nainai23012/Project_cost_list`（房建广联达）均核验存在**无标准开源 LICENSE（默认保留所有权利）**问题，且招投标类强依赖外网及商业 API Key，**商业软件严禁直接复用代码或作为内置核心**（`wshxbqq/smartbid-tender-review` 仅可借鉴其“跨文档核验 + 页码溯源报告”产品交互思路）。
   - **行业结构性空白**：全球与中文开源生态中**不存在**任何合法开源的国网/南网预算定额（2018/2023/2025 版）、预规、GB 50500 / DL/T 电力工程量清单或云南 2021 征地清理费 MCP Server。PowerCostingAI 现网已沉淀的 `quota_library.py`、`price_library.py`、`knowledge.py`、`domain_kg.py`、`tizi/aux_rules.py` 正是最高壁垒的私有核心资产——最优路径是**自建内部标准只读 `powercosting-domain-mcp`** 将这五大资产标准服务化。
3. **Agent Skills 开放标准（`agentskills.io` `SKILL.md`）与 `anthropics/skills` 授权警示**：
   - **采纳 `agentskills.io` 开放标准**：目录结构为 `<skill-name>/{SKILL.md, scripts/, references/, assets/}`，`SKILL.md` 顶部使用标准 YAML Frontmatter（必填 `name` `^[a-z0-9-]{1,64}$`、`description` ≤1024 字符；可选 `license`、`compatibility`、`metadata`、`allowed-tools`），原生支持**三阶段渐进式披露**（启动仅扫 Frontmatter 约 30–100 Tokens/技能 → 命中意图再读 `SKILL.md` 正文 → 执行期按需加载 `references/` 规范条文或受控执行 `scripts/`），彻底解决桌面端小上下文与多规范版本化热更新难题。
   - **`anthropics/skills` 许可证历史陷阱警示**：该仓 2025–2026 秋存在极易踩坑的双重许可（根示例为 Apache-2.0，但 `skills/docx`/`xlsx`/`pptx`/`pdf` 早期使用专有源可用 `LICENSE.txt` 禁止在 Anthropic 服务外商用再分发）；虽已于 **2026 年 11 月（PR #2146）** 统一变更为 **Apache-2.0**，但网络上大量早期 Fork/教程副本仍带专有条款。**本软件洁净红线**：绝不搬运上游旧副本；仅采用无版权负担的 `agentskills.io` 规范格式，所有电力定额、云南 2021 征地、13-Sheet 提资与 Word 审计技能均 **100% 自主编写**。

---

### 2.4 报表与办公文档编辑（Excel / Word / 审计成果）比选

1. **Excel 报表编辑：严守母版独占 + 吸收契约**：
   - 对比 `haris-musa/excel-mcp-server`（**MIT**，纯 Python + `openpyxl`，25+ 工具，支持 `stdio`/Streamable HTTP、公式黑名单拦截 `INDIRECT`/`WEBSERVICE`/`HYPERLINK` 与 `--allow-dir` 沙箱）与 `negokaz/excel-mcp-server`（MIT，但依赖 Node.js 与本地 MS Excel，不适配离线纯 Python 桌面端）。
   - **架构铁律**：**绝不开放任何通用 Excel MCP 工具直接写 13-Sheet 院标母版**（LLM 按 A1 坐标覆盖极易冲毁 `ALLOWED_PROTO_FORMULA_COLS` 护壁公式、跨行合并单元格与 `_sanitize_data_validations` 数据验证）。
   - **职责边界**：① 院标 13-Sheet 回填与双轨/分卷导出继续由 `tizi/template_writer.py` 独家把控；② 提资业务底稿单元格修改继续由 `tizi/tools/store_patch.py`（`workbook_store_patch`）独家把控；③ `excel_skills.py` 精准吸收 `haris-musa/excel-mcp-server` 的**结构自省与公式只读掩码、分页防爆、公式安全黑名单、项目目录白名单沙箱** 4 项契约，用于辅助读取异院表格与生成非母版临时分析表（如主材比价草稿），无需再额外拉起外部 Excel MCP 进程。
2. **Word 审计成果报告：排除 `docxtpl` LGPL 风险，选型 `python-docx`（MIT）确定性渲染**：
   - `GongRzhe/Office-Word-MCP-Server`（**MIT**）：纯 Python + `python-docx`，适合借鉴其只读结构检查与批注提取契约；但让 LLM 通过命令式 `add_paragraph`/`add_table` 逐段拼装 20 页院标审计报告，慢、耗 Token 且版式难以严格符合宋体/仿宋 `w:eastAsia` 红头标准。
   - **`elapouya/python-docx-template`（`docxtpl`）排除结论**：经源码仓库核验，其协议为 **LGPL-2.1**（**非 MIT**）。在 PowerCostingAI 使用 **Nuitka 静态编译**分发闭源商业软件的场景下，将 `docxtpl` 编入不可拆分二进制会违反 LGPL-2.1 要求终端用户可自行替换/重链接 LGPL 库的条款。**明确排除出主包编译**（仅在未来极特殊富文本子文档场景且彻底剥离出 Nuitka 编译保持独立可替换时方可审慎评估）。
   - **最终选型**：基于现网已安装的 **`python-docx`（MIT）+ `lxml`（BSD-3）**，新建 `tizi/report_docx.py` 实现约 250 行确定性院标模板渲染器（Run 合并安全替换 `{{var}}` + 模板表格行 XML 深拷贝 + 状态底纹着色），由 Agent 汇总校验结果后单次输出 JSON，1 秒内离线渲染《输变电施工图提资编制说明与校验审计报告.docx》。

---

### 2.5 汇总：最终推荐技术栈与红灯禁用清单（开源协议合规总表）

| 分级 | 开源项目 / 依赖库 / 规范 | 核验许可证 | 在 PowerCostingAI 中的落位与合规边界 |
| :---: | :--- | :--- | :--- |
| **绿灯采纳** | `pdfplumber`（协同现网已有 `PyMuPDF`） | **MIT**（`pdfplumber`） | Tier 1 数字矢量 PDF 极速提取（注：`pdfplumber` 纯 MIT 无传染风险；`PyMuPDF` 为现网既有依赖，保持原有授权策略不变） |
| **绿灯采纳** | `RapidOCR`（`PP-OCRv5` ONNX）+ `RapidLayout` + `TableStructureRec`（`wired_table_rec`）+ `RapidTable`（`SLANet_plus`）+ `onnxruntime` | **Apache-2.0** / **MIT** | Tier 2 纯 CPU 离线视觉解析主力引擎（优先预编译 Sidecar 扩展包部署，保留 Apache-2.0 声明与 NOTICE） |
| **绿灯采纳** | `ezdxf` | **MIT** | Tier 0 原生 DXF 解析与散碎线段网格重建（与 ONNX 共享 `numpy` 侧车或纯 venv 轻量 `numpy`） |
| **绿灯采纳** | `python-docx`（已有）+ `lxml` + `openpyxl`（已有） | **MIT** / **BSD-3** | Word 提资审计报告确定性渲染器（`tizi/report_docx.py`）与增强版 `excel_skills.py` |
| **绿灯采纳** | `agentskills.io` `SKILL.md` 规范 + 自研 MCP Bridge（参考 MCP 2025-11-25 规范） | **开放标准 / 自研** | 宿主零重依赖 JSON-RPC 2.0 Client Bridge + 100% 自研电力造价领域技能包 |
| **绿灯按需** | `PP-StructureV3` + `paddleocr-mcp` / `SLANeXt_wired` / `PaddleOCR-VL`（GGUF） | **Apache-2.0** | Tier 3 独立外部可选 Sidecar / 模型扩展包（严禁打入默认核心安装包） |
| **绿灯按需** | `modelcontextprotocol/python-sdk`（v2.3.0） | **MIT** | 仅用于独立外部 Sidecar Server 开发，严禁打入主包宿主侧避免 14+ 重依赖膨胀 |
| **黄灯隔离** | `ODA File Converter` | **专有 Freeware（非开源）** | **严禁捆绑或随安装器再分发**；仅探测调用用户自行安装的本地 CLI |
| **黄灯远期** | `e2nIEE/pandapower` / `Power-Agent/PowerMCP` | **BSD-3-Clause** / **MIT** | 与提资造价匹配度 <15% 且绑 `pandas`/`scipy`，仅作 P3 远期外部可选仿真 Sidecar |
| **黄灯警示** | `anthropics/skills`（2026-11 PR #2146 后） | Apache-2.0（早期曾含专有条款） | 严禁拷贝旧 Fork；本软件坚持 100% 自研电力技能，如参考思路须核验 PR #2146 后提交 |
| **红灯禁用** | `LibreDWG` / `Marker` | **GPLv3** / **GPL-3.0 + 非商用权重** | 闭源商业软件强传染风险，**绝对禁止引入或链接** |
| **红灯禁用** | `DynMEP/YOLOplan` / Ultralytics YOLO11 / `Ghostscript`（`camelot`） | **AGPL-3.0** | 强传染许可，**绝对禁止商用集成或随包分发** |
| **红灯禁用** | `elapouya/python-docx-template`（`docxtpl`） | **LGPL-2.1** | 与 Nuitka 静态编译分发存在动态重链接法务冲突，**禁止打入主程序编译** |
| **红灯禁用** | `MonkeyOCR` / `MinerU 2.5`（商业触发） | **非商用权重** / **定制限制协议** | `MonkeyOCR` 权重禁商用；`MinerU` 含 MAU/营收商授触发与署名要求且 PyTorch 过重，**均不采纳** |
| **红灯禁用** | `handaas/bidding-mcp-server` / `BidRadar` / `cost-data` / `eDOCr2` | **无标准开源 LICENSE** | 法律上默认保留所有权利，**严禁复用源码或内置打包** |

---

## 三、统一融合架构设计（Skill + ToolRegistry + MCP Bridge + Sidecar）

### 3.1 能力归属分层决策树

为防止“什么都做成外部 MCP 导致进程碎片化与通信开销飙升”或“什么都塞进主包导致安装包膨胀到 2 GB”，所有新增与改造能力必须严格按以下三层决策树归属落位：

```text
待接入能力评估
  │
  ├─ Q1：是否强耦合 ProjectTiziStore 内存锁 / 13-Sheet 院标母版写入 / 毫秒级高频调用（<10ms）？
  │     ├─ 是 ──► 【Layer A：内置原生 Python 工具（@register_tool + skill_templates）】
  │     │         例：workbook_store_patch、tizi_excel_export、tizi_audit_docx_export、
  │     │             excel_skills 增强、PyMuPDF/pdfplumber 矢量直提、SKILL.md 声明式规范
  │     └─ 否 ──► 进入 Q2
  │
  ├─ Q2：是否为零重依赖纯 Python 领域知识/计算服务，且需同时被平台 Agent、提资 Agent 与未来外部宿主复用？
  │     ├─ 是 ──► 【Layer B：内部标准只读 MCP Server（默认进程内直调 + 可选 stdio 暴露）】
  │     │         例：powercosting-domain-mcp（封装 quota_library / price_library /
  │     │             knowledge / domain_kg / tizi/aux_rules）
  │     └─ 否 ──► 进入 Q3
  │
  └─ Q3：是否引入 numpy/onnxruntime/PaddlePaddle/大型模型权重、存在内存崩溃隔离诉求、或依赖第三方外部程序？
        └─ 是 ──► 【Layer C：独立本地 Sidecar 进程 / 可选扩展插件包（经 MCPBridgeManager 统一纳管）】
                  ├─ 默认随离线增强包分发：PowerCostOcrCadWorker.exe（RapidONNX + ezdxf）
                  ├─ 按需下载高阶扩展：PP-StructureV3（paddleocr-mcp local）、SLANeXt_wired、PaddleOCR-VL GGUF
                  ├─ 用户自装外部工具探测：ODA File Converter CLI
                  └─ 远期 P3 可选扩展：PowerMCP（pandapower 电气校核）
```

### 3.2 整体融合架构图与端到端提资数据流

```mermaid
flowchart TB
    subgraph UI["桌面端 WebView2 交互层 (desktop.py + static/tizi/)"]
        U1["1:1 九表审阅台\n(筛选/排序/四色置信度染色)"]
        U2["高精度单源框选与多图气泡溯源\n(对接 20261211 第六项)"]
        U3["引擎状态/MCP设置与 Word 审计报告导出"]
    end

    subgraph API["本地 HTTP / SSE 服务层 (server.py + tizi/api/routes.py)"]
        A1["server.py 核心路由与 edit_gate 审批流\n(POST /api/approval, 900s 超时)"]
        A2["tizi/api/routes.py 扩展路由\n(/engines/status, /mcp/*, /report/docx, /cad/*)"]
    end

    subgraph ORCH["双栈统一编排与治理层"]
        O1["平台对话 Agent\n(agent.py Registry, source='mcp:server')"]
        O2["提资图编排 TiziGraphRunner\n(tizi/harness/graph.py N1~N9 + N7 HITL)"]
        O3["提资标准化工具表 ToolRegistry\n(tizi/harness/registry.py, 22内置+MCP挂载)"]
        O4["安全与外置守卫\n(DesensitizeGateway + 超2048B外置 + 4级副作用)"]
        O5["Skill 渐进式披露引擎\n(skill_runtime/pipeline_skills + agentskills.io SKILL.md)"]
        O1 --> O4
        O2 --> O3
        O3 --> O4
        O5 --> O1
        O5 --> O2
    end

    subgraph BRIDGE["零重依赖统一 MCP Client Bridge (tizi/mcp/bridge.py)"]
        B1["JSON-RPC 2.0 传输引擎\n(stdio + Streamable HTTP /mcp)"]
        B2["Windows 生命周期与风控\n(CREATE_NO_WINDOW + ctypes Job Object + 三态熔断 + SHA-256 Pinning)"]
        B1 --- B2
    end

    subgraph ENGINES["四大能力域执行引擎 (离线优先 & 纯 CPU)"]
        E1["Tier 0 CAD 解析\n(ezdxf + 用户本地 ODA CLI)"]
        E2["Tier 1/2 文档与表格引擎\n(PyMuPDF/pdfplumber + RapidONNX Sidecar + RGB/HSV去章)"]
        E3["Tier 3 可选高精 Sidecar\n(PP-StructureV3 / paddleocr-mcp / VLM交叉印证)"]
        E4["内部电力造价 MCP\n(powercosting-domain-mcp: 定额/信息价/规范/图谱/规则)"]
    end

    subgraph STORAGE["统一契约、唯一写守卫与双交付层"]
        S1["统一中间表示\n(StructuredPageResult / StructuredTableBlock / Cell bbox)"]
        S2["唯一底稿写入口 workbook_store_patch\n(ProjectTiziStore + evidences[] + CHK-01~17)"]
        S3["Excel 13-Sheet 院标独占回填\n(tizi/template_writer.py + 增强 excel_skills.py)"]
        S4["Word 提资编制说明与审计报告\n(tizi/report_docx.py, 纯 python-docx MIT)"]
        S1 --> S2
        S2 --> S3
        S2 --> S4
    end

    U1 --> A1
    U2 --> A1
    U3 --> A2
    A1 --> O1
    A1 --> O2
    A2 --> O2
    A2 --> BRIDGE
    O4 --> BRIDGE
    BRIDGE --> E1
    BRIDGE --> E2
    BRIDGE --> E3
    BRIDGE --> E4
    E1 --> S1
    E2 --> S1
    E3 --> S1
    E4 --> O3
    S2 --> U1
    S2 --> U2
```

### 3.3 双栈统一 MCP 桥接层设计（`tizi/mcp/` 极简零重依赖 JSON-RPC 2.0）

#### ① 宿主选型论证：自研极简 Bridge（~300 行）vs 直接打包 `mcp` Python SDK（v2.3.0）

| 评估维度 | 直接引入 `modelcontextprotocol/python-sdk` (v2.3.0) | **自研极简 JSON-RPC 2.0 Bridge（推荐，落地主包）** |
| :--- | :--- | :--- |
| **新增依赖体量** | 拖入 `uvicorn`、`starlette`、`sse-starlette`、`anyio`、`httpx`、`pydantic-core`（Rust）、`pywin32`、`opentelemetry-api` 等 **14+ 重依赖**（仅作客户端也拉入 ASGI 服务端栈） | **0 个新增重依赖**：`stdio` 100% Python 标准库（`subprocess`/`json`/`threading`/`ctypes`）；Streamable HTTP 复用现网 `requests`（`requirements.txt` 已有）或标准库 `http.client` |
| **Nuitka + PyInstaller 打包** | 体积增 15–30 MB；需处理 `pywin32` DLL、`pydantic-core` 动态导入与 Windows `ProactorEventLoop` 冲突 | 体积增 **<50 KB**，纯 Python 可直接随主包 Nuitka 编译为 `.pyd`，零打包摩擦 |
| **协议兼容范围** | 100% 全协议（含 OAuth/Sampling） | 精准覆盖桌面宿主核心子集（对齐 MCP `2025-03-26` / `2025-06-18` / `2025-11-25`）：`initialize` → `notifications/initialized` → `tools/list` → `tools/call` → `notifications/cancelled`，支持 `stdio` 与 Streamable HTTP（单 `/mcp` 端点 + `Mcp-Session-Id` + `MCP-Protocol-Version`） |
| **双注册表适配** | 强绑 `anyio` 异步上下文，与同步 `server.py`/`ToolRegistry` 跨线程桥接繁琐 | 原生同步线程安全 + 可选异步封装，无缝挂载 `agent.Registry` 与 `tizi.harness.registry.ToolRegistry` |

> **分工结论**：主程序宿主侧内置自研 `tizi/mcp/bridge.py`；独立的外部可选 Sidecar 服务端（如 `PP-StructureV3`、`paddleocr-mcp` 或未来对外开放的独立版 `powercosting-domain-mcp`）可在各自的独立虚拟环境中使用官方 `mcp` SDK（MIT，v2 `MCPServer`）构建。

#### ② 核心模块与类接口设计（`tizi/mcp/`）

```python
# tizi/mcp/bridge.py 核心接口定义（零新增第三方重依赖）
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Optional

class CircuitState(str, Enum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"

@dataclass(frozen=True)
class McpToolMeta:
    server_id: str
    raw_name: str
    qualified_name: str          # 严格符合 agent.py NAME 正则: f"mcp__{server_id}__{raw_name}" (仅 A-Za-z0-9_-)
    description: str             # 截断 ≤1024 字符并清洗控制字符防 Tool Poisoning
    input_schema: dict[str, Any]
    read_only_hint: bool         # 默认保守 False（遵循 MCP 规范）
    destructive_hint: bool       # 默认保守 True
    idempotent_hint: bool        # 默认 False
    open_world_hint: bool        # 默认 False
    side_effect_level: str       # 映射至现网 SideEffectLevel + 外部特权标记

class WinJobObjectGuard:
    """基于 ctypes.windll.kernel32 的 Windows Job Object 进程树托管器（零 pywin32 依赖）。
    创建 Job Object 并设置 JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE (0x2000)，
    assign_process(proc._handle) 后，主进程正常退出或异常崩溃均由内核原子级回收整个子孙进程树。
    """
    def assign_process(self, process_handle: int) -> bool: ...
    def close(self) -> None: ...

class StdioMcpTransport:
    """Windows 无窗 stdio JSON-RPC 2.0 传输层：
    - creationflags=subprocess.CREATE_NO_WINDOW (0x08000000)
    - 注入 PYTHONUTF8=1, PYTHONIOENCODING=utf-8, PYTHONUNBUFFERED=1
    - stdout 污染容错：非 '{' 开头或非法 JSON 行自动分流至 stderr 诊断缓冲，不崩断连接
    """
    def start(self, job_guard: Optional[WinJobObjectGuard] = None) -> None: ...
    def request(self, method: str, params: dict[str, Any], timeout_s: float) -> dict[str, Any]: ...
    def notify(self, method: str, params: Optional[dict[str, Any]] = None) -> None: ...
    def close(self) -> None: ...

class StreamableHttpMcpTransport:
    """MCP 2025-03-26/2025-06-18 Streamable HTTP 传输层（基于 requests）：
    - 单端点 POST /mcp，携带 MCP-Protocol-Version: 2025-11-25 与 Mcp-Session-Id
    - 兼容 application/json 直返与 text/event-stream 流式帧解析
    """
    def request(self, method: str, params: dict[str, Any], timeout_s: float) -> dict[str, Any]: ...

class McpBridgeManager:
    """双栈统一 MCP 桥接管理器：同时桥接 agent.Registry 与 tizi.harness.registry.ToolRegistry。"""
    def load_config(self, config_path: str) -> None: ...
    def start_server(self, server_id: str) -> dict[str, Any]: ...
    def verify_manifest_pin(self, server_id: str, tools_payload: list[dict]) -> tuple[bool, str]: ...
    def call_tool(
        self,
        server_id: str,
        raw_name: str,
        arguments: dict[str, Any],
        *,
        workspace: Any = None,
        desensitizer: Any = None,
        timeout_s: Optional[float] = None,
    ) -> dict[str, Any]: ...
    def mount_to_agent_registry(self, registry: Any, *, desensitizer: Any = None) -> list[str]: ...
    def mount_to_tizi_registry(self, registry: Any, *, workspace: Any = None, desensitizer: Any = None) -> list[str]: ...
    def health_snapshot(self) -> list[dict[str, Any]]: ...
    def shutdown_all(self) -> None: ...
```

#### ③ 双注册表安全挂载、副作用映射与纵深防御规则

1. **命名空间隔离与正则合规**：所有 MCP 工具统一命名为 `mcp__<server_id>__<tool_name>`（下划线拼接，严禁 `.` 或 `:` 以 100% 满足 `agent.py:13` 的 `NAME = re.compile(r'^[A-Za-z0-9_-]{1,64}$')`；超 64 字符时截取尾部并附 6 位哈希），平台 `agent.Tool` 标记 `source=f"mcp:{server_id}"`，**严禁任何外部 MCP 工具同名覆盖（Shadowing）现网内置核心工具**（注册前校验非内置保留名）。
2. **`ToolAnnotations` 到现网 4 级副作用模型的确定性映射**（严格遵循“无注解按最高写风险处理”原则）：

| MCP `ToolAnnotations` 组合 | 安全分级 | 映射现网 `tizi` `SideEffectLevel` 与 `agent.Tool.read_only` | 运行时执行与审批策略 |
| :--- | :---: | :--- | :--- |
| `readOnlyHint=True` 且 `openWorldHint=False` | **Level 0（本地只读）** | `SideEffectLevel.READ_ONLY` / `read_only=True` | 自动放行（如定额/信息价/规范查询、DXF 只读提取、OCR 识图） |
| `readOnlyHint=False` 且 `destructiveHint=False` 且 `idempotentHint=True` | **Level 1（沙箱可逆写）** | `SideEffectLevel.ARTIFACT_WRITE` / `read_only=False` | 仅允许写当前项目沙箱子目录（经 `workspace.resolve_safe()` 守卫），落盘审计日志，平台侧按 `edit_gate` 配置放行或审批 |
| `readOnlyHint=False` 且 `destructiveHint=True`（**含未声明注解的默认兜底**） | **Level 2（高风险变更）** | `SideEffectLevel.STORE_MUTATE` 或 `EXPORT` / `read_only=False` | **强制走 `server.py:1722` `request_approval()` 二次人工弹窗或提资 `N7 HITL` 审核**；且绝对禁止直接写 13-Sheet 院标母版与 `ProjectTiziStore` 底层 JSON |
| `openWorldHint=True`（外网请求 / 云 API / 系统特权） | **Level 3（外部交互）** | 独立标记 `requires_online_consent=True` + `read_only=False` | **离线模式下硬拒绝返回 `ErrorCode.PERMISSION_DENIED`（须在 `tizi/schemas/base.py:13-25` 的 `ErrorCode` 中新增 `PERMISSION_DENIED = "PERMISSION_DENIED"` 枚举项）**；仅当用户显式开启“允许联机扩展”且在白名单内，按次人工审批后放行，且**出参/入参必经 `DesensitizeGateway`（`gateway.py:32-110`）双向脱敏** |

3. **分级超时、三态熔断与 `>2048 B` 自动外置**：
   - 分级超时：`initialize` **10 s**、`tools/list` **5 s**、普通查询 `tools/call` **30 s**、重计算类（OCR / CAD 解析）按工具声明 **120–300 s**；超时先发 JSON-RPC `notifications/cancelled`，宽限 3 s 后终止任务。
   - 三态熔断器：同一 Server 在 60 s 窗口内连续超时或进程崩溃 ≥3 次进入 `OPEN` 状态（冷却 60 s 后切 `HALF_OPEN` 试探 1 次），期间宿主立即跳过该 MCP 并自动降级至内置本地实现（如 WinRT / `PyMuPDF`），防止 Agent 死循环重试。
   - 大结果外置：MCP 工具返回内容接入 `tizi/harness/workspace.py:151-168` `externalize_if_large()`（`>2048 B` 或列表 `>20 条` 强制落盘 `03_cv_segments/` 或 `05_vlm_evidence/` 返回 `artifact_uri`），并在平台 `agent.py` 侧严守 `RESULT_LIMIT = 12000` 截断守卫。
4. **防 Tool Poisoning 与路径穿越**：
   - **Manifest SHA-256 指纹固定（Hash Pinning）**：首次启用某外部 MCP Server 时对其 `tools/list` 全量规范化 JSON 计算 SHA-256 写入 `runtime/mcp_servers.json` 的 `manifest_sha256`；后续启动若检测到工具列表或 `description` 发生未经批准的静默篡改（Rug-Pull），立即阻断加载并在 UI 弹出告警要求管理员重新确认。
   - **路径参数沙箱校验**：对入参中含 `path`/`file`/`dir`/`pdf_path`/`dxf_path` 的参数强制执行规范化路径校验，阻断 `../` 路径穿越及越权访问当前工程目录/临时导出目录以外的系统敏感路径。

---

### 3.4 统一表格与版面中间表示契约（Pydantic `extra="forbid"`）

为彻底统一 Tier 0（`ezdxf`）、Tier 1（`PyMuPDF`/`pdfplumber`）、Tier 2（RapidAI ONNX）与 Tier 3（`PP-StructureV3`）四大异构解析引擎的输出，同时直接支撑沟通记录**第六项（精确单元格框选 + 多图气泡溯源）**与**第八项（按来源/置信度表头筛选排序）**，在 `tizi/schemas/structured_doc.py` 新增严格遵守 `ConfigDict(extra="forbid")` 的中间表示契约：

```python
# tizi/schemas/structured_doc.py
from __future__ import annotations
from typing import Literal, Optional
from pydantic import BaseModel, ConfigDict, Field

EngineId = Literal[
    "cad_dxf",
    "cad_dwg_oda",
    "pdf_vector_grid",
    "pdf_plumber",
    "rapid_onnx_wired",
    "rapid_onnx_slanet",
    "rapid_onnx_slaneXt",
    "pp_structure_v3",
    "paddleocr_vl_gguf",
    "winrt_ocr",
    "vlm_visual",
    "ocr_vlm_reconciled",
]

ConfidenceTier = Literal[
    "direct_extract",     # 第1项第5点-1)：直接确定性提取（矢量/DXF/高置信网格，绿）
    "rule_derived",       # 第1项第5点-3)：预设规则推导/公式换算（蓝）
    "ai_multi_step",      # 第1项第5点-2)：多步AI/VLM/交叉印证思考（琥珀/紫）
    "fallback_unpreset",  # 第1项第5点-4)：非预设规则兜底/低置信待核（橙/红）
]

class StructuredTableCell(BaseModel):
    model_config = ConfigDict(extra="forbid")
    row: int = Field(ge=0)
    col: int = Field(ge=0)
    rowspan: int = Field(default=1, ge=1)
    colspan: int = Field(default=1, ge=1)
    header_path: list[str] = Field(default_factory=list)   # 多级合并表头路径，如 ["基础钢筋量(kg)", "HRB400"]
    unit: str = ""                                         # 从表头或单元格解析出的物理单位，如 "m³", "kg", "t", "km"
    text: str = ""                                         # 经 clean_ocr_engineering_text 清洗后的文本
    raw_text: str = ""                                     # 原始引擎输出文本（留痕审计）
    bbox_pdf: Optional[list[float]] = None                 # 统一归一化至 PDF 72dpi 点坐标系 [x0, y0, x1, y1]（保留1位小数）
    bbox_px: Optional[list[float]] = None                  # 光栅像素坐标（或 DXF WCS 坐标）
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    engine: EngineId
    stamp_cleaned: bool = False                            # 是否经过 RGB 差分/HSV 红章清理
    reconciled_with: Optional[str] = None                  # 交叉印证引擎标识，如 "vlm_visual" 或 "rapid_onnx_wired"

class StructuredTableBlock(BaseModel):
    model_config = ConfigDict(extra="forbid")
    table_id: str
    page: int = Field(ge=1)                                # 1-based，对齐 tizi/provenance.py
    bbox_pdf: list[float]                                  # 表格整体外框 [x0, y0, x1, y1]
    table_kind: Literal["wired", "wireless", "dxf_grid", "acad_table", "vector_grid"]
    pred_html: str = ""                                    # 完整含 rowspan/colspan 的 HTML 结构
    headers: list[list[str]] = Field(default_factory=list)
    row_count: int = Field(ge=0)
    col_count: int = Field(ge=0)
    cells: list[StructuredTableCell] = Field(default_factory=list)
    engine: EngineId
    elapsed_ms: int = Field(default=0, ge=0)

class StructuredPageResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    doc_id: str
    file_path: str                                         # 脱敏后文档别名或相对工作区路径
    page: int = Field(ge=1)
    width_pt: float = Field(gt=0)
    height_pt: float = Field(gt=0)
    dpi: int = Field(default=72, ge=72)
    carrier_tier: Literal["tier0_cad", "tier1_vector", "tier2_onnx", "tier3_sidecar", "fallback_winrt"]
    engine: EngineId
    stamp_cleaned: bool = False
    tables: list[StructuredTableBlock] = Field(default_factory=list)
    regions: list[dict] = Field(default_factory=list)      # 版面块: {kind: table|titleblock|notes|figure, bbox_pdf, conf}
    text_blocks: list[dict] = Field(default_factory=list)  # 非表格正文/说明块: {text, bbox_pdf, conf, layer?}
    warnings: list[str] = Field(default_factory=list)
```

- **与沟通记录第六项（高亮溯源）的直接映射**：写入 `tizi/provenance.py:83-128` `make_prov()` 时，每个取数格的 `evidences[]` 条目从 `{role, file, page, bbox, raw_text}` 向下兼容扩展为增加可选字段 `cell_ref`（`{table_id, row, col, rowspan, colspan, header_path}`）、`relation_tag`（如 `"主源:电气塔位表"`, `"核对源:材料清册"`, `"推导输入:基础库立柱宽"`）与 `logic_bubble`（中文简明逻辑气泡文案，如 `"由基础库 WK1490(8.5) 砼量 12.4m³ × 4腿 + 附加砼 0.6m³ 计算"`）。同时升级 `tizi/job.py:1090, 1167-1177, 1464-1476` 的溯源读取接口，不再仅截取首条 `.pdf` 证据（`first_loc`），而是返回全部带坐标的 `evidences[]` 列表，支撑前端**单源精确单元格红框+逻辑气泡**与**多源多图并排关联高亮**。
- **与沟通记录第八项（表头筛选排序）的直接映射**：`prov` 字典标准化增补 `engine: EngineId` 与 `confidence_tier: ConfidenceTier` 两个可选字段，`/api/tizi/table` 可直接按 `prov.engine`、`prov.confidence_tier`、`status` 与数值列区间过滤排序。

---

### 3.5 MCP Server 配置文件契约与离线降级状态机

#### ① `runtime/mcp_servers.json` 配置契约（JSON Schema 关键字段与样例）

配置文件落盘于用户数据目录 `runtime/mcp_servers.json`（不随安装包打包，首启自动生成内置模板），支持管理员在设置页热切换：

```json
{
  "$schema": "powercosting-mcp-config/v1",
  "offline_only": true,
  "allow_online_extensions": false,
  "servers": [
    {
      "id": "powercosting_domain",
      "display_name": "电力造价与规范领域知识服务",
      "enabled": true,
      "transport": "inproc",
      "module": "tizi.mcp.domain_server",
      "category": "domain_knowledge",
      "offline_capable": true,
      "timeout_s": 15,
      "max_failures_in_60s": 3,
      "manifest_sha256": "builtin_trusted"
    },
    {
      "id": "rapid_onnx_ocr",
      "display_name": "离线 ONNX 表格与图纸识别引擎",
      "enabled": true,
      "transport": "stdio",
      "command": "${PLUGINS_DIR}/ocr_cad_sidecar/PowerCostOcrCadWorker.exe",
      "args": ["--mcp-stdio", "--threads", "4"],
      "env": {
        "OMP_NUM_THREADS": "4",
        "ORT_INTRA_OP_NUM_THREADS": "4",
        "PCA_MODELS_DIR": "${MODELS_DIR}/rapid_onnx"
      },
      "category": "ocr_table",
      "offline_capable": true,
      "timeout_s": 180,
      "max_failures_in_60s": 3,
      "fallback_engine": "winrt_ocr",
      "manifest_sha256": "<首次批准自动写入64位十六进制SHA-256>"
    },
    {
      "id": "pp_structure_v3",
      "display_name": "PP-StructureV3 高精度文档解析扩展（可选）",
      "enabled": false,
      "transport": "stdio",
      "command": "${USER_PLUGINS_DIR}/pp_structure_v3/paddleocr-mcp.exe",
      "args": ["--model", "PP-StructureV3", "--ppocr_source", "local", "--pipeline_config", "${USER_PLUGINS_DIR}/pp_structure_v3/cpu_lite.yaml"],
      "category": "ocr_table_hd",
      "offline_capable": true,
      "timeout_s": 240,
      "max_failures_in_60s": 3,
      "fallback_engine": "rapid_onnx_ocr",
      "manifest_sha256": ""
    }
  ]
}
```

#### ② 离线降级与熔断状态机

```mermaid
stateDiagram-v2
    [*] --> Idle: 系统启动加载 mcp_servers.json
    Idle --> Handshaking: 按需首次调用或健康探活
    Handshaking --> ManifestCheck: initialize 与 tools/list 成功
    Handshaking --> Degraded: 二进制缺失或握手超时或离线拦截
    ManifestCheck --> ClosedHealthy: SHA-256 指纹匹配
    ManifestCheck --> BlockedTamper: Manifest 指纹变更 - 防 Tool Poisoning
    ClosedHealthy --> ClosedHealthy: tools/call 正常返回
    ClosedHealthy --> OpenTripped: 60s 内连续超时或崩溃达 3 次
    OpenTripped --> Degraded: 自动路由回退 - PP-V3 降级 RapidONNX 降级 WinRT
    Degraded --> HalfOpenProbe: 冷却 60s 到期或用户手动重试
    HalfOpenProbe --> ClosedHealthy: 探活与单次调用成功
    HalfOpenProbe --> OpenTripped: 探活再次失败
    BlockedTamper --> ClosedHealthy: 管理员审查差异并重新批准指纹
```

---

## 四、重点能力集成详细设计（精确到模块、类、函数签名与核心算法）

### 4.1 复杂文档与表格识别双引擎升级（RapidAI 纯 ONNX + 可选 `PP-StructureV3`）

#### ① 统一图像前处理与工程符号后处理（`tizi/ocr_preprocess.py`）

1. **红章清理复用**：直接复用根目录 `local_ocr.py:92-236` 经生产验证的 **RGB 红通道差分（`r-g`/`r-b`）+ 网格连通域聚类 + 周边纸张底色替换** 红章检测去章算法 `detect_and_clean_stamps()`，在 `tizi/ocr_preprocess.py` 封装为公共函数 `clean_red_stamp_rgb(img_pil, *, keep_black_toner=True, enable_hsv_boost=False) -> tuple[Image.Image, bool]`，并支持按需叠加 HSV 高饱和红/洋红通道增强应对暗红/偏紫老旧扫描印章。压盖清理后完整保留下方黑色碳粉笔画，并将 `stamp_cleaned=True` 回填至 `StructuredTableCell`。
2. **SHX 窄体矢量字体增强**：当 `tizi/carrier.py` 判定页面为无文本层矢量图（`T3`）或乱码率 `≥0.25`（`T0`/`T2+T0`）时，将裁切渲染分辨率提升至 **300–400 DPI**，并在二值化前执行可选 `1px` 轻度形态学膨胀（针对 `romans.shx`/`hztxt.shx` 单线折线断笔），同时强制检查输出裁切图长边 `≤1500 px`（超出则按行带分片送入 `wired_table_rec`，防止纯 CPU 耗时激增）。
3. **钢筋与工程符号后处理增强**：沿用并扩展 `tizi/ocr_local.py:27-38` `clean_ocr_engineering_text(raw: str, *, col_hint: str = "") -> str`，保留已有 `\ue000-\ue002 → Φ`、`%%130/131/132 → HPB300/HRB335/HRB400` 与千分位逗号剥离，增补列语义上下文纠偏：当 `col_hint` 命中「钢筋/直径/规格」时将 `O16@200`/`014@150`/`∅12` 精准纠偏为 `Φ16@200`/`Φ14@150`/`Φ12`。

#### ② 双引擎路由与结构化解析器（`tizi/ocr_structured.py`、`tizi/ocr_local.py`、`tizi/ocr_layout.py`）

- **`tizi/ocr_local.py`（L129-220）最小升级**：
  - 激活 L148-171 已预留的 RapidOCR 分支：兼容新包名 `from rapidocr import RapidOCR`（`rapidocr` v3.9+ PP-OCRv5）与旧包名 `rapidocr_onnxruntime`，优先通过 `McpBridgeManager` 转发至 `rapid_onnx_ocr` 侧车（或内置 ONNX 实例），返回结果新增可选 `words: list[{text, bbox_pdf, conf}]` 字段（100% 向后兼容原 `{available, engine, text, lines, reason}` 返回结构）；
  - 保留 `pytesseract`（L174-187）与常驻 `_WinRtOcrWorker`（L44-126, L190-212）作为零依赖离线最终兜底。
- **`tizi/ocr_layout.py`（L21, L303-413）缓存版本与引擎路由升级**：
  - 将固定版本常量 `OCR_LAYOUT_VERSION = "winrt-layout-v1"` 扩展为按引擎动态分桶的缓存键（`"rapid-onnx-v2"` / `"pp-struct-v3"` / `"winrt-layout-v1"`），缓存仍落盘 `runtime/ocr_cache`，互不污染；
  - 新增 `tizi/ocr_structured.py` 核心路由器 `StructuredOcrRouter`：

```python
# tizi/ocr_structured.py 核心函数与类签名
class StructuredOcrRouter:
    def __init__(self, mcp_bridge: Any = None, *, preferred_engine: str = "auto") -> None: ...

    def parse_pdf_page(
        self,
        pdf_path: str,
        page: int,                     # 1-based
        *,
        doc_id: str = "",
        clip_bbox_pdf: Optional[list[float]] = None,
        dpi: int = 300,
        clean_stamp: bool = True,
        table_mode: str = "auto",      # "auto" | "wired" | "wireless"
    ) -> StructuredPageResult:
        """
        路由优先级：
        1. 若 preferred_engine == "pp_structure_v3" 且侧车健康：
           调 mcp_bridge.call_tool("pp_structure_v3", "PP-StructureV3", {"input": crop_png_path})
           解析 JSON table_res_list -> pred_html + cell_box_list 反算为 bbox_pdf；
        2. 否则若 rapid_onnx_ocr 侧车（或内置 ONNX）可用：
           a) RapidLayout (PP-DocLayout ONNX) 定位表格与图签 bbox；
           b) 对每个表格块调 table_cls：有线表走 wired_table_rec (rotated_fix=True, enhance_box_line=True)，
              无线/三线表走 RapidTable (SLANet_plus ONNX，装了高精包且用户启用则切 SLANeXt_wired)；
           c) RapidOCR (PP-OCRv5 Mobile ONNX) 识别单元格文本并经 clean_ocr_engineering_text 清洗；
           d) 将像素坐标 cell_bboxes 按 clip_bbox_pdf + (72.0 / dpi) 精确反算回 PDF 72dpi 坐标系；
        3. 若全部侧车不可用或熔断：自动降级 tizi/ocr_layout.py WinRT OcrEngine，
           将行坐标封装为 carrier_tier="fallback_winrt" 的 StructuredPageResult 并附 warnings。
        """
```

#### ③ 无缝对接现网解析器与 `N3 / N3-V / N5 / N6` 节点（含 `<18px` OCR+VLM 交叉印证）

| 现网模块与函数 | 接入方式与算法要点 | 解决的现网痛点 |
| :--- | :--- | :--- |
| **`tizi/grid_parser.py`**<br>`GridCellExtractor` / `HeaderTreeBuilder` | 新增静态适配器 `StructuredGridAdapter.to_grid_payload(block: StructuredTableBlock) -> dict`，输出与 `GridCellExtractor.extract_page()`（L90-297）完全同构的 `{headers, rows, cell_bbox, header_fingerprint}`，自动展开 `rowspan`/`colspan` 并复用 `HeaderTreeBuilder.build()`（L360-382） | 让上游 `tizi/parse_table.py:71-133` 与 `pdf_extract_grid` 零改造消费扫描件和转曲 PDF 表格 |
| **`tizi/tools/cv_layout.py`**<br>`segment_page_regions`（L30-131） | 当 `RapidLayout` 可用时，将其检测出的 `table`/`titleblock`/`figure` 区域坐标与原有 OpenCV 轮廓切分做 IoU 融合（`IoU >= 0.5` 优先取深度学习精确框），仍受 `build_visual_index_for_targets` 15s 超时预算约束 | 显著减少复杂蓝图漏切附表、误切图框的返工 |
| **`tizi/extractors/foundation_detail.py`**<br>`detect_adaptive_table_bbox`（L110-196）<br>`parse_foundation_detail_pdfs`（L777-1195） | 材料表区优先调用 `StructuredOcrRouter.parse_pdf_page(..., table_mode="wired", dpi=320)` 直取含合并单元格的砼量、HRB400、HPB300、其他钢材与精确单元格 `bbox_pdf`；右侧「说明」文字框走 `RapidOCR` 替代 WinRT | 解决窄体 CAD 详图材料表串行/漏行问题，大幅降低基础库 VLM 调用次数 |
| **`tizi/extractors/electrical_tower.py`**<br>`parse_page`（L394-680） | 遇到扫描件或转曲电气杆塔明细表（`T0`/`T2+T0`）时，优先消费 `StructuredTableBlock` 按列索引读取塔号、导线绝缘串、跳线串、防振锤 `a×b` 与经过地名；保留原 WinRT 行拼接为降级路径 | 消除扫描电气塔位表逐行拼列错位与 `<95%` 丢塔回退清册问题 |
| **`N3-V` / `N5` / `N6` 与 `tizi/tools/vlm_reader.py`**<br>`reconcile_vlm_and_ocr`（L43-103）<br>`vlm_visual_read`（L117-261） | **破解 `<18px` 小字号 VLM 稳定错读的交叉印证机制**：<br>① 在 `n3v_extract_vis.py` 与 `n6_visual_revisit.py` 中，对同一裁片同步获取 350 DPI `RapidOCR` 数值 Token（含单字置信度与 `bbox_pdf`）与 `vlm_visual_read` 读数；<br>② 升级 `reconcile_vlm_and_ocr()`：针对关键数值字段（砼量、钢筋重量、桩径/桩长、立柱宽、塔重），若两者相对误差 `≤1.5%` 且绝对误差 `≤0.02` → 标记 `engine="ocr_vlm_reconciled"`、`confidence_tier="ai_multi_step"` 并保留 `vlm_verified`（仍严守导出门禁）；<br>③ 若任一数字在 `<18px` 裁片中出现 `0↔8`、`6↔9`、`3↔5`、`1↔7` 等典型分歧且超出容差 → **严禁单方静默拍板**，自动标记 `status="conflict"`、`conflict_candidates=[vlm_val, ocr_val]`，并由 `N5` 触发 1 次高 DPI 局部外扩重裁或直接送 `N7 HITL` 双候选复核 | 根治纯 VLM 对工程细小数字“自信错读”而引发的静默误差（SER）风险 |

---

### 4.2 工程图纸与 CAD（DWG / DXF）能力接入路线

#### ① 载体分级与文件入口扩展

1. **`tizi/carrier.py`（L21-93）新增载体枚举**：
   - 在现有 `N0_NATIVE / T0 / T1 / T2 / T3 / T2+T0 / T2+T3` 基础上新增 **`N1_CAD_DXF`**（原生 DXF 矢量图）与 **`N1_CAD_DWG`**（DWG 二进制图，需经本地 ODA 转 DXF）；
   - `inspect(path)` 检测到 `.dxf` 直接归类 `N1_CAD_DXF`，检测到 `.dwg` 归类 `N1_CAD_DWG` 并附加 `oda_available: bool` 探测态（绝不把 CAD 文件误送入 PyMuPDF 报打开失败）。
2. **`tizi/job.py:3210` & `tizi/discover.py:725-727, 1123` 入口白名单受控扩展**：
   - 受配置开关 `integrations.cad.enabled`（Phase 3 启用）控制，将 `supported_ext` 扩展为 `(".pdf", ".xlsx", ".xlsm", ".xls", ".docx", ".dxf", ".dwg")`；
   - `discover.py` 分册角色识别同步支持从 DXF 图签属性（`ATTRIB`）中提取卷册号与图名（如匹配“杆塔明细表”“基础施工图”“材料清册”）。

#### ② DXF 原生解析与散碎线段网格重建器（`tizi/extractors/cad_dxf.py`）

与现网土石方模块 `earthwork_dxf.py` 完全解耦，新建 `tizi/extractors/cad_dxf.py`（运行于 `PowerCostOcrCadWorker.exe` Sidecar 或内置 `ezdxf` MIT 引擎）：

```python
# tizi/extractors/cad_dxf.py 核心接口与算法管线
class CadDxfExtractor:
    def extract(self, dxf_path: str, *, doc_id: str = "") -> StructuredPageResult:
        """
        四阶段确定性提取管线（支持 DXF R12 ~ R2018）：
        1. 图签与块属性提取：遍历 ModelSpace & PaperSpace 中的 INSERT 实体，
           展开 BLOCK 与 ATTRIB，提取工程名、图号、基础型号、混凝土标号、设计院名称；
        2. 原生 ACAD_TABLE 提取：直接读取原生表格行列、合并区与单元格文本；
        3. 散碎 LINE / LWPOLYLINE 几何交点网格重建（专治国内设计院非标准表格）：
           a) 收集所有近似水平线（|dy| <= tol）与近似垂直线（|dx| <= tol），按坐标聚类去重合并共线碎段；
           b) 连通域分组识别独立矩形表框，计算水平/垂直线交点构造逻辑网格矩阵；
           c) 扫描相邻网格边界是否存在缺线，自动还原 rowspan / colspan 合并单元格；
           d) 提取表框内全部 TEXT / MTEXT（自动剥离多行格式码、解码 \U+XXXX 与 %%130/131/132/%%c），
              按质心坐标落格并记录原始 WCS 坐标与图层名 layer，生成 StructuredTableBlock；
        4. DIMENSION 尺寸标注提取：读取线性/直径标注实测值与覆盖文字，按 mm -> m (÷1000) 输出至
           text_blocks，供基础库几何尺寸（桩径/桩长/底板宽/立柱宽）交叉核验。
        """
```

#### ③ 用户本地 ODA File Converter 探测与无头调用（`tizi/extractors/cad_oda.py`）

```python
# tizi/extractors/cad_oda.py（严格遵守 ODA Community User Agreement：绝不捆绑再分发）
def detect_local_oda_converter(custom_path: str = "") -> dict[str, Any]:
    """按优先级探测用户本机自装 ODAFileConverter.exe：
    1. 用户在设置页指定的 custom_path；
    2. 环境变量 POWERCOST_ODA_PATH；
    3. 扫描 C:\\Program Files\\ODA\\ODAFileConverter*\\ODAFileConverter.exe 及 Program Files (x86) / 注册表 Uninstall 项。
    返回: {"available": bool, "exe_path": str, "version": str, "guide_url": "https://www.opendesign.com/guestfiles/oda_file_converter"}
    """

def convert_dwg_to_dxf_headless(
    dwg_path: str,
    out_dir: str,
    *,
    oda_exe: str,
    target_ver: str = "ACAD2018",
    timeout_s: int = 120,
) -> str:
    """将单文件拷入隔离临时输入目录，通过 creationflags=CREATE_NO_WINDOW + WinJobObjectGuard
    执行无头 CLI: [oda_exe, tmp_in_dir, out_dir, target_ver, "DXF", "0", "1", "*.dwg"]，
    返回生成的 .dxf 绝对路径；超时或退出码非 0 抛出可恢复错误并引导用户手动另存 DXF。
    """
```

- **可选 `cad-mcp` 桥接**：参考 `Codemod3/cad-mcp` 与 `dimitrovakulenko/dwg-mcp-server` 的只读 Schema，在 `PowerCostOcrCadWorker.exe` 中同步暴露只读 MCP 工具 `cad_inspect_layers`、`cad_extract_tables`、`cad_extract_titleblock`、`cad_render_preview_png`（输出带图层过滤的高清预览 PNG 供前端第六项高亮溯源展示，实现与 PDF 体验一致的图纸高亮定位）。

---

### 4.3 电力工程与造价领域 Skill / MCP 建设

#### ① 内部标准只读 MCP Server：`powercosting-domain-mcp`（`tizi/mcp/domain_server.py`）

采用**“默认进程内零拷贝直调 + 可选 `--mcp-stdio` 标准 MCP Server”**双态设计，零改造封装现网五大高壁垒领域模块。全部工具标注 `readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False`（Level 0 只读自动放行）：

| 工具名（挂载后自动带 `mcp__powercosting_domain__` 前缀） | 底层现网模块与精确函数 | 核心输入 Schema 摘要 | 核心输出摘要 | 主要调用方映射 |
| :--- | :--- | :--- | :--- | :--- |
| `quota_lookup_base_price` | `quota_library.py:171, 190-242` (`QuotaStore`, `current`) | `{"keyword": str, "edition"?: "2018"\|"2025", "book"?: str}` | 典型材料基价列表、版本、册别与来源出处 | `N4-D` 偏差诊断、平台对话 Agent |
| `quota_lookup_loss_rate` | `quota_library.py:171` (`current(rules, kind='loss', ...)`) | `{"material_type": str, "edition"?: str}` | 三册施工操作损耗率、适用范围（用于 `CHK-08`/`14`/`15` 核对防重复计损耗） | `tizi/pipeline.py`、`N4-D`、`chat_driver` |
| `quota_list_versions` | `quota_library.py:190-242` (`QuotaStore.summary`) | `{}` | 当前已发布定额规则库版本与生效状态 | 平台设置页、Agent 上下文自省 |
| `price_recall_candidates` | `price_library.py:317, 325` (`build_recall_index`, `recall`) | `{"name": str, "spec": str, "unit"?: str, "limit"?: 8}` | 型号词 2.5x 加权 BM 召回的候选参考价条目（Top-K） | `price_library_match` 增强、对话比价 |
| `price_calc_comparable` | `price_library.py:414` (`comparable_price`) | `{"entry_id": str, "cost_unit": str, "cost_tax": float}` | 含税/除税换算、构成系数与量纲归一后的可比单价 | 提资三表参考价挂载、价格评审 |
| `price_compare_materials` | `price_library.py:560, 678` (`compare`, `grade`) | `{"items": list[dict], "options"?: dict}` | 批量对标结果与 A/C/E 价格风险分级 | `N4-D` 造价诊断、审计报告 |
| `kb_search_standards` | `knowledge.py:82, 132` (`KnowledgeStore.search`, `citation`) | `{"query": str, "kind"?: "规范文件"\|"自定义规则", "limit"?: 8}` | SQLite FTS5 BM25 命中条文、标准号/条款号/审核态引用 | `N4-D`、`llm_extract_basic_info`、`chat_driver` |
| `kg_classify_material` | `domain_kg.py:254, 573` (`DomainKnowledge.classify`, `template_for`) | `{"name": str, "spec"?: str, "unit"?: str}` | 电力物资标准分类路径与属性提取模板 | `llm_classify_materials_and_strings` 确定性辅助 |
| `kg_calc_unit_weight` | `domain_kg.py:360, 441, 468` (`linear_mass`, `piece_mass`, `quantity_check`) | `{"name": str, "spec": str, "qty"?: float, "unit"?: str}` | 导地线/光缆/角钢理论线密度、单重与 `kg↔t`/`m↔km` 量纲核验 | 赋能 `CHK-06` 电气/光缆行级单重自校与 `unit_wt_anomaly` 解释 |
| `kg_check_identity` | `domain_kg.py:322` (`compare`, `conflicts`) | `{"item_a": dict, "item_b": dict}` | 跨册同名异型物资一致性比对与冲突项 | `N4` 跨表对账诊断 |
| `aux_rules_get` | `tizi/aux_rules.py:111-137` (`load_aux_rules`) | `{"section"?: "strings"\|"survey"\|"foundation"\|"materials"\|"yunnan_2021"}` | 热加载最新 YAML 业务口径、云南 2021 占地指标、10 类土质与税率表 | 对话解释规则口径、`chat_table_edit` 护栏校验 |

#### ② 兼容现网体系的 `agentskills.io` `SKILL.md` 三阶段渐进式披露引擎（`tizi/skills/loader.py`）

- **零破坏兼容策略**：保持现网 `skill_runtime.py`（9 规则技能）、`pipeline_skills.py`（15 流程技能）、`custom_skills.py`（用户自定义技能）与 `skill_templates/` 24 个加密 `.pye` 模板 100% 正常运行；在此之上新增目录 `tizi/defaults/skills/`（纯数据目录，不含裸 `.py`），存放遵循 `agentskills.io` 标准的声明式领域技能包。
- **标准目录与三阶段渐进式披露**：
  ```text
  tizi/defaults/skills/
  ├── tizi-13sheet-backfill/
  │   ├── SKILL.md            # YAML frontmatter + 13-Sheet院标母版防破坏与回填规程
  │   └── references/         # 母版列键映射表、FORBIDDEN_PROTO_DEFAULT_COLS 约束说明（JSON/MD）
  ├── tizi-cross-sheet-audit/
  │   ├── SKILL.md            # CHK-01~17 跨表守恒归因 SOP 与偏差诊断决策树
  │   └── references/         # 典型偏差案例库（防振锤2倍差、护板重复计价、双联耐张组数等）
  ├── yn-2021-land-clearing/
  │   ├── SKILL.md            # 云南2021征地清理费永久/临时占地核算与10类土质转换 SOP
  │   └── references/         # 表1.1/2.1/2.2/7.1 指标摘要与旱地待确认口径说明
  └── power-quota-2018-2025/
      ├── SKILL.md            # 2018/2025电力预算定额套用、损耗剥离与甲乙供区分规程
      └── references/         # 税率表(13%/3%)与三册定额换算要点
  ```
- **核心类接口（`tizi/skills/loader.py`）**：
  - `SkillDiscoveryIndex.scan(roots) -> list[SkillHeader]`：启动阶段仅解析 YAML Frontmatter（校验 `name` 符合 `^[a-z0-9-]{1,64}$`、`description` ≤1024 字符、`compatibility`、`allowed-tools`），每个技能仅注入 **30–100 Tokens** 摘要至系统提示词；
  - `SkillLoader.activate(skill_name) -> str`：仅当 `N4-D` 诊断或对话 `chat_driver` 命中该技能意图时，按需载入 `SKILL.md` 正文；
  - `SkillLoader.read_reference(skill_name, rel_path) -> str`：执行阶段按需分片读取 `references/` 条文（严守路径沙箱防越权），若未来技能含确定性计算脚本，强制加密为 `.pye` 并交由 `skill_runtime.py` 受限 AST 执行，绝不落地裸 `.py`。

---

### 4.4 报表编辑与 Word / Excel 成果增强

#### ① 不可逾越的两道写保护底线

1. **院标 13-Sheet 母版独占**：`tizi/template_writer.py`（2446 行）继续独家负责 `line_tizi_template.xlsx` 原位回填、双轨导出（`tizi_standard.xlsx` / `tizi_audit.xlsx`）与分卷导出；严守 `ALLOWED_PROTO_FORMULA_COLS`（L76-81）、`FORBIDDEN_PROTO_DEFAULT_COLS`（L84-95）、`_sanitize_data_validations`（L176-245+）与 `_sync_material_unit_range`（L139-173），**严禁任何 MCP 或通用 Excel 工具直接写入母版文件**。
2. **底稿唯一写入口独占**：`tizi/tools/store_patch.py:23-78` 的 `workbook_store_patch` 继续作为全系统唯一修改 `ProjectTiziStore` 单元格的入口（线程锁 `_STORE_PATCH_LOCK` + `is_human_protected()` 护栏 + `recalc_foundation_links()` 联动）。

#### ② `excel_skills.py` 与 `tizi/tools/chat_table_edit.py` 安全升级

吸收 `haris-musa/excel-mcp-server`（MIT）的四项成熟工具契约，增量升级 `excel_skills.py`（零新增第三方包，沿用 `openpyxl`）：

- `describe_workbook_safe(path: str, allowed_dirs: list[str]) -> dict`：校验目录沙箱白名单后，返回工作簿各 Sheet 名称、有效数据边界（`max_row`/`max_col`）、全部合并单元格区坐标（`merged_ranges`）及**公式单元格只读掩码（`formula_cells`）**，供 Agent 自省禁写区；
- `validate_formula_safe(formula: str) -> tuple[bool, str]`：公式安全黑名单校验，严格拦截 `WEBSERVICE`、`HYPERLINK`、`INDIRECT`、`CALL`、`REGISTER.ID`、`DDE`、`CMD` 等高危或易触发外部断链的函数；
- `write_analysis_workbook(out_path: str, sheets: dict, *, allowed_dirs: list[str], protect_templates: tuple[str, ...] = ("line_tizi_template.xlsx",)) -> dict`：仅允许在项目导出沙箱目录内**新建非母版临时分析表**（如跨卷主材比价草稿、工程量核对差异表），自动复用 `document_tools.py:78` 公式注入转义（`=,+,-,@` 前置单引号）与 `validate_formula_safe`，拒绝覆盖受保护院标母版；
- **赋能 `tizi/tools/chat_table_edit.py`**：在 `llm_plan_table_edit`（L550-604）上下文中自动注入目标表的只读公式列、虚拟归属列与受人工保护格统计，避免规划出非法写操作计划。

#### ③ Word 提资编制说明与校验审计报告生成器（新增 `tizi/report_docx.py` + 增强 `document_tools.py`）

彻底规避 `docxtpl`（LGPL-2.1）在 Nuitka 静态编译下的法务风险，100% 基于现网已安装的 **`python-docx`（MIT）+ `lxml`（BSD-3）** 构建确定性渲染引擎：

```python
# tizi/report_docx.py 核心契约（纯 python-docx + lxml，零 LGPL 风险）
class TiziAuditReportPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_name: str
    voltage_level: str
    audit_date: str
    signoff_note: str = ""
    sheet_summaries: list[dict]       # 9张表行数、已确认率、待核数、冲突数
    engine_coverage: list[dict]       # 各解析引擎(DXF/矢量PDF/RapidONNX/PP-V3/WinRT/VLM)覆盖统计
    chk_results: list[dict]           # CHK-01~17 逐项编号、名称、状态(PASS/WARN/BLOCK)、偏差值与归因诊断
    human_revisions: list[dict]       # 从 store 各格 revisions[] 聚合的人工修订台账(表/行/列/机提值/人工值/理由)
    unconfirmed_items: list[dict]     # 全部 pending / ai_pending / conflict 未确认项清单(含原件页码出处)

class TiziAuditDocxRenderer:
    """预置院标模板 tizi/defaults/templates/tizi_audit_report_template.docx 确定性渲染器（~250行）：
    1. Run 级合并安全替换：合并拆散的 w:t Run 后替换 {{key}}，100% 保留宋体/仿宋 w:eastAsia 字体与字号；
    2. 表格行 XML 深拷贝：以模板表格第 2 行为样式母行，clone 追加动态行并按 PASS/WARN/BLOCK 自动填充绿/黄/红底纹；
    3. 单次结构化生成：1 秒内离线产出《输变电施工图提资编制说明与校验审计报告.docx》至 workspace/11_exports/。
    """
    def render(self, payload: TiziAuditReportPayload, output_path: str) -> str: ...

def build_audit_report_payload(store: Any, checks: list[dict], *, metrics: Optional[dict] = None) -> TiziAuditReportPayload: ...
```

- **同步注册标准化工具**：在 `tizi/tools/report_export.py` 以 `@register_tool(name="tizi_audit_docx_export", side_effect=SideEffectLevel.EXPORT, artifact_subdir="11_exports")` 注册，复用 `tizi/harness/workspace.py` 沙箱导出规范。
- **借鉴 `GongRzhe/Office-Word-MCP-Server`（MIT）补齐只读 Word 能力**：在 `document_tools.py` 增补只读函数 `docx_inspect_structure(path)`（提取标题大纲、段落与表格索引）与 `docx_extract_comments(path)`（解析 `word/comments.xml` 提取审稿人批注与定位段落），辅助读取设计院历史提资编制说明与审稿意见回流。

---

### 4.5 平台设置与前端最小增量交互

#### ① 最小侵扰 `server.py` 的扩展 HTTP API 契约（分发全落 `tizi/api/routes.py` + `ADMIN_ROUTES` 1 行守卫）

复用 `server.py:2571-3061` 对扩展 `/api/tizi/*` 路由的兜底分发机制（`server.py:3028` 转发至 `dispatch_harness_get` / `dispatch_harness_post`），**免改 `handle_tizi_get/post` 主干路由逻辑**；同时为彻底杜绝普通登录用户越权启停 MCP 服务或批准变更 Manifest，**须在 `server.py:293` 的 `ADMIN_ROUTES` 增量追加 `'/api/tizi/mcp/toggle'`（仅 1 行配置）实现管理员 403 硬守卫**。基础鉴权沿用 `server.py:4076-4106` 本地 `Origin` + `X-Agent-Demo: 1` + 登录态校验，POST 写操作会话一致性参数严格对齐 `server.py:2744-2758` 的 **`sid`**（query/body 均支持，并可向下兼容 `session_id` 别名）：

| 路由 | 方法 | 请求体 / 查询参数 | 核心响应字段 | 职责与安全守卫 |
| :--- | :---: | :--- | :--- | :--- |
| `/api/tizi/engines/status` | `GET` | 无 | `ok, engines: [{id, tier, available, version, mode, latency_ms, fallback}]` | 实时回报 PyMuPDF、pdfplumber、RapidONNX Sidecar、PP-StructureV3 Sidecar、WinRT、ezdxf、ODA、VLM 就绪态 |
| `/api/tizi/mcp/servers` | `GET` | 无 | `ok, offline_only, servers: [{id, enabled, transport, circuit_state, tool_count, manifest_status, last_error}]` | 列出 `runtime/mcp_servers.json` 全部服务、三态熔断器状态与 SHA-256 指纹校验结果 |
| `/api/tizi/mcp/health` | `POST` | `{"sid"?: "...", "server_id"?: "..."}` | `ok, results: [{server_id, healthy, elapsed_ms, tools_discovered, error}]` | 按需探活单个或全部已启用 MCP Server 并刷新健康快照 |
| `/api/tizi/mcp/toggle` | `POST` | `{"sid"?: "...", "server_id": "...", "enabled": bool, "approve_manifest"?: bool}` | `ok, server, mounted_tools, message` | **仅管理员可调用（纳入 `server.py:293` `ADMIN_ROUTES` 强制 403 守卫）**：启停指定 MCP Server 或审查差异后重新固定 `manifest_sha256`，热刷新双注册表 |
| `/api/tizi/report/docx` | `POST` | `{"sid": "...", "signoff_note"?: "...", "include_revisions"?: true}` | `ok, file_name, download_url, summary: {chk_pass, chk_warn, chk_block, unconfirmed_count}` | 基于当前 `ProjectTiziStore` 与最新 `CHK-01~17` 一键生成《提资编制说明与校验审计报告.docx》至 `11_exports/`（`sid` 对齐 `server.py:2744-2758`，兼容 `session_id` 别名） |
| `/api/tizi/cad/detect-oda` | `POST` | `{"sid"?: "...", "custom_path"?: "..."}` | `ok, available, exe_path, version, guide_url` | 自动探测或校验用户自装 `ODAFileConverter.exe` 路径并持久化用户偏好 |

#### ② 前端最小增量改动点（`static/tizi/`）

1. **顶部状态栏引擎健康徽标**：紧凑展示当前生效解析引擎（如 `ONNX离线就绪` / `PP-V3高精` / `降级WinRT`），点击展开轻量设置抽屉。
2. **设置抽屉“解析引擎与扩展服务”卡片**：
   - 引擎路由偏好切换（`自动分级推荐` / `轻量 ONNX 离线` / `高精度 PP-StructureV3 Sidecar`）；
   - MCP 服务列表开关、健康探活按钮、熔断状态标签及 Manifest 指纹变更安全确认弹窗；
   - CAD 设置项：自动探测本地 ODA 路径、手工选择 `ODAFileConverter.exe` 路径及 ODA 官方免费下载指引链接（明确告知不随软件捆绑）。
3. **导出操作区增量按钮**：在现有「导出标准版/复核版 Excel」旁新增 **「导出提资审计报告 (.docx)」** 一键下载入口。
4. **面向第六/八项的数据透传**：`/api/tizi/table` 与 `/api/tizi/cell` 响应每格透传 `prov.engine`、`prov.confidence_tier`、`prov.evidences[]`（含 `cell_ref`/`relation_tag`/`logic_bubble`），前端第六项单源框选+多图气泡与第八项表头筛选排序可直接消费。

---

## 五、打包分发、离线部署与性能/合规保障方案

### 5.1 正面破解 `build_secure.py` 两大工程红线

#### ① 红线一：`EXCLUDES = ['pandas', 'numpy', 'matplotlib', 'scipy']`（`build_secure.py:32`）的架构抉择

所有现代纯 CPU ONNX 引擎（`onnxruntime`、`rapidocr`、`rapid-table`、`rapid-layout`）与 `ezdxf` 均强依赖 `numpy`，但**均不依赖 `pandas`/`matplotlib`/`scipy`/`torch`/`paddlepaddle`**。现就两种工程路线做正面对比决策：

| 对比维度 | 方案 A：主包纯净 venv 仅放行轻量 `numpy` + ONNX + `ezdxf` | **方案 B（推荐首选）：主包 0 `numpy` + 独立预编译 Sidecar 插件包** |
| :--- | :--- | :--- |
| **`build_secure.py:32` 改动** | 将 `numpy` 移出 `EXCLUDES`（继续严守排除 `pandas`/`matplotlib`/`scipy`）；构建机**必须使用纯净 `venv` + PyPI 官方 `numpy` wheel（~25 MB，严禁 Conda MKL 版防 150 MB 膨胀）** | **`EXCLUDES` 保持原样 100% 不动**；核心主包零 `numpy`、零 `onnxruntime`、零打包风险回归 |
| **安装包形态与体积** | 单安装器开箱即用，但主安装器体积直接增加 **+180 ~ 260 MB** | 主安装器 `PowerCostAgent-Setup.exe` **+0 MB**（极速构建与增量升级）；另独立构建 `PowerCostOcrCadWorker.exe` 离线引擎扩展包（~180–260 MB），随完整离线介质合并下发或按需导入 |
| **进程与内存稳定性** | OCR/ONNX C++ 推理与主 WebView2 HTTP 服务共享进程空间，超大 A1 图纸内存峰值或原生异常可能波及主进程 | **天然内存与崩溃隔离**：ONNX 推理运行在独立受 Job Object 托管的子进程中，闲置 10 分钟可优雅退出彻底归还 0.8–1.0 GB 内存给操作系统 |
| **与现网先例一致性** | 需额外维护主包内 `onnxruntime` / `cv2` DLL 收集钩子 | **100% 复用现网 `local_llm_runtime.py`（`llama-server.exe`）与 `PowerCostSkillWorker.exe`（`build_secure.py:184-190`）已验证的成熟侧车模式** |

- **最终工程决策**：
  - **默认采用方案 B（双包解耦 + 独立预编译 Sidecar）**：核心主包维持 `EXCLUDES` 原红线；单独提供 `build_sidecar_ocr_cad.py` 在纯净 venv 中用 PyInstaller 构建独立侧车包 `PowerCostOcrCadWorker`（内置 `numpy` + `onnxruntime` + `rapidocr` + `rapid-layout` + `wired_table_rec` + `rapid-table` + `ezdxf`），解压置于 `%LOCALAPPDATA%\PowerCostAgent\plugins\ocr_cad_sidecar\`（开发态位于 `runtime/mcp_plugins/ocr_cad_sidecar/`），由 `McpBridgeManager` 通过 `stdio` + `WinJobObjectGuard` 托管；
  - **预留单包构建开关**：若特定客户要求单 `.exe` 离线全量交付，支持通过 `python build_secure.py --bundle-ocr-sidecar` 仿照 `local_llm/`（L172-174）将预编译的 `ocr_cad_sidecar/`（已确保无 `.py` 文件）随 `datas` 一并打入发布介质。
- **`build_secure.py` 同步必改项（消除现网隐患）**：
  1. 扩展 `own_modules()`（L48-63）：当前仅扫描根目录 `*.py`，须扩展递归扫描 `tizi/**/*.py` 纳入 Nuitka 编译（确保提资新增的 `tizi/mcp/`、`tizi/report_docx.py`、`tizi/skills/` 等模块全部编译为 `.pyd`，零源码泄露）；
  2. 扩展 `build_app()` `datas`（L169-174）：将 `tizi/defaults/templates/`（含 `line_tizi_template.xlsx` 与新增 `tizi_audit_report_template.docx`）、`tizi/defaults/config/`（YAML 规则）、`tizi/defaults/prompts/`（`.md`）与 `tizi/defaults/skills/`（`SKILL.md` 与 `references/` 纯文本）正式纳入发布数据目录；
  3. 新增 `pdfplumber`（MIT 纯 Python <10 MB）至 `requirements.txt` 与 `APP_IMPORTS`（L33-34）。

#### ② 红线二：`dist/PowerCostAgent` 零 `.py` 硬断言（`build_secure.py:133, 204-206`）的 100% 合规解法

`build_secure.py` L133 过滤第三方 `datas` 中全部 `.py/.pyi`，且 `finish_app()` L204-206 对 `dist/PowerCostAgent` 执行递归零 `.py` 硬断言（`if other_py: raise SystemExit(...)`）。为 100% 满足该红线：

1. **内部领域 MCP（`tizi/mcp/domain_server.py`）与宿主 Bridge（`tizi/mcp/bridge.py`）**：随主程序经 Nuitka 编译为 `.pyd` 字节码，**零裸 `.py` 落盘**；
2. **自研 OCR/CAD 侧车（`PowerCostOcrCadWorker.exe`）**：参照 `build_secure.py:184-190` `PowerCostSkillWorker.exe` 打包规范，独立编译为单文件或无 `.py` 的冻结目录（应用同样的 `a.datas` `.py/.pyi` 过滤与 `finish_app` 零 `.py` 校验），并纳入 `protected.write_manifest()` 完整性清单；
3. **声明式领域技能（`tizi/defaults/skills/`）**：仅含 `SKILL.md`（Markdown/YAML）与 `references/*.md|*.json` 纯文本数据，**严禁放入任何裸 `.py` 脚本**；若未来技能需携带确定性计算脚本，统一经 `seal_sources()` 加密为 `.pye`（`protected.SEALED_SUFFIX`）并由 `skill_runtime.py` 受限引擎加载；
4. **可选第三方重型 Sidecar（如 `PP-StructureV3` / `paddleocr-mcp`、`PaddleOCR-VL` GGUF）**：安装并运行于用户数据目录 **`%LOCALAPPDATA%\PowerCostAgent\plugins\`**（与 `dist/PowerCostAgent` 程序安装目录物理隔离），确保主程序安装目录与完整性校验清单永远 100% 洁净且卸载软件时保留用户已下载的模型资产。

---

### 5.2 安装包与扩展包体积增量预算表

| 发布包形态 | 包含内容 | 体积预算（增量） | 分发策略 |
| :--- | :--- | :---: | :--- |
| **核心主安装包**<br>(`PowerCostAgent-Setup.exe`) | `tizi/mcp/` Bridge（<50 KB）、`powercosting-domain-mcp`（进程内）、`tizi/report_docx.py` + Word 院标模板（<200 KB）、`pdfplumber`（~3 MB）、`tizi/defaults/skills/`（<500 KB） | **+4 ~ 8 MB**（零 `numpy`/ONNX 膨胀） | 全部客户标配默认升级 |
| **标准离线增强包（推荐标配）**<br>(`PowerCost-OcrCad-Pack.zip`) | 独立预编译 `PowerCostOcrCadWorker.exe`：`numpy`（pip wheel ~25 MB）+ `onnxruntime` CPU（~65 MB）+ `opencv-python-headless`/`shapely`/`pyclipper`（~45 MB）+ `ezdxf`（~10 MB）+ `PP-OCRv5 Mobile`（21 MB）+ `PP-DocLayout` + `wired_table_rec` + `SLANet_plus` 模型（~55–80 MB） | **180 ~ 260 MB** | 随完整离线安装盘默认附带，或设置页一键导入离线包 |
| **高难有线表模型补丁**<br>(`SLANeXt-Wired-Patch.zip`) | `SLANeXt_wired` ONNX 权重（较 `SLANet_plus` 高难中文表精度 +6%） | **+351 MB** | 针对复杂老旧扫描清册按需导入 |
| **可选重型高精 Sidecar**<br>(`PP-StructureV3-Sidecar.zip`) | 精简裁剪版 PaddlePaddle 3.x CPU + `paddleocr-mcp` + Mobile/Server 裁剪权重 | **1.2 ~ 1.8 GB** | **严禁打入主包**；仅高配置机器（≥16 GB RAM）按需独立安装至 `%LOCALAPPDATA%\PowerCostAgent\plugins\` |
| **可选单页难例 VLM 插件**<br>(`PaddleOCR-VL-GGUF`) | 复用 `llama-server.exe` + `PaddleOCR-VL-0.9B` Q4_K_M/Q8_0 GGUF + `mmproj.gguf` | **0.6 ~ 1.2 GB** | 仅极难单页精修可选（明确提示纯 CPU 15–30 s/页） |

---

### 5.3 纯 CPU 性能预算、并发治理与离线模型缓存安全

1. **纯 CPU 分级延迟与内存预算红线**（基准环境：Windows 10/11，4核8线程~8核16线程商用办公 CPU，8–16 GB 内存，无独立 GPU）：

| 解析层级与引擎 | 单页 / 单表目标延迟 | 内存峰值上限 | 并发与生命周期治理策略 |
| :--- | :---: | :---: | :--- |
| **Tier 0**：`ezdxf` DXF 直读 + 网格重建 | **< 0.2 s / 图**（ODA 转 DWG 约 1–3 s/图） | ≤ 250 MB | 复用 `PowerCostOcrCadWorker.exe` 进程，单图处理完毕即时释放临时对象 |
| **Tier 1**：`PyMuPDF` + `pdfplumber` | **< 0.1 s / 页** | ≤ 150 MB | 主进程内同步/线程池执行，沿用现有 `PageFeatureCache` |
| **Tier 2**：RapidONNX 离线主力栈 | 局部裁切 **0.05–0.15 s**；完整扫描页 **0.5–1.5 s / 页** | 稳态 **0.4–1.0 GB**（硬上限 1.2 GB） | 常驻 1 个 Sidecar Worker；显式注入 `OMP_NUM_THREADS=4`、`MKL_NUM_THREADS=4`、`ORT_INTRA_OP_NUM_THREADS=4`、`ORT_INTER_OP_NUM_THREADS=1`；闲置 **10 分钟**自动回收释放内存 |
| **Tier 3**：`SLANeXt_wired` / `PP-StructureV3` Sidecar | 单表 ~0.5 s；全管线 **1.0–3.7 s / 页** | 峰值 **2.0–3.5 GB** | 全局并发锁 **最多 1 个并发页**（防 OOM 与 WebView2 UI 卡顿），任务结束后闲置 **5 分钟**自动退出回收内存 |
| **Tier 3 兜底**：`PaddleOCR-VL` GGUF | **15–30 s+ / 页** | 1.5–2.5 GB | 仅限单页手动/冲突精修触发，强制 UI 进度条与可取消按钮 |

2. **线程与 CPU 抢占治理**：主程序进程池并发上限严格设为 `max(1, min(2, (os.cpu_count() or 4) // 4))`，确保全册批处理时至少预留 50% CPU 算力给 WebView2 渲染线程与本地 `server.py` SSE 心跳，杜绝界面假死。
3. **离线模型缓存目录与零静默联网守卫**：
   - 模型统一落盘于 `%LOCALAPPDATA%\PowerCostAgent\models\{rapid_onnx, pp_structure_v3, gguf}\`（开发态允许 `POWERCOST_MODELS_DIR` 覆盖）；
   - 启动加载模型前强制校验 `models_manifest.json` 中每个 `.onnx`/`.gguf` 文件的 **SHA-256** 完整性；
   - 运行时强制设置环境变量 `HF_HUB_OFFLINE=1`、`PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK=True`、`RAPIDOCR_OFFLINE=1`（离线模式严禁第三方库在客户内网环境中静默发起 HuggingFace / ModelScope / GitHub 连接导致长时间卡死或触发政企安全审计告警）。

---

### 5.4 开源许可证商用合规审计总表

| 组件 / 依赖 | 核验协议 | 合规状态 | 商用闭源软件必须履行的法务义务与处理方式 |
| :--- | :--- | :---: | :--- |
| `RapidOCR` / `RapidLayout` / `RapidTable` / `TableStructureRec` | **Apache-2.0** | 允许（绿灯） | 随安装包附带 `THIRD_PARTY_LICENSES.txt` 完整保留版权声明、`LICENSE` 与 `NOTICE` 文件，如有改动须声明变更 |
| `PP-StructureV3` / `paddleocr-mcp` / `PaddleOCR-VL` | **Apache-2.0** | 允许（绿灯） | 同上；仅以独立可选扩展包形态提供 |
| `onnxruntime` / `ezdxf` / `pdfplumber` / `python-docx` / `openpyxl` / `mcp` SDK | **MIT** | 允许（绿灯） | 随安装包保留各组件 MIT 版权声明与许可文本 |
| `numpy` / `lxml` / `Jinja2` / `pandapower`（远期） | **BSD-3-Clause** | 允许（绿灯） | 保留 BSD-3 版权声明及免责声明，不得以原作者名义背书 |
| `ODA File Converter` | **专有 Freeware** | 严格隔离（黄灯） | **严禁捆绑/随安装包再分发**；仅由用户从官网自行下载安装，程序只做路径探测与 CLI 调用 |
| `anthropics/skills`（历史参考） | Apache-2.0（2026-11 PR #2146 后） | 警示（黄灯） | 严禁复制 2026-11 前旧 Fork（含专有条款）；本软件 100% 自主编写电力造价 `SKILL.md` |
| `elapouya/python-docx-template` (`docxtpl`) | **LGPL-2.1** | 排除出主包（红灯） | Nuitka 静态编译会违反 LGPL 动态替换/重链接条款；已用纯 `python-docx`(MIT) 彻底替代 |
| `LibreDWG` / `Marker` | **GPLv3** / **GPL-3.0** | **严禁（红灯）** | 强传染许可，绝对禁止引入、链接或随包分发 |
| `YOLOplan` / Ultralytics YOLO11 / `Ghostscript`(`camelot`) | **AGPL-3.0** | **严禁（红灯）** | 强传染许可，绝对禁止商用集成或随包分发 |
| `MonkeyOCR` / `MinerU 2.5` | 非商用权重 / 商业触发定制协议 | **不采纳（红灯）** | `MonkeyOCR` 权重禁商用；`MinerU` 含 MAU/营收商授触发与署名条款且依赖过重 |
| `handaas/bidding-mcp-server` / `BidRadar` / `cost-data` / `eDOCr2` | **无标准 LICENSE** | **严禁复用代码（红灯）** | 法律默认保留所有权利，严禁搬运代码或内置打包 |

---

## 六、开发改造文件地图与分期实施路线（Phase 0 ~ Phase 3）

### 6.1 完整新增与修改文件地图

| 文件路径 | 改动类型 | 核心职责 | 所属分期 | 影响 `build_secure.py` |
| :--- | :---: | :--- | :---: | :---: |
| `tizi/mcp/__init__.py` | 新增 | MCP 子包导出与单例获取 | Phase 1 | 是（随 `tizi/` 编译 `.pyd`） |
| `tizi/mcp/bridge.py` | 新增 | 零重依赖 JSON-RPC 2.0 `StdioMcpTransport`、`StreamableHttpMcpTransport`、`WinJobObjectGuard`、三态熔断器、Manifest SHA-256 Pinning、双注册表挂载器 `McpBridgeManager` | Phase 1 | 是（随 `tizi/` 编译 `.pyd`） |
| `tizi/mcp/security.py` | 新增 | `ToolAnnotations → SideEffectLevel` 映射、命名空间正则/防 Shadowing、路径沙箱、`DesensitizeGateway` 包装器 | Phase 1 | 是 |
| `tizi/schemas/base.py` | 修改 | 在 `ErrorCode`（L13-25）新增 `PERMISSION_DENIED = "PERMISSION_DENIED"`，供离线模式硬拒绝外网/越权 MCP 工具 | Phase 1 | 否 |
| `tizi/schemas/structured_doc.py` | 新增 | `StructuredPageResult` / `StructuredTableBlock` / `StructuredTableCell` / `EngineId` / `ConfidenceTier`（`extra="forbid"`） | Phase 1 | 是 |
| `tizi/ocr_preprocess.py` | 新增 | 复用 `local_ocr.py:92-236` RGB 红通道差分与连通域红章去章（可按需叠加 HSV 增强）+ 300–400 DPI SHX 细笔画增强与 1500px 分片裁剪 | Phase 1 | 是 |
| `tizi/ocr_structured.py` | 新增 | `StructuredOcrRouter` 四层解析路由器（RapidONNX / PP-StructureV3 / WinRT 降级）与坐标反算 | Phase 1 | 是 |
| `sidecar/ocr_cad_worker.py` + `build_sidecar_ocr_cad.py` | 新增 | 独立离线侧车 `PowerCostOcrCadWorker.exe`（封装 RapidOCR/RapidLayout/wired_table_rec/RapidTable + Phase 3 `ezdxf`）与独立打包脚本 | Phase 1 / Phase 3 | 独立打包脚本（不影响主包 `EXCLUDES`） |
| `tizi/ocr_local.py` | 修改 | 激活 L148-171 RapidOCR 通道（接侧车/ONNX），增强 `clean_ocr_engineering_text()` 钢筋符号纠偏，保留 WinRT 兜底 | Phase 1 | 否 |
| `tizi/ocr_layout.py` | 修改 | 按引擎隔离 `runtime/ocr_cache` 版本键，接入 `StructuredOcrRouter` | Phase 1 | 否 |
| `tizi/grid_parser.py` | 修改 | 新增 `StructuredGridAdapter.to_grid_payload()` 输出同构网格，衔接 `pdfplumber` Tier 1 通道 | Phase 1 | 否 |
| `tizi/tools/cv_layout.py` | 修改 | `segment_page_regions()` 融合 `RapidLayout` 表格/图签检测框 | Phase 1 | 否 |
| `tizi/tools/vlm_reader.py` | 修改 | 升级 `reconcile_vlm_and_ocr()` 实现 `<18px` 小字号高 DPI OCR Token 与 VLM 强制交叉印证 | Phase 1 | 否 |
| `tizi/extractors/foundation_detail.py` & `electrical_tower.py` | 修改 | 扫描/转曲页优先消费 `StructuredTableBlock` 与精确 `cell_bboxes` | Phase 1 | 否 |
| `tizi/provenance.py` & `tizi/job.py` | 修改 | `evidences[]` 扩展 `cell_ref`/`relation_tag`/`logic_bubble`，`prov` 增补 `engine`/`confidence_tier`，`job.py` 突破首条 `.pdf` 证据限制（赋能第六/八项） | Phase 1 | 否 |
| `tizi/harness/registry.py` & `agent.py` | 修改 | 支持 `McpBridgeManager` 挂载只读/受控 MCP 工具，补齐 22 工具 Schema 元数据，严守 `workbook_store_patch` 独占写权 | Phase 1 | 否 |
| `tizi/mcp/domain_server.py` | 新增 | 内部标准只读 MCP Server `powercosting-domain-mcp`（初版设计 11 工具，落地审计后精简去重保留 **5 个高频提资只读工具**：`aux_rules_get`、`kg_calc_unit_weight`、`price_calc_comparable`、`quota_lookup_base_price`、`quota_lookup_loss_rate`，剔除 6 个与平台已有功能重复或零调用的冗余工具） | Phase 2 | 是 |
| `tizi/report_docx.py` + `tizi/tools/report_export.py` | 新增 | 基于 `python-docx`(MIT) 的确定性院标 Word 渲染器 `TiziAuditDocxRenderer` + `tizi_audit_docx_export` 工具 | Phase 2 | 是（模板纳入 `datas`） |
| `tizi/defaults/templates/tizi_audit_report_template.docx` | 新增 | 院标《提资编制说明与校验审计报告》Word 母版 | Phase 2 | 是（纳入 `datas`） |
| `excel_skills.py` & `tizi/tools/chat_table_edit.py` & `document_tools.py` | 修改 | `excel_skills.py` 增补公式只读掩码/安全黑名单/沙箱；`chat_table_edit.py` 注入公式禁区；`document_tools.py` 增补 Word 结构/批注只读提取 | Phase 2 | 否 |
| `tizi/api/routes.py` & `static/tizi/*` | 修改 | 新增 6 个 `/api/tizi/*` 扩展路由分发（免改 `server.py` 主干路由逻辑）；前端新增引擎徽标、MCP 设置抽屉与 Word 审计报告导出按钮 | Phase 2 | 否 |
| `server.py` | 修改（1 行） | 仅在 `ADMIN_ROUTES`（L293）增量追加 `'/api/tizi/mcp/toggle'` 实现管理员 403 硬守卫，免改 `handle_tizi_get/post` 主干分发逻辑 | Phase 2 | 否 |
| `tizi/carrier.py` & `tizi/discover.py` | 修改 | 新增 `N1_CAD_DXF` / `N1_CAD_DWG` 载体与受控 `.dxf/.dwg` 发现支持 | Phase 3 | 否 |
| `tizi/extractors/cad_dxf.py` & `tizi/extractors/cad_oda.py` | 新增 | 基于 `ezdxf` 的 DXF 图签/`ACAD_TABLE`/散碎线段网格重建/尺寸提取器与本地 ODA File Converter 无头转码适配器 | Phase 3 | 侧车扩展包 |
| `tizi/skills/loader.py` + `tizi/defaults/skills/*` | 新增 | `agentskills.io` `SKILL.md` 三阶段渐进式披露加载器与首批 4 套 100% 自研电力造价技能包 | Phase 3 | 是（纯文本纳入 `datas`） |
| `build_secure.py` & `requirements.txt` & `tizi/defaults/config/rules.aux_20261208.yaml` | 修改 | `requirements.txt` 新增 `pdfplumber`；`build_secure.py` 扩展 `tizi/` 编译与 `tizi/defaults/` 数据收集；YAML 新增 `integrations:` 特性开关段 | Phase 1 / Phase 2 | 是 |

### 6.2 分期实施路线与 KPI 验收挂钩（Phase 0 ~ Phase 3）

为杜绝“定性验收”与“新能力无样本可测”，在正式编码实施前增设前置 **Phase 0（基线标定与脱敏评测样本集冻结）**，并将第七章 `KPI-01 ~ KPI-18` 精确挂载至各期里程碑门禁：

- **Phase 0：基线标定、开发分支切换与专项样本集冻结（预估 2 ~ 3 人日，强制前置）**
  - **前置依赖**：按仓库 `AGENTS.md` 约定核对并切换开发分支（严禁直接修改或推送 `main`）。
  - **核心任务**：
    1. 完成脱敏基准集 B（`≥ 30` 页合并表/红章/SHX）、基准集 C（`≥ 15` 组 `<18px` 三档缩放裁片）、基准集 D（`≥ 15` 份 DXF/DWG）与基准集 E（50 题电力造价问答 + `≥ 2` 家异院工程）的建库与真值标注（全量经 `DesensitizeGateway` / `local_redact.py` 脱敏）；
    2. 使用**未改造的现网代码**在基准集 A/B/C 上跑出全部 `[Phase 0 待标定]` 指标的客观快照（WinRT 合并表 `TEDS-Struct`、扫描件离线 `R_act`/`HVER`、红章恢复率、人工复核 + 写报告双盲基准工时），并归档为基线 JSON；
    3. 锁定纯净 Python 3.13 venv 与离线 RapidONNX 模型 `models_manifest.json` SHA-256 清单。
  - **挂载 KPI 验收编号**：冻结 **`KPI-02`、`KPI-04`、`KPI-05`、`KPI-06`、`KPI-07`** 的现网 Phase 0 基线快照（无基线快照不得启动 Phase 1 验收评比）。

- **Phase 1：MCP 统一桥接 + 离线 ONNX 主力升级 + 单元格级 `bbox` 与交叉印证（预估 2.5 ~ 3 周，优先级 P0）**
  - **前置依赖**：Phase 0 基线快照冻结完毕；离线 RapidONNX 模型 SHA-256 清单就绪。
  - **核心任务**：
    1. 落地 `tizi/mcp/bridge.py` + `security.py` + `tizi/schemas/base.py`（`ErrorCode.PERMISSION_DENIED`），实现 stdio/Streamable HTTP、Job Object、三态熔断、SHA-256 Pinning、双注册表挂载与脱敏/外置守卫；
    2. 落地 `StructuredPageResult` / `StructuredTableBlock` / `StructuredTableCell` 契约、`tizi/ocr_preprocess.py`（复用 RGB 红通道差分去章 + 可选 HSV 增强 + SHX 增强）与 `PowerCostOcrCadWorker.exe`（RapidOCR PP-OCRv5 + RapidLayout + `wired_table_rec` + `SLANet_plus`）；
    3. 接入 `pdfplumber`（Tier 1）、`ocr_local.py`、`ocr_layout.py`、`grid_parser.py`、`cv_layout.py`、`foundation_detail.py`、`electrical_tower.py` 及 `vlm_reader.py`（`<18px` OCR+VLM 交叉印证）；
    4. 扩展 `provenance.py` `evidences[]` 与 `job.py` 多源证据透传，支撑第六项与第八项并行联调。
  - **里程碑交付物**：全离线无 GPU 状态下扫描件与基础详图表格自动还原合并单元格并精准产出单元格 `bbox_pdf`；无侧车时无缝降级 WinRT；现有 635+ 项单测与黄金集 0 回归。
  - **挂载 KPI 验收编号**：**`KPI-01`、`KPI-02`、`KPI-03`、`KPI-04`（扫描/详图核抄工时降 `≥ 30%`）、`KPI-05`（Tier 2）、`KPI-06`、`KPI-07`、`KPI-08`、`KPI-10`（8 格式 & Tier 1/2 路由）、`KPI-11`（双注册表 + 22 工具 Schema）、`KPI-13`（写保护 Layer A 12/12）、`KPI-14`（Tier 1/2 耗时与内存）、`KPI-15`、`KPI-16`、`KPI-17`（①~④ 及离线 `PERMISSION_DENIED`）、`KPI-18`**（红线否决项 100% 通过方可进入 Phase 2）。

- **Phase 2：`PP-StructureV3` 可选 Sidecar + 内部电力造价 MCP + Word 审计报告与 Excel 增强（预估 2 ~ 2.5 周，优先级 P1）**
  - **前置依赖**：Phase 1 的 `McpBridgeManager`、`StructuredPageResult` 与 `tizi/api/routes.py` 就绪且全部 Phase 1 挂载 KPI 过关。
  - **核心任务**：
    1. 对接可选高精 Sidecar **`PP-StructureV3`（`paddleocr-mcp` local `stdio` + 轻量化 CPU YAML）** 与按需 `SLANeXt_wired` 权重切换；
    2. 上线内部只读 **`powercosting-domain-mcp`**（11 个只读工具封装五大库）并接入 `N4-D` 偏差诊断、`CHK-06` 单重解释与平台对话 Agent；
    3. 上线基于 `python-docx`（MIT）的 **`tizi/report_docx.py`** 生成《输变电施工图提资编制说明与校验审计报告.docx》，补齐 `excel_skills.py` 公式安全护栏与 `document_tools.py` Word 批注提取；
    4. 落地 `tizi/api/routes.py` 6 个扩展端点、`server.py:293` `ADMIN_ROUTES` 1 行守卫、前端最小设置抽屉与 `build_secure.py` 零 `.py` 打包闭环验证。
  - **里程碑交付物**：支持 `≤ 1.0 s` 一键输出院标 Word 审计报告；电力造价知识库贯穿提资对账与问答；高难度复杂扫描表可按需切换 `PP-StructureV3` Sidecar；`build_secure.py` 通过 `--smoke-test` 与零 `.py` 硬断言。
  - **挂载 KPI 验收编号**：**`KPI-01`、`KPI-02`、`KPI-03`、`KPI-04`（Word `≤ 1.0 s` & 综合工时降 `≥ 45%`）、`KPI-05`（Tier 3）、`KPI-06`（Tier 3）、`KPI-07`（Server 侧车）、`KPI-08`、`KPI-10`（Tier 3 路由）、`KPI-11`（11 工具 & 50 题 `≥ 95%`）、`KPI-13`（Excel 护栏 + Word 完整率 100%）、`KPI-14`（Tier 3 并发与内存）、`KPI-15`（含 `--smoke-test`）、`KPI-16`（含 PP-V3 侧车）、`KPI-17`（全 5 维含 403 守卫）、`KPI-18`**。

- **Phase 3：`ezdxf` + ODA CAD 接入 + `SKILL.md` 领域技能包生态 + 跨院泛化验收（预估 2 ~ 3 周，优先级 P1/P2）**
  - **前置依赖**：Phase 1 侧车打包链、Phase 2 路由设置页与基准集 D/E 就绪。
  - **核心任务**：
    1. 落地 `tizi/carrier.py`（`N1_CAD_DXF` / `N1_CAD_DWG`）、`tizi/extractors/cad_dxf.py`（`ezdxf` 图签/`ACAD_TABLE`/散碎线段网格重建/`DIMENSION`）与 `cad_oda.py`（用户本地 ODA 探测与无头转码）；
    2. 落地 `tizi/skills/loader.py`（`agentskills.io` `SKILL.md` 三阶段渐进式披露）与 4 套 100% 自研版本化电力造价技能包；
    3. 完成跨省/异院 `≥ 3` 工程泛化回归验收，并预留 `PaddleOCR-VL` GGUF（复用 `llama-server.exe`）单页难例精修口与远期 P3 `PowerMCP`（`pandapower`）外部可选 Sidecar 接入位。
  - **里程碑交付物**：原生 DXF 与本地装有 ODA 的 DWG 施工图直入提资管线，材料表与基础详图矢量直提零 OCR 误差；领域规则实现基于 `SKILL.md` 的版本化热插拔。
  - **挂载 KPI 验收编号**：**全量 `KPI-01 ~ KPI-18`**（重点验收 **`KPI-09`** CAD 直提、**`KPI-10`** 10 格式全覆盖、**`KPI-12`** `SKILL.md` 披露压缩与 0 代码热扩、**`KPI-14`** Tier 0 及跨院 `≥ 3` 工程 **`KPI-01/02/05/07`**）。

#### 分期里程碑与 `KPI-01 ~ KPI-18` 验收挂钩总览表

| 实施阶段 | 核心定位与关键交付范围 | 必须通过的挂载 KPI 验收编号 | 放行决策门禁 |
| :--- | :--- | :--- | :--- |
| **Phase 0**（前置，2~3 人日） | 切换合规开发分支；建脱敏基准集 B/C/D/E；现网代码跑出 `[Phase 0 待标定]` 基线并锁定模型 SHA-256 | 冻结 `KPI-02`、`KPI-04`、`KPI-05`、`KPI-06`、`KPI-07` 现网基线快照 | 无基线快照不得启动 Phase 1 验收评比 |
| **Phase 1**（P0，2.5~3 周） | MCP Bridge + 侧车打包链 + Tier 1 `pdfplumber` + Tier 2 RapidONNX + RGB/HSV 去章 + 单元格 `bbox_pdf` & 多源透传 + `<18px` 交叉印证 | `KPI-01~03`、`KPI-04`(阶段)、`KPI-05~08`、`KPI-10`(8 格式)、`KPI-11`(Schema)、`KPI-13`(写保护)、`KPI-14`(Tier 1/2)、`KPI-15~16`、`KPI-17`(①~④)、`KPI-18` | 红线否决项 100% 通过，否则阻断进入 Phase 2 |
| **Phase 2**（P1，2~2.5 周） | 可选 `PP-StructureV3`/`SLANeXt_wired` + 11 工具 `powercosting-domain-mcp` + `python-docx`(MIT) Word 审计报告 + `excel_skills.py` 护栏 + 6 路由与 `ADMIN_ROUTES` 403 + `build_secure.py` 闭环 | `KPI-01~08`、`KPI-10`(Tier 3)、`KPI-11`(11 工具)、`KPI-13`(全项)、`KPI-14`(Tier 3)、`KPI-15~16`、`KPI-17`(全 5 维含 403)、`KPI-18` | 红线否决项 100% 通过且打包 `--smoke-test` 全绿 |
| **Phase 3**（P1/P2，2~3 周） | `ezdxf` 原生 DXF 直提（含散碎线段网格重建）+ 本地 ODA DWG 探测转码 + `SKILL.md` 三阶段披露（4 套自研技能）+ 跨院 `≥ 3` 工程泛化验收 | **全量 `KPI-01 ~ KPI-18`**（重点新增 `KPI-09`、`KPI-10` 10 格式、`KPI-12`、`KPI-14` Tier 0 与跨院泛化） | 全量 18 项指标达标，签发正式发布验收报告 |

---

## 七、最终效果量化评价指标体系、回归门禁与风险降级预案

### 7.1 北极星与分级量化评价指标总表（`KPI-01 ~ KPI-18`）

本方案建立四层 **18 项量化评价指标体系（`KPI-01 ~ KPI-18`）**，覆盖**业务效能与体验（`KPI-01 ~ 04`）**、**识别精度与结构还原（`KPI-05 ~ 09`）**、**载体覆盖与领域闭环（`KPI-10 ~ 13`）**以及**纯 CPU 性能、安全与合规底线（`KPI-14 ~ 18`）**。全部基线严格区分 `[实测/代码已核实]` 与 `[Phase 0 待标定]`，任何触及“红线否决阈值”的提交均由 CI/评测门禁一票否决。

#### ① 类别一：北极星业务效能与体验指标（`KPI-01 ~ KPI-04`）

| 指标编号 | 指标名称 | 精确计算公式 / 口径 | 现网实况基线（区分已核实 vs 待标定） | Phase 1 目标 | Phase 2 目标 | Phase 3 终态目标 | 红线否决阈值 | 自动化测量脚本与数据集 |
| :---: | :--- | :--- | :--- | :---: | :---: | :---: | :---: | :--- |
| **`KPI-01`** | **静默错误率 `SER` 与自动精确率 `P_conf`** *(北极星)* | `SER = SE / (TP_conf + SE) × 100%`；`P_conf = 100% - SER`（任意自动 `confirmed` 错值/幻觉行均计入 `SE`） | **`[实测已核实]`** 龙泉山 117 PDF `SER=0.00%`, `P_conf=100.00%`；专项扫描/详图/CAD 集 **`[Phase 0 待标定]`** | 龙泉山 + 扫描/详图集 **`SER = 0.00%`**（`P_conf=100%`） | 叠加 PP-V3 / 领域 MCP 维持 **`SER = 0.00%`** | 含 DXF/DWG + 跨院 `≥ 3` 工程 **`SER = 0.00%`** | **`> 0.00%`**（任意 1 格静默错值即一票否决） | `eval/run_cell_diff_eval.py --strict-gate` + 基准集 A/B/D/E |
| **`KPI-02`** | **协同有效召回 `R_act` 与实质改值率 `HVER`** *(北极星)* | `R_act = (TP_conf + AB_hit) / G_non_empty × 100%`；`HVER = (SE + AB_miss + FN_silent) / G_non_empty × 100%` | **`[实测已核实]`** 龙泉山在线全 9 表 `R_act=96.27%` / 四表 `97.65%`、`HVER=3.73%`；离线全 9 表 `84.33%`；扫描/详图专项集 **`[Phase 0 待标定]`** | 龙泉山零退化；扫描/详图集离线 `R_act` 较基线 **`≥ +15 pct`**（`≥ 85%`），`HVER` 降 **`≥ 40%`** | 扫描/详图集（含可选 PP-V3）`R_act ≥ 90%`，`HVER ≤ 8%`；龙泉山 `HVER ≤ 3.5%` | 含 DXF/DWG 工程 `R_act ≥ 96%`、`HVER ≤ 3.0%`；跨院纯 PDF `R_act ≥ 92%` | 龙泉山 `R_act` 回退 `> 0.5 pct` 或专项集提升 `< +10 pct` | `eval/run_cell_diff_eval.py`（`evaluate_cell_diff`）+ 基准集 A/B/D/E |
| **`KPI-03`** | **溯源实证率 `PCGC_L3` 与多图多源覆盖率** *(支撑第六项)* | ① `PCGC_L3`：`bbox ± 8pt` 裁剪区实含目标值或引文比例；② `MultiSrcCov`：多源推导格返回 `≥ 2` 条带坐标 `evidences[]` + `logic_bubble` 比例 | **`[实测/代码已核实]`** 龙泉山四表 `PCGC_4`: `L1=100% / L2=99.68% / L3=94.90%`（离线 `94.64%`）；`job.py:1090` 仅取首条（`MultiSrcCov=0%`）；扫描格坐标覆盖 `0%` | 龙泉山 `PCGC_4 L3 ≥ 97.5%`；`MultiSrcCov ≥ 95%`；扫描表取数格坐标覆盖 **`≥ 90%`** | 全 9 表 `PCGC L3 ≥ 98.0%`；`MultiSrcCov = 100%` | 含 DXF 实体坐标映射 `PCGC L3 ≥ 98.5%`；`MultiSrcCov = 100%` | `PCGC_4 L3 < 94.90%`（退化）或 `MultiSrcCov < 90%` | `eval/run_cell_diff_eval.py`（`compute_pcgc` 扩展多源统计）+ `tests/tizi/test_structured_ocr_and_reconcile.py` |
| **`KPI-04`** | **Word 审计出稿耗时与综合人工复核工时降幅** *(北极星)* | ① `T_docx`：离线渲染院标 Word 审计报告耗时；② `ΔH = (H_as_is - H_to_be) / H_as_is × 100%`（同工程双盲复核 + 写报告总工时） | **`[代码已核实]`** Word 报告自动生成 **无（0%，人工常规 1–2 h/工程）**；单工程人工复核总工时 **`[Phase 0 待标定]`** | 扫描/详图复核核抄工时较 Phase 0 基线降 **`≥ 30%`** | **`T_docx ≤ 1.0 s`**；复核 + 写报告综合工时较基线降 **`≥ 45%`** | 含 DXF/DWG 原图工程综合工时降 **`≥ 60%`**；纯 PDF 工程维持 **`≥ 45%`** | `T_docx > 3.0 s` 或报告模板要素缺失/损坏 | `tests/tizi/test_report_docx_and_excel_guard.py` + Phase 0~3 双盲工时台账 |

#### ② 类别二：识别精度与结构还原核心技术指标（`KPI-05 ~ KPI-09`）

| 指标编号 | 指标名称 | 精确计算公式 / 口径 | 现网实况基线（区分已核实 vs 待标定） | Phase 1 目标 | Phase 2 目标 | Phase 3 终态目标 | 红线否决阈值 | 自动化测量脚本与数据集 |
| :---: | :--- | :--- | :--- | :---: | :---: | :---: | :---: | :--- |
| **`KPI-05`** | **复杂合并表结构还原度（`TEDS-Struct` & `MergeAcc`）** | ① `TEDS-Struct`：预测 HTML 树与真值 HTML 树编辑距离相似度；② `MergeAcc`：`(row,col,rowspan,colspan)` 精确匹配合并格占比 | **`[代码已核实]`** WinRT 仅输出行文本，扫描/转曲 PDF 合并格还原 **`0%`**；`TEDS` 基线 **`[Phase 0 待标定]`** | Tier 2 RapidONNX：有线表 `TEDS-Struct ≥ 92%`、`MergeAcc ≥ 92%`；无线表 `≥ 88%` | Tier 3 可选 `PP-StructureV3`/`SLANeXt_wired`：复杂表 `TEDS-Struct ≥ 96%`、`MergeAcc ≥ 96%` | 跨院 `≥ 3` 院样本稳定维持 Phase 2 达标（波动 `< ±2 pct`） | Tier 2 有线表 `TEDS-Struct < 88%` 或 `MergeAcc < 85%` | 新增 `eval/run_ocr_table_eval.py` + 基准集 B（`≥ 30` 页合并表） |
| **`KPI-06`** | **单元格级 `bbox_pdf` 空间定位精度（IoU & pt 偏差）** | 反算回 PDF 72dpi 坐标系后对比人工标注真值单元格框：① `Mean IoU`；② P95 边界绝对偏差 `Δ_pt` | **`[代码已核实]`** 扫描件自动单元格 `bbox` 覆盖率为 **`0%`**；矢量 PDF 框偏差 **`[Phase 0 待标定]`** | **`Mean IoU ≥ 0.85`**，中位偏差 `≤ 2.0 pt`，**P95 `≤ 3.0 pt`**（300 DPI `≤ 12 px`） | Tier 3 `PP-StructureV3` 同步满足 `Mean IoU ≥ 0.88`、P95 `≤ 3.0 pt` | DXF 预览图映射 `Mean IoU ≥ 0.95`、P95 `≤ 1.5 pt` | `Mean IoU < 0.80` 或 P95 偏差 `> 5.0 pt`（导致红框偏格） | `eval/run_ocr_table_eval.py` + 基准集 B（`≥ 500` 个标注单元格框） |
| **`KPI-07`** | **工程符号（`Φ`/钢筋/SHX）与红章压字恢复准确率** | ① `EngSymAcc`：含 `Φ`/钢筋牌号/SHX 窄体数字字段精确率；② `StampRecov`：去章后被红章压盖字段识别恢复率 | **`[实测/代码已核实]`** WinRT 频发 `Φ18→018`、`3.27→丑27` 错识；提资管线红章去章未接入（`0%`）；字段级精确基线 **`[Phase 0 待标定]`** | `EngSymAcc ≥ 96.0%`；`StampRecov ≥ 90.0%`（较不去章提升 `≥ +30 pct`） | 可选 `PP-OCRv5` Server 侧车：`EngSymAcc ≥ 98.0%`、`StampRecov ≥ 93.0%` | 跨院维持 `EngSymAcc ≥ 96.5%`、`StampRecov ≥ 90.0%` | `EngSymAcc < 92%` 或去章误擦黑字致清晰页降精度 `> 0.5 pct` | `tests/tizi/test_structured_ocr_and_reconcile.py` + 基准集 B（红章/SHX 子集） |
| **`KPI-08`** | **`<18px` 小字号 VLM 稳定错读双源拦截率** | 在行高 `<18px` 对抗数字集上，VLM 错读被 `reconcile_vlm_and_ocr` 标 `conflict` 或触发重裁纠正的比例，及单边错读致 `SER` | **`[实测已核实]`** `vision_probe/notes.md` 0.85×（~18px）VLM 精确率 `95%`、稳定错读逃逸重跑一致检查（拦截率 **`0%`**） | VLM 与 RapidOCR 分歧拦截率 **`100%`**，单边错读致 **`SER = 0.00%`**；放大重裁后一致率 `≥ 95%` | 联动 `PP-StructureV3` 维持 **`100%`** 拦截、`SER = 0.00%` | 接入 DXF 矢量第三源，维持 **`100%`** 拦截、`SER = 0.00%` | 任意 1 例 `<18px` 双源分歧未标 `conflict` 而静默入 `confirmed` | `tests/tizi/test_structured_ocr_and_reconcile.py` + 基准集 C（三档分辨率阶梯） |
| **`KPI-09`** | **CAD 原生 DXF 表格与图签矢量直提准确率** | 在含 `ACAD_TABLE`、散碎 `LINE/LWPOLYLINE+TEXT` 拼表、`ATTRIB` 图签与 `DIMENSION` 的脱敏 DXF 集上的单元格文本精确率 | **`[代码已核实]`** 提资模块 `.dxf/.dwg` 支持率为 **`0%`**（白名单拒绝） | N/A（Phase 3 交付） | N/A（Phase 3 交付） | 表格文本精确率 **`≥ 99.5%`**、`ATTRIB` 提取率 **`≥ 98.0%`**、ODA 标准 DWG 转换率 **`≥ 98%`** | 标准 DXF 表格提取 `< 98.0%` 或缺 ODA 时程序崩溃 | `tests/tizi/test_cad_dxf_and_oda_bridge.py` + 基准集 D（`≥ 15` 份脱敏 DXF/DWG） |

#### ③ 类别三：载体覆盖、领域知识与技能闭环指标（`KPI-10 ~ KPI-13`）

| 指标编号 | 指标名称 | 精确计算公式 / 口径 | 现网实况基线（区分已核实 vs 待标定） | Phase 1 目标 | Phase 2 目标 | Phase 3 终态目标 | 红线否决阈值 | 自动化测量脚本与数据集 |
| :---: | :--- | :--- | :--- | :---: | :---: | :---: | :---: | :--- |
| **`KPI-10`** | **输入载体格式覆盖数与四层路由分流准确率** | ① 受控支持格式数；② `carrier.inspect()` + `StructuredOcrRouter` 命中正确 Tier 0/1/2/3 的页面/文件占比 | **`[代码已核实]`** 仅支持 **5 种**（`.pdf/.xlsx/.xlsm/.xls/.docx`），CAD 与独立图片 **`0`** 支持 | 支持 **8 种**（+`.png/.jpg/.tif`）；Tier 1/2 路由准确率 **`≥ 99%`** | 叠加 Tier 3 按需路由，准确率 **`≥ 99%`** | 全覆盖 **10 种**（+`.dxf/.dwg`）；Tier 0~3 路由准确率 **`100%`** | 将 CAD 误送 PyMuPDF 报错或漏判扫描页 | `tests/tizi/test_structured_ocr_and_reconcile.py` + `tests/tizi/test_cad_dxf_and_oda_bridge.py` |
| **`KPI-11`** | **内部电力造价 MCP 封装完整度与专业查询命中率** | ① 封装五大资产的只读 MCP 工具数与协议合规率；② 50 题电力造价/提资基准集工具召回准确率、出处引用率与单次耗时 | **`[代码已核实]`** MCP 工具数 **`0`**，22 个提资工具均缺 `input_schema` | 双注册表打通 + 22 内置工具补齐 Schema（100%） | 上线 **11/11** 只读工具；直调 **`< 50 ms`**；50 题命中率 **`≥ 95%`**、出处引用 **`100%`** | 与 `SKILL.md` 协同，`N4-D` 归因带定额/规范/单重依据率 **`≥ 90%`** | 任一只读工具产生写副作用或查询 `> 500 ms` | `tests/tizi/test_domain_mcp_and_skills.py` + 基准集 E（50 题问答夹具） |
| **`KPI-12`** | **`SKILL.md` 渐进式披露上下文压缩率与热扩展度** | ① 启动扫描单技能注入 Token 数（及较全量正文节省率）；② 新增 1 套省级/新版定额技能需改主程序 `.py` 行数 | **`[代码已核实]`** `0` 套声明式 `SKILL.md`；现 24 套 `.pye` 改规则须改代码发版 | 既有 24 套 `.pye` 零回归 | 既有 24 套 `.pye` 零回归 | 上线 **4 套**自研技能包；发现阶段 **`≤ 100 Tokens/技能`**（省 **`≥ 80%`**）；新增技能改主代码 **`0 行`** | 发现阶段 `> 150 Tokens/技能` 或技能目录含裸 `.py` | `tests/tizi/test_domain_mcp_and_skills.py` + `tests/test_build_secure_packaging_guards.py` |
| **`KPI-13`** | **Excel 安全护栏拦截率与 Word 审计报告完整率** | ① `excel_skills.py` 高危公式与母版/越界覆写拦截率；② Word 报告 4 大核心要素（9 表汇总/`CHK-01~17`/修订/未确认）完整率与 `python-docx` 无损重读率 | **`[代码已核实]`** `excel_skills.py` 缺公式黑名单/掩码（拦截率 **`0%`**）；Word 审计报告生成器 **`0`** | 坚守 `template_writer.py` 与 `workbook_store_patch` 写保护（Layer A `12/12`） | 高危公式与越权覆写拦截 **`100%`**；Word 要素完整与无损重读 **`100%`**；批注提取 **`100%`** | Word 报告增补 CAD 源与 Skill 版本段，完整率 **`100%`** | 任一高危公式/母版覆写逃逸，或进程加载 `docxtpl`(LGPL) | `tests/tizi/test_report_docx_and_excel_guard.py` |

#### ④ 类别四：纯 CPU 性能、离线鲁棒、安全与合规底线指标（`KPI-14 ~ KPI-18`）

| 指标编号 | 指标名称 | 精确计算公式 / 口径 | 现网实况基线（区分已核实 vs 待标定） | Phase 1 目标 | Phase 2 目标 | Phase 3 终态目标 | 红线否决阈值 | 自动化测量脚本与数据集 |
| :---: | :--- | :--- | :--- | :---: | :---: | :---: | :---: | :--- |
| **`KPI-14`** | **Windows 纯 CPU 耗时与内存峰值控制** | 4C8T~8C16T / 8–16 GB RAM 无 GPU 办公本：各 Tier 单页耗时、Sidecar 工作集峰值内存、闲置内存回收及龙泉山 117 PDF `T_cold`/`T_warm` | **`[实测已核实]`** 龙泉山 117 PDF `T_cold=48.29 s`、`T_warm=20.48 s`（纯 WinRT，无 ONNX 侧车） | Tier 1 `< 0.1 s/页`；Tier 2 裁切 `0.05–0.15 s`、整页 **`≤ 1.5 s/页`**、RAM **`≤ 1.2 GB`**（闲置 10m 释放）；龙泉山 `T_cold ≤ 60 s` / `T_warm ≤ 25 s` | Tier 3 `PP-StructureV3`（裁剪）`≤ 4.0 s/页`、RAM `≤ 3.5 GB`、单并发锁、闲置 5m 释放 | Tier 0 `ezdxf` **`< 0.2 s/图`**、RAM `≤ 250 MB`；ODA DWG `≤ 3.0 s/图` | Tier 2 均耗时 `> 3.0 s/页`、RAM `> 1.5 GB` 或 8 GB 机 OOM / UI 假死 | `eval/run_cell_diff_eval.py --cold-cache --measure-warm` + 进程内存采样单测 |
| **`KPI-15`** | **安装包体积增量与 `build_secure.py` 零 `.py` 合规** | ① 核心主包体积增量；② 标准离线侧车包总体积；③ `dist/PowerCostAgent` 递归 `.py` 文件数；④ 主包 `EXCLUDES` 保持率 | **`[代码已核实]`** 主包 `EXCLUDES` 排除 `numpy/pandas/matplotlib/scipy`，`dist` 零 `.py` 硬断言；`own_modules()` 未递归 `tizi/` | 主包增量 **`≤ +8 MB`**（`EXCLUDES` 不动）；侧车包 **`≤ 260 MB`**；`dist` `.py` **`= 0`**；`tizi/` 全编译 `.pyd` | 主包总增量 **`≤ +8 MB`**；`.py = 0`；通过 `--smoke-test` | 主包总增量 **`≤ +10 MB`**；侧车包 **`≤ 280 MB`**；`.py = 0` | 主包增量 `> +20 MB`、引入 `numpy`/Torch/Paddle 或 `dist` 含 `≥ 1` 裸 `.py` | `python build_secure.py` + `tests/test_build_secure_packaging_guards.py` |
| **`KPI-16`** | **离线零外联、三态熔断降级率与进程零僵尸率** | ① 断网全链路静默外联请求数；② 删侧车/连续 3 次崩溃或超时后触发 `OPEN` 熔断降级 WinRT 成功率；③ 主进程退出/强杀后子孙进程残留数 | **`[代码已核实]`** 现网无 MCP Sidecar、无三态熔断器、无 Windows Job Object 托管 | 静默外联 **`= 0`**；故障注入降级 **`100%`**（`0` 个 500 报错）；强杀残留进程 **`= 0`** | 覆盖 `PP-StructureV3` Sidecar 维持 **`100%`** 降级与 **`0`** 僵尸进程 | 覆盖 `ODAFileConverter.exe` 子进程维持 **`0`** 僵尸进程 | 任意 1 次静默外联卡死、1 次降级 500 报错或 1 个僵尸子进程 | `tests/tizi/test_mcp_bridge_lifecycle.py`（故障注入 + Win32 巡检） |
| **`KPI-17`** | **MCP 纵深安全防线拦截率（5 维对抗）** | ① 外部/联机敏感明文泄漏数；② 缺省/高危注解未审批拦截率；③ Manifest 篡改（Rug-Pull）阻断率；④ 路径穿越/Shadowing 拦截率；⑤ 普通用户调 `/api/tizi/mcp/toggle` 返 403 & 离线调外网返 `PERMISSION_DENIED` | **`[代码已核实]`** 现有脱敏/审批仅覆盖内置工具，MCP 专项防线为 **`0`（新建）** | ①②③④ 及离线 `PERMISSION_DENIED` **`100%`**（明文泄漏 **`0`**） | 补齐 ⑤ `ADMIN_ROUTES` 非管理员 403 拦截 **`100%`** | 覆盖 `SKILL.md` 与 CAD 路径校验，全项 **`100%`** | 任意 1 项安全对抗 `< 100%` 或出现 `≥ 1` 例敏感明文泄漏 | `tests/tizi/test_mcp_security_and_desensitize.py` |
| **`KPI-18`** | **开源协议纯净度与现网零回归门禁** | ① GPLv3/AGPL-3.0/LGPL-2.1(主包)/非商用权重/无证源码引入数；② 既有 **77 文件 / 635+ 项 `def test_`** 通过率；③ `run_golden_eval.py` `golden_micro_f1` 零退化；④ Layer A 12 项契约通过率 | **`[实测/代码已核实]`** 77 文件 635 项 `def test_` 全绿；龙泉山 Layer A **`12/12 (100%)`**；`golden_micro_f1` 基线已建 | 违规依赖 **`= 0`**；635+ 既有单测 + 本期新增 **`100%`**；Layer A **`12/12`**；`F1 ≥ 基线` | 同左（含 Phase 2 新增单测 **`100%`**） | 同左（含 Phase 3 全部 7 大专项单测 **`100%`**） | 出现 `≥ 1` 红灯依赖、`≥ 1` 既有单测失败或 Layer A 任意 1 项污染 | `pytest tests/` + `eval/run_golden_eval.py` + `eval/run_cell_diff_eval.py --strict-gate` + `tests/test_build_secure_packaging_guards.py` |

---

### 7.2 评测基准数据集建设与自动化打分闭环

#### ① 现网基准集覆盖局限诊断

经核查现网 `eval/datasets/longquanshan_golden.json`、`eval/run_golden_eval.py` 与 `eval/run_cell_diff_eval.py`（v3.1），仅依赖单一龙泉山基准无法覆盖本轮改造的核心增量能力：
1. **抽样稀疏**：`longquanshan_golden.json` 仅 217 行（29 行、136 个单元格），仅占龙泉山全簿 16,115 核心格的 **0.84%**（须配合 `run_cell_diff_eval.py` 的 Layer A 12 项物理检查 `audit_exported_workbooks`、`compute_rcr_4` 与 `evaluate_longquanshan_assertions` 补盲）；
2. **载体与场景失衡**：龙泉山 117 份 PDF（633 页）中纯扫描位图仅占 **3.95%（25 页）**，**`.dxf`/`.dwg` 为 0 份**、**独立扫描图片为 0 份**、**重度红章压字与无线合并表缺失**；
3. **单一设计院**：仅代表云南省单家设计院 220kV 一种排版风格，无法验证跨省/异院泛化与 `SKILL.md` 零代码切换效果。

#### ② 五大脱敏评测基准集建设清单（全量经 `DesensitizeGateway` / `local_redact.py` 脱敏）

| 基准集编号 | 存放路径与规模要求 | 覆盖场景与标注真值格式 | 服务的 KPI 与评测脚本 |
| :---: | :--- | :--- | :--- |
| **基准集 A** *(既有保留)* | `eval/datasets/longquanshan_golden.json` + 龙泉山 117 PDF（633 页） | 9 表复合主键对齐真值 + Layer A 12 项物理导出契约 + `RCR_4` / `PCGC` / Q01~Q16 防错硬断言 | `KPI-01/02/03/14/18`<br>`eval/run_golden_eval.py`<br>`eval/run_cell_diff_eval.py --strict-gate` |
| **基准集 B** *(Phase 0 新建)* | `eval/datasets/scan_table_bench/`（**`≥ 30` 页**，`≥ 500` 个标注单元格框） | ① 扫描电气塔位表（含 P15–30 扫描页 + 异院扫描续页）；② SHX 转曲基础详图材料表（`≥ 10` 页）；③ 无线/三线复杂合并表（`≥ 5` 页）；④ 真实/合成红章压字页（`≥ 10` 页）。真值含 `gt_html`（`rowspan`/`colspan`）、`gt_cell_bboxes_pdf`、`gt_eng_symbols` | `KPI-02/05/06/07/10`<br>新增 `eval/run_ocr_table_eval.py` |
| **基准集 C** *(Phase 0 新建)* | `eval/datasets/vlm_small_font_bench/`（**`≥ 15` 组**三档缩放裁片） | 复现 `vision_probe/notes.md` 方法构造 `1.2× (~26px) / 0.85× (~18px) / 0.55× (~12px)` 三档阶梯样本，重点覆盖 `0/8/6/9/3/5/1/7`、`Φ/HRB400/HPB300` 对抗数字 | `KPI-08`<br>`tests/tizi/test_structured_ocr_and_reconcile.py` |
| **基准集 D** *(Phase 0/2 新建)* | `eval/datasets/cad_dxf_bench/`（**`≥ 15` 份**脱敏 `.dxf` + 对应 `.dwg`） | 覆盖 `ACAD_TABLE`、国内设计院散碎 `LINE/LWPOLYLINE + TEXT/MTEXT` 拼表、`BLOCK/INSERT/ATTRIB` 图签栏、`DIMENSION` 尺寸标注（R2004–R2018，ASCII 与二进制 DXF） | `KPI-09/10/14`<br>`tests/tizi/test_cad_dxf_and_oda_bridge.py` |
| **基准集 E** *(Phase 0/2 新建)* | `eval/datasets/domain_mcp_qa.json`（**50 题**）+ **`≥ 2` 家外省/异院脱敏工程** | 50 题覆盖定额基价/损耗率、信息价可比价、规范 FTS5 条文、构件线密度/单重自校、云南 2021 口径；外省/异院工程验证跨院 `SER=0%` 与 `SKILL.md` 零代码切换 | `KPI-01/02/11/12`<br>`tests/tizi/test_domain_mcp_and_skills.py`<br>`eval/run_cell_diff_eval.py` |

#### ③ Phase 0 基线采集与全自动回归打分闭环规程

每期合入主线前，均按统一命令采集 JSON 指标快照并与 Phase 0 冻结基线自动 Diff，任一红线否决项超阈即返回非零退出码阻断发布：

```powershell
# 1. 现网零回归单测与新增 7 大专项套件
pytest tests/

# 2. 基准集 A：黄金集 F1 回归（保留既有 --folder / --golden / --out 参数）
python eval/run_golden_eval.py --folder <龙泉山施工图目录> --golden eval/datasets/longquanshan_golden.json --out runtime/eval_reports/golden_latest.json

# 3. 基准集 A：双层逐格 Diff + 冷/热缓存耗时 + 严格零静默错误门禁（SER > 0% 或 Layer A 污染即 exit 1）
python eval/run_cell_diff_eval.py --folder <龙泉山施工图目录> --golden eval/datasets/longquanshan_golden.json --mode deterministic --cold-cache --measure-warm --strict-gate --out runtime/eval_reports/cell_diff_latest.json

# 4. 基准集 B：新增扫描/红章/合并表结构（TEDS-Struct / MergeAcc）与单元格 bbox（Mean IoU / P95 pt）专项打分
python eval/run_ocr_table_eval.py --bench eval/datasets/scan_table_bench --baseline runtime/eval_reports/phase0_ocr_baseline.json --strict-gate --out runtime/eval_reports/ocr_table_latest.json
```

---

### 7.3 现网零回归门禁（强制前置条件）

任一分期合入开发主线前，必须 100% 通过以下三道现网既有硬门禁（与 `KPI-01`、`KPI-18` 强绑定）：

1. **全量单元测试门禁**：`pytest tests/` 全部 **77 个测试文件 / 635+ 项现有 `def test_`**（平台 399 项 + 提资 236 项）**100% 全绿，零跳过、零退化**；
2. **黄金集轻量 F1 门禁**：执行 `python eval/run_golden_eval.py --folder <龙泉山施工图目录> --golden eval/datasets/longquanshan_golden.json`，9 表 `golden_micro_f1`、`golden_per_sheet_f1` 与 `checks_passed` 指标**严格 ≥ 改造前基线**；
3. **双层零静默错误硬门禁**：执行 `python eval/run_cell_diff_eval.py --folder <目录> --golden eval/datasets/longquanshan_golden.json --strict-gate`，**返回码必须为 `0`**，满足 `SER == 0%`（零静默错误）、Layer A 12 项（`A01~A12`）13-Sheet 物理导出 `0 个 #REF!`、`0 条母版第 4 行脏样例残留`、`0 个非法下拉枚举`。

---

### 7.4 新增专项自动化测试套件清单

以下 7 大新增专项测试套件与 `KPI-01 ~ KPI-18` 一一对应，按分期同步合入 `tests/`：

1. **`tests/tizi/test_mcp_bridge_lifecycle.py`**（覆盖 `KPI-16`）：
   - 验证 `StdioMcpTransport` 与 `StreamableHttpMcpTransport`（模拟本地 `/mcp` JSON 与 SSE 双响应）完整 `initialize → notifications/initialized → tools/list → tools/call` 握手周期；
   - 注入非 JSON 启动 Banner 验证 `stdout` 污染容错分流不崩断；
   - 注入超时与连续 3 次崩溃验证 `notifications/cancelled` 发送、三态熔断器（`CLOSED → OPEN → HALF_OPEN → CLOSED`）状态迁移；
   - 在 Windows 下拉起嵌套孙进程 Sidecar 后销毁 `WinJobObjectGuard`，断言进程树 **0 残留**；
   - 篡改模拟 Server 的 `tools/list` 描述验证 Manifest SHA-256 Hash Pinning 立即阻断并告警。
2. **`tests/tizi/test_mcp_security_and_desensitize.py`**（覆盖 `KPI-17`）：
   - 逐一覆盖 `ToolAnnotations` 全部组合（含缺省空注解）至 4 级副作用与 `SideEffectLevel` 的映射断言；
   - 断言外部 MCP 工具无法同名覆盖 `workbook_store_patch`、`tizi_excel_export` 等内置核心工具；
   - 断言离线模式硬拒绝 `openWorldHint=True` 工具并返回 `ErrorCode.PERMISSION_DENIED`；验证普通用户调用 `/api/tizi/mcp/toggle` 返回 403；验证 `DesensitizeGateway` 双向脱敏、路径穿越 `../` 拦截、`>2048 B / >20 条` 自动外置至 `workspace` 及 `edit_gate` 写审批拦截。
3. **`tests/tizi/test_structured_ocr_and_reconcile.py`**（覆盖 `KPI-03/06/07/08/10`）：
   - 验证复用 `local_ocr.py` RGB 红通道差分与连通域红章去章（及可选 HSV 增强）前后数字识别恢复率与 `clean_ocr_engineering_text()` 对 `Φ`/`HPB300`/`HRB400`/`O16@200` 纠偏；
   - 验证 `StructuredTableBlock` 合并单元格 `rowspan`/`colspan` 展开、`bbox_pdf` 反算误差 `≤ 3 pt` 及 `job.py` 多源多图证据与 `logic_bubble` 透传；
   - 验证 `<18px` 小字号 OCR Token 与 VLM 读数一致升格与分歧标 `conflict`；验证无侧车时 100% 自动降级 WinRT 并携带 `warnings`。
4. **`tests/tizi/test_domain_mcp_and_skills.py`**（覆盖 `KPI-11/12`）：
   - 逐一测试 `powercosting-domain-mcp` 全部 11 个只读工具对 `quota_library`、`price_library`、`knowledge`、`domain_kg`、`aux_rules` 的封装准确性、`< 50 ms` 响应与只读注解；
   - 验证 `SkillDiscoveryIndex` 启动阶段仅加载 YAML Frontmatter（单技能 `≤ 100 Tokens` 预算受控）、激活按需读 `SKILL.md` 与 `references/`，且与现网 9 规则 + 15 流程技能零冲突。
5. **`tests/tizi/test_report_docx_and_excel_guard.py`**（覆盖 `KPI-04/13`）：
   - 验证 `TiziAuditDocxRenderer` 基于 `python-docx`（断言进程 `sys.modules` 中不含 `docxtpl`）在 `≤ 1.0 s` 内正确渲染 9 表汇总、`CHK-01~17` 校验底纹、人工修订台账与未确认清单，生成的 `.docx` 可被 `python-docx` 无损重读；
   - 验证 `document_tools.py` `docx_inspect_structure` / `docx_extract_comments` 准确读取批注；
   - 验证 `excel_skills.py` `describe_workbook_safe` 返回准确 `formula_cells` 掩码、`validate_formula_safe` 拦截 `WEBSERVICE`/`HYPERLINK`/`INDIRECT`、`write_analysis_workbook` 拒绝覆写 `line_tizi_template.xlsx` 与越出沙箱目录。
6. **`tests/tizi/test_cad_dxf_and_oda_bridge.py`**（覆盖 `KPI-09/10/14`）：
   - 构造含 `ACAD_TABLE`、`BLOCK`/`INSERT`/`ATTRIB` 图签、`DIMENSION` 尺寸标注及散碎 `LINE/LWPOLYLINE + TEXT/MTEXT` 模拟设计院表格的 `.dxf` 夹具，断言 `CadDxfExtractor` 输出完整 `StructuredTableBlock` 与精确坐标（精确率 `≥ 99.5%`、单图 `< 0.2 s`）；
   - 模拟本机装有/未装 ODA File Converter 两种场景，验证自动探测、无头命令参数拼接与未装时的友好指引提示（绝不崩溃）。
7. **`tests/test_build_secure_packaging_guards.py`**（覆盖 `KPI-12/15/18`）：
   - 静态校验 `build_secure.py` 维持主包 `EXCLUDES`、扫描 `tizi/` 编译且 `tizi/defaults/skills/` 不含任何 `.py` 文件；校验打包产物目录零 `.py` 断言逻辑与依赖许可证白名单（阻断 GPL/AGPL/LGPL 误入 `requirements.txt`）。

---

### 7.5 关键技术 / 法务 / 业务风险矩阵与特性开关（Feature Flag）回退预案

所有新引入能力均受统一热加载特性开关控制（挂载于 `tizi/defaults/config/rules.aux_20261208.yaml` 新增 `integrations:` 段及 `runtime/mcp_servers.json`），支持客户现场**零代码、秒级一键回退至现网基线**：

| 风险编号 | 风险类别 | 风险场景描述 | 架构缓解措施 | 特性开关（Feature Flag）与一键回退预案 |
| :--- | :---: | :--- | :--- | :--- |
| **`RSK-01`** | 技术/性能 | 低配办公本（8 GB 内存 / 双核 CPU）运行 ONNX 或 `PP-StructureV3` 导致内存吃紧或界面卡顿 | 限制 `OMP_NUM_THREADS=4` 与单并发页；超过 1500px 强制分片；Sidecar 闲置自动退出释放内存；默认仅启轻量 RapidONNX，不启 `PP-StructureV3` | `integrations.ocr.engine: "auto"\|"rapid_onnx"\|"pp_structure_v3"\|"winrt_only"`；设为 `"winrt_only"` 秒级回退现网纯 WinRT |
| **`RSK-02`** | 技术/安全 | 外部或第三方 MCP Server 发生 Tool Poisoning（恶意 Prompt 注入）或静默更新（Rug-Pull） | 离线模式默认仅允许内置/签名本地 Server；启用 Manifest SHA-256 Pinning 与 `description ≤1024` 清洗；强制命名空间隔离防 Shadowing | `runtime/mcp_servers.json` 中 `"offline_only": true` + 单个 Server `"enabled": false` 秒级摘除 |
| **`RSK-03`** | 技术/运维 | Windows 杀毒软件（如 360/火绒/政企 EDR）误拦截侧车 `.exe` 启动或管道通信失败 | 侧车使用代码签名与标准版本资源块（沿用 `version_file()`）；`McpBridgeManager` 三态熔断捕获启动失败并友好提示用户加白，同时无缝降级内置引擎 | `integrations.mcp.enabled: true\|false`；关闭后完全停用外部侧车，仅跑主进程内置能力 |
| **`RSK-04`** | 法务/合规 | 研发误将 GPLv3/AGPL-3.0/LGPL-2.1 库（如 `LibreDWG`/`docxtpl`/`YOLOplan`）或 ODA 二进制打入安装包 | 在 CI/单测 `test_build_secure_packaging_guards.py` 建立黑名单依赖门禁；ODA 严格采用路径探测不随包分发；Word 渲染纯用 `python-docx`(MIT) | 门禁直接阻断打包发布，确保违规包绝不流出 |
| **`RSK-05`** | 业务/精度 | 极端老旧歪斜蓝图或非标天正代理实体 CAD 图纸导致 `wired_table_rec` 或 `ezdxf` 漏提列 | 强约束跨表守恒门禁 `CHK-01~17` + 含钢率/覆盖率（`<95%` 告警）兜底；`<18px` 走 OCR+VLM 交叉印证；所有非确定性单元格一律标 `pending`/`conflict` 严禁静默签认 | `integrations.ocr.cross_verify_vlm: true\|false` 与 `integrations.cad.enabled: true\|false`；可单开/单关且保留人工框选与清册兜底 |
| **`RSK-06`** | 业务/母版 | Agent 误调报表写入工具覆盖 13-Sheet 院标母版或人工已确认格 | `tizi/template_writer.py` 与 `workbook_store_patch` 双独占锁死写路径；`excel_skills.py` 强制禁止覆盖母版文件名与拦截高危公式；写操作强制走 `edit_gate`/`N7 HITL` | 架构硬约束（无绕过开关），彻底杜绝母版与人工修订格被污染 |
