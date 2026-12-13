---
id: power-geological-survey
name: 逐塔地质分层
version: "2026.12.12"
description: 匹配勘测塔号、土质分层和地下水
triggers: [地质分层,地下水位,钻孔编号]
applicable_sheets: [勘测信息一览表]
required_mcp_tools: [mcp__powercosting_domain__drawing_evidence_search, mcp__powercosting_domain__document_parse_structured]
license: Proprietary-Internal
---

# 逐塔地质分层

1. 优先匹配相同项目、线路段、塔号及勘测阶段。核对钻孔编号、地层顺序和地下水位基准。不得跨段借用同名塔。
2. 区分层厚与层底深度，不混用百分比和米数。施工图分层数据不足时保留缺项。CHK-16 覆盖塔数不能代表地层资料齐全。
3. 输出原报告页码、塔号和缺层原因。涉林类型及地区适用性单独复核，禁止默认套用异省指标。

只读复核。返回证据、差异、建议核对位置及未核原因。人工签认值保持原样，未取得依据时明确说明。
