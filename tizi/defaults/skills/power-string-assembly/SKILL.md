---
id: power-string-assembly
name: 串型与金具组装核对
version: "2026.12.12"
description: 区分串、组、个和耐张端配置
triggers: [串组换算,串型配置,防振锤]
applicable_sheets: [串型汇总表]
required_mcp_tools: [mcp__powercosting_domain__quantity_reconcile, mcp__powercosting_domain__drawing_evidence_search]
license: Proprietary-Internal
---

# 串型与金具组装核对

1. 分段读取悬垂串、耐张串和跳线串配置，核实相数、回路数、联数、分裂数及特殊跨越段。
2. CHK-13 分开复核串数、耐张组数及防振锤件数。以组装图明示倍率换算，不默认双联翻倍。终端单侧与中间双侧分别核实。
3. 定位型号、数量、单位及图页。无配置依据时输出待核明细，不从全线合计反推各段。

只读复核。返回证据、差异、建议核对位置及未核原因。人工签认值保持原样，未取得依据时明确说明。
