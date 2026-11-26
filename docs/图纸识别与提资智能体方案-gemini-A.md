# 图纸识别与提资智能体方案实现审查与问题分析报告（gemini-A）

> **审查基准**：`docs/业务架构图/图纸识别与提资智能体方案.md`（`Agent = Model + Harness` 范式，Phase M1–M4）与 `docs/业务架构图/图纸识别与提资智能体方案实现报告.md`  
> **审查范围**：`tizi/` 全量 91 个源码文件、`server.py`、`static/tizi/` 前端模块化文件、`tests/tizi/` 自动化测试套件与 `eval/` 离线评测集  
> **审查时间**：2026-11-25

---

## 一、总体实现评估：主骨架与核心机制完成度 ~92%

对照《图纸识别与提资智能体方案.md》对现有源码进行逐模块、逐节点与 AST 静态边界核查后，总体结论如下：

### 1.1 Harness 六层体系已全部工程化落地

| Harness 层级 | 方案规划核心要求 | 现存代码落地位置与核查结论 | 状态 |
| :--- | :--- | :--- | :---: |
| **L1 信息边界层** | 双向路径/工程名脱敏；视觉裁切预算硬限（单次 `≤3` 图、长边 `≤1568px`）；大对象外置指针 | `tizi/harness/gateway.py` 实现 `DesensitizeGateway`（本地路径替换为相对别名、工程名替换为 `SEGMENT_i` 并双向无感还原）与 `VlmGateway`（长边缩放 `≤1568px`、图数 `≤3`、并发信号量 `≤4`、指数退避重试）；`tizi/harness/workspace.py` 实现 `>2,048B` 工件自动外置化。 | ✅ 已落地 |
| **L2 工具系统层** | `@register_tool` 统一注册、Pydantic 强契约、`ToolResult[T]`、`SideEffectLevel` 守卫 | `tizi/harness/registry.py` + `tizi/schemas/base.py` + `tizi/tools/` 共注册 **13 个标准化原子工具**，自动记录 `elapsed_ms` 并对 `>2,048B` 或 `>20` 行输出自动落盘转为 `artifact_uri`；全系统仅 `workbook_store_patch` 拥有 `STORE_MUTATE` 写库权限。 | ✅ 已落地 |
| **L3 执行编排层** | 宏观 `Graph` 状态图 + `N4→N5→N6→N4` 受控回边 + `Send` 并行扇出 + 预算护栏 | `tizi/harness/graph.py`（通过 `runtime.py` 薄封装 `LangGraph`）编排 `N1 ~ N9` + `N3-V` 10 个节点，支持 `revisit_round < max_revisits (2)`、`max_vlm_crops (24)` 预算守卫、`Send("n6_visual_revisit", ...)` 并发扇出与 `operator.add` 归并。 | ✅ 已落地 |
| **L4 记忆与状态层** | `DATA/tizi/<session_id>/01~11` 分层工件目录 + SQLite Checkpoint + 跨工程 `enterprise_memory` | `tizi/harness/workspace.py` 管理 `01_catalog` ~ `11_exports` 沙箱目录；`tizi/harness/store.py` 维护 9 表唯一真源 `08_store/workbook_v2.json`、人类确认格防覆盖保护与导出闸门；`tizi/harness/memory.py` 管理 `enterprise_memory/`（强制校验 `human_confirmed=True`）。 | ⚠️ 主体已落地（塔型记忆未接通，详见问题 1） |
| **L5 评估与观测层** | 调用级 Trace、`graph.stream()` → SSE 实时事件桥接、Golden Dataset 自动评测 | `tizi/harness/tracer.py` 写盘 `10_traces/trace.jsonl`；`tizi/api/sse_bridge.py` 统一发射 6 类标准 SSE 事件；`eval/run_golden_eval.py` 与 `eval/datasets/longquanshan_golden.json` 落地离线评测。 | ✅ 已落地 |
| **L6 约束验证与恢复层** | 实体级硬校验驱动重访 + 校准置信度 + `interrupt()`/`Command(resume)` 跨重启 HITL | `tizi/tools/validator.py` 生成实体级 `ConflictReport`；`tizi/harness/confidence.py` 实现校准置信度；`n7_hitl_gate.py` 与 `n8_post_hitl.py` 实现 `interrupt()` 挂起、注入 `human_decisions.jsonl` 审计流与四腿基础 DAG 增量重算。 | ⚠️ 主体已落地（`vlm_verified` 晋升未接通，详见问题 2） |

### 1.2 历史 12 项缺陷（D-01 ~ D-12）与工程规范核查

- **D-01 ~ D-12 修复完备性**：方案第一阶段列出的 12 项历史缺陷均已在代码中针对性消解，包括：
  - `D-01`：`tizi/extractors/rho.py` 接入动态表头边界探测与 `layout_profile`；
  - `D-02`：`tizi/extractors/grounding.py` 新增 `_extract_grounding_by_grid()` 优先走框线网格提取；
  - `D-03`：`tizi/parse_table.py` 支持 `_parse_with_grid()` 与 `UnitConverter` 单位换算（`kg -> t`）；
  - `D-04`：`tizi/segments.py` 与 `tizi/extractors/crossing.py` 去除 `A/D/E/F` 及 `N[A-F]` 硬编码前缀；
  - `D-05`：`tizi/extractors/materials.py` 扩充跨院章节/表头同义词并接入 `layout_profile`；
  - `D-06 / D-07`：建立 `N4 → N5 → N6 → N4` 局部视觉重访闭环，支持按 `model_code` 合并同型号多行 `target_rows`、严格过滤 `doc_role in ("foundation_detail", "tower_profile")`、拦截未收敛区间值（如 `13.9～28.7t`）与占位词；
  - `D-08`：`tizi/extractors/crossing.py` 移除单塔去重跳过逻辑，支持同一塔位多条交叉跨越聚合入表；
  - `D-09`：`tizi/discover.py` 与 `tizi/extractors/survey.py` 支持纯标准库解析 `.docx` 勘察报告，`N3-V` 支持 `T0` 扫描件视觉抽取；
  - `D-10`：建立 `01~11` 标准会话工件目录与 `08_store/workbook_v2.json` 权威仓库；
  - `D-11`：`tizi/ocr_local.py` 支持 `rapidocr_onnxruntime` 快路径与常驻 `_WinRtOcrWorker` 进程复用；
  - `D-12`：前端拆分为 `static/tizi/{index,stream-card,sheet-grid,split-pdf,hitl-review}.js` 5 个模块化文件，实现中栏单主干对话驱动 + 内联 HITL 审核/交付卡片 + 右栏按需 Inspector 画布。
- **AST 静态合规检查**：
  - `tizi/` 全量 Python 文件中 **0 处裸 `print()`**（全部遵循 `logging.getLogger("tizi.*")` 规范）；
  - **100% 满足 §F.2 单向包依赖红线**：`tizi/schemas/` 零内部业务模块依赖，`tizi/extractors/` 零 `langgraph`/`gateway`/`llm_client`/`requests` 依赖，`tizi/nodes/` 零直接网络或底层模型客户端调用。

---

## 二、源码级审查发现的 7 项现存问题与架构偏差

对照方案设计细则与源码实现，当前模块仍存在以下 **7 个具体未闭环点或架构偏差**（按影响优先级由高到低排列）：

### 问题 1：【闭环缺失】塔型长期记忆库（`tower_param_custom.jsonl`）仅实现了类方法，未接入主流程读/写

- **方案设计要求**（§A.3.3 & §B.4）：
  - 位于 `DATA/tizi/enterprise_memory/` 的跨工程长期记忆包含三大库：`foundation_lib_custom.jsonl`（非标基础库）、`tower_param_custom.jsonl`（塔头高与单基重补充库）、`institute_layout_profiles.jsonl`（跨设计院版式模板库）；
  - 经造价员在 HITL 阶段审核确认后的塔型参数，应在 `N9` 沉淀至 `tower_param_custom.jsonl`，并在后续工程 `N3` 提取杆塔表时自动加载复用。
- **源码现状与坐标**：
  1. `tizi/harness/memory.py:77-99` 虽然完整定义了 `load_tower_params()` 与 `promote_tower_param()` 两个方法，但全仓库检索显示**没有任何业务节点或抽取器调用过这两个方法**；
  2. `tizi/nodes/n9_export.py:17-57` 的 `_promote_confirmed_knowledge(ctx)` 仅遍历并沉淀了 `基础库`（调用 `ctx.memory.promote_foundation`）和 `01_catalog/layout_profiles.json`（调用 `ctx.memory.promote_layout_profile`），**完全遗漏了对《杆塔明细表》中已由人工确认的塔型参数（`杆塔.全重(t)`、`杆塔.全高（m）`、`杆塔.塔头高(m)` 等）的沉淀**；
  3. `tizi/extractors/tower_v2.py` 与 `tizi/rules.py` 在查表补全塔重/塔高时，仅读取了静态 CSV（`tower_weight.csv` / `tower_kind.csv`），未像 `tizi/extractors/foundation.py:48-71`（`load_std_foundation_lib` 自动合并 `foundation_lib_custom.jsonl`）那样加载 `tower_param_custom.jsonl`。
- **实际影响**：新塔型（如 `2E1Y7-GFJ3`）在当前工程由人工或 VLM 补齐并确认后，下一个同院工程遇到相同塔型时无法从企业长期记忆中自动命中，仍会重复触发 `CHK-04` 缺口与视觉重访。

---

### 问题 2：【机制未生效】校准置信度第二档 `vlm_verified (0.88~0.93)` 恒为死代码，VLM 补读项即使经 `CHK` 收敛印证也无法自动晋升

- **方案设计要求**（§B.2.2）：
  - `T2 确定性直取 + 通过 CHK`：`0.98–1.00`（`confirmed`）
  - `VLM 局部重读 + 经 CHK-04/08 跨表数值收敛印证`：`0.88–0.93`（`vlm_verified`，标注视觉来源供抽检）
  - `VLM 局部重读但无独立交叉印证`：`≤ 0.78`（强制标 `vlm_pending`，必须进 `N7` 人工审核）
- **源码现状与坐标**：
  1. `tizi/harness/confidence.py:9-36` 的 `calibrate_confidence()` 实现了 `chk_corroborated: bool = False` 分支——当 `chk_corroborated=True` 时返回 `(min(0.93, score), "vlm_verified")`；
  2. 然而在全库所有调用点——`tizi/nodes/n6_visual_revisit.py:122`、`tizi/nodes/n3v_extract_vis.py:156`、`tizi/tools/vlm_reader.py:124`——**全部硬编码传入了 `chk_corroborated=False`**；
  3. 当 `N6` 完成视觉补写并回边进入 `N4`（`tizi/nodes/n4_validate.py:22-28`，`round_idx > 0`）重算 `recompute_workbook_checks()` 后，即使此时 `CHK-04` 或 `CHK-08` 跨表守恒偏差已收敛通过（`chk["ok"] == True`），`N4` **也没有任何回写逻辑去将该校验项下关联的 `vlm_pending` 单元格晋升为 `vlm_verified`**。
- **实际影响**：所有经 VLM 视觉重读补齐的单元格永远停留在 `status="vlm_pending"`（置信度 `≤0.78`），而在 `tizi/harness/store.py:evaluate_export_gate()` 中，默认 `allow_draft_skip_unconfirmed=False` 会拦截所有未确认的 `vlm_pending` 项。这导致即便 VLM 读出的基础砼量已与材料清册完美跨表守恒（`CHK-08` 绿灯），造价员在 `N7` 仍必须人工逐格点击确认才能导出标准版。

---

### 问题 3：【设计偏差】定向重访闭环 3（P0 冲突与量纲复核）未纳入 `N5/N6` 重访，且 `revisit_planner_v1.md` 处于闲置状态

- **方案设计要求**（§B.1.2 闭环 3 & §F.1）：
  1. **闭环 3（实体冲突与量纲复核）**：针对 `工地运距 15m`、`排水沟 60m` 等冲突，裁切说明书/编制说明上下文段落原图，由 Model 结合前后文生成带原文依据的裁决建议（供造价员在 `N7` 一键采纳）；
  2. `N5 (revisit_planner)` 在 `tizi/prompts/revisit_planner_v1.md` 中配有专属 Prompt 模板。
- **源码现状与坐标**：
  1. `tizi/tools/validator.py:61-79` 在扫描 `status == "conflict"` 的 P0 项时，全部硬编码设置了 `revisitable=False`，且未将其加入 `revisitable_gaps`；目前 `revisitable_gaps` 仅包含 `CHK-08`（基础库缺失）与 `CHK-04`（杆塔全重/全高缺失）两类缺口；
  2. `tizi/nodes/n5_plan_revisit.py:15-148` 完全采用确定性 Python 代码按 `model_code` 分组和 `impact_score` 排序生成 `RevisitTask`，**从未读取或调用 `tizi/prompts/revisit_planner_v1.md`**（该 Prompt 文件在仓库中未被任何运行代码引用）。
- **实际影响**：对于纯结构化的 `CHK-04/08` 缺口，确定性 `N5` 规划器既快又准（零 Token 消耗，本身是合理的工程优化）；但对于说明书自然语言引起的 P0 冲突，缺少了一步由视觉/语言模型结合上下文原图生成辅助裁决理由的环节，且闲置的 `revisit_planner_v1.md` 与实际代码存在文档不一致。

---

### 问题 4：【拓扑差异】`N3` 与 `N3-V` 在图编排中为固定串行边，而非方案定义的按载体条件分流边

- **方案设计要求**（§A.2 状态图拓扑）：
  - `N2 (n2_route_schema)` 之后应按载体形态条件分流：`T2 规范矢量表` 路由至 `N3 (n3_extract_det)`，`T0 扫描件 / T3 核心详图` 路由至 `N3-V (n3v_extract_vis)`，二者并联汇入 `N4`。
- **源码现状与坐标**：
  - `tizi/harness/graph.py:66-68` 写为固定串行拓扑：
    ```python
    g.add_edge("n2_route_schema", "n3_extract_det")
    g.add_edge("n3_extract_det", "n3v_extract_vis")
    g.add_edge("n3v_extract_vis", "n4_validate")
    ```
  - 同时，`tizi/nodes/n3v_extract_vis.py:29-39` 仅筛选 `carrier == "T0"` 或 `kind == "scan"` 的扫描件文档执行表格补读，并未在首轮主动处理 `T3` 矢量详图（`T3` 详图全部推迟到 `N4` 产出缺口后，由 `N5/N6` 被动重访）。
- **实际影响**：
  - 在「主体为 T2 矢量表 + 个别分册为 T0 扫描件」的混合工程中，串行先跑 `N3` 再由 `N3-V` 补齐扫描页实际上比二选一分流更稳妥（无扫描件时 `N3-V` 耗时 `<5ms` 即跳过）；
  - 但当输入工程为**全套纯 T0 扫描件（完全无 T2 矢量表）**时，`N3` 仍会无意义地先空跑一遍 `step2_parse ~ step4_rules`；此外状态图代码拓扑与方案 §A.2 的 Mermaid 图存在名义差异。

---

### 问题 5：【Phase M4 尾项未收口】V1 影子数据、旧单图视觉旁路与 1,500 行 `job.py` 兼容层尚未退役

- **方案设计要求**（§D.1、§D.2 Phase M4 & §F.2 红线 5）：
  1. 彻底下线 `tizi/writer.py`、V1 `pipe.rows`（215 行含构架影子表）、巨型 `job.json` 及 `out/result*.xlsx|csv` 旧产物；
  2. 废弃并移除 `server.py:recognize_drawing()`（`POST /api/drawing/recognize`）单图前 3 页在线视觉旁路；
  3. `server.py` 禁止保留 `tizi` 业务逻辑，仅保留向 `tizi/api/routes.py` 的薄路由转发，`tizi/job.py` 大幅瘦身。
- **源码现状与坐标**：
  1. 为确保既有 23 项 `test_tizi_*.py` 旧回归测试零改动通过，`tizi/writer.py`、`pipe.rows` 与 `job.json` 仍与新 `08_store/workbook_v2.json` 双轨并存；
  2. `tizi/job.py` 目前仍达 **1,504 行**，内部同时维护了旧线性 `run_steps()` 与新 `TiziGraphRunner` 两套状态同步逻辑；
  3. `server.py:2903` 仍保留了 `recognize_drawing(body)` 函数及 `/api/drawing/recognize` 路由入口（尽管前端已移除旧第 4 页签），且 `server.py` 中仍有大段 `handle_tizi_get` / `handle_tizi_post` 处理代码未彻底迁入 `tizi/api/routes.py`。
- **实际影响**：双轨状态与大体量 `job.py`/`server.py` 增加了后续维护的心智负担，且每次导出时除生成 `11_exports/` 双轨包外，还会额外写盘一份旧版 `out/result*.xlsx|csv`。

---

### 问题 6：【并发 I/O 优化点】`N6` 并行扇出子任务在每次单实体 Patch 时均触发全量 DAG 重算与整库落盘

- **源码现状与坐标**（`tizi/nodes/n6_visual_revisit.py:158-168` & `tizi/tools/store_patch.py:35-64`）：
  - 当 `N5` 通过 LangGraph `Send` 并发扇出最多 `12` 个 `n6_visual_revisit` 子任务时，每个子任务完成 VLM 读数后会各自调用 `workbook_store_patch`；
  - 在 `workbook_store_patch` 的 `_STORE_PATCH_LOCK` 锁块内，每写完 1 个实体，若触及 `基础库`，就会立即对全表 214 基杆塔执行一次 `foundation_ext.recalc_foundation_links(store)`，并立即调用 `save_store_to_workspace(store, workspace)` 将整个 9 表 `08_store/workbook_v2.json` 全量序列化并原子替换写盘。
- **实际影响**：虽然 `_STORE_PATCH_LOCK` 保证了线程安全不会丢数据，但在单轮 12 个并发重访任务下，会连续触发 **12 次全表 DAG 联动重算 + 12 次整库 JSON 磁盘全量序列化写盘**。若将 `recalc_foundation_links` 与全量落盘延迟到 `N6` 扇出归并结束（即进入下一轮 `N4` 入口处）统一执行 1 次，可显著减少并发磁盘 I/O 抖动。

---

### 问题 7：【验收样本集缺口】真实工程评测目录缺少《基础施工详图》与异院真实图纸，制约 §E 两项核心业务 KPI 实测验收

- **方案设计要求**（§E 量化验收指标）：
  - 指标 2（提资条目完整率）：9 表核心列综合完整率 `≥ 92%`，`CHK-08` 基础砼量覆盖率 `≥ 85%`（`CHK-04 = 100%`）；
  - 指标 6（跨表合规与导出一次通过率）：`CHK-01~08` 一次闭合率 `≥ 7/8`；
  - 指标 8（跨设计院零代码适配率）：包含 `≥ 2` 家异院真实施工图样例集，异院首跑关键字段 `F1 ≥ 0.95`。
- **实测现状**（见 `实现报告.md` §6.2 & §6.3）：
  - 在现有《220kV 龙泉山（提资前期技术预演）》9 份 PDF 上，`golden_micro_f1 = 1.0`、冷启动耗时 `16.807s`（`≤ 25s`）均表现优异；
  - 但由于该预演目录**未放入《基础施工详图》（`doc_role="foundation_detail"`）分册及独立勘察报告**，且 `eval/datasets/` 下目前仅有 `longquanshan_golden.json` 1 套数据集，导致真实工程离线评测中：
    - `overall_core_completeness_pct = 45.43%`（低于 `92%` 目标）；
    - `foundation_models_filled = 12/120 (10%)`（`CHK-08` 未闭合）；
    - `checks_passed = 6/8`（`CHK-04` 与 `CHK-08` 因缺详图分册而安全跳过重访，低于 `7/8` 目标）。
  - 虽然 `tests/tizi/test_full_plan_closure.py` 已用合成 PDF + Mock VLM 验证了 `N4→N5→N6→N4` 代码闭环能力，但真实多设计院、全分册评测集仍待补齐。

---

## 三、分优先级整改建议路线图

| 优先级 | 整改项 | 具体修改位置与动作 | 预计工作量 |
| :---: | :--- | :--- | :---: |
| **P0** | **1. 打通塔型长期记忆读/写闭环** | ① 在 `tizi/nodes/n9_export.py:_promote_confirmed_knowledge()` 中增加对《杆塔明细表》已人工确认行（`is_human_protected`）的遍历，调用 `ctx.memory.promote_tower_param()`；<br>② 在 `tizi/extractors/tower_v2.py`（或 `rules.py`）加载标准塔重库时，调用 `EnterpriseMemory.load_tower_params()` 合并已确认塔型参数。 | 0.5 人日 |
| **P0** | **2. 激活 `vlm_verified` 跨表收敛自动晋升** | 在 `tizi/nodes/n4_validate.py`（当 `round_idx > 0` 重算 `recompute_workbook_checks()` 后）：若 `CHK-08` 或 `CHK-04` 已变为 `ok=True`，扫描对应表内 `prov.method == "vlm_visual_read"` 且 `status == "vlm_pending"` 的单元格，重新调用 `calibrate_confidence(source="vlm_visual_read", chk_corroborated=True, ...)` 将其晋升为 `vlm_verified (0.88~0.93)` 并持久化。 | 0.5 人日 |
| **P1** | **3. 补齐 P0 冲突原文视觉佐证重访（或清理闲置 Prompt）** | 在 `tizi/tools/validator.py` 中，对带 PDF 页码/坐标证据的 P0 冲突生成辅助复核任务，由 `N6` 裁切说明书原图调用 VLM 生成裁决建议写入 `prov.note`（保持 `status="conflict"` 交 `N7` 人工一键采纳）；同时在 `n5_plan_revisit.py` 中明确规则规划与 `revisit_planner_v1.md` 的职责边界。 | 0.5 人日 |
| **P1** | **4. 合并 `N6` 并发写盘与 DAG 重算频次** | 在 `workbook_store_patch` 中增加可选参数 `defer_persist: bool = False`，`N6` 扇出子任务仅在锁内更新内存 Store 并写 `05_vlm_evidence/`，待扇出归并进入 `N4` 时统一执行 1 次 `recalc_foundation_links()` 与 `save_store_to_workspace()`。 | 0.5 人日 |
| **P2** | **5. 清理 `server.py:recognize_drawing` 旁路并收敛 V1 兼容层** | 移除 `server.py` 中已废弃的 `recognize_drawing()` 单图识图旁路；将 `server.py` 中的 `/api/tizi/*` 处理器收拢至 `tizi/api/routes.py`；分批将旧 `test_tizi_*.py` 对 `pipe.rows` / `writer.py` 的断言迁移至 `workbook_v2.json`，完成 `job.py` 瘦身。 | 1.0 人日 |
| **P2** | **6. 扩充全分册与异院 Golden 评测集** | 向 `eval/datasets/` 补充含完整《基础施工详图》（T3）与独立勘察报告的收口工程，以及 `≥ 2` 家异院真实图纸样本，跑通 `eval/run_golden_eval.py` 完成 §E 全部 8 项 KPI 的实测闭环验收。 | 1.0 人日 |
