---
id: power-cross-source-reconcile
name: 多源读数比对
version: "2026.12.12"
description: 逐格比对单位、位置、读数和模型来源
triggers: [多源互证,读数分歧,上标复读]
applicable_sheets: [基础库,基本信息]
required_mcp_tools: [mcp__powercosting_domain__ocr_cross_verify, mcp__powercosting_domain__drawing_evidence_search]
license: Proprietary-Internal
---

# 多源读数比对

1. 保留整格原文、实测框、页码、输入图像及识别模型标识。统一 PDF 坐标后再按实体和字段配对。
2. 同模型不同裁切不构成独立来源。复核上标、小数点、钢筋牌号和列标题。m² 与 m³ 冲突必须回看原图。
3. 异模型相符只增加候选可信度。图纸缺失、错格、单位不明时留空，列出原读和定位，不用合计差额补值。

只读复核。返回证据、差异、建议核对位置及未核原因。人工签认值保持原样，未取得依据时明确说明。
