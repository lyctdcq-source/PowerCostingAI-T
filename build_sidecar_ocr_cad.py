# -*- coding: utf-8 -*-
"""独立离线 OCR + CAD Sidecar 构建脚本（纯净 venv PyInstaller 构建，不影响主包 EXCLUDES）。

设计约束：
1. 独立于主包 `build_secure.py`（主包继续维持 `EXCLUDES = ['pandas', 'numpy', 'matplotlib', 'scipy']`）；
2. 仿照 `build_secure.py:133, 204-206`：在 `.spec` 中过滤全部 `.py/.pyi` 数据文件，
   并在构建完成后对产物目录执行递归零 `.py` 硬断言；
3. 支持在纯净虚拟环境中打包 `PowerCostOcrCadWorker`（内置可选 `onnxruntime`/`rapidocr`/`wired_table_rec`/
   `rapid_table`/`rapid_layout`/`ezdxf`），不带入 `pandas`/`matplotlib`/`scipy`/`torch`/`paddlepaddle`。

用法：
  .venv_sidecar\\Scripts\\python build_sidecar_ocr_cad.py [--output-dir runtime/mcp_plugins/ocr_cad_sidecar] [--spec-only]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Iterable, Optional

ROOT = Path(__file__).resolve().parent
WORKER_SCRIPT = ROOT / "sidecar" / "ocr_cad_worker.py"
WORK = Path(tempfile.gettempdir()) / "pca-sidecar-ocr-cad-build"
SIDECAR_NAME = "PowerCostOcrCadWorker"

# 严禁将重型/违规框架打入轻量 ONNX/CAD 侧车
SIDECAR_EXCLUDES = [
    "pandas",
    "matplotlib",
    "scipy",
    "torch",
    "torchvision",
    "paddle",
    "paddlepaddle",
    "tkinter",
    "PyQt5",
    "PyQt6",
]

# 按当前纯净 venv 实际安装情况收集的可选纯 CPU ONNX / CAD 包
OPTIONAL_COLLECT_PACKAGES = [
    "onnxruntime",
    "rapidocr",
    "rapidocr_onnxruntime",
    "rapid_table",
    "wired_table_rec",
    "rapid_layout",
    "ezdxf",
    "cv2",
    "PIL",
]


def log(msg: str) -> None:
    print("[build-sidecar]", msg, flush=True)


def detect_installed_packages(candidates: Iterable[str] = OPTIONAL_COLLECT_PACKAGES) -> list[str]:
    """检测当前纯净 venv 中实际已安装的可选包，避免缺包导致 PyInstaller hook 报错。"""
    found: list[str] = []
    for pkg in candidates:
        try:
            __import__(pkg)
            found.append(pkg)
        except Exception:  # noqa: BLE001
            continue
    return found


def build_spec_text(
    worker_script: Path = WORKER_SCRIPT,
    *,
    collect_packages: Optional[list[str]] = None,
    extra_datas: Optional[list[tuple[str, str]]] = None,
    onefile: bool = False,
) -> str:
    """生成仿照 build_secure.py 规范的 PyInstaller .spec 文本（强过滤 .py/.pyi）。"""
    pkgs = list(collect_packages or [])
    datas = list(extra_datas or [])
    if onefile:
        exe_block = (
            f"exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], name={SIDECAR_NAME!r}, "
            f"debug=False, strip=False, upx=False, runtime_tmpdir=None, console=True, "
            f"disable_windowed_traceback=True)"
        )
    else:
        exe_block = (
            f"exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name={SIDECAR_NAME!r}, "
            f"debug=False, strip=False, upx=False, console=True, disable_windowed_traceback=True)\n"
            f"coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name={SIDECAR_NAME!r})"
        )

    return f"""# 由 build_sidecar_ocr_cad.py 生成（严禁随包发布任何 .py/.pyi 文件）
from PyInstaller.utils.hooks import collect_all

datas = {datas!r}
binaries = []
hiddenimports = ['json', 'os', 'sys', 'pathlib', 'argparse']
for package in {pkgs!r}:
    try:
        d, b, h = collect_all(package)
        datas += d
        binaries += b
        hiddenimports += h
    except Exception:
        pass

a = Analysis(
    [{str(worker_script)!r}],
    pathex=[{str(ROOT)!r}],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes={SIDECAR_EXCLUDES!r},
    noarchive=False,
    optimize=0,
)
# 与 build_secure.py:133 对齐：过滤全部第三方 .py/.pyi 源码副本，保证产物目录零 .py 文件
a.datas = [entry for entry in a.datas if not entry[0].lower().endswith(('.py', '.pyi'))]
pyz = PYZ(a.pure)
{exe_block}
"""


def assert_zero_py_files(dist_dir: Path) -> None:
    """递归断言侧车产物目录中零 `.py`/`.pyi` 文件（仿照 build_secure.py:204-206）。"""
    root = Path(dist_dir)
    if not root.exists():
        raise SystemExit(f"侧车产物目录不存在：{root}")
    leaked = sorted(
        str(p.relative_to(root))
        for p in root.rglob("*")
        if p.is_file() and p.suffix.lower() in (".py", ".pyi")
    )
    if leaked:
        raise SystemExit("侧车产物目录中检测到 .py/.pyi 文件泄露：" + ", ".join(leaked[:10]))


def write_models_manifest(models_dir: Path) -> Path:
    """为离线模型目录生成 SHA-256 `models_manifest.json` 完整性清单。"""
    mdir = Path(models_dir)
    entries = []
    for p in sorted(mdir.rglob("*")):
        if not p.is_file() or p.name == "models_manifest.json":
            continue
        if p.suffix.lower() in (".py", ".pyi"):
            continue
        h = hashlib.sha256()
        with p.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        entries.append({
            "path": str(p.relative_to(mdir)).replace("\\", "/"),
            "size": p.stat().st_size,
            "sha256": h.hexdigest(),
        })
    manifest = {
        "$schema": "powercosting-models-manifest/v1",
        "files": entries,
    }
    out_path = mdir / "models_manifest.json"
    out_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return out_path


def build_sidecar(
    *,
    output_dir: Path,
    models_dir: Optional[Path] = None,
    onefile: bool = False,
    spec_only: bool = False,
) -> Path:
    """执行侧车 PyInstaller 构建并强制校验零 `.py` 产物断言。"""
    if not WORKER_SCRIPT.is_file():
        raise SystemExit(f"未找到侧车入口脚本：{WORKER_SCRIPT}")

    WORK.mkdir(parents=True, exist_ok=True)
    pkgs = detect_installed_packages()
    log(f"检测到侧车 venv 已安装可选包：{pkgs}")

    extra_datas: list[tuple[str, str]] = []
    if models_dir and Path(models_dir).is_dir():
        write_models_manifest(Path(models_dir))
        extra_datas.append((str(Path(models_dir)), "models"))

    spec_path = WORK / f"{SIDECAR_NAME}.spec"
    spec_content = build_spec_text(
        WORKER_SCRIPT,
        collect_packages=pkgs,
        extra_datas=extra_datas,
        onefile=onefile,
    )
    spec_path.write_text(spec_content, encoding="utf-8")
    log(f"已生成 spec：{spec_path}")

    if spec_only:
        return spec_path

    dist_root = Path(output_dir).resolve()
    dist_root.mkdir(parents=True, exist_ok=True)
    work_dir = WORK / "pyi-work"
    shutil.rmtree(work_dir, ignore_errors=True)

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--log-level=WARN",
        "--distpath",
        str(dist_root),
        "--workpath",
        str(work_dir),
        str(spec_path),
    ]
    log("执行 PyInstaller 构建独立侧车...")
    proc = subprocess.run(cmd)
    if proc.returncode != 0:
        raise SystemExit(f"侧车 PyInstaller 构建失败（退出码 {proc.returncode}）")

    target_dir = dist_root if onefile else (dist_root / SIDECAR_NAME)
    assert_zero_py_files(target_dir)
    log(f"零 .py 文件断言通过：{target_dir}")
    return target_dir


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="构建 PowerCostingAI 独立离线 OCR/CAD Sidecar")
    parser.add_argument(
        "--output-dir",
        default=str(ROOT / "runtime" / "mcp_plugins" / "ocr_cad_sidecar"),
        help="侧车产物输出目录",
    )
    parser.add_argument("--models-dir", default="", help="可选离线 ONNX 模型目录（自动生成 SHA-256 清单）")
    parser.add_argument("--onefile", action="store_true", help="构建为单文件 exe")
    parser.add_argument("--spec-only", action="store_true", help="仅生成 .spec 文件，不执行 PyInstaller")
    args = parser.parse_args(argv)

    build_sidecar(
        output_dir=Path(args.output_dir),
        models_dir=Path(args.models_dir) if args.models_dir else None,
        onefile=bool(args.onefile),
        spec_only=bool(args.spec_only),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
