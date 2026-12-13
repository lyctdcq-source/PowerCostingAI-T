---
id: power-drawing-classifier
name: 图号与版本核对
version: "2026.12.12"
description: 按专业和图号建台账，识别版本冲突
triggers: [图纸版本,图纸分类,图号核验]
applicable_sheets: [基本信息,杆塔明细表]
required_mcp_tools: [mcp__powercosting_domain__drawing_revision_check, mcp__powercosting_domain__document_parse_structured]
license: Proprietary-Internal
---

# 图号与版本核对

1. 按单项工程分开施工图、编制说明、设计变更及参考图。核对图签的图号、版本和日期，文件名只作检索线索。
2. 同图号多版须查设计变更和替代关系，缺明确生效说明时并列原版和新版。禁按文件修改时间、字典序或编号大小选版。
3. 记录每个冲突的专业、图号、页码、版本、受影响表和需重算的列。无图签时标缺依据。

只读复核。返回证据、差异、建议核对位置及未核原因。人工签认值保持原样，未取得依据时明确说明。
