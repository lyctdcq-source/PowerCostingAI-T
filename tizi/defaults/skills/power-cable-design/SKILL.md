---
id: power-cable-design
name: 光缆及附件核对
version: "2026.12.12"
description: 按线路段核实光缆、接续盒和余缆
triggers: [余缆,光缆配置,接续盒,OPGW]
applicable_sheets: [光缆设备材料表]
required_mcp_tools: [mcp__powercosting_domain__material_spec_match, mcp__powercosting_domain__quantity_reconcile]
license: Proprietary-Internal
---

# 光缆及附件核对

1. 按线路段、地线位置和光缆型号分开核实 OPGW、普通地线及其他通信光缆。记录长度单位、回路与配置范围。
2. CHK-15 比较设计长度和地线配置，另列弧垂、接续、引下和余缆。设计清册已含预留时不得再加一次。
3. 接续盒、金具、余缆架按配置图逐项定位，缺数量时禁止按经验间距推算。列示分段差值、缺口及出处。

只读复核。返回证据、差异、建议核对位置及未核原因。人工签认值保持原样，未取得依据时明确说明。
