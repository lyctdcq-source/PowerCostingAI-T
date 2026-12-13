"""内置本机小参数 LLM 运行时管理：自动发现、按需拉起、健康检查与随平台退出关闭。

不依赖 Ollama、LM Studio 等任何第三方平台；直接管理随安装包内置在 local_llm/ 下的
llama-server.exe 与 .gguf 模型文件，仅绑定 127.0.0.1 本地回环端口，隐藏控制台窗口。
"""
import atexit
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_LOCK = threading.RLock()
_PROC = None
_PORT = 0
_STATE = 'stopped'   # missing | stopped | starting | ready | error
_ERROR = ''
_MODEL_NAME = ''
_BASE_URL = ''


def locate_assets():
    """查找内置的 llama-server.exe 与 .gguf 模型文件（支持开发环境与打包安装目录）。"""
    candidates = []
    if os.environ.get('POWER_COST_LOCAL_LLM_DIR'):
        candidates.append(Path(os.environ['POWER_COST_LOCAL_LLM_DIR']))
    if getattr(sys, 'frozen', False):
        exe_dir = Path(sys.executable).resolve().parent
        candidates.append(exe_dir / 'local_llm')
        candidates.append(exe_dir / '_internal' / 'local_llm')
    if getattr(sys, '_MEIPASS', None):
        candidates.append(Path(sys._MEIPASS) / 'local_llm')
    candidates.append(HERE / 'local_llm')

    for folder in candidates:
        if not folder.is_dir():
            continue
        exe = folder / 'llama-server.exe'
        models = sorted(p for p in folder.glob('*.gguf') if p.is_file() and p.stat().st_size > 10_000_000)
        if exe.is_file() and models:
            return exe, models[0]
    return None, None


def _pick_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def _probe_health(port, timeout=1.5):
    try:
        with _OPENER.open(f'http://127.0.0.1:{port}/health', timeout=timeout) as resp:
            if resp.status == 200:
                data = json.loads(resp.read().decode('utf-8', 'replace') or '{}')
                return data.get('status') in ('ok', None)
    except Exception:
        return False
    return False


def status():
    """返回当前内置小模型状态，供前端显示。"""
    global _STATE, _MODEL_NAME
    exe, model = locate_assets()
    if not exe or not model:
        return {'installed': False, 'state': 'missing', 'model': '', 'error': '未检测到内置模型文件（local_llm/）'}
    _MODEL_NAME = model.stem
    with _LOCK:
        st = _STATE
        err = _ERROR
        proc = _PROC
        if proc is not None and proc.poll() is not None and st in ('starting', 'ready'):
            _STATE = st = 'error'
            err = f'内置推理进程已退出（退出码 {proc.returncode}）'
    return {
        'installed': True,
        'state': st,
        'model': _MODEL_NAME,
        'size_mb': round(model.stat().st_size / 1e6, 1),
        'error': err,
    }


def _wait_ready_bg(proc, port):
    global _STATE, _ERROR
    deadline = time.time() + 90
    while time.time() < deadline:
        if proc.poll() is not None:
            with _LOCK:
                if _PROC is proc:
                    _STATE = 'error'
                    _ERROR = f'内置模型启动失败（退出码 {proc.returncode}）'
            return
        if _probe_health(port):
            with _LOCK:
                if _PROC is proc:
                    _STATE = 'ready'
                    _ERROR = ''
            return
        time.sleep(0.4)
    with _LOCK:
        if _PROC is proc and _STATE == 'starting':
            _STATE = 'error'
            _ERROR = '内置模型加载超时'


def start(wait=False, timeout=60):
    """按需拉起内置 llama-server.exe；已在运行则直接复用。"""
    global _PROC, _PORT, _STATE, _ERROR, _MODEL_NAME, _BASE_URL
    exe, model = locate_assets()
    if not exe or not model:
        with _LOCK:
            _STATE = 'missing'
            _ERROR = '未检测到内置模型文件'
        return status()

    with _LOCK:
        _MODEL_NAME = model.stem
        if _PROC is not None and _PROC.poll() is None:
            if _STATE == 'ready':
                return status()
            proc, port = _PROC, _PORT
        else:
            port = _pick_port()
            threads = max(2, min(8, (os.cpu_count() or 4) // 2))
            cmd = [
                str(exe),
                '-m', model.name,   # 使用相对文件名，避免 Windows 中文父路径导致 C 标准库 fopen 失败
                '--host', '127.0.0.1',
                '--port', str(port),
                '--ctx-size', '8192',
                '--threads', str(threads),
                '--jinja',
                '--reasoning-budget', '0',
                '--chat-template-kwargs', '{"enable_thinking":false}',
            ]
            flags = 0x08000000 if sys.platform == 'win32' else 0
            try:
                proc = subprocess.Popen(
                    cmd, cwd=str(exe.parent),
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=flags,
                )
            except OSError as exc:
                _STATE = 'error'
                _ERROR = f'无法启动内置模型引擎：{exc}'
                return status()
            _PROC = proc
            _PORT = port
            _BASE_URL = f'http://127.0.0.1:{port}/v1'
            _STATE = 'starting'
            _ERROR = ''
            threading.Thread(target=_wait_ready_bg, args=(proc, port), daemon=True).start()

    if wait:
        deadline = time.time() + timeout
        while time.time() < deadline:
            st = status()
            if st['state'] in ('ready', 'error', 'missing'):
                return st
            time.sleep(0.3)
    return status()


def stop():
    """关闭内置推理子进程（平台退出或用户手动停止时调用）。"""
    global _PROC, _PORT, _STATE, _BASE_URL
    with _LOCK:
        proc = _PROC
        _PROC = None
        _PORT = 0
        _BASE_URL = ''
        if _STATE in ('starting', 'ready'):
            _STATE = 'stopped'
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=4)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


atexit.register(stop)


def _extract_json(text):
    text = re.sub(r'<think>.*?</think>', '', text, flags=re.S).strip()
    if text.startswith('```'):
        text = re.sub(r'^```(?:json)?\s*|\s*```$', '', text, flags=re.S).strip()
    start_i, end_i = text.find('{'), text.rfind('}')
    if start_i >= 0 and end_i > start_i:
        return json.loads(text[start_i:end_i + 1])
    return json.loads(text)


def chat_json(system_prompt, user_prompt, timeout=60):
    """调用内置本机小模型返回结构化 JSON；未启动时自动等待拉起。"""
    st = start(wait=True, timeout=45)
    if st['state'] != 'ready':
        raise RuntimeError(st.get('error') or '内置模型尚未就绪')
    payload = {
        'model': st['model'],
        'temperature': 0.1,
        'max_tokens': 320,
        'chat_template_kwargs': {'enable_thinking': False},
        'messages': [
            {'role': 'system', 'content': system_prompt},
            {'role': 'user', 'content': user_prompt},
        ],
    }
    req = urllib.request.Request(
        f'{_BASE_URL}/chat/completions',
        data=json.dumps(payload).encode('utf-8'),
        headers={'Content-Type': 'application/json'},
    )
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode('utf-8', 'replace'))
    except urllib.error.HTTPError as exc:
        detail = ''
        try:
            detail = exc.read().decode('utf-8', 'replace')[:160]
        except Exception:
            pass
        raise RuntimeError(f'HTTP {exc.code}: {detail or exc.reason}') from exc
    content = (((data.get('choices') or [{}])[0].get('message') or {}).get('content') or '').strip()
    return _extract_json(content)
