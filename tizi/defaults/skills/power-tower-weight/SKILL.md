---
id: power-tower-weight
name: 杆塔重量匹配
version: "2026.12.12"
description: 逐基匹配塔型、呼高、接腿及重量表
triggers: [塔重匹配,角钢塔,钢管杆,呼称高]
applicable_sheets: [杆塔明细表]
required_mcp_tools: [mcp__powercosting_domain__tower_weight_lookup, mcp__powercosting_domain__drawing_evidence_search]
license: Proprietary-Internal
---

# 杆塔重量匹配

1. 按项目、塔型、呼称高和接腿组合检索批准的杆塔重量表，校对图号版本与塔材统计范围。全高不能代替呼称高。
2. CHK-03 核对角钢塔，CHK-04 单列钢管杆。核实紧固件、接腿、附件及地脚螺栓是否已含，防止重复计重。
3. 仅唯一匹配且单位明确时给出吨数候选、原单位和换算式。冲突或缺重列出塔号及缺少条件，禁止按全线差额平摊。

4. 扫描件调用 tower_weight_lookup 的 drawing_grid 模式，逐页核验表头单位、同列呼高和重量。钢管杆按构件表 kg 换算 t，保留原始单元格坐标。区间耗钢只作参考，禁止内插为单基全重。
5. 同型号不同呼高逐基核对。缺档、跨档或现值不符时列出塔号、原值与图面依据，禁止按型号批量套用。

只读复核。返回证据、差异、建议核对位置及未核原因。人工签认值保持原样，未取得依据时明确说明。
