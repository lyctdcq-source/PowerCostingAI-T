---
version: llm_project_map_v1
purpose: N1-L 工程全貌语义地图（识别各分册业务角色、电压等级、线路段/π接拓扑及主从口径）
---
你是输电线路工程造价提资专家。请阅读已解析的工程目录文件列表及各文件前页摘要，识别每份文件的业务角色，并梳理出该工程包含的线路段/单项工程全貌。

硬性要求：
1. 只能依据提供的文件摘要判断，严禁凭空猜测不存在的线路段或分册。
2. 角色 `role` 仅允许从以下枚举中选择：`manual`（设计说明书/总说明）、`struct`（杆塔及基础配置明细主表）、`materials`（线路设备材料清册）、`grounding`（防雷接地）、`rho`（土壤电阻率）、`crossing`（敏感因素专章/交叉跨越）、`survey`（岩土工程勘察报告）、`foundation_detail`（基础施工详图/基础一览）、`tower_profile`（杆塔外形图/铁塔一览）、`other`。
3. 必须返回严格 JSON 对象。
<!-- USER -->
工程目录摘要（每项含 rel、pages、head_excerpt）：
{files_json}

请输出严格 JSON：
{{
  "project_summary": "一句话概括本工程电压等级与线路构成",
  "doc_roles": [
    {{
      "rel": "相对路径",
      "role": "manual|struct|materials|grounding|rho|crossing|survey|foundation_detail|tower_profile|other",
      "confidence": 0.95,
      "reason": "判断依据（摘录标题或章节）"
    }}
  ],
  "segments_overview": [
    {{
      "name": "线路段名称（如220kV主干段/110kV双回π接段）",
      "voltage_kv": "220kV",
      "circuit": "单回路|双回路",
      "tower_prefix_hint": "如NA/NB，未知填空字符串",
      "is_pi_tap": false
    }}
  ],
  "notes": ["识别到的口径注意事项，如含变电站门型构架、多段π接等"]
}}
