# -*- coding: utf-8 -*-
"""零重依赖 JSON-RPC 2.0 MCP Client Bridge 与双注册表统一管理器。

严格零新增重依赖：仅使用 Python 标准库（subprocess/json/threading/ctypes/queue/urllib）
与项目既有 requests / pydantic，严禁引入 mcp 重 SDK。
"""
from __future__ import annotations

import atexit
import collections
import copy
import ctypes
import hashlib
import json
import logging
import os
import queue
import signal
import subprocess
import sys
import threading
import time
import urllib.parse
import weakref
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Optional

import requests

from ..aux_rules import load_aux_rules
from ..harness.gateway import DesensitizeGateway
from ..schemas.base import ErrorCode, SideEffectLevel, ToolResult
from .domain_server import SERVER_ID as DOMAIN_SERVER_ID
from .domain_server import SERVER_NAME as DOMAIN_SERVER_ALIAS
from .domain_server import DomainMcpServer, get_domain_mcp_server
from .security import (
    McpPathViolationError,
    McpPermissionDeniedError,
    check_offline_network_policy,
    classify_annotation_security,
    sanitize_tool_description,
    validate_arguments_paths,
    validate_mcp_tool_name,
    wrap_with_desensitize,
)

_LOG = logging.getLogger("tizi.mcp.bridge")

MCP_PROTOCOL_VERSION = "2025-11-25"
_REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MCP_CONFIG_PATH = _REPO_ROOT / "runtime" / "mcp_servers.json"
_LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})

_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000


class McpRpcError(RuntimeError):
    """JSON-RPC 2.0 远端/子进程返回错误对象。"""

    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(f"JSON-RPC error {code}: {message}")
        self.rpc_code = code
        self.rpc_message = message
        self.rpc_data = data


class CircuitState(str, Enum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


@dataclass(frozen=True)
class McpToolMeta:
    server_id: str
    raw_name: str
    qualified_name: str
    description: str
    input_schema: dict[str, Any]
    annotations: dict[str, Any]
    read_only_hint: bool
    destructive_hint: bool
    idempotent_hint: bool
    open_world_hint: bool
    requires_network: bool
    requires_approval: bool
    security_level: int
    side_effect_level: SideEffectLevel


class CircuitBreaker:
    """三态熔断器（CLOSED -> OPEN 连续失败 failure_threshold 次，冷却后 -> HALF_OPEN）。"""

    def __init__(
        self,
        *,
        failure_threshold: int = 3,
        window_seconds: float = 60.0,
        cooldown_seconds: float = 60.0,
    ) -> None:
        self.failure_threshold = max(1, int(failure_threshold))
        self.window_seconds = max(1.0, float(window_seconds))
        self.cooldown_seconds = max(0.05, float(cooldown_seconds))
        self._lock = threading.RLock()
        self._state = CircuitState.CLOSED
        self._failure_timestamps: collections.deque[float] = collections.deque()
        self._consecutive_failures = 0
        self._opened_at: Optional[float] = None
        self._last_error: str = ""
        self._half_open_in_flight: bool = False

    @property
    def state(self) -> CircuitState:
        with self._lock:
            if self._state == CircuitState.OPEN and self._opened_at is not None:
                if (time.monotonic() - self._opened_at) >= self.cooldown_seconds:
                    self._state = CircuitState.HALF_OPEN
                    self._half_open_in_flight = False
            return self._state

    @property
    def last_error(self) -> str:
        with self._lock:
            return self._last_error

    def allow_request(self) -> bool:
        with self._lock:
            st = self.state
            if st == CircuitState.CLOSED:
                return True
            if st == CircuitState.HALF_OPEN:
                if not self._half_open_in_flight:
                    self._half_open_in_flight = True
                    return True
                return False
            return False

    def record_success(self) -> None:
        with self._lock:
            self._state = CircuitState.CLOSED
            self._failure_timestamps.clear()
            self._consecutive_failures = 0
            self._opened_at = None
            self._last_error = ""
            self._half_open_in_flight = False

    def record_failure(self, reason: str = "") -> None:
        now = time.monotonic()
        with self._lock:
            self._last_error = str(reason or "")
            if self._state == CircuitState.HALF_OPEN:
                self._state = CircuitState.OPEN
                self._opened_at = now
                self._half_open_in_flight = False
                return
            self._consecutive_failures += 1
            self._failure_timestamps.append(now)
            cutoff = now - self.window_seconds
            while self._failure_timestamps and self._failure_timestamps[0] < cutoff:
                self._failure_timestamps.popleft()
            if self._consecutive_failures >= self.failure_threshold or len(self._failure_timestamps) >= self.failure_threshold:
                self._state = CircuitState.OPEN
                self._opened_at = now
                self._half_open_in_flight = False

    def reset(self) -> None:
        self.record_success()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            st = self.state
            return {
                "state": st.value,
                "consecutive_failures": self._consecutive_failures,
                "failure_threshold": self.failure_threshold,
                "cooldown_seconds": self.cooldown_seconds,
                "last_error": self._last_error,
            }


# ---------------------------------------------------------------------- Windows Job Object 托管器
if sys.platform == "win32":
    from ctypes import wintypes

    class _IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_uint64),
            ("WriteOperationCount", ctypes.c_uint64),
            ("OtherOperationCount", ctypes.c_uint64),
            ("ReadTransferCount", ctypes.c_uint64),
            ("WriteTransferCount", ctypes.c_uint64),
            ("OtherTransferCount", ctypes.c_uint64),
        ]

    class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", _IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]


class WinJobObjectGuard:
    """基于 ctypes.WinDLL('kernel32') 的 Windows Job Object 进程树托管器（零 pywin32 依赖）。

    设置 JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE (0x2000)，确保宿主正常退出、异常崩溃或销毁 Guard 时，
    子进程及其嵌套孙进程由操作系统内核原子级回收（0 僵尸进程残留）。非 Windows 优雅降级为进程组清理。
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._job_handle: Optional[int] = None
        self._fallback_procs: list[subprocess.Popen[Any]] = []
        self._kernel32: Any = None
        if sys.platform == "win32":
            self._init_win_job()

    def _init_win_job(self) -> None:
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
        k32.SetInformationJobObject.restype = wintypes.BOOL
        k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        k32.AssignProcessToJobObject.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL
        self._kernel32 = k32

        handle = k32.CreateJobObjectW(None, None)
        if not handle:
            err = ctypes.get_last_error()
            _LOG.warning("CreateJobObjectW failed (winerr=%s)", err)
            return
        info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = k32.SetInformationJobObject(
            handle,
            _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(info),
            ctypes.sizeof(info),
        )
        if not ok:
            err = ctypes.get_last_error()
            k32.CloseHandle(handle)
            _LOG.warning("SetInformationJobObject failed (winerr=%s)", err)
            return
        self._job_handle = int(handle)

    @property
    def active(self) -> bool:
        with self._lock:
            return self._job_handle is not None

    def assign_process(self, proc_or_handle: Any) -> bool:
        """将子进程（subprocess.Popen 或原始进程句柄 int）纳入 Job Object 托管。"""
        with self._lock:
            if isinstance(proc_or_handle, subprocess.Popen):
                self._fallback_procs.append(proc_or_handle)
                handle_val = int(getattr(proc_or_handle, "_handle", 0) or 0)
            else:
                handle_val = int(proc_or_handle or 0)

            if sys.platform != "win32":
                return True
            if not self._job_handle or not handle_val or self._kernel32 is None:
                return False
            ok = bool(self._kernel32.AssignProcessToJobObject(self._job_handle, handle_val))
            if not ok:
                _LOG.warning("AssignProcessToJobObject failed (winerr=%s)", ctypes.get_last_error())
            return ok

    def close(self) -> None:
        with self._lock:
            if sys.platform == "win32" and self._job_handle and self._kernel32 is not None:
                try:
                    self._kernel32.CloseHandle(self._job_handle)
                finally:
                    self._job_handle = None
            for proc in self._fallback_procs:
                if proc.poll() is None:
                    try:
                        if sys.platform != "win32":
                            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                        else:
                            proc.terminate()
                    except OSError:
                        pass
                    try:
                        proc.wait(timeout=1.5)
                    except (subprocess.TimeoutExpired, OSError):
                        try:
                            proc.kill()
                        except OSError:
                            pass
            self._fallback_procs.clear()

    def __enter__(self) -> "WinJobObjectGuard":
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:  # noqa: BLE001
            pass


# ---------------------------------------------------------------------- Manifest SHA-256 Pinning
class ManifestPinStore:
    """记录并校验每个 MCP Server tools/list 规范化 JSON 的 SHA-256 指纹（防 Rug-Pull / Tool Poisoning）。"""

    BUILTIN_TRUSTED = "builtin_trusted"

    def __init__(self, initial_pins: Optional[dict[str, str]] = None) -> None:
        self._lock = threading.RLock()
        self._pins: dict[str, str] = {
            str(k): str(v).strip()
            for k, v in (initial_pins or {}).items()
            if str(k).strip() and str(v or "").strip()
        }

    @staticmethod
    def compute_sha256(tools_payload: list[dict[str, Any]]) -> str:
        normalized = sorted(
            [
                {
                    "name": str(t.get("name") or ""),
                    "description": str(t.get("description") or ""),
                    "inputSchema": t.get("inputSchema") or {},
                    "annotations": t.get("annotations") or {},
                }
                for t in (tools_payload or [])
                if isinstance(t, dict)
            ],
            key=lambda item: item["name"],
        )
        canonical = json.dumps(normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def get_pin(self, server_id: str) -> str:
        with self._lock:
            return self._pins.get(server_id, "")

    def set_pin(self, server_id: str, sha256_hex: str) -> None:
        with self._lock:
            val = str(sha256_hex or "").strip()
            if val:
                self._pins[server_id] = val
            else:
                self._pins.pop(server_id, None)

    def verify(
        self,
        server_id: str,
        tools_payload: list[dict[str, Any]],
        *,
        auto_pin_if_empty: bool = True,
    ) -> tuple[bool, str, str]:
        """校验 tools/list 指纹。返回 (ok, actual_sha256, status_message)。"""
        actual = self.compute_sha256(tools_payload)
        with self._lock:
            pinned = self._pins.get(server_id, "")
            if pinned == self.BUILTIN_TRUSTED:
                return True, actual, "builtin_trusted"
            if not pinned:
                if auto_pin_if_empty:
                    self._pins[server_id] = actual
                    return True, actual, "pinned_initial"
                return False, actual, "unpinned"
            if pinned == actual:
                return True, actual, "verified"
            return (
                False,
                actual,
                f"Manifest SHA-256 指纹漂移（疑似 Rug-Pull/Tool Poisoning）：期望 {pinned[:12]}…，实际 {actual[:12]}…",
            )

    def approve(self, server_id: str, tools_payload_or_sha256: list[dict[str, Any]] | str) -> str:
        sha = (
            tools_payload_or_sha256.strip()
            if isinstance(tools_payload_or_sha256, str)
            else self.compute_sha256(tools_payload_or_sha256)
        )
        self.set_pin(server_id, sha)
        return sha


# ---------------------------------------------------------------------- Transports
class StdioMcpTransport:
    """标准输入/输出 JSON-RPC 2.0 换行分帧传输层（CREATE_NO_WINDOW + Job Object + 污染日志容错 + 闲置回收）。"""

    def __init__(
        self,
        command: str,
        args: Optional[list[str]] = None,
        *,
        env: Optional[dict[str, str]] = None,
        cwd: Optional[str] = None,
        idle_timeout_sec: float = 600.0,
        offline_mode: bool = True,
        job_guard: Optional[WinJobObjectGuard] = None,
    ) -> None:
        self.command = str(command)
        self.args = [str(a) for a in (args or [])]
        self.extra_env = dict(env or {})
        self.cwd = cwd
        self.idle_timeout_sec = max(0.0, float(idle_timeout_sec))
        self.offline_mode = bool(offline_mode)
        self._external_guard = job_guard
        self._owned_guard: Optional[WinJobObjectGuard] = None

        self._lock = threading.RLock()
        self._write_lock = threading.Lock()
        self._proc: Optional[subprocess.Popen[str]] = None
        self._pending: dict[int, queue.Queue[dict[str, Any]]] = {}
        self._next_id = 0
        self._reader_thread: Optional[threading.Thread] = None
        self._stderr_thread: Optional[threading.Thread] = None
        self.pollution_logs: collections.deque[str] = collections.deque(maxlen=200)
        self.stderr_logs: collections.deque[str] = collections.deque(maxlen=200)
        self.last_active_ts: float = time.monotonic()

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    @property
    def pid(self) -> Optional[int]:
        with self._lock:
            return self._proc.pid if self._proc is not None else None

    def start(self, job_guard: Optional[WinJobObjectGuard] = None) -> None:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return
            env = os.environ.copy()
            env.update({
                "PYTHONUTF8": "1",
                "PYTHONIOENCODING": "utf-8",
                "PYTHONUNBUFFERED": "1",
            })
            if self.offline_mode:
                env.setdefault("HF_HUB_OFFLINE", "1")
                env.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True")
                env.setdefault("RAPIDOCR_OFFLINE", "1")
            env.update(self.extra_env)

            popen_kwargs: dict[str, Any] = {
                "stdin": subprocess.PIPE,
                "stdout": subprocess.PIPE,
                "stderr": subprocess.PIPE,
                "text": True,
                "encoding": "utf-8",
                "errors": "replace",
                "bufsize": 1,
                "env": env,
                "cwd": self.cwd,
            }
            if sys.platform == "win32":
                popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            else:
                popen_kwargs["start_new_session"] = True

            proc = subprocess.Popen([self.command, *self.args], **popen_kwargs)
            guard = job_guard or self._external_guard
            if guard is None:
                self._owned_guard = WinJobObjectGuard()
                guard = self._owned_guard
            guard.assign_process(proc)

            self._proc = proc
            self.last_active_ts = time.monotonic()
            self._reader_thread = threading.Thread(
                target=self._stdout_loop, args=(proc,), name=f"mcp-stdio-out-{proc.pid}", daemon=True
            )
            self._stderr_thread = threading.Thread(
                target=self._stderr_loop, args=(proc,), name=f"mcp-stdio-err-{proc.pid}", daemon=True
            )
            self._reader_thread.start()
            self._stderr_thread.start()

    def _stdout_loop(self, proc: subprocess.Popen[str]) -> None:
        stdout = proc.stdout
        if stdout is None:
            return
        try:
            for raw_line in stdout:
                line = raw_line.strip()
                if not line:
                    continue
                if not line.startswith("{"):
                    self.pollution_logs.append(line)
                    continue
                try:
                    msg = json.loads(line)
                except ValueError:
                    self.pollution_logs.append(line)
                    continue
                if not isinstance(msg, dict):
                    self.pollution_logs.append(line)
                    continue
                req_id = msg.get("id")
                if req_id is not None:
                    with self._lock:
                        waiter = self._pending.get(req_id)
                    if waiter is not None:
                        waiter.put(msg)
        finally:
            # 进程退出时立即唤醒全部等待中的请求，防止挂死到超时
            with self._lock:
                for waiter in list(self._pending.values()):
                    waiter.put({"_transport_eof": True, "returncode": proc.poll()})

    def _stderr_loop(self, proc: subprocess.Popen[str]) -> None:
        stderr = proc.stderr
        if stderr is None:
            return
        try:
            for raw_line in stderr:
                line = raw_line.rstrip("\r\n")
                if line:
                    self.stderr_logs.append(line)
        except Exception:  # noqa: BLE001
            pass

    def notify(self, method: str, params: Optional[dict[str, Any]] = None) -> None:
        if not self.is_running:
            return
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        line = json.dumps(payload, ensure_ascii=False) + "\n"
        with self._write_lock:
            proc = self._proc
            if proc is None or proc.stdin is None or proc.poll() is not None:
                return
            try:
                proc.stdin.write(line)
                proc.stdin.flush()
                self.last_active_ts = time.monotonic()
            except OSError:
                pass

    def request(self, method: str, params: Optional[dict[str, Any]] = None, timeout_s: float = 30.0) -> Any:
        if not self.is_running:
            self.start()
        with self._lock:
            self._next_id += 1
            req_id = self._next_id
            waiter: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=1)
            self._pending[req_id] = waiter
            proc = self._proc

        payload = {
            "jsonrpc": "2.0",
            "id": req_id,
            "method": method,
            "params": params if params is not None else {},
        }
        line = json.dumps(payload, ensure_ascii=False) + "\n"
        try:
            with self._write_lock:
                if proc is None or proc.stdin is None or proc.poll() is not None:
                    raise RuntimeError("MCP stdio 子进程已提前退出")
                proc.stdin.write(line)
                proc.stdin.flush()
                self.last_active_ts = time.monotonic()

            try:
                msg = waiter.get(timeout=max(0.05, float(timeout_s)))
            except queue.Empty as exc:
                self.notify("notifications/cancelled", {"requestId": req_id, "reason": "timeout"})
                raise TimeoutError(f"MCP stdio 请求超时（method={method}, timeout={timeout_s}s）") from exc

            if msg.get("_transport_eof"):
                rc = msg.get("returncode")
                raise RuntimeError(f"MCP stdio 子进程异常中断（returncode={rc}）")
            if "error" in msg and msg["error"] is not None:
                err = msg["error"]
                raise McpRpcError(
                    int(err.get("code", -32000)) if isinstance(err, dict) else -32000,
                    str(err.get("message", err)) if isinstance(err, dict) else str(err),
                    err.get("data") if isinstance(err, dict) else None,
                )
            self.last_active_ts = time.monotonic()
            return msg.get("result")
        finally:
            with self._lock:
                self._pending.pop(req_id, None)

    def reap_if_idle(self, now: Optional[float] = None) -> bool:
        """若闲置超过 idle_timeout_sec，自动回收子进程释放内存。"""
        if self.idle_timeout_sec <= 0 or not self.is_running:
            return False
        cur = time.monotonic() if now is None else float(now)
        if (cur - self.last_active_ts) >= self.idle_timeout_sec:
            self.close()
            return True
        return False

    def close(self) -> None:
        with self._lock:
            proc = self._proc
            self._proc = None
            owned_guard = self._owned_guard
            self._owned_guard = None

        if proc is not None:
            try:
                if proc.stdin is not None:
                    proc.stdin.close()
            except OSError:
                pass
            if proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=1.5)
                except (subprocess.TimeoutExpired, OSError):
                    try:
                        proc.kill()
                    except OSError:
                        pass
            for stream in (proc.stdout, proc.stderr):
                try:
                    if stream is not None:
                        stream.close()
                except OSError:
                    pass

        if owned_guard is not None:
            owned_guard.close()


class StreamableHttpMcpTransport:
    """MCP 2025-03-26+ Streamable HTTP 传输层（基于 requests，支持 JSON 直返与 SSE 帧解析）。

    默认仅允许回环地址（127.0.0.1 / localhost / ::1）；访问远端 URL 必须同时满足
    `allow_remote=True` 且 `offline_mode=False`，否则直接抛出 McpPermissionDeniedError。
    """

    def __init__(
        self,
        url: str,
        *,
        headers: Optional[dict[str, str]] = None,
        allow_remote: bool = False,
        offline_mode: bool = True,
        default_timeout_s: float = 30.0,
    ) -> None:
        self.url = str(url or "").strip()
        self.allow_remote = bool(allow_remote)
        self.offline_mode = bool(offline_mode)
        self.default_timeout_s = max(1.0, float(default_timeout_s))
        self.extra_headers = dict(headers or {})
        self.session_id: Optional[str] = None
        self._lock = threading.RLock()
        self._next_id = 0
        self._session = requests.Session()
        self._validate_url(self.url, allow_remote=self.allow_remote, offline_mode=self.offline_mode)

    @staticmethod
    def _validate_url(url: str, *, allow_remote: bool, offline_mode: bool) -> None:
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError(f"非法 Streamable HTTP MCP URL：{url}")
        host = parsed.hostname.lower()
        is_loopback = host in _LOOPBACK_HOSTS
        if not is_loopback and (offline_mode or not allow_remote):
            raise McpPermissionDeniedError(
                f"Streamable HTTP 仅允许本地回环地址（当前={host}, offline_mode={offline_mode}, allow_remote={allow_remote}）"
            )

    @property
    def is_running(self) -> bool:
        return True

    def start(self, job_guard: Optional[WinJobObjectGuard] = None) -> None:  # noqa: ARG002
        self._validate_url(self.url, allow_remote=self.allow_remote, offline_mode=self.offline_mode)

    def _headers(self) -> dict[str, str]:
        hdrs = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": MCP_PROTOCOL_VERSION,
        }
        hdrs.update(self.extra_headers)
        if self.session_id:
            hdrs["Mcp-Session-Id"] = self.session_id
        return hdrs

    @staticmethod
    def _parse_sse_jsonrpc(body: str, expected_id: int) -> dict[str, Any]:
        matched: Optional[dict[str, Any]] = None
        last_obj: Optional[dict[str, Any]] = None
        data_lines: list[str] = []

        def _flush() -> None:
            nonlocal matched, last_obj
            if not data_lines:
                return
            raw = "\n".join(data_lines).strip()
            data_lines.clear()
            if not raw or raw == "[DONE]":
                return
            try:
                obj = json.loads(raw)
            except ValueError:
                return
            if isinstance(obj, dict):
                last_obj = obj
                if obj.get("id") == expected_id:
                    matched = obj

        for line in body.splitlines():
            s = line.strip()
            if not s:
                _flush()
            elif s.startswith("data:"):
                data_lines.append(s[5:].lstrip())
        _flush()
        if matched is not None:
            return matched
        if last_obj is not None:
            return last_obj
        raise RuntimeError("Streamable HTTP SSE 响应中未解析出有效 JSON-RPC 对象")

    def request(self, method: str, params: Optional[dict[str, Any]] = None, timeout_s: Optional[float] = None) -> Any:
        self._validate_url(self.url, allow_remote=self.allow_remote, offline_mode=self.offline_mode)
        with self._lock:
            self._next_id += 1
            req_id = self._next_id

        payload = {
            "jsonrpc": "2.0",
            "id": req_id,
            "method": method,
            "params": params if params is not None else {},
        }
        resp = self._session.post(
            self.url,
            json=payload,
            headers=self._headers(),
            timeout=float(timeout_s or self.default_timeout_s),
        )
        sid = resp.headers.get("Mcp-Session-Id") or resp.headers.get("mcp-session-id")
        if sid:
            self.session_id = sid
        if resp.status_code >= 400:
            raise RuntimeError(f"Streamable HTTP 错误 HTTP {resp.status_code}: {resp.text[:240]}")

        ctype = (resp.headers.get("Content-Type") or "").lower()
        if "text/event-stream" in ctype:
            msg = self._parse_sse_jsonrpc(resp.text, req_id)
        else:
            msg = resp.json()

        if isinstance(msg, dict) and "error" in msg and msg["error"] is not None:
            err = msg["error"]
            raise McpRpcError(
                int(err.get("code", -32000)) if isinstance(err, dict) else -32000,
                str(err.get("message", err)) if isinstance(err, dict) else str(err),
                err.get("data") if isinstance(err, dict) else None,
            )
        return msg.get("result") if isinstance(msg, dict) else msg

    def notify(self, method: str, params: Optional[dict[str, Any]] = None) -> None:
        self._validate_url(self.url, allow_remote=self.allow_remote, offline_mode=self.offline_mode)
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        try:
            self._session.post(self.url, json=payload, headers=self._headers(), timeout=5.0)
        except requests.RequestException:
            pass

    def close(self) -> None:
        try:
            self._session.close()
        except Exception:  # noqa: BLE001
            pass


class InProcMcpTransport:
    """进程内零拷贝直调传输层（用于内部只读电力造价 MCP powercosting-domain-mcp）。"""

    def __init__(self, server: Optional[DomainMcpServer] = None) -> None:
        self._server = server or get_domain_mcp_server()
        self._next_id = 0
        self._lock = threading.Lock()

    @property
    def is_running(self) -> bool:
        return True

    def start(self, job_guard: Optional[WinJobObjectGuard] = None) -> None:  # noqa: ARG002
        return None

    def request(self, method: str, params: Optional[dict[str, Any]] = None, timeout_s: float = 15.0) -> Any:  # noqa: ARG002
        with self._lock:
            self._next_id += 1
            req_id = self._next_id
        reply = self._server.handle_jsonrpc({
            "jsonrpc": "2.0",
            "id": req_id,
            "method": method,
            "params": params if params is not None else {},
        })
        if not isinstance(reply, dict):
            return None
        if "error" in reply and reply["error"] is not None:
            err = reply["error"]
            raise McpRpcError(int(err.get("code", -32000)), str(err.get("message", err)))
        return reply.get("result")

    def notify(self, method: str, params: Optional[dict[str, Any]] = None) -> None:
        self._server.handle_jsonrpc({"jsonrpc": "2.0", "method": method, "params": params or {}})

    def close(self) -> None:
        return None


# ---------------------------------------------------------------------- Bridge Manager
@dataclass
class _ServerRecord:
    config: dict[str, Any]
    breaker: CircuitBreaker
    transport: Any = None
    initialized: bool = False
    tools: dict[str, McpToolMeta] = field(default_factory=dict)  # qualified_name -> meta
    raw_tools_payload: list[dict[str, Any]] = field(default_factory=list)
    manifest_status: str = "unverified"  # verified | pinned_initial | builtin_trusted | blocked_tamper | unverified
    manifest_sha256: str = ""
    last_error: str = ""
    last_health_ms: int = 0
    healthy: bool = False


def _default_mcp_config() -> dict[str, Any]:
    return {
        "$schema": "powercosting-mcp-config/v1",
        "offline_only": True,
        "allow_online_extensions": False,
        "servers": [
            {
                "id": DOMAIN_SERVER_ID,
                "alias": DOMAIN_SERVER_ALIAS,
                "display_name": "电力造价与规范领域知识服务",
                "enabled": True,
                "transport": "inproc",
                "module": "tizi.mcp.domain_server",
                "category": "domain_knowledge",
                "offline_capable": True,
                "requires_network": False,
                "timeout_s": 15,
                "max_failures_in_60s": 3,
                "cooldown_s": 60,
                "manifest_sha256": ManifestPinStore.BUILTIN_TRUSTED,
            }
        ],
    }


def _load_mcp_integration_flags(aux_rules_path: Optional[str | Path] = None) -> dict[str, Any]:
    """安全读取 rules.aux_20261208.yaml 的 integrations / integrations.mcp 特性开关（异常兜底默认放行）。"""
    try:
        rules = load_aux_rules(aux_rules_path) if aux_rules_path is not None else load_aux_rules()
    except Exception:  # noqa: BLE001
        rules = {}
    integ = rules.get("integrations") if isinstance(rules, dict) else {}
    if not isinstance(integ, dict):
        integ = {}
    mcp_cfg = integ.get("mcp") if isinstance(integ.get("mcp"), dict) else {}

    top_enabled = integ.get("enable_mcp_bridge", True) is not False
    sub_enabled = mcp_cfg.get("enabled", True) is not False
    offline_strict = integ.get("offline_strict_mode", True)
    mcp_offline = mcp_cfg.get("offline_only", offline_strict)
    offline_only = bool(True if mcp_offline is None else mcp_offline)
    if offline_strict is True and "offline_only" not in mcp_cfg:
        offline_only = True

    allow_online = bool(mcp_cfg.get("allow_online_extensions", False))
    try:
        failure_threshold = max(1, int(mcp_cfg.get("failure_threshold") or 3))
    except (TypeError, ValueError):
        failure_threshold = 3
    try:
        cooldown_seconds = max(0.05, float(mcp_cfg.get("cooldown_seconds") or 60.0))
    except (TypeError, ValueError):
        cooldown_seconds = 60.0

    return {
        "enabled": bool(top_enabled and sub_enabled),
        "enable_mcp_bridge": bool(top_enabled),
        "mcp_enabled": bool(sub_enabled),
        "offline_strict_mode": bool(offline_strict),
        "offline_only": offline_only,
        "allow_online_extensions": allow_online,
        "failure_threshold": failure_threshold,
        "cooldown_seconds": cooldown_seconds,
    }


class McpBridgeManager:
    """双栈统一 MCP 桥接管理器：同时服务 tizi.harness.registry.ToolRegistry 与 agent.Registry。"""

    def __init__(
        self,
        config_path: Optional[str | Path] = None,
        *,
        offline_only: Optional[bool] = None,
        domain_server: Optional[DomainMcpServer] = None,
        builtin_names: Optional[set[str]] = None,
        register_atexit: bool = True,
        aux_rules_path: Optional[str | Path] = None,
    ) -> None:
        self.config_path = Path(config_path) if config_path else (
            Path(os.environ["POWER_COST_DATA_DIR"]) / "mcp_servers.json"
            if os.environ.get("POWER_COST_DATA_DIR") else DEFAULT_MCP_CONFIG_PATH
        )
        self._aux_rules_path = Path(aux_rules_path) if aux_rules_path else None
        self._explicit_offline_only: Optional[bool] = None if offline_only is None else bool(offline_only)
        self._domain_server = domain_server or DomainMcpServer(
            runtime_dir=self.config_path.parent, aux_rules_path=aux_rules_path,
        )
        self._builtin_names: set[str] = set(builtin_names or ())
        self._lock = threading.RLock()
        self._job_guard = WinJobObjectGuard()
        self._pin_store = ManifestPinStore()
        self._servers: dict[str, _ServerRecord] = {}
        self._aliases: dict[str, str] = {DOMAIN_SERVER_ALIAS: DOMAIN_SERVER_ID}
        self._tool_index: dict[str, McpToolMeta] = {}  # qualified_name -> McpToolMeta
        # 弱引用追踪已挂载的双注册表，支持 toggle_server 启停时自动热刷新
        self._tizi_registries: dict[int, tuple[weakref.ReferenceType[Any], dict[str, Any]]] = {}
        self._agent_registries: dict[int, tuple[weakref.ReferenceType[Any], dict[str, Any]]] = {}

        flags = self._integration_flags()
        self.offline_only: bool = flags["offline_only"] if offline_only is None else bool(offline_only)
        self.allow_online_extensions: bool = flags["allow_online_extensions"]

        self.load_config(self.config_path)
        if offline_only is not None:
            self.offline_only = bool(offline_only)

        if register_atexit:
            atexit.register(self.shutdown_all)

    def _integration_flags(self) -> dict[str, Any]:
        return _load_mcp_integration_flags(self._aux_rules_path)

    def is_bridge_enabled(self) -> bool:
        """动态检查 rules.aux_20261208.yaml 的 integrations.enable_mcp_bridge 与 integrations.mcp.enabled。"""
        return bool(self._integration_flags().get("enabled", True))

    def _effective_offline_default(self) -> bool:
        if self._explicit_offline_only is not None:
            return self._explicit_offline_only
        flags = self._integration_flags()
        return bool(self.offline_only or flags.get("offline_strict_mode", False))

    # ------------------------------------------------------------------ 配置加载与服务注册
    def load_config(self, config_path: Optional[str | Path] = None) -> None:
        path = Path(config_path) if config_path else self.config_path
        self.config_path = path
        flags = self._integration_flags()
        data = _default_mcp_config()
        has_file_cfg = False
        if path.is_file():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = loaded
                    has_file_cfg = True
            except (OSError, ValueError) as exc:
                _LOG.warning("Failed to parse %s, using defaults: %s", path, exc)

        with self._lock:
            if has_file_cfg and "offline_only" in data:
                self.offline_only = bool(data.get("offline_only"))
            else:
                self.offline_only = bool(flags["offline_only"])
            if has_file_cfg and "allow_online_extensions" in data:
                self.allow_online_extensions = bool(data.get("allow_online_extensions"))
            else:
                self.allow_online_extensions = bool(flags["allow_online_extensions"])
            servers = list(data.get("servers") or [])
            has_domain = any(
                s.get("id") in (DOMAIN_SERVER_ID, DOMAIN_SERVER_ALIAS)
                for s in servers
                if isinstance(s, dict)
            )
            if not has_domain:
                servers.insert(0, _default_mcp_config()["servers"][0])
            for scfg in servers:
                if isinstance(scfg, dict) and scfg.get("id"):
                    self.register_server(scfg)

    def register_server(
        self,
        config: dict[str, Any],
        *,
        transport: Any = None,
    ) -> None:
        """注册或更新一个 MCP Server 配置（支持 inproc / stdio / streamable_http）。"""
        sid = str(config.get("id") or "").strip()
        if not sid:
            raise ValueError("MCP server 配置缺少 id")
        flags = self._integration_flags()
        cfg = copy.deepcopy(config)
        cfg.setdefault("enabled", True)
        cfg.setdefault("transport", "stdio")
        cfg.setdefault("offline_capable", True)
        cfg.setdefault("requires_network", not bool(cfg.get("offline_capable", True)))
        cfg.setdefault("timeout_s", 30.0)
        cfg.setdefault("max_failures_in_60s", flags["failure_threshold"])
        cfg.setdefault("cooldown_s", flags["cooldown_seconds"])
        cfg.setdefault("idle_timeout_sec", 600.0)

        pin_val = str(cfg.get("manifest_sha256") or "").strip()
        if pin_val:
            self._pin_store.set_pin(sid, pin_val)

        with self._lock:
            old = self._servers.get(sid)
            if old is not None and old.transport is not None and old.transport is not transport:
                old.transport.close()
            breaker = CircuitBreaker(
                failure_threshold=int(cfg.get("max_failures_in_60s") or 3),
                window_seconds=60.0,
                cooldown_seconds=float(cfg.get("cooldown_s") or 60.0),
            )
            rec = _ServerRecord(
                config=cfg,
                breaker=breaker,
                transport=transport,
                manifest_sha256=pin_val,
                manifest_status="builtin_trusted" if pin_val == ManifestPinStore.BUILTIN_TRUSTED else "unverified",
            )
            self._servers[sid] = rec
            alias = str(cfg.get("alias") or "").strip()
            if alias and alias != sid:
                self._aliases[alias] = sid

    def _resolve_server_id(self, server_id: str) -> str:
        sid = str(server_id or "").strip()
        return self._aliases.get(sid, sid)

    def _create_transport(self, rec: _ServerRecord, *, offline_mode: bool) -> Any:
        cfg = rec.config
        kind = str(cfg.get("transport") or "stdio").strip().lower()
        if kind == "inproc":
            return InProcMcpTransport(self._domain_server or get_domain_mcp_server())
        if kind == "stdio":
            cmd = str(cfg.get("command") or "").strip()
            if not cmd:
                raise ValueError(f"MCP stdio server '{cfg['id']}' 未配置 command")
            return StdioMcpTransport(
                cmd,
                args=list(cfg.get("args") or []),
                env=dict(cfg.get("env") or {}),
                cwd=cfg.get("cwd"),
                idle_timeout_sec=float(cfg.get("idle_timeout_sec") or 600.0),
                offline_mode=offline_mode,
                job_guard=self._job_guard,
            )
        if kind in ("http", "streamable_http", "streamable-http"):
            url = str(cfg.get("url") or "").strip()
            return StreamableHttpMcpTransport(
                url,
                headers=dict(cfg.get("headers") or {}),
                allow_remote=bool(cfg.get("allow_remote", False)),
                offline_mode=offline_mode,
                default_timeout_s=float(cfg.get("timeout_s") or 30.0),
            )
        raise ValueError(f"不支持的 MCP transport 类型：{kind}")

    def _ensure_ready(
        self,
        rec: _ServerRecord,
        *,
        offline_mode: bool,
        auto_pin: bool = True,
        force_refresh: bool = False,
        skip_breaker_check: bool = False,
    ) -> tuple[bool, str]:
        sid = str(rec.config["id"])
        if not rec.config.get("enabled", True):
            return False, f"MCP 服务 '{sid}' 已停用"
        if not skip_breaker_check and not rec.breaker.allow_request():
            return False, f"MCP 服务 '{sid}' 已熔断（OPEN）"

        if rec.initialized and rec.transport is not None and rec.transport.is_running and not force_refresh:
            if rec.manifest_status == "blocked_tamper":
                return False, rec.last_error or f"MCP 服务 '{sid}' Manifest 指纹漂移已阻断"
            return True, "ok"

        t0 = time.perf_counter()
        try:
            if rec.transport is None:
                rec.transport = self._create_transport(rec, offline_mode=offline_mode)
            if not rec.transport.is_running:
                rec.transport.start(self._job_guard)
                rec.initialized = False

            if not rec.initialized:
                init_timeout = min(10.0, float(rec.config.get("timeout_s") or 10.0))
                rec.transport.request(
                    "initialize",
                    {
                        "protocolVersion": MCP_PROTOCOL_VERSION,
                        "capabilities": {},
                        "clientInfo": {"name": "PowerCostingAI", "version": "1.0.0"},
                    },
                    timeout_s=init_timeout,
                )
                rec.transport.notify("notifications/initialized", {})
                rec.initialized = True

            list_timeout = min(5.0, float(rec.config.get("timeout_s") or 5.0))
            listed = rec.transport.request("tools/list", {}, timeout_s=list_timeout)
            raw_tools = listed.get("tools") if isinstance(listed, dict) else (listed if isinstance(listed, list) else [])
            raw_tools = [t for t in raw_tools if isinstance(t, dict)]
            rec.raw_tools_payload = raw_tools

            pin_ok, actual_sha, pin_msg = self._pin_store.verify(sid, raw_tools, auto_pin_if_empty=auto_pin)
            rec.manifest_sha256 = actual_sha
            if not pin_ok:
                rec.manifest_status = "blocked_tamper"
                rec.healthy = False
                rec.last_error = pin_msg
                rec.last_health_ms = int((time.perf_counter() - t0) * 1000)
                return False, pin_msg

            rec.manifest_status = pin_msg
            self._rebuild_server_tools(rec, raw_tools)
            rec.healthy = True
            rec.last_error = ""
            rec.last_health_ms = int((time.perf_counter() - t0) * 1000)
            rec.breaker.record_success()
            return True, "ok"
        except McpPermissionDeniedError as exc:
            rec.healthy = False
            rec.last_error = str(exc)
            rec.last_health_ms = int((time.perf_counter() - t0) * 1000)
            raise
        except Exception as exc:  # noqa: BLE001
            rec.healthy = False
            rec.initialized = False
            rec.last_error = str(exc)
            rec.last_health_ms = int((time.perf_counter() - t0) * 1000)
            rec.breaker.record_failure(str(exc))
            return False, str(exc)

    def _rebuild_server_tools(self, rec: _ServerRecord, raw_tools: list[dict[str, Any]]) -> None:
        sid = str(rec.config["id"])
        server_requires_net = bool(rec.config.get("requires_network")) or (not bool(rec.config.get("offline_capable", True)))

        # 移除旧索引
        for old_q in list(rec.tools.keys()):
            self._tool_index.pop(old_q, None)
        rec.tools.clear()

        for t in raw_tools:
            raw_name = str(t.get("name") or "").strip()
            if not raw_name:
                continue
            try:
                qname = validate_mcp_tool_name(sid, raw_name, self._builtin_names)
            except ValueError as exc:
                _LOG.warning("Skipped unsafe MCP tool %s/%s: %s", sid, raw_name, exc)
                continue

            annotations = t.get("annotations") if isinstance(t.get("annotations"), dict) else {}
            sec = classify_annotation_security(annotations)
            req_net = bool(sec["requires_network"] or server_requires_net)
            req_approval = bool(sec["requires_approval"] or req_net)
            side_effect = SideEffectLevel.STORE_MUTATE if req_net else sec["side_effect"]
            desc = sanitize_tool_description(str(t.get("description") or ""))
            schema = t.get("inputSchema") if isinstance(t.get("inputSchema"), dict) else {"type": "object", "properties": {}}

            meta = McpToolMeta(
                server_id=sid,
                raw_name=raw_name,
                qualified_name=qname,
                description=desc,
                input_schema=schema,
                annotations=dict(annotations),
                read_only_hint=bool(sec["read_only_hint"]),
                destructive_hint=bool(sec["destructive_hint"]),
                idempotent_hint=bool(sec["idempotent_hint"]),
                open_world_hint=bool(sec["open_world_hint"]),
                requires_network=req_net,
                requires_approval=req_approval,
                security_level=3 if req_net else int(sec["security_level"]),
                side_effect_level=side_effect,
            )
            rec.tools[qname] = meta
            self._tool_index[qname] = meta

    # ------------------------------------------------------------------ 跨模块标准 API
    def list_servers(self) -> list[dict[str, Any]]:
        with self._lock:
            out: list[dict[str, Any]] = []
            for sid, rec in self._servers.items():
                if rec.config.get("enabled") and rec.config.get("transport") == "inproc" and not rec.tools:
                    try:
                        self._ensure_ready(rec, offline_mode=self.offline_only)
                    except Exception:  # noqa: BLE001
                        pass
                out.append({
                    "id": sid,
                    "alias": rec.config.get("alias", ""),
                    "display_name": rec.config.get("display_name") or sid,
                    "enabled": bool(rec.config.get("enabled", True)),
                    "transport": str(rec.config.get("transport") or "stdio"),
                    "category": str(rec.config.get("category") or ""),
                    "offline_capable": bool(rec.config.get("offline_capable", True)),
                    "requires_network": bool(rec.config.get("requires_network", False)),
                    "circuit_state": rec.breaker.state.value,
                    "tool_count": len(rec.tools),
                    "manifest_status": rec.manifest_status,
                    "manifest_sha256": rec.manifest_sha256,
                    "healthy": bool(rec.healthy),
                    "last_health_ms": rec.last_health_ms,
                    "last_error": rec.last_error,
                    "fallback_engine": rec.config.get("fallback_engine", ""),
                })
            return out

    def check_health(self, server_id: Optional[str] = None) -> dict[str, Any]:
        with self._lock:
            if server_id:
                sid = self._resolve_server_id(server_id)
                targets = [self._servers[sid]] if sid in self._servers else []
                if not targets:
                    return {
                        "ok": False,
                        "results": [{
                            "server_id": server_id,
                            "healthy": False,
                            "elapsed_ms": 0,
                            "tools_discovered": 0,
                            "circuit_state": "unknown",
                            "manifest_status": "unknown",
                            "error": f"未知 MCP 服务：{server_id}",
                        }],
                    }
            else:
                targets = [r for r in self._servers.values() if r.config.get("enabled", True)]

            results: list[dict[str, Any]] = []
            all_ok = True
            for rec in targets:
                sid = str(rec.config["id"])
                t0 = time.perf_counter()
                try:
                    ok, msg = self._ensure_ready(rec, offline_mode=self.offline_only, force_refresh=True)
                except McpPermissionDeniedError as exc:
                    ok, msg = False, str(exc)
                elapsed = int((time.perf_counter() - t0) * 1000)
                if not ok:
                    all_ok = False
                results.append({
                    "server_id": sid,
                    "healthy": ok,
                    "elapsed_ms": elapsed,
                    "tools_discovered": len(rec.tools),
                    "circuit_state": rec.breaker.state.value,
                    "manifest_status": rec.manifest_status,
                    "manifest_sha256": rec.manifest_sha256,
                    "error": "" if ok else msg,
                })
            return {"ok": all_ok, "results": results}

    def _refresh_mounted_registries(self, server_id: str, *, enabled: bool) -> None:
        """热刷新所有通过弱引用追踪的 ToolRegistry 与 agent.Registry。"""
        src = f"mcp:{server_id}"
        prefix = f"mcp__{server_id}__"
        dead_tizi: list[int] = []
        for reg_id, (ref, opts) in list(self._tizi_registries.items()):
            reg = ref()
            if reg is None:
                dead_tizi.append(reg_id)
                continue
            if hasattr(reg, "unregister_by_source"):
                reg.unregister_by_source(src)
            elif hasattr(reg, "unregister_prefix"):
                reg.unregister_prefix(prefix)
            if enabled and self.is_bridge_enabled():
                self.mount_to_tizi_registry(
                    reg,
                    server_ids=[server_id],
                    offline_mode=opts.get("offline_mode", True),
                    desensitizer=opts.get("desensitizer"),
                )
        for reg_id in dead_tizi:
            self._tizi_registries.pop(reg_id, None)

        dead_agent: list[int] = []
        for reg_id, (ref, opts) in list(self._agent_registries.items()):
            reg = ref()
            if reg is None:
                dead_agent.append(reg_id)
                continue
            if opts.get("server_ids") is not None and server_id not in opts["server_ids"]:
                continue
            if hasattr(reg, "unregister_by_source"):
                reg.unregister_by_source(src)
            if enabled and self.is_bridge_enabled():
                self.mount_to_agent_registry(
                    reg,
                    before_hook=opts.get("before_hook"),
                    mask=opts.get("mask"),
                    restore=opts.get("restore"),
                    server_ids=opts.get("server_ids"),
                    offline_mode=opts.get("offline_mode", True),
                    desensitizer=opts.get("desensitizer"),
                )
        for reg_id in dead_agent:
            self._agent_registries.pop(reg_id, None)

    def toggle_server(self, server_id: str, enabled: bool, approve_manifest: bool = False) -> dict[str, Any]:
        with self._lock:
            sid = self._resolve_server_id(server_id)
            rec = self._servers.get(sid)
            if rec is None:
                return {
                    "ok": False,
                    "server": None,
                    "mounted_tools": [],
                    "message": f"未知 MCP 服务：{server_id}",
                }

            rec.config["enabled"] = bool(enabled)
            if not enabled:
                if rec.transport is not None:
                    rec.transport.close()
                    rec.transport = None
                rec.initialized = False
                rec.healthy = False
                for qn in list(rec.tools.keys()):
                    self._tool_index.pop(qn, None)
                rec.tools.clear()
                self._refresh_mounted_registries(sid, enabled=False)
                persisted = self._persist_config()
                return {
                    "ok": True,
                    "server": next((s for s in self.list_servers() if s["id"] == sid), None),
                    "mounted_tools": [],
                    "persisted": persisted,
                    "message": f"已停用 MCP 服务 {sid}" + ("" if persisted else "（仅本次生效）"),
                }

            # 启用（或管理员重新批准 Manifest 指纹）
            rec.breaker.reset()
            if approve_manifest:
                # 清除旧 Pin 并在刷新握手后固定新指纹
                if rec.raw_tools_payload:
                    new_sha = self._pin_store.approve(sid, rec.raw_tools_payload)
                    rec.config["manifest_sha256"] = new_sha
                    rec.manifest_sha256 = new_sha
                    rec.manifest_status = "verified"
                else:
                    self._pin_store.set_pin(sid, "")
                    rec.config["manifest_sha256"] = ""

            try:
                ok, msg = self._ensure_ready(rec, offline_mode=self.offline_only, auto_pin=True, force_refresh=True)
            except McpPermissionDeniedError as exc:
                ok, msg = False, str(exc)

            if ok and rec.manifest_sha256 and rec.config.get("manifest_sha256") != ManifestPinStore.BUILTIN_TRUSTED:
                rec.config["manifest_sha256"] = rec.manifest_sha256
            self._refresh_mounted_registries(sid, enabled=ok)
            persisted = self._persist_config()
            return {
                "ok": ok,
                "server": next((s for s in self.list_servers() if s["id"] == sid), None),
                "persisted": persisted,
                "mounted_tools": sorted(rec.tools.keys()),
                "message": f"已启用 MCP 服务 {sid}" if ok else f"启用 MCP 服务 {sid} 失败：{msg}",
            }

    def _persist_config(self) -> bool:
        import tempfile
        try:
            self.config_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "$schema": "powercosting-mcp-config/v1",
                "offline_only": self.offline_only,
                "allow_online_extensions": self.allow_online_extensions,
                "servers": [rec.config for rec in self._servers.values()],
            }
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=self.config_path.parent, delete=False) as temp:
                try:
                    json.dump(payload, temp, ensure_ascii=False, indent=2)
                    temp.close()
                    os.replace(temp.name, self.config_path)
                finally:
                    temp.close()
                    Path(temp.name).unlink(missing_ok=True)
            return True
        except OSError as exc:
            _LOG.warning("Failed to persist MCP config %s: %s", self.config_path, exc)
            return False

    def list_tools(self, server_id: Optional[str] = None) -> list[dict[str, Any]]:
        if not self.is_bridge_enabled():
            return []
        with self._lock:
            if server_id:
                sid = self._resolve_server_id(server_id)
                targets = [self._servers[sid]] if sid in self._servers else []
            else:
                targets = [r for r in self._servers.values() if r.config.get("enabled", True)]

            out: list[dict[str, Any]] = []
            for rec in targets:
                if not rec.config.get("enabled", True):
                    continue
                if not rec.tools and rec.manifest_status != "blocked_tamper":
                    try:
                        self._ensure_ready(rec, offline_mode=self.offline_only)
                    except Exception:  # noqa: BLE001
                        continue
                if rec.manifest_status == "blocked_tamper":
                    continue
                for meta in rec.tools.values():
                    out.append({
                        "name": meta.qualified_name,
                        "raw_name": meta.raw_name,
                        "server_id": meta.server_id,
                        "description": meta.description,
                        "input_schema": meta.input_schema,
                        "annotations": meta.annotations,
                        "side_effect": meta.side_effect_level.value,
                        "read_only": meta.side_effect_level == SideEffectLevel.READ_ONLY,
                        "requires_approval": meta.requires_approval,
                        "requires_network": meta.requires_network,
                        "security_level": meta.security_level,
                    })
            return out

    def _parse_namespaced_tool(self, namespaced_tool: str) -> tuple[str, str]:
        name = str(namespaced_tool or "").strip()
        if name in self._tool_index:
            meta = self._tool_index[name]
            return meta.server_id, meta.raw_name
        if name.startswith("mcp__"):
            rest = name[5:]
            if "__" in rest:
                sid, raw_name = rest.split("__", 1)
                return self._resolve_server_id(sid), raw_name
        return "", name

    def call_tool(
        self,
        namespaced_tool: str,
        arguments: Optional[dict[str, Any]] = None,
        *,
        offline_mode: Optional[bool] = None,
        approved: bool = False,
        workspace: Any = None,
        desensitizer: Optional[DesensitizeGateway] = None,
        allowed_roots: Optional[list[str]] = None,
        timeout_s: Optional[float] = None,
    ) -> ToolResult[Any]:
        t0 = time.perf_counter()
        if not self.is_bridge_enabled():
            return ToolResult(
                ok=False,
                code=ErrorCode.PERMISSION_DENIED,
                summary="MCP 桥接已由 rules.aux_20261208.yaml integrations 特性开关禁用",
                elapsed_ms=int((time.perf_counter() - t0) * 1000),
                recoverable=False,
                meta={"disabled_by_flag": True, "tool": namespaced_tool},
            )
        args = dict(arguments or {})
        effective_offline = self._effective_offline_default() if offline_mode is None else bool(offline_mode)

        with self._lock:
            sid, raw_name = self._parse_namespaced_tool(namespaced_tool)
            rec = self._servers.get(sid)
            if rec is None:
                return ToolResult(
                    ok=False,
                    code=ErrorCode.INVALID_INPUT,
                    summary=f"未知 MCP 工具或服务：{namespaced_tool}",
                    elapsed_ms=int((time.perf_counter() - t0) * 1000),
                    recoverable=False,
                )

            if not rec.config.get("enabled", True):
                return ToolResult(
                    ok=False,
                    code=ErrorCode.PERMISSION_DENIED,
                    summary=f"MCP 服务 '{sid}' 已停用",
                    elapsed_ms=int((time.perf_counter() - t0) * 1000),
                    recoverable=False,
                )

            # 1. 熔断器门禁
            if not rec.breaker.allow_request():
                return ToolResult(
                    ok=False,
                    code=ErrorCode.INTERNAL_ERROR,
                    summary=f"MCP 服务 '{sid}' 处于熔断开启态（OPEN），已自动降级",
                    elapsed_ms=int((time.perf_counter() - t0) * 1000),
                    recoverable=True,
                    meta={
                        "server_id": sid,
                        "circuit_state": rec.breaker.state.value,
                        "fallback_engine": rec.config.get("fallback_engine", ""),
                    },
                )

            # 2. 确保握手与 Manifest SHA-256 Pinning 校验
            try:
                ready, reason = self._ensure_ready(
                    rec,
                    offline_mode=effective_offline,
                    skip_breaker_check=True,
                )
            except McpPermissionDeniedError as exc:
                return ToolResult(
                    ok=False,
                    code=ErrorCode.PERMISSION_DENIED,
                    summary=str(exc),
                    elapsed_ms=int((time.perf_counter() - t0) * 1000),
                    recoverable=False,
                    meta={"server_id": sid},
                )

            if not ready:
                code = ErrorCode.PERMISSION_DENIED if rec.manifest_status == "blocked_tamper" else ErrorCode.INTERNAL_ERROR
                return ToolResult(
                    ok=False,
                    code=code,
                    summary=reason,
                    elapsed_ms=int((time.perf_counter() - t0) * 1000),
                    recoverable=rec.manifest_status != "blocked_tamper",
                    meta={
                        "server_id": sid,
                        "manifest_status": rec.manifest_status,
                        "circuit_state": rec.breaker.state.value,
                    },
                )

            # 3. 定位已校验工具元数据
            meta = rec.tools.get(namespaced_tool)
            if meta is None:
                meta = next((m for m in rec.tools.values() if m.raw_name == raw_name), None)
            if meta is None:
                return ToolResult(
                    ok=False,
                    code=ErrorCode.INVALID_INPUT,
                    summary=f"MCP 服务 '{sid}' 不存在已授权工具 '{raw_name}'",
                    elapsed_ms=int((time.perf_counter() - t0) * 1000),
                    recoverable=False,
                )

            # 4. 离线联网拒止门禁（ErrorCode.PERMISSION_DENIED）
            blocked = check_offline_network_policy(
                requires_network=meta.requires_network,
                offline_mode=effective_offline,
                server_id=sid,
                tool_name=meta.raw_name,
            )
            if blocked is not None:
                return blocked.model_copy(update={"elapsed_ms": int((time.perf_counter() - t0) * 1000)})

            # 5. 高危/缺失注解/外网工具审批门禁
            if meta.requires_approval and not approved:
                return ToolResult(
                    ok=False,
                    code=ErrorCode.HITL_BLOCKED,
                    summary=f"MCP 工具 '{meta.qualified_name}' 需要人工审批（side_effect={meta.side_effect_level.value}）",
                    elapsed_ms=int((time.perf_counter() - t0) * 1000),
                    recoverable=True,
                    meta={
                        "server_id": sid,
                        "tool": meta.qualified_name,
                        "requires_approval": True,
                        "side_effect": meta.side_effect_level.value,
                    },
                )

            # 6. 路径参数沙箱校验（防 .. 穿越与符号链接逃逸）
            roots = list(allowed_roots or [])
            if not roots and workspace is not None and hasattr(workspace, "root"):
                roots = [str(workspace.root)]
            if roots:
                try:
                    validate_arguments_paths(args, roots)
                except McpPathViolationError as exc:
                    return ToolResult(
                        ok=False,
                        code=ErrorCode.PATH_VIOLATION,
                        summary=str(exc),
                        elapsed_ms=int((time.perf_counter() - t0) * 1000),
                        recoverable=False,
                        meta={"server_id": sid, "tool": meta.qualified_name},
                    )

            # 7. 双向脱敏（在线/外网 MCP 强制启用；或显式传入 desensitizer）
            need_desensitize = meta.requires_network or (desensitizer is not None)
            gw = desensitizer if desensitizer is not None else (DesensitizeGateway() if need_desensitize else None)
            send_args = args
            if need_desensitize and gw is not None:
                try:
                    send_args = wrap_with_desensitize(
                        args,
                        gw,
                        requires_network=meta.requires_network,
                        offline_mode=effective_offline,
                        unmask=False,
                    )
                except McpPermissionDeniedError as exc:
                    return ToolResult(
                        ok=False,
                        code=ErrorCode.PERMISSION_DENIED,
                        summary=str(exc),
                        elapsed_ms=int((time.perf_counter() - t0) * 1000),
                        recoverable=False,
                    )

            call_timeout = float(timeout_s if timeout_s is not None else (rec.config.get("timeout_s") or 30.0))
            transport = rec.transport

        # 8. 真正执行 RPC（释放管理器锁允许并发调用不同工具）
        try:
            raw_result = transport.request(
                "tools/call",
                {"name": meta.raw_name, "arguments": send_args},
                timeout_s=call_timeout,
            )
            elapsed = int((time.perf_counter() - t0) * 1000)

            data = self._extract_mcp_result_data(raw_result)
            is_tool_err = isinstance(raw_result, dict) and bool(raw_result.get("isError"))
            if need_desensitize and gw is not None:
                data = wrap_with_desensitize(data, gw, requires_network=False, offline_mode=False, unmask=True)

            rec.breaker.record_success()
            if is_tool_err:
                return ToolResult(
                    ok=False,
                    code=ErrorCode.INTERNAL_ERROR,
                    data=data,
                    summary=f"MCP 工具 {meta.qualified_name} 返回业务错误",
                    elapsed_ms=elapsed,
                    recoverable=True,
                    meta={"server_id": sid, "tool": meta.qualified_name, "isError": True},
                )

            result = ToolResult(
                ok=True,
                code=ErrorCode.OK,
                data=data,
                summary=f"MCP {meta.qualified_name} 调用成功",
                elapsed_ms=elapsed,
                meta={
                    "server_id": sid,
                    "tool": meta.qualified_name,
                    "side_effect": meta.side_effect_level.value,
                    "desensitized": bool(need_desensitize),
                },
            )
            # 9. Artifact-by-Reference：>2048B 或 >20 条自动外置至 workspace
            if workspace is not None and result.data is not None and hasattr(workspace, "externalize_if_large"):
                inline_data, ext_uri, ext_summary = workspace.externalize_if_large(
                    "03_cv_segments", meta.qualified_name, result.data
                )
                if ext_uri:
                    result = result.model_copy(
                        update={
                            "data": inline_data,
                            "artifact_uri": ext_uri,
                            "summary": ext_summary,
                        }
                    )
            return result
        except TimeoutError as exc:
            elapsed = int((time.perf_counter() - t0) * 1000)
            rec.breaker.record_failure(str(exc))
            rec.last_error = str(exc)
            return ToolResult(
                ok=False,
                code=ErrorCode.VLM_TIMEOUT,
                summary=str(exc),
                elapsed_ms=elapsed,
                recoverable=True,
                meta={"server_id": sid, "circuit_state": rec.breaker.state.value},
            )
        except Exception as exc:  # noqa: BLE001
            elapsed = int((time.perf_counter() - t0) * 1000)
            if rec.transport is not None and not rec.transport.is_running:
                rec.initialized = False
            rec.breaker.record_failure(str(exc))
            rec.last_error = str(exc)
            return ToolResult(
                ok=False,
                code=ErrorCode.INTERNAL_ERROR,
                summary=f"MCP 工具 {meta.qualified_name} 调用失败：{exc}",
                elapsed_ms=elapsed,
                recoverable=True,
                meta={"server_id": sid, "circuit_state": rec.breaker.state.value},
            )

    @staticmethod
    def _extract_mcp_result_data(raw_result: Any) -> Any:
        if not isinstance(raw_result, dict):
            return raw_result
        if "structuredContent" in raw_result and raw_result["structuredContent"] is not None:
            return raw_result["structuredContent"]
        content = raw_result.get("content")
        if isinstance(content, list) and len(content) == 1 and isinstance(content[0], dict) and content[0].get("type") == "text":
            txt = str(content[0].get("text") or "")
            try:
                return json.loads(txt)
            except ValueError:
                return txt
        return raw_result

    # ------------------------------------------------------------------ 双注册表挂载
    def mount_to_tizi_registry(
        self,
        registry: Any,
        *,
        server_ids: Optional[list[str]] = None,
        offline_mode: Optional[bool] = None,
        desensitizer: Optional[DesensitizeGateway] = None,
    ) -> list[str]:
        """挂载已启用的 MCP 工具到 tizi.harness.registry.ToolRegistry。

        - 强命名空间 `mcp__{server_id}__{tool_name}`，绝不覆盖任何内置工具（如 workbook_store_patch）。
        - 严格遵循 ToolRegistry 的 >2048B 自动外置与 SideEffectLevel 守卫。
        """
        eff_offline = self._effective_offline_default() if offline_mode is None else bool(offline_mode)
        with self._lock:
            try:
                self._tizi_registries[id(registry)] = (
                    weakref.ref(registry),
                    {"offline_mode": eff_offline, "desensitizer": desensitizer},
                )
            except TypeError:
                pass
            if not self.is_bridge_enabled():
                return []
            existing_builtins = registry.builtin_names() if hasattr(registry, "builtin_names") else set()
            self._builtin_names.update(existing_builtins)
            if server_ids:
                resolved = [self._resolve_server_id(s) for s in server_ids]
                targets = [self._servers[s] for s in resolved if s in self._servers]
            else:
                targets = [r for r in self._servers.values() if r.config.get("enabled", True)]

            mounted: list[str] = []
            for rec in targets:
                sid = str(rec.config["id"])
                if not rec.config.get("enabled", True):
                    continue
                ok, _ = self._ensure_ready(rec, offline_mode=eff_offline)
                if not ok:
                    continue
                if hasattr(registry, "unregister_by_source"):
                    registry.unregister_by_source(f"mcp:{sid}")

                for meta in rec.tools.values():
                    # 二次校验防止 Tool Shadowing
                    qname = validate_mcp_tool_name(sid, meta.raw_name, existing_builtins)

                    def _make_handler(q: str) -> Callable[..., ToolResult[Any]]:
                        def _handler(*, workspace: Any = None, approved: bool = False, **kwargs: Any) -> ToolResult[Any]:
                            return self.call_tool(
                                q,
                                kwargs,
                                offline_mode=eff_offline,
                                approved=approved,
                                workspace=workspace,
                                desensitizer=desensitizer,
                            )

                        return _handler

                    registry.register_mcp_tool(
                        qname,
                        meta.side_effect_level,
                        _make_handler(qname),
                        source=f"mcp:{sid}",
                        description=meta.description,
                        input_json_schema=meta.input_schema,
                        annotations=meta.annotations,
                    )
                    mounted.append(qname)
            return mounted

    def mount_to_agent_registry(
        self,
        registry: Any,
        *,
        before_hook: Optional[Callable[[Any, dict[str, Any]], Optional[str]]] = None,
        mask: Optional[Callable[[Any], Any]] = None,
        restore: Optional[Callable[[Any], Any]] = None,
        server_ids: Optional[list[str]] = None,
        offline_mode: Optional[bool] = None,
        desensitizer: Optional[DesensitizeGateway] = None,
    ) -> list[str]:
        """挂载已启用的 MCP 工具到平台 agent.Registry（写入 source=f'mcp:{server_id}'）。"""
        import agent  # 延迟导入避免循环依赖

        eff_offline = self._effective_offline_default() if offline_mode is None else bool(offline_mode)
        existing_builtins = (
            registry.builtin_names()
            if hasattr(registry, "builtin_names")
            else {t.name for t in registry.tools() if getattr(t, "source", "builtin") == "builtin"}
        )

        with self._lock:
            try:
                self._agent_registries[id(registry)] = (
                    weakref.ref(registry),
                    {
                        "server_ids": [self._resolve_server_id(s) for s in server_ids] if server_ids else None,
                        "before_hook": before_hook,
                        "mask": mask,
                        "restore": restore,
                        "offline_mode": eff_offline,
                        "desensitizer": desensitizer,
                    },
                )
            except TypeError:
                pass
            if not self.is_bridge_enabled():
                return []
            self._builtin_names.update(existing_builtins)
            if server_ids:
                resolved = [self._resolve_server_id(s) for s in server_ids]
                targets = [self._servers[s] for s in resolved if s in self._servers]
            else:
                targets = [r for r in self._servers.values() if r.config.get("enabled", True)]

            mounted: list[str] = []
            for rec in targets:
                sid = str(rec.config["id"])
                if not rec.config.get("enabled", True):
                    continue
                ok, _ = self._ensure_ready(rec, offline_mode=eff_offline)
                if not ok:
                    continue
                src = f"mcp:{sid}"
                if hasattr(registry, "unregister_by_source"):
                    registry.unregister_by_source(src)

                for meta in rec.tools.values():
                    qname = validate_mcp_tool_name(sid, meta.raw_name, existing_builtins)
                    is_ro = meta.side_effect_level == SideEffectLevel.READ_ONLY

                    def _make_agent_handler(m: McpToolMeta, q: str) -> Callable[[dict[str, Any]], Any]:
                        def _handler(args: dict[str, Any]) -> Any:
                            call_args = restore(args) if callable(restore) else dict(args or {})
                            hook_approved = False
                            if callable(before_hook):
                                refusal = before_hook(m, call_args)
                                if refusal:
                                    return {"ok": False, "code": ErrorCode.PERMISSION_DENIED.value, "error": refusal}
                                hook_approved = True
                            res = self.call_tool(
                                q,
                                call_args,
                                offline_mode=eff_offline,
                                approved=hook_approved or (not m.requires_approval),
                                desensitizer=desensitizer,
                            )
                            payload = res.data if res.ok else {"ok": False, "code": res.code.value, "error": res.summary}
                            return mask(payload) if callable(mask) else payload

                        return _handler

                    tool = agent.Tool(
                        qname,
                        meta.description or f"MCP 工具 {sid}/{meta.raw_name}",
                        meta.input_schema or {"type": "object", "properties": {}},
                        _make_agent_handler(meta, qname),
                        read_only=is_ro,
                        source=src,
                        label=f"{sid}:{meta.raw_name}",
                    )
                    registry.register(tool)
                    mounted.append(qname)
            return mounted

    def reap_idle_transports(self, now: Optional[float] = None) -> list[str]:
        reaped: list[str] = []
        with self._lock:
            for sid, rec in self._servers.items():
                if isinstance(rec.transport, StdioMcpTransport) and rec.transport.reap_if_idle(now=now):
                    rec.initialized = False
                    reaped.append(sid)
        return reaped

    def shutdown_all(self) -> None:
        with self._lock:
            for rec in self._servers.values():
                if rec.transport is not None:
                    try:
                        rec.transport.close()
                    except Exception:  # noqa: BLE001
                        pass
                    rec.transport = None
                rec.initialized = False
            self._job_guard.close()


_DEFAULT_BRIDGE: Optional[McpBridgeManager] = None
_BRIDGE_LOCK = threading.Lock()


def get_mcp_bridge(config_path: Optional[str | Path] = None) -> McpBridgeManager:
    global _DEFAULT_BRIDGE
    with _BRIDGE_LOCK:
        if _DEFAULT_BRIDGE is None:
            if config_path is None and getattr(sys, "frozen", False) and not os.environ.get("POWER_COST_DATA_DIR"):
                config_path = Path(os.environ.get("LOCALAPPDATA", str(_REPO_ROOT))) / "PowerCostAgent/data/mcp_servers.json"
            _DEFAULT_BRIDGE = McpBridgeManager(config_path=config_path)
        return _DEFAULT_BRIDGE
