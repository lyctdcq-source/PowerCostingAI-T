# -*- coding: utf-8 -*-
"""符合 agentskills.io 开放标准的 SKILL.md 三阶段渐进式披露加载器。

核心设计：
- Stage 1 发现（`list_skills()`）：仅解析每个技能包 `SKILL.md` 顶部 YAML Frontmatter
  （`id`, `name`, `version`, `description`, `triggers`, `applicable_sheets`, `required_mcp_tools`），
  严格执行单技能摘要 `<= 100 Tokens` 预算守卫，绝不加载正文或参考文档；
- Stage 2 按需加载（`load_skill_body(skill_id)`）：仅在命中业务意图时读取 `SKILL.md` 正文 SOP；
- Stage 3 懒加载参考（`load_reference(skill_id, ref_name)`）：按需读取 `references/*.md|*.json`，
  强制路径防穿越（阻断 `..` / 绝对路径 / 越界符号链接）；
- 零 `.py` 硬守卫：扫描与加载阶段递归校验技能目录，严禁存在任何 `.py`/`.pyi` 文件
  （100% 遵守 `build_secure.py` 打包零 `.py` 红线），发现即拒绝加载并告警；
- 支持自定义技能目录与热重载（新增省级/新版定额技能包无需修改主程序代码）。
"""
from __future__ import annotations

import logging
import hashlib
import math
import os
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

logger = logging.getLogger(__name__)

DEFAULT_SKILLS_DIR = Path(__file__).resolve().parent.parent / "defaults" / "skills"
MAX_STAGE1_TOKENS = 100
MAX_DESCRIPTION_CHARS = 1024
SKILL_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
ALLOWED_REF_EXTS: frozenset[str] = frozenset({".md", ".json"})
FORBIDDEN_CODE_EXTS: frozenset[str] = frozenset({".py", ".pyi", ".pyc", ".pyo"})

_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]")
_ASCII_WORD_RE = re.compile(r"[A-Za-z0-9_./-]+")


class SkillError(Exception):
    """技能加载基础异常。"""


class SkillSecurityError(SkillError):
    """安全红线违规异常（包含禁止的 `.py` 文件、路径穿越或非法扩展名）。"""


class SkillNotFoundError(SkillError, KeyError):
    """未找到指定技能或参考文档。"""


class SkillValidationError(SkillError, ValueError):
    """Frontmatter 字段或 Stage 1 Token 预算校验失败。"""


def estimate_tokens(text: str) -> int:
    """保守估算中英文混合文本的 Token 数（用于严格守卫 Stage 1 `<= 100 Tokens` 预算）。

    估算口径（偏严格上界，兼容 GPT / Claude / Qwen 词表）：
    - 每个汉字计 1.0 Token（主流模型实际约 0.5~0.8 Token，按 1.0 估算留足安全余量）；
    - 每个英文/数字词按 `ceil(len(word) / 4)` 计 Token；
    - 其余非空白标点按 0.5 Token 计。
    """
    s = str(text or "").strip()
    if not s:
        return 0
    cjk_count = len(_CJK_CHAR_RE.findall(s))
    no_cjk = _CJK_CHAR_RE.sub(" ", s)
    ascii_tokens = sum(max(1, math.ceil(len(m.group(0)) / 4.0)) for m in _ASCII_WORD_RE.finditer(no_cjk))
    rest = _ASCII_WORD_RE.sub("", no_cjk)
    punct_count = len(re.sub(r"\s+", "", rest))
    return int(math.ceil(cjk_count + ascii_tokens + punct_count * 0.5))


def audit_skills_dir_no_py(root_dir: str | os.PathLike) -> list[str]:
    """递归检查目录是否存在违禁 `.py`/`.pyi` 文件，返回违规相对路径列表。"""
    base = Path(root_dir)
    if not base.exists():
        return []
    violations: list[str] = []
    for p in base.rglob("*"):
        if p.is_file() and p.suffix.lower() in FORBIDDEN_CODE_EXTS:
            try:
                violations.append(str(p.relative_to(base)).replace("\\", "/"))
            except ValueError:
                violations.append(str(p))
    return sorted(violations)


def _read_frontmatter_only(skill_md: Path) -> dict[str, Any]:
    """仅读取 `SKILL.md` 顶部的 YAML Frontmatter（绝不将整篇正文读入 Stage 1 内存）。"""
    fm_lines: list[str] = []
    with open(skill_md, "r", encoding="utf-8-sig") as fh:
        first = fh.readline()
        if first.strip() != "---":
            raise SkillValidationError(f"{skill_md} 缺少标准 YAML Frontmatter 起始分隔符 `---`")
        for line in fh:
            if line.strip() == "---":
                break
            fm_lines.append(line)
            if len(fm_lines) > 120:
                raise SkillValidationError(f"{skill_md} Frontmatter 超过 120 行上限")
        else:
            raise SkillValidationError(f"{skill_md} 缺少 YAML Frontmatter 结束分隔符 `---`")

    loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
    data = yaml.load("".join(fm_lines), Loader=loader)
    if not isinstance(data, dict):
        raise SkillValidationError(f"{skill_md} Frontmatter 必须为 YAML 映射对象")
    return data


def _read_body_only(skill_md: Path) -> str:
    """按需读取 `SKILL.md` 正文（跳过顶部 YAML Frontmatter）。"""
    with open(skill_md, "r", encoding="utf-8-sig") as fh:
        raw = fh.read()
    lines = raw.splitlines()
    if lines and lines[0].strip() == "---":
        for i in range(1, len(lines)):
            if lines[i].strip() == "---":
                return "\n".join(lines[i + 1 :]).strip()
    return raw.strip()


@dataclass(frozen=True)
class SkillSummary:
    """Stage 1 发现阶段轻量技能摘要元数据（不含正文与参考资料）。"""

    id: str
    name: str
    version: str
    description: str
    triggers: tuple[str, ...] = ()
    applicable_sheets: tuple[str, ...] = ()
    required_mcp_tools: tuple[str, ...] = ()
    license: str = "Proprietary-Internal"
    summary_text: str = ""
    summary_tokens: int = 0
    skill_dir: str = ""
    references: tuple[str, ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "version": self.version,
            "description": self.description,
            "triggers": list(self.triggers),
            "applicable_sheets": list(self.applicable_sheets),
            "required_mcp_tools": list(self.required_mcp_tools),
            "license": self.license,
            "summary_text": self.summary_text,
            "summary_tokens": self.summary_tokens,
            "references": list(self.references),
        }


# 兼容设计文档 4.3 命名别名
SkillHeader = SkillSummary


def _build_stage1_summary_text(
    skill_id: str,
    name: str,
    description: str,
    triggers: list[str],
    applicable_sheets: list[str],
) -> str:
    """构造注入系统提示词的 Stage 1 发现摘要（单技能严格 <= 100 Tokens）。"""
    parts = [f"[{skill_id}] {name}: {description}"]
    if triggers:
        parts.append("触发:" + "/".join(triggers[:6]))
    if applicable_sheets:
        parts.append("表:" + "/".join(applicable_sheets[:6]))
    return " | ".join(parts)


def _get_skills_integration_flags() -> tuple[bool, int]:
    """读取 `rules.aux_20261208.yaml` `integrations` 开关，返回 `(enabled, max_stage1_tokens)`。"""
    try:
        from ..aux_rules import load_aux_rules
        integ = (load_aux_rules() or {}).get("integrations") or {}
        if not isinstance(integ, dict):
            return True, MAX_STAGE1_TOKENS
        skills_cfg = integ.get("skills") if isinstance(integ.get("skills"), dict) else {}
        enabled = bool(integ.get("enable_skill_md", True)) and bool(skills_cfg.get("enabled", True))
        raw_limit = skills_cfg.get("max_discovery_tokens_per_skill")
        limit = int(raw_limit) if raw_limit is not None and int(raw_limit) > 0 else MAX_STAGE1_TOKENS
        return enabled, limit
    except Exception:  # noqa: BLE001
        return True, MAX_STAGE1_TOKENS


class SkillCatalog:
    """`agentskills.io` 开放标准三阶段渐进式披露技能目录与热加载管理器。"""

    def __init__(
        self,
        skills_dir: str | os.PathLike | None = None,
        *,
        extra_dirs: list[str | os.PathLike] | None = None,
        max_stage1_tokens: int | None = None,
        auto_reload: bool = True,
    ) -> None:
        self._lock = threading.RLock()
        self._explicit_max_tokens: int | None = int(max_stage1_tokens) if max_stage1_tokens is not None else None
        _, default_limit = _get_skills_integration_flags()
        self.max_stage1_tokens = self._explicit_max_tokens if self._explicit_max_tokens is not None else default_limit
        self.auto_reload = bool(auto_reload)
        self._dirs: list[Path] = []
        primary = Path(skills_dir) if skills_dir is not None else DEFAULT_SKILLS_DIR
        self._dirs.append(primary)
        for d in extra_dirs or []:
            p = Path(d)
            if p not in self._dirs:
                self._dirs.append(p)

        self._skills: dict[str, SkillSummary] = {}
        self._rejected: dict[str, dict[str, Any]] = {}
        self._dir_signature: tuple[Any, ...] = ()
        self.reload()

    @property
    def skills_dirs(self) -> list[Path]:
        with self._lock:
            return list(self._dirs)

    @property
    def rejected_skills(self) -> dict[str, dict[str, Any]]:
        """返回因安全红线（如含 `.py` 文件）或 Token 超预算被拒载的技能诊断记录。"""
        with self._lock:
            return dict(self._rejected)

    def add_skills_dir(self, path: str | os.PathLike) -> None:
        """热挂载自定义/省级/新版定额技能目录（0 行主代码改动扩展）。"""
        p = Path(path)
        with self._lock:
            if p not in self._dirs:
                self._dirs.append(p)
            self.reload()

    def _compute_dir_signature(self) -> tuple[Any, ...]:
        sig: list[Any] = []
        for root in self._dirs:
            if not root.is_dir():
                sig.append((str(root), False))
                continue
            entries: list[tuple[str, int]] = []
            try:
                for child in sorted(root.iterdir()):
                    if not child.is_dir() or child.name.startswith("."):
                        continue
                    sk_md = child / "SKILL.md"
                    mtime = sk_md.stat().st_mtime_ns if sk_md.is_file() else 0
                    # 同时纳入目录自身 mtime，感知新增/删除文件（包括违禁 .py 注入）
                    dir_mtime = child.stat().st_mtime_ns
                    entries.append((child.name, mtime ^ dir_mtime))
            except OSError:
                pass
            sig.append((str(root.resolve()), True, tuple(entries)))
        return tuple(sig)

    def _maybe_auto_reload(self) -> None:
        if not self.auto_reload:
            return
        cur_sig = self._compute_dir_signature()
        if cur_sig != self._dir_signature:
            self.reload()

    def _scan_one_skill_dir(self, skill_dir: Path) -> SkillSummary | None:
        dir_key = skill_dir.name
        # 1. 零 .py 硬守卫（最高优先级，扫描整个技能目录树）
        py_files = audit_skills_dir_no_py(skill_dir)
        if py_files:
            msg = f"安全拦截：技能目录 {skill_dir} 含违禁 Python 文件 {py_files}，已拒绝加载（违反 build_secure.py 零 .py 红线）。"
            logger.warning(msg)
            self._rejected[dir_key] = {
                "skill_id": dir_key,
                "skill_dir": str(skill_dir),
                "reason": "forbidden_py_file",
                "files": py_files,
                "message": msg,
            }
            return None

        skill_md = skill_dir / "SKILL.md"
        if not skill_md.is_file():
            return None

        # 2. Stage 1：仅解析 YAML Frontmatter
        try:
            fm = _read_frontmatter_only(skill_md)
        except Exception as exc:  # noqa: BLE001
            msg = f"技能 {dir_key} Frontmatter 解析失败：{exc}"
            logger.warning(msg)
            self._rejected[dir_key] = {
                "skill_id": dir_key,
                "skill_dir": str(skill_dir),
                "reason": "invalid_frontmatter",
                "message": msg,
            }
            return None

        skill_id = str(fm.get("id") or fm.get("name") or dir_key).strip()
        name = str(fm.get("name") or skill_id).strip()
        version = str(fm.get("version") or "1.0.0").strip()
        description = str(fm.get("description") or "").strip()

        if not SKILL_ID_RE.match(skill_id):
            msg = f"技能 ID `{skill_id}` 不符合 agentskills.io 命名规范 (`^[a-z0-9][a-z0-9-]{{0,63}}$`)。"
            logger.warning(msg)
            self._rejected[skill_id] = {
                "skill_id": skill_id,
                "skill_dir": str(skill_dir),
                "reason": "invalid_skill_id",
                "message": msg,
            }
            return None

        if not description or len(description) > MAX_DESCRIPTION_CHARS:
            msg = f"技能 `{skill_id}` description 为空或超过 {MAX_DESCRIPTION_CHARS} 字符。"
            logger.warning(msg)
            self._rejected[skill_id] = {
                "skill_id": skill_id,
                "skill_dir": str(skill_dir),
                "reason": "invalid_description",
                "message": msg,
            }
            return None

        def _str_tuple(v: Any) -> tuple[str, ...]:
            if isinstance(v, (list, tuple)):
                return tuple(str(x).strip() for x in v if str(x).strip())
            if isinstance(v, str) and v.strip():
                return (v.strip(),)
            return ()

        triggers = _str_tuple(fm.get("triggers"))
        applicable_sheets = _str_tuple(fm.get("applicable_sheets"))
        required_mcp_tools = _str_tuple(fm.get("required_mcp_tools") or fm.get("allowed-tools"))
        lic = str(fm.get("license") or "Proprietary-Internal").strip()

        summary_text = _build_stage1_summary_text(
            skill_id,
            name,
            description,
            list(triggers),
            list(applicable_sheets),
        )
        tokens = estimate_tokens(summary_text)
        if tokens > self.max_stage1_tokens:
            msg = (
                f"技能 `{skill_id}` Stage 1 发现摘要超预算（{tokens} > {self.max_stage1_tokens} Tokens），已拒绝加载。"
            )
            logger.warning(msg)
            self._rejected[skill_id] = {
                "skill_id": skill_id,
                "skill_dir": str(skill_dir),
                "reason": "stage1_token_budget_exceeded",
                "tokens": tokens,
                "limit": self.max_stage1_tokens,
                "message": msg,
            }
            return None

        # 仅枚举 references 文件名清单（不读文件内容）
        ref_names: list[str] = []
        refs_dir = skill_dir / "references"
        if refs_dir.is_dir():
            for rp in sorted(refs_dir.iterdir()):
                if rp.is_file() and rp.suffix.lower() in ALLOWED_REF_EXTS:
                    ref_names.append(rp.name)

        meta_extra = fm.get("metadata") if isinstance(fm.get("metadata"), dict) else {}
        return SkillSummary(
            id=skill_id,
            name=name,
            version=version,
            description=description,
            triggers=triggers,
            applicable_sheets=applicable_sheets,
            required_mcp_tools=required_mcp_tools,
            license=lic,
            summary_text=summary_text,
            summary_tokens=tokens,
            skill_dir=str(skill_dir.resolve()),
            references=tuple(ref_names),
            metadata=meta_extra,
        )

    def reload(self) -> list[SkillSummary]:
        """重新扫描全部技能目录（支持热加载新增技能包）。"""
        with self._lock:
            self._skills.clear()
            self._rejected.clear()
            for root in self._dirs:
                if not root.is_dir():
                    continue
                for child in sorted(root.iterdir()):
                    if not child.is_dir() or child.name.startswith("."):
                        continue
                    summary = self._scan_one_skill_dir(child)
                    if summary is not None:
                        # 后挂载的自定义目录可热覆盖同 ID 内置技能
                        self._skills[summary.id] = summary
            self._dir_signature = self._compute_dir_signature()
            return list(self._skills.values())

    # ---- Stage 1: 发现 ----
    def list_skills(self) -> list[SkillSummary]:
        """Stage 1 发现：返回全部合法技能的 Frontmatter 摘要清单（受 integrations.skills 开关与 Token 预算控制）。"""
        with self._lock:
            enabled, cfg_limit = _get_skills_integration_flags()
            if not enabled:
                return []
            if self._explicit_max_tokens is None and cfg_limit != self.max_stage1_tokens:
                self.max_stage1_tokens = cfg_limit
                self.reload()
            else:
                self._maybe_auto_reload()
            return list(self._skills.values())

    def get_skill_summary(self, skill_id: str) -> SkillSummary:
        with self._lock:
            self._maybe_auto_reload()
            if skill_id in self._rejected:
                rej = self._rejected[skill_id]
                if rej.get("reason") == "forbidden_py_file":
                    raise SkillSecurityError(rej.get("message", f"技能 {skill_id} 触发零 .py 安全守卫"))
                raise SkillValidationError(rej.get("message", f"技能 {skill_id} 校验未通过"))
            if skill_id not in self._skills:
                raise SkillNotFoundError(f"未找到技能：{skill_id}")
            return self._skills[skill_id]

    def build_discovery_prompt(self) -> str:
        """构建低 Token 占用的 Stage 1 系统提示词索引块。"""
        skills = self.list_skills()
        if not skills:
            return ""
        lines = ["可用电力造价专业技能（按需激活）："]
        for sk in skills:
            lines.append(f"- {sk.summary_text}")
        return "\n".join(lines)

    def match_skills(self, query: str, *, sheet: str = "", region: str = "", design_stage: str = "") -> list[SkillSummary]:
        return _rank_skills(self.list_skills(), query, sheet, [], region, design_stage)

    # ---- Stage 2: 按需加载正文 SOP ----
    def load_skill_body(self, skill_id: str) -> str:
        """Stage 2 按需加载：读取指定技能 `SKILL.md` 正文 SOP（加载前复核零 `.py` 守卫）。"""
        with self._lock:
            summary = self.get_skill_summary(skill_id)
            sdir = Path(summary.skill_dir)
            py_files = audit_skills_dir_no_py(sdir)
            if py_files:
                raise SkillSecurityError(
                    f"安全拦截：技能 `{skill_id}` 目录在运行期检测到违禁 Python 文件 {py_files}，拒绝加载。"
                )
            skill_md = sdir / "SKILL.md"
            if not skill_md.is_file():
                raise SkillNotFoundError(f"技能 `{skill_id}` 缺少 SKILL.md")
            return _read_body_only(skill_md)

    # 兼容设计文档 4.3 别名
    def activate(self, skill_id: str) -> str:
        return self.load_skill_body(skill_id)

    # ---- Stage 3: 懒加载参考资料（防路径穿越） ----
    def list_references(self, skill_id: str) -> list[str]:
        summary = self.get_skill_summary(skill_id)
        return list(summary.references)

    def load_reference(self, skill_id: str, ref_name: str) -> str:
        """Stage 3 懒加载参考：安全读取 `references/*.md|*.json`（严格路径防穿越 + 扩展名白名单）。"""
        with self._lock:
            summary = self.get_skill_summary(skill_id)
            sdir = Path(summary.skill_dir)
            py_files = audit_skills_dir_no_py(sdir)
            if py_files:
                raise SkillSecurityError(
                    f"安全拦截：技能 `{skill_id}` 目录检测到违禁 Python 文件 {py_files}，拒绝读取参考文档。"
                )

            raw_name = str(ref_name or "").strip()
            if not raw_name or "\x00" in raw_name:
                raise SkillSecurityError("参考文档路径非法或为空")
            # 显式阻断绝对路径、盘符、反斜杠与父目录穿越
            if raw_name.startswith(("/", "\\")) or ":" in raw_name:
                raise SkillSecurityError(f"拒绝绝对路径或盘符访问：{raw_name}")
            norm_parts = Path(raw_name.replace("\\", "/")).parts
            if any(part in ("..", "") for part in norm_parts):
                raise SkillSecurityError(f"检测到路径穿越尝试：{raw_name}")

            refs_root = (sdir / "references").resolve()
            if not refs_root.is_dir():
                raise SkillNotFoundError(f"技能 `{skill_id}` 不存在 references 目录")

            target = (refs_root / Path(*norm_parts)).resolve()
            try:
                target.relative_to(refs_root)
            except ValueError as exc:
                raise SkillSecurityError(f"参考路径越出 references 沙箱目录：{raw_name}") from exc

            if target.suffix.lower() in FORBIDDEN_CODE_EXTS or target.suffix.lower() not in ALLOWED_REF_EXTS:
                raise SkillSecurityError(
                    f"参考文档扩展名不被允许（仅限 .md/.json）：{target.name}"
                )
            if not target.is_file():
                raise SkillNotFoundError(f"技能 `{skill_id}` 未找到参考文档：{raw_name}")

            with open(target, "r", encoding="utf-8-sig") as fh:
                return fh.read()

    # 兼容设计文档 4.3 别名
    def read_reference(self, skill_id: str, rel_path: str) -> str:
        return self.load_reference(skill_id, rel_path)


# 兼容设计文档 4.3 类名别名
SkillDiscoveryIndex = SkillCatalog
SkillLoader = SkillCatalog

_CATALOG_LOCK = threading.RLock()
_DEFAULT_CATALOG: SkillCatalog | None = None


def get_skill_catalog(skills_dir: str | os.PathLike | None = None) -> SkillCatalog:
    """获取技能目录实例：未传 `skills_dir` 时返回默认全局单例，传入自定义目录时返回独立热加载实例。"""
    global _DEFAULT_CATALOG
    if skills_dir is not None:
        return SkillCatalog(skills_dir=skills_dir)
    with _CATALOG_LOCK:
        if _DEFAULT_CATALOG is None:
            _DEFAULT_CATALOG = SkillCatalog(skills_dir=DEFAULT_SKILLS_DIR)
        return _DEFAULT_CATALOG


def project_scope(store) -> dict[str, str]:
    """仅使用各工程一致的口径，不把第一行地区或阶段当作全项目默认值。"""
    rows = (store.get_sheet("基本信息") or {}).get("rows") or [] if store else []
    result = {}
    for field, col in (("region", "省份和地区"), ("design_stage", "设计阶段"),
                       ("edition", "定额版本"), ("library_id", "定额库ID")):
        values = {str((r.get("out") or {}).get(col) or "").strip() for r in rows}
        if len(values) > 1:
            result[field] = "混合"
        elif values and "" not in values:
            result[field] = values.pop()
    return result


def _rank_skills(skills, query, sheet, codes, region, design_stage):
    q = str(query or "").lower()
    codes = list(dict.fromkeys([str(c).upper() for c in codes] + re.findall(r"CHK-\d{2}", q.upper())))
    scored = []
    for sk in skills:
        if sk.id == "yunnan-land-acquisition-2021":
            if region and region not in ("云南", "云南省"):
                continue
            if not region and "云南" not in q:
                continue
            if design_stage and not re.search("施工图|施设|初步设计|初设|可研|可行性研究", design_stage):
                continue
            if not design_stage and "云南" not in q:
                continue
            if "CHK-16" not in codes and not any(k in q for k in ("征地", "占地", "青苗", "土质", "云南2021", "林木", "勘测")):
                continue
        score = sum(2 for trig in sk.triggers if trig.lower() in q)
        if sheet and sheet in sk.applicable_sheets:
            score += 3
        if sk.id in q or sk.name in q:
            score += 5
        if sk.id == "power-line-tizi-audit" and codes:
            score += 6
        if sk.id == "foundation-detail-reconcile" and any(k in q for k in ("基础详图", "hrb", "hpb", "钢筋", "砼")):
            score += 4
        if sk.id == "power-quota-price-mapping" and any(k in q for k in ("定额", "含税", "除税", "损耗", "单重", "线密度")):
            score += 4
        relevant = {
            "foundation-detail-reconcile": {"CHK-07", "CHK-08", "CHK-09", "CHK-10", "CHK-11"},
            "power-quota-price-mapping": {"CHK-06", "CHK-14", "CHK-15"},
            "yunnan-land-acquisition-2021": {"CHK-16"},
        }.get(sk.id, set())
        # 先展示原有校验总规，再按本轮异常补入专项规程。显式专业词优先。
        specialty = {
            "power-tower-weight": {"CHK-03", "CHK-04"},
            "power-foundation-variant": {"CHK-07", "CHK-08", "CHK-10"},
            "power-material-reconcile": {"CHK-05", "CHK-06", "CHK-14"},
            "power-geological-survey": {"CHK-16"},
            "power-string-assembly": {"CHK-13"},
            "power-cable-design": {"CHK-15"},
        }.get(sk.id, set())
        if specialty.intersection(codes):
            score += 5
        for i, code in enumerate(codes):
            if code in relevant:
                score += 15 + len(codes) - i
                break
        if score:
            scored.append((score, sk))
    return [sk for _, sk in sorted(scored, key=lambda pair: (-pair[0], pair[1].id))]


def build_skill_context_for_prompt(
    query_text: str = "", *, sheet_name: str = "", chk_codes: list[str] | None = None,
    max_active_skills: int = 2, max_body_chars: int = 2400, catalog: SkillCatalog | None = None,
    region: str = "", design_stage: str = "", available_tools=None,
) -> dict[str, Any]:
    """按适用范围选取一次，正文和引用合计严格遵守字符预算。"""
    cat = catalog or get_skill_catalog()
    skills = cat.list_skills()
    ranked = _rank_skills(skills, query_text, sheet_name, chk_codes or [], region, design_stage)
    budget = max(0, int(max_body_chars))
    chosen = ranked[:max(0, int(max_active_skills))]
    parts, meta = [], []
    skipped = {s.id: ("数量预算" if s in ranked else "范围或触发条件不符") for s in skills if s not in chosen}
    for sk in chosen:
        try:
            body = cat.load_skill_body(sk.id).strip()
            refs = []
            for name in sk.references:
                if name.endswith(".md"):
                    text = cat.load_reference(sk.id, name)
                    for line in text.splitlines():
                        if any(code in line for code in chk_codes or []) or any(
                            term in line and term in query_text for term in ("根开", "永久占地", "税率", "损耗", "钢筋", "单重", "HRB500")
                        ):
                            refs.append((name, line))
        except (OSError, ValueError, SkillSecurityError, SkillNotFoundError, SkillValidationError):
            skipped[sk.id] = "正文或引用不可用"
            continue
        header = f"### [已激活领域技能 SOP] {sk.name} ({sk.id} v{sk.version})"
        block = header
        limit = (budget - 2 * len(chosen)) // len(chosen)
        selected_refs = []
        for name, line in refs:
            if len(block) + len(line) + len(name) + 4 <= limit // 2:
                block += f"\n[{name}] {line}"
                selected_refs.append({"name": name, "quote": line})
        for line in body.splitlines():
            if line.strip() and len(block) + len(line) + 1 <= limit:
                block += "\n" + line
        if block == header:
            skipped[sk.id] = "字符预算不足"
            continue
        parts.append(block)
        tools = list(sk.required_mcp_tools)
        meta.append({
            "id": sk.id, "name": sk.name, "version": sk.version,
            "body_sha256": hashlib.sha256(body.encode()).hexdigest(),
            "prompt_sha256": hashlib.sha256(block.encode()).hexdigest(),
            "references": list(sk.references), "reference_segments": selected_refs,
            "required_mcp_tools": tools,
            "available_mcp_tools": [t for t in tools if t in available_tools] if available_tools is not None else None,
        })
    prompt = "\n\n".join(parts)
    return {"prompt_block": prompt, "stage1_count": len(skills), "matched_skills": meta,
            "matched_skill_ids": [m["id"] for m in meta], "skipped": skipped,
            "prompt_chars": len(prompt), "estimated_tokens": estimate_tokens(prompt)}


def review_weight_rows(store, edits=None):
    """对单重异常行按设计用量复算，仅返回只读提示。编辑预览只看受影响的行。"""
    from ..mcp import get_mcp_bridge

    changes = {}
    for edit in edits or []:
        key = (edit["sheet"], edit["row_idx"])
        changes.setdefault(key, {})[edit["col_key"]] = edit["new_value"]
    reviews = []
    for sheet in ("电气设备材料表", "光缆设备材料表"):
        for index, row in enumerate((store.get_sheet(sheet) or {}).get("rows") or []):
            check = row.get("unit_wt_check") or {}
            if not check.get("checked") or check.get("ok") is not False:
                continue
            if edits is not None and (sheet, index) not in changes:
                continue
            out = {**row["out"], **changes.get((sheet, index), {})}
            args = {"name": out.get("材料名称"), "spec": out.get("规格型号"),
                    "qty": out.get("设计用量（不含损耗）"), "unit": out.get("单位")}
            review = {"code": "CHK-06", "evidence_id": f"CHK-06:{sheet}:{index}", "sheet": sheet,
                      "row_idx": index, "input": args, "called": False, "destination": "reference_only",
                      "observed_unit_kg": out.get("单重（kg）"), "status": "skipped"}
            reviews.append(review)
            missing = [k for k, v in args.items() if v in (None, "")]
            if missing:
                review["reason"] = "缺少 " + ", ".join(missing)
                continue
            try:
                bridge = get_mcp_bridge()
                review["called"] = True
                result = bridge.call_tool("mcp__powercosting_domain__kg_calc_unit_weight", args, offline_mode=True)
                data = result.data if result.ok and isinstance(result.data, dict) else {}
                bounds = data.get("calculated_total_kg")
                prov = data.get("provenance") or {}
                if not (data.get("found") and bounds and prov.get("knowledge_refs") and float(args["qty"]) > 0):
                    review["reason"] = data.get("reason") or "单重依据未取得"
                    continue
                review.update(status="reference", provenance=prov, steps=data.get("steps"), reference_total_kg=bounds)
                observed = review["observed_unit_kg"]
                if isinstance(observed, (int, float)):
                    total = round(float(args["qty"]) * observed, 4)
                    review.update(drawing_total_kg=total, in_range=bounds[0] <= total <= bounds[1])
            except Exception:
                review["reason"] = "单重依据未取得"
    return reviews
