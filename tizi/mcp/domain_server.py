# -*- coding: utf-8 -*-
"""内部标准只读电力造价 MCP Server（powercosting-domain-mcp）。

封装现网四大核心提资造价领域模块（包含 5 个基础工具和 8 个专业只读工具，严禁任何写操作副作用）：
1. quota_library.py  -> quota_lookup_base_price, quota_lookup_loss_rate
2. price_library.py  -> price_calc_comparable（13%/3% 含除税防混算换算）
3. domain_kg.py      -> kg_calc_unit_weight（导地线/型钢理论线密度与单重校核）
4. tizi/aux_rules.py -> aux_rules_get（云南 2021 征地清理费/勘测规则与 CHK-01~17 跨表校验释义）

支持两种运行形态：
- 进程内零拷贝直调（<50ms）：`get_domain_mcp_server().call_tool(name, arguments)`
- 标准 JSON-RPC 2.0 stdio MCP Server：`python -m tizi.mcp.domain_server --stdio`
"""
from __future__ import annotations

import argparse
import copy
import json
import hashlib
import math
import os
import re
import sys
import threading
from pathlib import Path
from typing import Any, Callable, Optional

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

# 独立 --stdio 模式运行于精简 Python 3.11 环境时，避免 tizi/__init__.py 级联导入 job/pipeline（不涉 MCP 域）
if "tizi" not in sys.modules:
    try:
        import tizi as _tizi_pkg  # noqa: F401
    except (ModuleNotFoundError, SyntaxError):
        import types as _types
        _pkg = _types.ModuleType("tizi")
        _pkg.__path__ = [str(_REPO_ROOT / "tizi")]
        _pkg.__package__ = "tizi"
        sys.modules["tizi"] = _pkg

import domain_kg  # noqa: E402
import price_library  # noqa: E402
import quota_library  # noqa: E402
from tizi.aux_rules import DEFAULT_AUX_RULES_PATH, load_aux_rules  # noqa: E402

SERVER_NAME = "powercosting-domain-mcp"
SERVER_ID = "powercosting_domain"
SERVER_VERSION = "1.0.0"
MCP_PROTOCOL_VERSION = "2025-11-25"

READ_ONLY_ANNOTATIONS: dict[str, Any] = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}

# 权威跨表校验规则 CHK-01 ~ CHK-17 释义目录（对齐 tizi/pipeline.py L2200-4192）
CHK_RULES_CATALOG: dict[str, dict[str, Any]] = {
    "CHK-01": {
        "code": "CHK-01",
        "name": "杆塔总基数跨表闭环",
        "sheets": ["杆塔明细表", "基本信息"],
        "rule": "剔除门型构架后，逐基杆塔总数（及分单项工程基数）须与说明书/清册基准一致。",
        "source": "tizi/pipeline.py (CHK-01)",
    },
    "CHK-02": {
        "code": "CHK-02",
        "name": "分段亘长与总亘长闭环",
        "sheets": ["杆塔明细表", "基本信息"],
        "rule": "各耐张段/档距累加分段亘长与基本信息线路总亘长在允许容差内闭合。",
        "source": "tizi/pipeline.py (CHK-02)",
    },
    "CHK-03": {
        "code": "CHK-03",
        "name": "角钢塔耗钢量跨表守恒",
        "sheets": ["杆塔明细表", "结构设备材料表"],
        "rule": "《杆塔明细表》角钢塔逐基单重汇总与《结构设备材料表》角钢塔总量核对。",
        "source": "tizi/pipeline.py (CHK-03)",
    },
    "CHK-04": {
        "code": "CHK-04",
        "name": "钢管杆耗钢量跨表守恒",
        "sheets": ["杆塔明细表", "结构设备材料表"],
        "rule": "《杆塔明细表》钢管杆逐基重量汇总与《结构设备材料表》钢管杆总量核对。",
        "source": "tizi/pipeline.py (CHK-04)",
    },
    "CHK-05": {
        "code": "CHK-05",
        "name": "接地装置镀锌材料总重",
        "sheets": ["杆塔明细表", "电气设备材料表"],
        "rule": "严格剔除非镀锌接地项（柔性接地模块/生态成套接地等），校核镀锌接地钢材总重与塔基数。",
        "source": "tizi/pipeline.py (CHK-05)",
    },
    "CHK-06": {
        "code": "CHK-06",
        "name": "清册三表投射、单位换算与行级单重自校",
        "sheets": ["结构设备材料表", "电气设备材料表", "光缆设备材料表"],
        "rule": "校核结构表分工程合计等于总量、三大材料表单位换算及电气/光缆行级单重（unit_wt_anomaly 容差 2%）。",
        "source": "tizi/pipeline.py (CHK-06)",
    },
    "CHK-07": {
        "code": "CHK-07",
        "name": "塔型与基础四腿物理完整性校验",
        "sheets": ["杆塔明细表", "基础明细表"],
        "rule": "零容差核查每基铁塔四腿（A/B/C/D）基础配置完整性，复核异常腿数与人工签认状态。",
        "source": "tizi/pipeline.py (CHK-07)",
    },
    "CHK-08": {
        "code": "CHK-08",
        "name": "基础本体混凝土跨表守恒",
        "sheets": ["基础库", "基础明细表", "结构设备材料表"],
        "rule": "基础库+基础明细表本体及附加砼（含锯齿砼独立建账防重复扣减）vs 结构设备材料表 R11 基准。",
        "source": "tizi/pipeline.py (CHK-08)",
    },
    "CHK-09": {
        "code": "CHK-09",
        "name": "地脚螺栓总重跨表守恒",
        "sheets": ["杆塔明细表", "结构设备材料表"],
        "rule": "《杆塔明细表》地脚螺栓逐基合计 vs 《结构设备材料表》R10 地脚螺栓基准。",
        "source": "tizi/pipeline.py (CHK-09)",
    },
    "CHK-10": {
        "code": "CHK-10",
        "name": "基础本体钢筋跨表守恒",
        "sheets": ["基础库", "基础明细表", "结构设备材料表"],
        "rule": "基础本体 HPB300/HRB400/HRB500 钢筋汇总 vs 结构表 R08（及 R07+R08 双基准防护板重复计材价）。",
        "source": "tizi/pipeline.py (CHK-10)",
    },
    "CHK-11": {
        "code": "CHK-11",
        "name": "基础护壁混凝土跨表守恒",
        "sheets": ["基础明细表", "结构设备材料表"],
        "rule": "有筋护壁混凝土汇总与结构材料表对应项守恒，严禁护壁腿为空时静默跳过漏提。",
        "source": "tizi/pipeline.py (CHK-11)",
    },
    "CHK-12": {
        "code": "CHK-12",
        "name": "地形比例横向闭合校验",
        "sheets": ["基本信息"],
        "rule": "按单项工程三块地形比例逐项校验（仅填 7 类非平地地形），合计 ≤ 100%（余数为平地）。",
        "source": "tizi/pipeline.py (CHK-12)",
    },
    "CHK-13": {
        "code": "CHK-13",
        "name": "串型与防振锤双源对账及串/组/个防翻倍校验",
        "sheets": ["串型汇总表", "电气设备材料表", "杆塔明细表"],
        "rule": "核对绝缘子串型汇总与电气杆塔明细表/清册数量，防止防振锤按相/串翻倍错计及双联耐张组数错配。",
        "source": "tizi/pipeline.py (CHK-13)",
    },
    "CHK-14": {
        "code": "CHK-14",
        "name": "电气导线设计长度与基本信息闭合",
        "sheets": ["电气设备材料表", "基本信息"],
        "rule": "排除普通地线（JLB/GJ/LBGJ）及防混架共塔双回重复翻倍，核对导线长度比值、分裂数与回路配置。",
        "source": "tizi/pipeline.py (CHK-14)",
    },
    "CHK-15": {
        "code": "CHK-15",
        "name": "OPGW 光缆设计长度与基本信息地线配置闭合",
        "sheets": ["光缆设备材料表", "基本信息"],
        "rule": "严格剔除导引光缆，核对 OPGW 设计长度与地线路径及芯数（短线 <3km 放宽上限至 1.45 或 +0.6km）。配置 OPGW 而设计用量为零时阻断，以运行结果 required_for_export 为准。",
        "source": "tizi/pipeline.py (CHK-15)",
    },
    "CHK-16": {
        "code": "CHK-16",
        "name": "勘测塔号覆盖、土质阶段互斥与云南2021占地核查",
        "sheets": ["勘测信息一览表", "杆塔明细表"],
        "rule": "核查塔号覆盖、土质互斥、永久占地量纲与云南 2021 分阶段占地上限，施工图按表7.1，缺参待核。",
        "source": "tizi/pipeline.py (CHK-16)",
    },
    "CHK-17": {
        "code": "CHK-17",
        "name": "剩余六表母版下拉枚举与基础库三选一互斥校验",
        "sheets": ["串型汇总表", "基础库", "勘测信息一览表", "结构设备材料表", "电气设备材料表", "光缆设备材料表"],
        "rule": "扫描剩余六表母版全部下拉枚举合法性，及基础库原状土/重力式/灌注桩三选一尺寸组严格互斥。",
        "source": "tizi/pipeline.py (CHK-17)",
    },
}


class DomainMcpServer:
    """内部标准只读电力造价 MCP Server（13 个只读工具，零写副作用，毫秒级缓存加速）。"""

    def __init__(
        self,
        *,
        repo_root: Optional[Path | str] = None,
        runtime_dir: Optional[Path | str] = None,
        domain_dir: Optional[Path | str] = None,
        aux_rules_path: Optional[Path | str] = None,
    ) -> None:
        self.repo_root = Path(repo_root).resolve() if repo_root else _REPO_ROOT
        self.runtime_dir = Path(runtime_dir).resolve() if runtime_dir else (self.repo_root / "runtime")
        self.domain_dir = Path(domain_dir).resolve() if domain_dir else (self.repo_root / "domain_knowledge")
        self.aux_rules_path = Path(aux_rules_path).resolve() if aux_rules_path else DEFAULT_AUX_RULES_PATH

        self._lock = threading.RLock()
        self._kg_cache: Optional[domain_kg.DomainKnowledge] = None
        self._kg_signature = None
        self._rules_cache: Optional[tuple[tuple[int, int], dict[str, Any]]] = None
        self._prices_cache: Optional[tuple[int, list[dict[str, Any]], dict[str, list[int]], dict[str, Any]]] = None

        self._tool_defs: list[dict[str, Any]] = self._build_tool_defs()
        self._handlers: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
            "quota_lookup_base_price": self._tool_quota_lookup_base_price,
            "quota_lookup_loss_rate": self._tool_quota_lookup_loss_rate,
            "price_calc_comparable": self._tool_price_calc_comparable,
            "kg_calc_unit_weight": self._tool_kg_calc_unit_weight,
            "aux_rules_get": self._tool_aux_rules_get,
        }

        from tizi.mcp.engineering import TOOLS, definitions
        self._handlers.update({name: item[0] for name, item in TOOLS.items()})
        self._tool_defs.extend(definitions(READ_ONLY_ANNOTATIONS))

    # ------------------------------------------------------------------ 公共 MCP 协议入口
    def list_tools(self) -> list[dict[str, Any]]:
        """返回符合 MCP tools/list 规范的 13 个只读工具定义（全部 readOnlyHint=True）。"""
        return copy.deepcopy(self._tool_defs)

    def call_tool(self, name: str, arguments: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        """进程内零开销直调指定工具，返回带出处 provenance 的结构化字典。"""
        if name not in self._handlers:
            raise KeyError(f"powercosting-domain-mcp 未知只读工具：{name}")
        args = dict(arguments or {})
        result = self._handlers[name](args)
        provenance = result.setdefault("provenance", {})
        if name == "aux_rules_get":
            provenance["rules_source"] = ("builtin_fallback" if not self.aux_rules_path.is_file() else
                                          "default" if self.aux_rules_path == DEFAULT_AUX_RULES_PATH else "project")
            provenance["rules_file"] = self.aux_rules_path.name
            provenance["rules_digest"] = hashlib.sha256(
                json.dumps(result.get("rules"), ensure_ascii=False, sort_keys=True, default=str).encode()
            ).hexdigest()[:16]
            if result.get("section") == "yunnan_2021":
                result["applies_to"] = {"region": "云南", "施工图预算": "表7.1", "可研初设": "表1.1"}
        provenance["tool"] = name
        provenance["destination"] = "reference_only"
        provenance.setdefault("version", SERVER_VERSION)
        result.setdefault("found", bool(result.get("matched", result.get("ok", result.get("rules")))))
        return result

    def handle_jsonrpc(self, message: dict[str, Any]) -> Optional[dict[str, Any]]:
        """处理单条 JSON-RPC 2.0 请求（供 stdio 与进程内传输复用）。"""
        method = str(message.get("method") or "")
        req_id = message.get("id")
        params = message.get("params") if isinstance(message.get("params"), dict) else {}

        # 通知消息无 id，不返回响应
        if req_id is None and method.startswith("notifications/"):
            return None

        try:
            if method == "initialize":
                result: Any = {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                }
            elif method == "ping":
                result = {"status": "ok"}
            elif method == "tools/list":
                result = {"tools": self.list_tools()}
            elif method == "tools/call":
                tool_name = str(params.get("name") or "")
                tool_args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
                payload = self.call_tool(tool_name, tool_args)
                result = {
                    "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
                    "structuredContent": payload,
                    "isError": False,
                }
            else:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Method not found: {method}"},
                }
            return {"jsonrpc": "2.0", "id": req_id, "result": result}
        except KeyError as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": str(exc)},
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32000, "message": f"{type(exc).__name__}: {exc}"},
            }

    # ------------------------------------------------------------------ 内部只读缓存加载器
    def _get_kg(self) -> domain_kg.DomainKnowledge:
        with self._lock:
            signature = tuple((f.name, f.stat().st_mtime_ns) for f in sorted(self.domain_dir.glob("*.json")))
            if self._kg_cache is None or signature != self._kg_signature:
                self._kg_cache = domain_kg.DomainKnowledge(self.domain_dir)
                self._kg_signature = signature
                self._kg_cache.version_digest = hashlib.sha256(
                    json.dumps(self._kg_cache.params, sort_keys=True).encode()
                ).hexdigest()[:16]
            return self._kg_cache

    def _get_effective_quota_rules(self) -> dict[str, Any]:
        """只读加载 domain_knowledge/price_rules.json 并叠加 runtime/quota_library.json 启用版本。"""
        rules_file = self.domain_dir / "price_rules.json"
        quota_file = self.runtime_dir / "quota_library.json"
        m1 = rules_file.stat().st_mtime_ns if rules_file.is_file() else 0
        m2 = quota_file.stat().st_mtime_ns if quota_file.is_file() else 0
        key = (m1, m2)
        with self._lock:
            if self._rules_cache is not None and self._rules_cache[0] == key:
                return self._rules_cache[1]
            raw_rules = json.loads(rules_file.read_text(encoding="utf-8")) if rules_file.is_file() else {
                "version": "0.0.0",
                "loss_rates": {},
                "base_prices": {},
            }
            if quota_file.is_file():
                store = quota_library.QuotaStore(quota_file)
                effective = store.apply(raw_rules)
                for version in store.load()["versions"]:
                    if not version.get("active"):
                        continue
                    edition = version["edition"]
                    blocks = ([effective["base_prices"][edition]] if version["kind"] == "materials"
                              else [effective["loss_rates"][edition][book] for book in version["data"]])
                    for block in blocks:
                        block.update(library_id=str(version["id"]), region=version.get("region", ""))
            else:
                effective = raw_rules
            self._rules_cache = (key, effective)
            return effective

    def _get_price_library_data(self) -> tuple[list[dict[str, Any]], dict[str, list[int]], dict[str, Any]]:
        """只读加载 runtime/price_library.json 并缓存召回倒排索引。"""
        pfile = self.runtime_dir / "price_library.json"
        mtime = pfile.stat().st_mtime_ns if pfile.is_file() else -1
        with self._lock:
            if self._prices_cache is not None and self._prices_cache[0] == mtime:
                return self._prices_cache[1], self._prices_cache[2], self._prices_cache[3]
            prices: list[dict[str, Any]] = []
            meta: dict[str, Any] = {"file": str(pfile), "exists": pfile.is_file(), "versions": []}
            if pfile.is_file():
                try:
                    saved = json.loads(pfile.read_text(encoding="utf-8"))
                    if isinstance(saved, dict):
                        prices = list(saved.get("prices") or [])
                        meta["versions"] = list(saved.get("versions") or [])
                except (OSError, ValueError):
                    prices = []
            postings = price_library.build_recall_index(prices)
            self._prices_cache = (mtime, prices, postings, meta)
            return prices, postings, meta

    # ------------------------------------------------------------------ 5 个高频只读领域工具实现
    def _tool_quota_lookup_base_price(self, args: dict[str, Any]) -> dict[str, Any]:
        return self._lookup_quota(args, "base_prices")

    def _tool_quota_lookup_loss_rate(self, args: dict[str, Any]) -> dict[str, Any]:
        return self._lookup_quota(args, "loss_rates")

    def _lookup_quota(self, args: dict[str, Any], kind: str) -> dict[str, Any]:
        """只列匹配项。未指定版次时跨版本检索，绝不隐式选用最新版。"""
        rules = self._get_effective_quota_rules()
        editions = rules.get(kind) or {}
        loss = kind == "loss_rates"
        edition = str(args.get("edition") or "").strip()
        library_id = str(args.get("library_id") or "").strip()
        region = str(args.get("region") or "").strip().removesuffix("省")
        book = str(args.get("book") or "").strip()
        keyword = str(args.get("material_type") or args.get("keyword") or "").strip()
        category = str(args.get("category") or "").strip()
        code = str(args.get("code") or "").strip().upper()
        spec = str(args.get("spec") or "").strip()
        unit = str(args.get("unit") or "").strip()
        tokens = f"{keyword} {spec}".lower().split()
        limit = max(1, min(100, int(args.get("limit") or 20)))
        hits = []
        total = 0
        for year, data in sorted(editions.items()):
            if edition and edition != year:
                continue
            for title, block in (data.items() if loss else [("", data)]):
                lid = str(block.get("library_id") or "builtin")
                area = str(block.get("region") or "").removesuffix("省")
                if (library_id and library_id != lid) or (region and area and area != region):
                    continue
                if loss and book and book not in title:
                    continue
                source = block.get("source") or f"{year}版定额 {title}"
                rows = block.get("items" if loss else "materials") or []
                total += len(rows)
                for index, row in enumerate(rows):
                    if loss:
                        cat = str(row.get("category") or "")
                        pattern = row.get("match")
                        exempt = row.get("exclude")
                        query = f"{keyword} {spec}".strip()
                        if not query or (exempt and re.search(exempt, query, re.I)):
                            continue
                        if pattern and re.search(pattern, query, re.I):
                            mode = "regex"
                        elif cat and (query.lower() in cat.lower() or cat.lower() in query.lower()):
                            mode = "category"
                        else:
                            continue
                        if row.get("range") is None:
                            continue
                        hit = dict(book=title, category=cat, range_pct=row["range"], unit="%", match_mode=mode)
                    else:
                        if not (code or category or tokens) or not isinstance(row, (list, tuple)) or len(row) < 5:
                            continue
                        cid, name, base, price, cat = row[:5]
                        if (code and code != str(cid).upper()) or (category and category not in str(cat)):
                            continue
                        if unit and unit != base:
                            continue
                        if not all(token in f"{cid} {name} {cat}".lower() for token in tokens):
                            continue
                        hit = dict(code=cid, name=name, unit=base, price=price, category=cat)
                    hits.append(dict(hit, edition=year, library_id=lid, region=area, source=source,
                                     evidence_id=f"{kind}:{lid}:{year}:{title}:{index}"))
        return {
            "edition": edition, "available_editions": sorted(editions), "total_in_edition": total,
            "material_type": keyword, "book_filter": book, "matched": len(hits), "items": hits[:limit],
            "requires_confirmation": len(hits) != 1 or not edition,
            "provenance": {"library": "quota_library", "version": str(rules.get("version") or ""),
                           "source": "定额施工操作损耗率" if loss else "定额典型材料价格表",
                           "edition": edition, "region": region, "library_id": library_id},
        }

    @staticmethod
    def _normalize_tax_caliber(raw: Any, *, allow_default: Optional[str] = None) -> tuple[Optional[str], str]:
        """规范化税口径别名：'不含税'/'除税'/'未税' -> '除税'，含'含税' -> '含税'；非法值拒算绝不静默反转。"""
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            if allow_default is not None:
                return allow_default, ""
            return None, "税口径为空（须明确为“含税”或“除税/不含税”）"
        if isinstance(raw, bool):
            return None, f"非法税口径：{raw!r}"
        if isinstance(raw, (int, float)):
            val = float(raw)
            if val < 0:
                return None, f"非法数值税口径：{raw!r}"
            return ("含税" if val > 0 else "除税"), ""
        s = re.sub(r"\s+", "", str(raw))
        if any(k in s for k in ("不含税", "除税", "未税", "不含增值税", "除增值税")):
            return "除税", ""
        if "含税" in s or "含增值税" in s:
            return "含税", ""
        return None, f"无法识别的税口径：{raw!r}（仅接受含税/除税/不含税/未税，禁止静默换算）"

    @staticmethod
    def _normalize_tax_rate_pct(raw: Any) -> tuple[Optional[float], str]:
        """规范化税率为百分数（如 0.13 -> 13.0、'13%' -> 13.0、13 -> 13.0）。"""
        if raw is None or isinstance(raw, bool):
            return None, ""
        s = str(raw).strip()
        if not s:
            return None, ""
        has_pct = s.endswith("%") or s.endswith("％")
        num_str = s.rstrip("%％").replace(",", "").strip()
        try:
            val = float(num_str)
        except ValueError:
            return None, ""
        if not math.isfinite(val) or val <= 0 or val >= 100:
            return None, ""
        if not has_pct and 0 < val < 1:
            pct = round(val * 100.0, 6)
            return pct, f"小数税率 {raw} 归一为 {pct:g}%"
        return val, ""

    def _tool_price_calc_comparable(self, args: dict[str, Any]) -> dict[str, Any]:
        cost_unit = str(args.get("cost_unit") or "").strip()
        cost_tax, cost_tax_err = self._normalize_tax_caliber(
            args.get("cost_tax"),
            allow_default="除税" if ("cost_tax" not in args or args.get("cost_tax") is None) else None,
        )
        if cost_tax is None:
            return {
                "ok": False,
                "comparable_price": None,
                "cost_unit": cost_unit,
                "cost_tax": str(args.get("cost_tax") or ""),
                "steps": "",
                "reason": cost_tax_err,
                "provenance": {"library": "price_library", "file": "runtime/price_library.json"},
            }

        entry = args.get("entry") if isinstance(args.get("entry"), dict) else None
        entry_id = str(args.get("entry_id") or "").strip()
        if entry is None and entry_id:
            prices, _, _ = self._get_price_library_data()
            entries = [e for e in prices if str(e.get("code") or "") == entry_id
                       and all(not args.get(k) or e.get(k) == args[k] for k in ("region", "period", "spec"))]
            if len(entries) > 1:
                return {"ok": False, "reason": "信息价同码多条，请指定地区、期次和规格",
                        "items": [price_library.candidate_brief(e) for e in entries[:20]]}
            entry = entries[0] if entries else None

        if entry is None:
            return {
                "ok": False,
                "comparable_price": None,
                "cost_unit": cost_unit,
                "cost_tax": cost_tax,
                "steps": "",
                "reason": f"未找到信息价条目：{entry_id or '未提供 entry/entry_id'}",
                "provenance": {"library": "price_library", "file": "runtime/price_library.json"},
            }

        entry_tax, entry_tax_err = self._normalize_tax_caliber(entry.get("tax"), allow_default=None)
        if entry_tax is None:
            return {
                "ok": False,
                "comparable_price": None,
                "cost_unit": cost_unit or str(entry.get("unit") or ""),
                "cost_tax": cost_tax,
                "steps": "",
                "reason": f"信息价条目 {entry_tax_err}，严禁静默透传不同税口径价格",
                "entry": price_library.candidate_brief(entry),
                "provenance": {
                    "library": "price_library",
                    "source": entry.get("source") or "runtime/price_library.json",
                    "row": entry.get("row") or entry.get("page"),
                    "tax": entry.get("tax") or "",
                },
            }

        raw_rate = entry.get("tax_rate") if entry.get("tax_rate") not in (None, "") else args.get("tax_rate")
        norm_rate, rate_note = self._normalize_tax_rate_pct(raw_rate)
        cross_tax = entry_tax != cost_tax
        if cross_tax and norm_rate is None:
            return {
                "ok": False,
                "comparable_price": None,
                "cost_unit": cost_unit or str(entry.get("unit") or ""),
                "cost_tax": cost_tax,
                "steps": "",
                "reason": (
                    f"跨税口径换算（信息价{entry_tax} → 造价{cost_tax}）缺少有效税率 tax_rate，"
                    "请明确税率（常规材料/设备 13%，商品混凝土 3%），严禁静默透传或默认套用 13%"
                ),
                "entry": price_library.candidate_brief(entry),
                "provenance": {
                    "library": "price_library",
                    "source": entry.get("source") or "runtime/price_library.json",
                    "row": entry.get("row") or entry.get("page"),
                    "tax": entry_tax,
                    "tax_rate": raw_rate,
                },
            }

        if not math.isfinite(domain_kg.number(entry.get("price")) or 0):
            return {"ok": False, "reason": "无效单价"}
        norm_entry = dict(entry)
        norm_entry["tax"] = entry_tax
        if norm_rate is not None:
            norm_entry["tax_rate"] = norm_rate

        target_unit = cost_unit or str(norm_entry.get("unit") or "")
        value, steps, why = price_library.comparable_price(norm_entry, target_unit, cost_tax)
        if rate_note and steps:
            steps = f"{steps}（{rate_note}）"
        return {
            "ok": value is not None,
            "comparable_price": round(value, 4) if value is not None else None,
            "cost_unit": target_unit,
            "cost_tax": cost_tax,
            "steps": steps,
            "reason": why,
            "entry": price_library.candidate_brief(norm_entry),
            "provenance": {
                "library": "price_library",
                "source": norm_entry.get("source") or ("runtime/price_library.json" if entry_id else "输入单价"),
                "row": norm_entry.get("row") or norm_entry.get("page"),
                "period": norm_entry.get("period") or "",
                "region": norm_entry.get("region") or "",
                "tax": entry_tax,
                "tax_rate_pct": norm_rate,
                "tax_rate_note": rate_note,
                "basis": norm_entry.get("basis") or "",
            },
        }

    def _tool_kg_calc_unit_weight(self, args: dict[str, Any]) -> dict[str, Any]:
        kg = self._get_kg()
        item_a = args.get("item_a") if isinstance(args.get("item_a"), dict) else None
        item_b = args.get("item_b") if isinstance(args.get("item_b"), dict) else None

        def normalize(item):
            qty = domain_kg.item_qty(item)
            if qty is None:
                qty = domain_kg.number(item.get("qty"))
            if qty is not None and (qty < 0 or not math.isfinite(qty)):
                qty = None
            return {"name": domain_kg.item_name(item), "spec": domain_kg.item_spec(item),
                    "quantity": qty, "unit": domain_kg.item_unit(item)}

        primary = normalize(item_a if item_a is not None else args)
        lm = kg.linear_mass(primary)
        pm = kg.piece_mass(primary)
        secondary = normalize(item_b) if item_b is not None else normalize({
            **primary, "quantity": args.get("compare_qty"), "unit": args.get("compare_unit")
        })
        qcheck = kg.quantity_check(primary, secondary) if secondary["quantity"] is not None else None
        qty_val = primary["quantity"]
        ukind, ufactor = domain_kg.unit_kind(primary["unit"])
        basis = lm if ukind == "length" else pm if ukind == "count" else None
        mass = (basis or {}).get("range")
        total_kg = total_t = None
        if qty_val is None:
            reason = "未提供有效数量，不能合计"
        elif not ukind:
            reason = "缺少单位或单位未知，不能合计"
        elif ukind == "mass":
            reason = "仅作质量单位换算，未复算单重"
            total_kg = [round(qty_val * ufactor, 4)] * 2
        elif not mass:
            reason = "规格或单重依据未取得，不能合计"
        else:
            reason = ""
            total_kg = [round(v * qty_val * ufactor, 4) for v in mass]
        if total_kg is not None:
            total_t = [round(v / 1000, 8) for v in total_kg]

        knowledge_refs: list[dict[str, Any]] = []
        steps: list[str] = []
        for block in (lm, pm, qcheck):
            if isinstance(block, dict):
                steps.extend(block.get("steps") or [])
                for ref in block.get("knowledge") or []:
                    if ref not in knowledge_refs:
                        knowledge_refs.append(ref)

        if total_kg is not None:
            steps.append(f"{qty_val:g}{primary['unit']} × {ufactor:g} × {mass or 1} = {total_kg} kg")
        return {
            "found": bool(mass or (not ukind and any((b or {}).get("range") for b in (lm, pm)))),
            "input": primary, "reason": reason,
            "linear_mass": lm,
            "piece_mass": pm,
            "quantity_check": qcheck,
            "calculated_total_kg": total_kg,
            "calculated_total_t": total_t,
            "steps": steps,
            "provenance": {
                "library": "domain_kg",
                "file": "domain_knowledge/parameters.json",
                "knowledge_refs": knowledge_refs,
                "version": kg.version_digest,
            },
        }

    def _tool_aux_rules_get(self, args: dict[str, Any]) -> dict[str, Any]:
        rules = load_aux_rules(self.aux_rules_path)
        section = str(args.get("section") or "all").strip()
        chk_code = str(args.get("chk_code") or "").strip().upper()
        voltage_level = str(args.get("voltage_level") or "").strip()

        if chk_code:
            hit = CHK_RULES_CATALOG.get(chk_code)
            return {
                "version": str(rules.get("version") or ""),
                "section": "chk_rules",
                "chk_code": chk_code,
                "found": hit is not None,
                "rules": copy.deepcopy(hit or {}),
                "provenance": {
                    "library": "tizi.pipeline",
                    "file": "tizi/pipeline.py",
                    "clause": chk_code,
                    "version": str(rules.get("version") or ""),
                },
            }

        if section == "chk_rules":
            return {
                "version": str(rules.get("version") or ""),
                "section": "chk_rules",
                "count": len(CHK_RULES_CATALOG),
                "rules": copy.deepcopy(CHK_RULES_CATALOG),
                "provenance": {
                    "library": "tizi.pipeline",
                    "file": "tizi/pipeline.py",
                    "clause": "CHK-01~CHK-17",
                    "version": str(rules.get("version") or ""),
                },
            }

        if section == "yunnan_2021":
            yn = copy.deepcopy(rules.get("yunnan_2021") or {})
            if voltage_level:
                yn["filtered_voltage"] = {
                    "voltage_level": voltage_level,
                    "table_1_1_permanent_ref_mu": (yn.get("table_1_1_permanent_ref_mu") or {}).get(voltage_level),
                    "table_2_1_temp_mu": (yn.get("table_2_1_temp_mu") or {}).get(voltage_level),
                    "table_2_2_conductor_mu_per_site": (
                        (yn.get("table_2_2_pulling_field_mu") or {}).get("conductor_mu_per_site") or {}
                    ).get(voltage_level),
                }
            return {
                "version": str(rules.get("version") or ""),
                "section": "yunnan_2021",
                "rules": yn,
                "provenance": {
                    "library": "tizi.aux_rules",
                    "file": self.aux_rules_path.name,
                    "version": str(yn.get("version") or rules.get("version") or ""),
                    "standard": "《云南省输变电工程建设场地征用及清理费建设预算编制与计算规定（2021年版）》",
                },
            }

        if section in ("", "all"):
            payload = copy.deepcopy(rules)
            payload["chk_rules"] = copy.deepcopy(CHK_RULES_CATALOG)
            return {
                "version": str(rules.get("version") or ""),
                "section": "all",
                "rules": payload,
                "provenance": {
                    "library": "tizi.aux_rules",
                    "file": self.aux_rules_path.name,
                    "version": str(rules.get("version") or ""),
                },
            }

        section_data = copy.deepcopy(rules.get(section))
        return {
            "version": str(rules.get("version") or ""),
            "section": section,
            "found": section_data is not None,
            "rules": section_data if section_data is not None else {},
            "available_sections": sorted(set(rules.keys()) | {"chk_rules"}),
            "provenance": {
                "library": "tizi.aux_rules",
                "file": self.aux_rules_path.name,
                "version": str(rules.get("version") or ""),
            },
        }

    # ------------------------------------------------------------------ 5 个高频只读工具 JSON Schema 定义
    @staticmethod
    def _build_tool_defs() -> list[dict[str, Any]]:
        return [
            {
                "name": "quota_lookup_base_price",
                "description": "只读查询电力建设工程预算定额典型材料基准价（按关键词、编码、分类或版本检索，返回含出处的基准价列表）。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "keyword": {"type": "string", "description": "材料名称/规格/分类关键词"},
                        "unit": {"type": "string"},
                        "code": {"type": "string", "description": "定额材料编码，如 C01020100"},
                        "category": {"type": "string", "description": "材料分类，如 钢材及金属制品"},
                        "edition": {"type": "string", "description": "定额版本年份，如 2025"},
                        "library_id": {"type": "string"},
                        "region": {"type": "string"},
                        "spec": {"type": "string"},
                        "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                    },
                },
                "annotations": dict(READ_ONLY_ANNOTATIONS),
            },
            {
                "name": "quota_lookup_loss_rate",
                "description": "只读查询定额三册（电气/架空线路/电缆线路）施工操作损耗率及适用区间（用于防重复计损耗核对）。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "material_type": {"type": "string", "description": "材料名称或规格，如 导线/金具/光缆/YJV"},
                        "edition": {"type": "string", "description": "定额版本年份，如 2025"},
                        "library_id": {"type": "string"},
                        "region": {"type": "string"},
                        "spec": {"type": "string"},
                        "book": {"type": "string", "description": "定额册别：电气 / 架空线路 / 电缆线路"},
                    },
                },
                "annotations": dict(READ_ONLY_ANNOTATIONS),
            },
            {
                "name": "price_calc_comparable",
                "description": "只读将信息价条目按含/除税口径、构成系数与同量纲单位换算为可比单价并输出完整算式与出处（缺少税率严禁静默换算）。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "region": {"type": "string"},
                        "period": {"type": "string"},
                        "spec": {"type": "string"},
                        "tax_rate": {"type": ["number", "string"]},
                        "entry_id": {"type": "string", "description": "信息价条目 code，如 B01R00003"},
                        "entry": {"type": "object", "description": "直接传入的信息价条目字典"},
                        "cost_unit": {"type": "string", "description": "造价侧计量单位"},
                        "cost_tax": {"type": "string", "description": "造价侧税口径：除税 或 含税"},
                    },
                },
                "annotations": dict(READ_ONLY_ANNOTATIONS),
            },
            {
                "name": "kg_calc_unit_weight",
                "description": "只读计算导地线/母排/角钢/钢管/电缆支架理论线密度或单套重，并支持 kg↔t / m↔km 数量换算校核。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string", "description": "物资名称"},
                        "spec": {"type": "string", "description": "规格型号"},
                        "qty": {"type": "number", "description": "主侧数量"},
                        "unit": {"type": "string", "description": "主侧单位"},
                        "compare_qty": {"type": "number", "description": "对比侧数量（可选）"},
                        "compare_unit": {"type": "string", "description": "对比侧单位（可选）"},
                        "item_a": {"type": "object", "description": "双侧核对 A 条目（可选）"},
                        "item_b": {"type": "object", "description": "双侧核对 B 条目（可选）"},
                    },
                },
                "annotations": dict(READ_ONLY_ANNOTATIONS),
            },
            {
                "name": "aux_rules_get",
                "description": "只读查询热加载提资辅助规则（串型/勘测/基础/材料税率/云南2021征地清理费指标及 CHK-01~17 跨表校验规则释义）。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "section": {
                            "type": "string",
                            "description": "分段名：strings / survey / foundation / materials / yunnan_2021 / attachments_dict / chk_rules / all",
                        },
                        "chk_code": {"type": "string", "description": "单独查询某项跨表校验规则，如 CHK-08"},
                        "voltage_level": {"type": "string", "description": "按电压等级过滤云南 2021 指标，如 220kV"},
                    },
                },
                "annotations": dict(READ_ONLY_ANNOTATIONS),
            },
        ]


_DEFAULT_DOMAIN_SERVER: Optional[DomainMcpServer] = None
_DEFAULT_LOCK = threading.Lock()


def get_domain_mcp_server() -> DomainMcpServer:
    global _DEFAULT_DOMAIN_SERVER
    with _DEFAULT_LOCK:
        if _DEFAULT_DOMAIN_SERVER is None:
            _DEFAULT_DOMAIN_SERVER = DomainMcpServer()
        return _DEFAULT_DOMAIN_SERVER


def serve_stdio(server: Optional[DomainMcpServer] = None) -> None:
    """标准 JSON-RPC 2.0 换行分帧 stdio 服务循环。"""
    srv = server or get_domain_mcp_server()
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            resp = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": "Parse error"},
            }
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
            continue
        if not isinstance(msg, dict):
            continue
        reply = srv.handle_jsonrpc(msg)
        if reply is not None:
            sys.stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
            sys.stdout.flush()


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="PowerCostingAI 内部只读电力造价 MCP Server")
    parser.add_argument("--stdio", "--mcp-stdio", action="store_true", dest="stdio", help="以 JSON-RPC 2.0 stdio 模式运行")
    args = parser.parse_args(argv)
    if args.stdio:
        serve_stdio()
        return 0
    # 默认输出工具清单摘要
    srv = get_domain_mcp_server()
    print(json.dumps({"server": SERVER_NAME, "tools": [t["name"] for t in srv.list_tools()]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
