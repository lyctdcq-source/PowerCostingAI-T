---
id: power-material-reconcile
name: 材料清册对账
version: "2026.12.12"
description: 核对规格、单位、损耗和材料归属
triggers: [清册对账,材料归属,重复计列]
applicable_sheets: [结构设备材料表,电气设备材料表,光缆设备材料表]
required_mcp_tools: [mcp__powercosting_domain__material_spec_match, mcp__powercosting_domain__quantity_reconcile]
license: Proprietary-Internal
---

# 材料清册对账

1. 按单项工程、名称、规格型号、单位和含损耗口径分组。保留原材料行定位，跨专业同名行只提示核对。
2. CHK-05 检查接地材料镀锌属性。CHK-06 校验单重、计量单位和材料范围。区分净用量、损耗和另计附件。
3. 只有同量纲才换算。材料缺行、未分配、零值和负向调整分别列出。合计不能覆盖清册原数或静默删除重复候选。

只读复核。返回证据、差异、建议核对位置及未核原因。人工签认值保持原样，未取得依据时明确说明。
