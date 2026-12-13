---
id: power-foundation-variant
name: 基础埋深变体核对
version: "2026.12.12"
description: 按完整型号与埋深核对四腿适用图
triggers: [埋深变体,母图适用,变体详图]
applicable_sheets: [基础库,基础明细表]
required_mcp_tools: [mcp__powercosting_domain__foundation_variant_lookup, mcp__powercosting_domain__drawing_evidence_search]
license: Proprietary-Internal
---

# 基础埋深变体核对

1. 逐腿保留原型号和括号内埋深，先查同一工程同名详图。WK 和 WZ 不通用，禁止把其他埋深的变体当母图。
2. CHK-07 核对四腿与联体基础。CHK-08 和 CHK-10 分别核对本体混凝土与钢筋。母型仅命中时查变体调整表和设计说明。
3. 无明确调整依据禁止按比例缩放或插值。输出受影响塔号、腿位、借用母图的列和需补录的工程量。

只读复核。返回证据、差异、建议核对位置及未核原因。人工签认值保持原样，未取得依据时明确说明。
