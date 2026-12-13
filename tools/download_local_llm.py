"""下载并准备本地脱敏工具内置的推理引擎（llama-server.exe）与 Qwen3.5-2B GGUF 模型到 local_llm/。

用于开发环境准备及构建安装包前的素材拉取（local_llm/ 不提交到 Git，打包时由 build_secure.py 自动打入安装包）。
用法：.venv\\Scripts\\python.exe tools\\download_local_llm.py
"""
import io
import os
import re
import sys
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEST = ROOT / 'local_llm'
MODEL_NAME = 'Qwen3.5-2B-Q4_K_M.gguf'
MODEL_URLS = [
    f'https://hf-mirror.com/unsloth/Qwen3.5-2B-GGUF/resolve/main/{MODEL_NAME}',
    f'https://huggingface.co/unsloth/Qwen3.5-2B-GGUF/resolve/main/{MODEL_NAME}',
]
KEEP_PREFIXES = ('llama-server.exe', 'llama.dll', 'ggml', 'mtmd', 'libomp', 'vcruntime', 'msvcp')


def fetch_bytes(url, timeout=60):
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.geturl(), resp.read()


def download_file(urls, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + '.part')
    last_err = None
    for url in urls:
        try:
            print(f'[download] {url}', flush=True)
            req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
            with urllib.request.urlopen(req, timeout=60) as resp:
                total = int(resp.headers.get('Content-Length') or 0)
                done = 0
                last_pct = -1
                with open(tmp, 'wb') as f:
                    while True:
                        chunk = resp.read(1024 * 512)
                        if not chunk:
                            break
                        f.write(chunk)
                        done += len(chunk)
                        if total:
                            pct = int(done * 100 / total)
                            if pct >= last_pct + 10:
                                last_pct = pct
                                print(f'  {pct}% ({done / 1e6:.1f} / {total / 1e6:.1f} MB)', flush=True)
            tmp.replace(target)
            print(f'[ok] {target} ({target.stat().st_size / 1e6:.1f} MB)', flush=True)
            return
        except Exception as exc:
            last_err = exc
            print(f'[warn] {url} 失败：{exc}', flush=True)
    raise RuntimeError(f'下载失败：{last_err}')


def install_llama_server():
    exe = DEST / 'llama-server.exe'
    if exe.is_file():
        print(f'[skip] {exe} 已存在', flush=True)
        return
    _, rel_html = fetch_bytes('https://github.com/ggml-org/llama.cpp/releases', timeout=20)
    tags = re.findall(r'/ggml-org/llama\.cpp/releases/tag/(b\d+)', rel_html.decode('utf-8', 'replace'))
    tag = tags[0] if tags else 'b12676'
    expanded_url = f'https://github.com/ggml-org/llama.cpp/releases/expanded_assets/{tag}'
    _, html = fetch_bytes(expanded_url, timeout=20)
    m = re.search(r'href="([^"]*win-cpu-x64\.zip)"', html.decode('utf-8', 'replace'))
    zip_url = ('https://github.com' + m.group(1)) if m else f'https://github.com/ggml-org/llama.cpp/releases/download/{tag}/llama-{tag}-bin-win-cpu-x64.zip'
    print(f'[llama.cpp] {tag} → {zip_url}', flush=True)
    zip_path = DEST / '_llama_win_cpu.zip'
    download_file([zip_url], zip_path)
    kept = []
    with zipfile.ZipFile(zip_path) as z:
        for info in z.infolist():
            if info.is_dir():
                continue
            name = Path(info.filename).name
            low = name.lower()
            if low == 'llama-server.exe' or low.endswith('.dll'):
                (DEST / name).write_bytes(z.read(info))
                kept.append(name)
    zip_path.unlink(missing_ok=True)
    if not exe.is_file():
        raise RuntimeError('压缩包中未找到 llama-server.exe')
    print(f'[ok] 已提取推理内核：{", ".join(sorted(kept))}', flush=True)


def install_model():
    model_path = DEST / MODEL_NAME
    if model_path.is_file() and model_path.stat().st_size > 100_000_000:
        print(f'[skip] {model_path} 已存在（{model_path.stat().st_size / 1e6:.1f} MB）', flush=True)
        return
    download_file(MODEL_URLS, model_path)


def main():
    DEST.mkdir(parents=True, exist_ok=True)
    install_llama_server()
    install_model()
    print('[done] local_llm 已就绪：' + str(DEST), flush=True)


if __name__ == '__main__':
    main()
