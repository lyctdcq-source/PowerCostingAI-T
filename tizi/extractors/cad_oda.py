# -*- coding: utf-8 -*-
"""本机 ODA File Converter 探测与 DWG→DXF 无头转码适配器（严格合规隔离层）。

法务与架构红线：
1. 严格遵守 ODA Community User Agreement：严禁捆绑或随安装包再分发 ODAFileConverter.exe 及其 DLL；
2. 严禁引入、链接或调用 GPLv3 强传染的 LibreDWG；
3. 仅探测用户自行从 ODA 官网免费下载安装的本机 CLI，并通过 CREATE_NO_WINDOW 无头子进程转码；
4. 本机未安装 ODA 时优雅返回结构化降级指引（available=False），绝不抛未捕获异常阻塞提资主流程。
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

ODA_GUIDE_URL = "https://www.opendesign.com/guestfiles/oda_file_converter"
ODA_ENV_VARS: tuple[str, ...] = ("ODA_FILE_CONVERTER_PATH", "POWERCOST_ODA_PATH")
SUPPORTED_TARGET_VERSIONS: tuple[str, ...] = (
    "ACAD9",
    "ACAD10",
    "ACAD12",
    "ACAD14",
    "ACAD2000",
    "ACAD2004",
    "ACAD2007",
    "ACAD2010",
    "ACAD2013",
    "ACAD2018",
)
_FALLBACK_SUGGESTION = (
    "您也可以在 AutoCAD / 中望CAD / 浩辰CAD 中将 .dwg 另存为 .dxf（推荐 ACAD2018 ASCII DXF）"
    "或导出为矢量 .pdf 后重新导入提资模块。"
)
_VERSION_RE = re.compile(r"ODAFileConverter[_\s\-vV]*(\d+(?:\.\d+)*)", re.IGNORECASE)
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)


def _resolve_oda_exe(candidate: str | os.PathLike | None) -> str:
    """将用户输入或探测路径解析为实际存在的 ODAFileConverter 可执行文件绝对路径。"""
    if not candidate:
        return ""
    raw = str(candidate).strip().strip('"').strip("'")
    if not raw:
        return ""
    p = Path(raw)
    if p.is_file():
        return str(p.resolve())
    if p.is_dir():
        for name in ("ODAFileConverter.exe", "ODAFileConverter"):
            exe = p / name
            if exe.is_file():
                return str(exe.resolve())
    return ""


def _extract_version_from_path(exe_path: str) -> str:
    m = _VERSION_RE.search(str(exe_path or ""))
    if m:
        return m.group(1)
    return ""


def _probe_windows_registry() -> list[tuple[str, str]]:
    """安全探测 Windows 注册表 Uninstall 项中的 ODA File Converter 安装位置。"""
    if os.name != "nt":
        return []
    try:
        import winreg  # type: ignore
    except ImportError:
        return []

    found: list[tuple[str, str]] = []
    reg_roots = (
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    )
    for root_hive, sub_path in reg_roots:
        try:
            key = winreg.OpenKey(root_hive, sub_path)
        except OSError:
            continue
        try:
            count = winreg.QueryInfoKey(key)[0]
            for idx in range(count):
                try:
                    sub_name = winreg.EnumKey(key, idx)
                    sub_key = winreg.OpenKey(key, sub_name)
                except OSError:
                    continue
                try:
                    display_name = ""
                    try:
                        display_name = str(winreg.QueryValueEx(sub_key, "DisplayName")[0] or "")
                    except OSError:
                        pass
                    if "oda" not in display_name.lower() or "converter" not in display_name.lower():
                        continue
                    version = ""
                    try:
                        version = str(winreg.QueryValueEx(sub_key, "DisplayVersion")[0] or "").strip()
                    except OSError:
                        pass
                    for val_name in ("InstallLocation", "DisplayIcon"):
                        try:
                            val = str(winreg.QueryValueEx(sub_key, val_name)[0] or "").strip()
                        except OSError:
                            continue
                        if not val:
                            continue
                        cleaned = val.split(",")[0].strip().strip('"')
                        exe = _resolve_oda_exe(cleaned)
                        if exe:
                            found.append((exe, version or _extract_version_from_path(exe)))
                            break
                finally:
                    winreg.CloseKey(sub_key)
        finally:
            winreg.CloseKey(key)
    return found


def _probe_common_windows_dirs() -> list[str]:
    """扫描 Windows 常见 ODA 安装目录（不执行任何文件写入或联网）。"""
    roots: list[Path] = []
    for env_k in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        v = os.environ.get(env_k)
        if v:
            roots.append(Path(v))
    for fixed in (Path(r"C:\Program Files"), Path(r"C:\Program Files (x86)")):
        if fixed not in roots:
            roots.append(fixed)

    hits: list[str] = []
    seen: set[str] = set()
    for base in roots:
        oda_root = base / "ODA"
        if not oda_root.is_dir():
            continue
        try:
            subdirs = sorted(oda_root.glob("ODAFileConverter*"), reverse=True)
        except OSError:
            continue
        for sd in subdirs:
            exe = _resolve_oda_exe(sd)
            if exe and exe.lower() not in seen:
                seen.add(exe.lower())
                hits.append(exe)
    return hits


def detect_local_oda_converter(custom_path: str = "") -> dict[str, Any]:
    """按优先级自动探测本机用户自行安装的 ODAFileConverter.exe。

    探测优先级：
    1. 显式传入的 `custom_path`（设置页配置路径）；
    2. 环境变量 `ODA_FILE_CONVERTER_PATH` / `POWERCOST_ODA_PATH`；
    3. 系统 PATH（`shutil.which`）；
    4. Windows 注册表 Uninstall 项；
    5. Windows 常见 `Program Files\\ODA\\ODAFileConverter*` 目录。
    """
    # 1. 显式路径
    exe = _resolve_oda_exe(custom_path)
    if exe:
        return {
            "available": True,
            "exe_path": exe,
            "version": _extract_version_from_path(exe),
            "source": "custom",
            "guide_url": ODA_GUIDE_URL,
            "message": f"已定位本机 ODA File Converter：{exe}",
            "fallback_suggestion": _FALLBACK_SUGGESTION,
        }

    # 2. 环境变量
    for env_name in ODA_ENV_VARS:
        env_val = os.environ.get(env_name, "")
        exe = _resolve_oda_exe(env_val)
        if exe:
            return {
                "available": True,
                "exe_path": exe,
                "version": _extract_version_from_path(exe),
                "source": f"env:{env_name}",
                "guide_url": ODA_GUIDE_URL,
                "message": f"已通过环境变量 {env_name} 定位 ODA File Converter：{exe}",
                "fallback_suggestion": _FALLBACK_SUGGESTION,
            }

    # 3. PATH
    for bin_name in ("ODAFileConverter.exe", "ODAFileConverter"):
        which_hit = shutil.which(bin_name)
        exe = _resolve_oda_exe(which_hit)
        if exe:
            return {
                "available": True,
                "exe_path": exe,
                "version": _extract_version_from_path(exe),
                "source": "path",
                "guide_url": ODA_GUIDE_URL,
                "message": f"已通过系统 PATH 定位 ODA File Converter：{exe}",
                "fallback_suggestion": _FALLBACK_SUGGESTION,
            }

    # 4. Windows 注册表
    reg_hits = _probe_windows_registry()
    if reg_hits:
        exe, ver = reg_hits[0]
        return {
            "available": True,
            "exe_path": exe,
            "version": ver,
            "source": "registry",
            "guide_url": ODA_GUIDE_URL,
            "message": f"已通过 Windows 注册表定位 ODA File Converter：{exe}",
            "fallback_suggestion": _FALLBACK_SUGGESTION,
        }

    # 5. 常见 Program Files 目录
    dir_hits = _probe_common_windows_dirs()
    if dir_hits:
        exe = dir_hits[0]
        return {
            "available": True,
            "exe_path": exe,
            "version": _extract_version_from_path(exe),
            "source": "program_files",
            "guide_url": ODA_GUIDE_URL,
            "message": f"已自动探测到本机 ODA File Converter：{exe}",
            "fallback_suggestion": _FALLBACK_SUGGESTION,
        }

    return {
        "available": False,
        "exe_path": "",
        "version": "",
        "source": "not_found",
        "guide_url": ODA_GUIDE_URL,
        "message": (
            "本机未检测到 ODA File Converter（遵循 ODA Freeware 许可红线，本软件不捆绑再分发 ODA 二进制；"
            "请前往 ODA 官网免费下载安装，或通过环境变量 ODA_FILE_CONVERTER_PATH 指定可执行路径）。"
        ),
        "fallback_suggestion": _FALLBACK_SUGGESTION,
    }


def _validate_dxf_output(dxf_path: Path) -> tuple[bool, str]:
    """校验转码输出 .dxf 文件的完整性（非空且具备有效 ASCII 或 Binary DXF 标记）。"""
    if not dxf_path.is_file():
        return False, "输出 DXF 文件不存在"
    try:
        size = dxf_path.stat().st_size
    except OSError as exc:
        return False, f"无法读取输出 DXF 状态：{exc}"
    if size < 32:
        return False, f"输出 DXF 体积异常过小（{size} 字节）"
    try:
        with open(dxf_path, "rb") as fh:
            head = fh.read(4096)
            if size > 4096:
                fh.seek(max(0, size - 4096))
                tail = fh.read(4096)
            else:
                tail = head
    except OSError as exc:
        return False, f"读取输出 DXF 失败：{exc}"

    if head.startswith(b"AutoCAD Binary DXF"):
        return True, "binary_dxf"
    head_txt = head.decode("latin1", errors="ignore").upper()
    tail_txt = tail.decode("latin1", errors="ignore").upper()
    if "SECTION" not in head_txt and "ENTITIES" not in head_txt:
        return False, "输出 DXF 缺少 SECTION/ENTITIES 头结构"
    if "EOF" not in tail_txt:
        return False, "输出 DXF 缺少 EOF 结束标记（可能转码中断）"
    return True, "ascii_dxf"


def _find_converted_dxf(out_dir: Path, stem: str) -> Path | None:
    direct = out_dir / f"{stem}.dxf"
    if direct.is_file():
        return direct
    target_lower = f"{stem}.dxf".lower()
    try:
        for child in out_dir.iterdir():
            if child.is_file() and child.name.lower() == target_lower:
                return child
    except OSError:
        return None
    return None


def _safe_remove(path: Path | None) -> None:
    if path is None:
        return
    try:
        if path.is_file():
            path.unlink()
    except OSError:
        pass


def _is_dwg_oda_enabled() -> bool:
    """读取 `rules.aux_20261208.yaml` `integrations.cad` 特性开关（异常兜底允许）。"""
    try:
        from ..aux_rules import load_aux_rules
        integ = (load_aux_rules() or {}).get("integrations") or {}
        if not isinstance(integ, dict):
            return True
        cad_cfg = integ.get("cad") if isinstance(integ.get("cad"), dict) else {}
        return (
            bool(integ.get("enable_cad_dxf", True))
            and bool(cad_cfg.get("enabled", True))
            and bool(cad_cfg.get("allow_dwg_via_local_oda", True))
        )
    except Exception:  # noqa: BLE001
        return True


def convert_dwg_to_dxf(
    dwg_path: str | os.PathLike,
    out_dir: str | os.PathLike,
    *,
    target_ver: str = "ACAD2018",
    timeout_sec: int = 60,
    custom_oda_path: str = "",
    audit: bool = True,
) -> dict[str, Any]:
    """使用本机 ODA File Converter 无头 CLI 将单个 .dwg 转为 .dxf。

    特性：
    - 单文件隔离临时输入目录，避免误转同目录其他图纸；
    - Windows 下使用 `creationflags=CREATE_NO_WINDOW` 静默无窗执行；
    - 校验输出 `.dxf` 完整性，超时或失败自动清理残缺产物；
    - 本机未安装 ODA 时返回结构化降级字典（`available=False`），绝不抛未捕获异常。
    """
    t0 = time.perf_counter()
    dwg_p = Path(dwg_path)
    out_p = Path(out_dir)

    ver = str(target_ver or "ACAD2018").strip().upper()
    if ver not in SUPPORTED_TARGET_VERSIONS:
        ver = "ACAD2018"

    if not _is_dwg_oda_enabled():
        return {
            "ok": False,
            "available": False,
            "dxf_path": "",
            "dwg_path": str(dwg_p),
            "exe_path": "",
            "target_ver": ver,
            "elapsed_ms": int((time.perf_counter() - t0) * 1000),
            "error": "dwg_oda_disabled",
            "disabled_by_flag": True,
            "guide_url": ODA_GUIDE_URL,
            "message": "DWG 本地 ODA 转码已被配置开关（integrations.cad.enabled / allow_dwg_via_local_oda）关闭。",
            "fallback_suggestion": _FALLBACK_SUGGESTION,
        }

    oda_info = detect_local_oda_converter(custom_path=custom_oda_path)
    if not oda_info["available"]:
        return {
            "ok": False,
            "available": False,
            "dxf_path": "",
            "dwg_path": str(dwg_p),
            "exe_path": "",
            "target_ver": ver,
            "elapsed_ms": int((time.perf_counter() - t0) * 1000),
            "error": "oda_not_installed",
            "guide_url": ODA_GUIDE_URL,
            "message": oda_info["message"],
            "fallback_suggestion": _FALLBACK_SUGGESTION,
        }

    if not dwg_p.is_file():
        return {
            "ok": False,
            "available": True,
            "dxf_path": "",
            "dwg_path": str(dwg_p),
            "exe_path": oda_info["exe_path"],
            "target_ver": ver,
            "elapsed_ms": int((time.perf_counter() - t0) * 1000),
            "error": "dwg_not_found",
            "guide_url": ODA_GUIDE_URL,
            "message": f"待转换 DWG 文件不存在：{dwg_p}",
            "fallback_suggestion": _FALLBACK_SUGGESTION,
        }

    try:
        out_p.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return {
            "ok": False,
            "available": True,
            "dxf_path": "",
            "dwg_path": str(dwg_p),
            "exe_path": oda_info["exe_path"],
            "target_ver": ver,
            "elapsed_ms": int((time.perf_counter() - t0) * 1000),
            "error": "out_dir_error",
            "guide_url": ODA_GUIDE_URL,
            "message": f"无法创建 DXF 输出目录 {out_p}：{exc}",
            "fallback_suggestion": _FALLBACK_SUGGESTION,
        }

    expected_dxf = out_p / f"{dwg_p.stem}.dxf"
    existed_before = expected_dxf.is_file()
    exe_path = oda_info["exe_path"]

    try:
        with tempfile.TemporaryDirectory(prefix="pca_oda_in_") as tmp_in:
            tmp_in_p = Path(tmp_in)
            staged_dwg = tmp_in_p / dwg_p.name
            shutil.copy2(dwg_p, staged_dwg)

            cmd = [
                exe_path,
                str(tmp_in_p),
                str(out_p.resolve()),
                ver,
                "DXF",
                "0",
                "1" if audit else "0",
                "*.dwg",
            ]
            run_kwargs: dict[str, Any] = {
                "capture_output": True,
                "text": True,
                "timeout": max(1, int(timeout_sec)),
                "check": False,
            }
            if os.name == "nt":
                run_kwargs["creationflags"] = _CREATE_NO_WINDOW

            proc = subprocess.run(cmd, **run_kwargs)
    except subprocess.TimeoutExpired:
        if not existed_before:
            _safe_remove(_find_converted_dxf(out_p, dwg_p.stem))
        return {
            "ok": False,
            "available": True,
            "dxf_path": "",
            "dwg_path": str(dwg_p),
            "exe_path": exe_path,
            "target_ver": ver,
            "elapsed_ms": int((time.perf_counter() - t0) * 1000),
            "error": "timeout",
            "guide_url": ODA_GUIDE_URL,
            "message": f"ODA File Converter 转码超时（>{timeout_sec}s），已中止并清理临时文件。",
            "fallback_suggestion": _FALLBACK_SUGGESTION,
        }
    except OSError as exc:
        if not existed_before:
            _safe_remove(_find_converted_dxf(out_p, dwg_p.stem))
        return {
            "ok": False,
            "available": True,
            "dxf_path": "",
            "dwg_path": str(dwg_p),
            "exe_path": exe_path,
            "target_ver": ver,
            "elapsed_ms": int((time.perf_counter() - t0) * 1000),
            "error": "exec_error",
            "guide_url": ODA_GUIDE_URL,
            "message": f"调用本机 ODA File Converter 失败：{exc}",
            "fallback_suggestion": _FALLBACK_SUGGESTION,
        }

    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    if proc.returncode != 0:
        if not existed_before:
            _safe_remove(_find_converted_dxf(out_p, dwg_p.stem))
        return {
            "ok": False,
            "available": True,
            "dxf_path": "",
            "dwg_path": str(dwg_p),
            "exe_path": exe_path,
            "target_ver": ver,
            "elapsed_ms": elapsed_ms,
            "returncode": proc.returncode,
            "stderr": (proc.stderr or "")[:500],
            "command": cmd,
            "error": "cli_failed",
            "guide_url": ODA_GUIDE_URL,
            "message": f"ODA File Converter 返回非零退出码 ({proc.returncode})。",
            "fallback_suggestion": _FALLBACK_SUGGESTION,
        }

    out_dxf = _find_converted_dxf(out_p, dwg_p.stem)
    if out_dxf is None:
        return {
            "ok": False,
            "available": True,
            "dxf_path": "",
            "dwg_path": str(dwg_p),
            "exe_path": exe_path,
            "target_ver": ver,
            "elapsed_ms": elapsed_ms,
            "command": cmd,
            "error": "dxf_not_produced",
            "guide_url": ODA_GUIDE_URL,
            "message": "ODA File Converter 执行结束但未在输出目录生成目标 .dxf 文件。",
            "fallback_suggestion": _FALLBACK_SUGGESTION,
        }

    valid, reason = _validate_dxf_output(out_dxf)
    if not valid:
        if not existed_before:
            _safe_remove(out_dxf)
        return {
            "ok": False,
            "available": True,
            "dxf_path": "",
            "dwg_path": str(dwg_p),
            "exe_path": exe_path,
            "target_ver": ver,
            "elapsed_ms": elapsed_ms,
            "command": cmd,
            "error": "invalid_dxf_output",
            "guide_url": ODA_GUIDE_URL,
            "message": f"转码产物完整性校验未通过：{reason}",
            "fallback_suggestion": _FALLBACK_SUGGESTION,
        }

    return {
        "ok": True,
        "available": True,
        "dxf_path": str(out_dxf.resolve()),
        "dwg_path": str(dwg_p),
        "exe_path": exe_path,
        "target_ver": ver,
        "dxf_format": reason,
        "elapsed_ms": elapsed_ms,
        "command": cmd,
        "error": "",
        "guide_url": ODA_GUIDE_URL,
        "message": f"已成功将 {dwg_p.name} 转换为 {out_dxf.name}",
    }


def convert_dwg_to_dxf_headless(
    dwg_path: str,
    out_dir: str,
    *,
    oda_exe: str = "",
    target_ver: str = "ACAD2018",
    timeout_s: int = 120,
) -> str:
    """兼容设计文档 4.2 签名：成功返回 .dxf 绝对路径，失败抛出可恢复 RuntimeError。"""
    res = convert_dwg_to_dxf(
        dwg_path,
        out_dir,
        target_ver=target_ver,
        timeout_sec=timeout_s,
        custom_oda_path=oda_exe,
    )
    if not res.get("ok"):
        raise RuntimeError(f"{res.get('message', 'DWG 转码失败')} {res.get('fallback_suggestion', '')}".strip())
    return str(res["dxf_path"])
