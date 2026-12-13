# -*- coding: utf-8 -*-
"""L1 信息边界层：双向脱敏网关（DesensitizeGateway）与受限 VLM 视觉调用网关（VlmGateway）。"""
from __future__ import annotations

import base64
import io
import json
import logging
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

from PIL import Image

_LOG = logging.getLogger("tizi.harness.gateway")

MAX_CROPS_PER_CALL = 3
MAX_IMAGE_EDGE_PX = 1568
DEFAULT_CONCURRENCY = 4

_WIN_ABS_PATH_RE = re.compile(r"[A-Za-z]:\\[^\s\"'<>|]+")
_UNIX_ABS_PATH_RE = re.compile(r"/(?:Users|home|var|tmp|opt|mnt)/[^\s\"'<>|]+")
_SUBSTATION_RE = re.compile(r"[\u4e00-\u9fff]{2,8}(?:变电站|换流站|开关站|升压站)")
_ORG_UNIT_RE = re.compile(
    r"[\u4e00-\u9fff]{2,14}(?:勘察设计研究院|电力设计院|送变电设计有限公司|设计有限公司|供电局|电网有限责任公司)"
)


class DesensitizeGateway:
    """发往外部模型前做路径/工程名/变电站名/设计单位双向脱敏，返回后无感还原。"""

    def __init__(self, doc_aliases: Optional[dict[str, str]] = None, project_names: Optional[list[str]] = None):
        self._lock = threading.RLock()
        self._fwd: dict[str, str] = {}
        self._rev: dict[str, str] = {}
        self._dyn_seq = 0
        for idx, (orig, alias) in enumerate((doc_aliases or {}).items(), 1):
            if orig:
                tag = alias or f"DOC_{idx:02d}"
                self._register(orig, tag)
        for idx, pname in enumerate(project_names or [], 1):
            if pname and len(pname) >= 3:
                self._register(pname, f"PROJECT_{idx}")

    def _register(self, raw: str, alias: str) -> None:
        key = str(raw).strip()
        if not key:
            return
        with self._lock:
            self._fwd[key] = alias
            self._rev[alias] = key

    def _register_dynamic(self, raw: str, prefix: str) -> str:
        key = str(raw).strip()
        with self._lock:
            if key in self._fwd:
                return self._fwd[key]
            self._dyn_seq += 1
            alias = f"{prefix}_{self._dyn_seq}"
            self._fwd[key] = alias
            self._rev[alias] = key
            return alias

    def mask_text(self, text: str) -> str:
        s = str(text or "")
        with self._lock:
            fwd_snapshot = sorted(self._fwd.items(), key=lambda kv: len(kv[0]), reverse=True)
        for orig, alias in fwd_snapshot:
            s = s.replace(orig, alias)
        for m in list(_ORG_UNIT_RE.finditer(s)):
            val = m.group(0)
            if "PROJECT_" not in val and "ORG_" not in val:
                s = s.replace(val, self._register_dynamic(val, "ORG"))
        for m in list(_SUBSTATION_RE.finditer(s)):
            val = m.group(0)
            if "PROJECT_" not in val and "SUB_" not in val:
                s = s.replace(val, self._register_dynamic(val, "SUB"))
        s = _WIN_ABS_PATH_RE.sub("<LOCAL_PATH>", s)
        s = _UNIX_ABS_PATH_RE.sub("<LOCAL_PATH>", s)
        return s

    def unmask_text(self, text: str) -> str:
        s = str(text or "")
        with self._lock:
            rev_snapshot = sorted(self._rev.items(), key=lambda kv: len(kv[0]), reverse=True)
        for alias, orig in rev_snapshot:
            s = s.replace(alias, orig)
        return s

    def mask_obj(self, obj: Any) -> Any:
        if isinstance(obj, str):
            return self.mask_text(obj)
        if isinstance(obj, list):
            return [self.mask_obj(v) for v in obj]
        if isinstance(obj, dict):
            return {k: self.mask_obj(v) for k, v in obj.items()}
        return obj

    def unmask_obj(self, obj: Any) -> Any:
        if isinstance(obj, str):
            return self.unmask_text(obj)
        if isinstance(obj, list):
            return [self.unmask_obj(v) for v in obj]
        if isinstance(obj, dict):
            return {k: self.unmask_obj(v) for k, v in obj.items()}
        return obj


def encode_bounded_image_data_url(image_path: str | Path, max_edge: int = MAX_IMAGE_EDGE_PX) -> tuple[str, tuple[int, int]]:
    """强制将裁切图长边压至 <=1568px 并编码为 PNG data URL，控制视觉 Token 预算。"""
    p = Path(image_path)
    with Image.open(p) as im:
        im = im.convert("RGB")
        w, h = im.size
        longest = max(w, h)
        if longest > max_edge:
            scale = max_edge / float(longest)
            im = im.resize((max(1, int(round(w * scale))), max(1, int(round(h * scale)))), Image.Resampling.LANCZOS)
            w, h = im.size
        buf = io.BytesIO()
        im.save(buf, format="PNG", optimize=True)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return f"data:image/png;base64,{b64}", (w, h)


def _load_local_env_file() -> dict[str, str]:
    """从仓库根目录读取已加入 .gitignore 的 .env.local / .env（绝不写入日志）。"""
    repo_root = Path(__file__).resolve().parents[2]
    loaded: dict[str, str] = {}
    for fname in (".env", ".env.local"):
        p = repo_root / fname
        if not p.is_file():
            continue
        try:
            for ln in p.read_text(encoding="utf-8").splitlines():
                s = ln.strip()
                if not s or s.startswith("#") or "=" not in s:
                    continue
                k, v = s.split("=", 1)
                k = k.strip()
                v = v.strip().strip('"').strip("'")
                if k and v:
                    loaded[k] = v
        except OSError:
            continue
    return loaded


def _resolve_triplet(
    endpoint: str,
    model: str,
    api_key: str,
    *,
    env_keys: tuple[str, str, str],
    local_env: dict[str, str],
    allow_env_fallback: bool,
) -> tuple[str, str, str]:
    """原子解析 (endpoint, model, api_key) 三元组，严禁混拼不同来源的字段（防止把默认模型名发往另一家接口导致 HTTP 400）。"""
    ep, mdl, key = (endpoint or "").strip(), (model or "").strip(), (api_key or "").strip()
    if ep and mdl and key:
        return ep, mdl, key
    if not allow_env_fallback:
        return "", "", ""
    # 若调用方显式传入了不完整配置（如仅含占位 model 但无 endpoint/api_key），严禁将占位 model 混拼到环境变量
    if any((ep, mdl, key)):
        e_ep = (os.environ.get(env_keys[0]) or "").strip()
        e_mdl = (os.environ.get(env_keys[1]) or "").strip()
        e_key = (os.environ.get(env_keys[2]) or "").strip()
        if e_ep and e_mdl and e_key:
            return e_ep, e_mdl, e_key
        l_ep = (local_env.get(env_keys[0]) or "").strip()
        l_mdl = (local_env.get(env_keys[1]) or "").strip()
        l_key = (local_env.get(env_keys[2]) or "").strip()
        if l_ep and l_mdl and l_key:
            return l_ep, l_mdl, l_key
        return "", "", ""
    for src in (os.environ, local_env):
        c_ep = (src.get(env_keys[0]) or "").strip()
        c_mdl = (src.get(env_keys[1]) or "").strip()
        c_key = (src.get(env_keys[2]) or "").strip()
        if c_ep and c_mdl and c_key:
            return c_ep, c_mdl, c_key
    return "", "", ""


_NON_RETRYABLE_HTTP_MARKERS = (
    "image_url", "multimodal", "vision", "not supported",
    "http 400", "http 401", "http 403", "http 404",
)


class VlmGateway:
    """统一的大模型调用网关（Text LLM + VLM 双引擎：脱敏 + 磁盘缓存 + 预算/并发限流 + 可注入 mock）。"""

    def __init__(
        self,
        *,
        endpoint: str = "",
        model: str = "",
        api_key: str = "",
        llm_endpoint: str = "",
        llm_model: str = "",
        llm_api_key: str = "",
        llm_label: str = "",
        llm_mode: str = "",
        allow_env_fallback: bool = True,
        concurrency: int = DEFAULT_CONCURRENCY,
        timeout: int = 30,
        max_retries: int = 2,
        max_text_calls: int = 40,
        desensitizer: Optional[DesensitizeGateway] = None,
        mock_handler: Optional[Callable[[str, list[str], str], dict[str, Any]]] = None,
        text_mock_handler: Optional[Callable[[str, str, str], dict[str, Any]]] = None,
    ):
        local_env = _load_local_env_file() if allow_env_fallback else {}
        self.endpoint, self.model, self.api_key = _resolve_triplet(
            endpoint, model, api_key,
            env_keys=("TIZI_VLM_ENDPOINT", "TIZI_VLM_MODEL", "TIZI_VLM_API_KEY"),
            local_env=local_env,
            allow_env_fallback=allow_env_fallback,
        )

        # Text LLM 独立配置：优先严格采用对话框/显式传入的完整三元组；仅在未单独提供且视觉三元组完整时才复用视觉模型
        self.llm_endpoint, self.llm_model, self.llm_api_key = _resolve_triplet(
            llm_endpoint, llm_model, llm_api_key,
            env_keys=("TIZI_LLM_ENDPOINT", "TIZI_LLM_MODEL", "TIZI_LLM_API_KEY"),
            local_env=local_env,
            allow_env_fallback=allow_env_fallback,
        )
        if not (self.llm_endpoint and self.llm_model and self.llm_api_key) and (self.endpoint and self.model and self.api_key):
            self.llm_endpoint, self.llm_model, self.llm_api_key = self.endpoint, self.model, self.api_key
        self.llm_label = (llm_label or self.llm_model or "").strip()
        raw_mode = (
            llm_mode
            or os.environ.get("TIZI_LLM_MODE")
            or local_env.get("TIZI_LLM_MODE")
            or "llm_hybrid"
        ).strip().lower()
        self.llm_mode = raw_mode if raw_mode in ("llm_hybrid", "llm_full_pages", "deterministic_only") else "llm_hybrid"

        self.timeout = max(5, int(timeout))
        self.max_retries = max(0, int(max_retries))
        self.max_text_calls = max(1, int(max_text_calls))
        self.desensitizer = desensitizer or DesensitizeGateway()
        self.mock_handler = mock_handler
        self.text_mock_handler = text_mock_handler
        self._sem = threading.BoundedSemaphore(max(1, int(concurrency)))
        self._stats_lock = threading.Lock()
        self.text_calls_used = 0
        self.text_cache_hits = 0
        self.total_text_tokens = 0
        self.vision_calls_used = 0
        self.total_vision_tokens = 0
        self.vision_successes = 0
        self.text_successes = 0

    @classmethod
    def from_settings(cls, settings=None, *, project_names=()):
        explicit = settings is not None
        config = settings or {}
        allow_env = bool(config.get("allow_env_fallback", not explicit))
        return cls(
            endpoint=config.get("base_url") or "",
            model=config.get("model") or "",
            api_key=config.get("api_key") or "",
            llm_endpoint=config.get("llm_endpoint") or "",
            llm_model=config.get("llm_model") or "",
            llm_api_key=config.get("llm_api_key") or "",
            llm_label=config.get("llm_label") or "",
            allow_env_fallback=allow_env,
            desensitizer=DesensitizeGateway(project_names=list(project_names)),
        )

    @property
    def configured(self) -> bool:
        return bool(self.mock_handler or (self.endpoint and self.model and self.api_key))

    @property
    def text_configured(self) -> bool:
        if self.llm_mode == "deterministic_only":
            return False
        if self.text_mock_handler is not None:
            return True
        # 若调用方仅注入了 VLM mock_handler（离线单测场景）且未显式传入 text_mock_handler，不发真实外网文本请求
        if self.mock_handler is not None:
            return False
        return bool(self.llm_endpoint and self.llm_model and self.llm_api_key)

    def _text_cache_path(self, cache_dir: Optional[str | Path], prompt_version: str, masked_sys: str, masked_user: str) -> Optional[Path]:
        if not cache_dir:
            return None
        import hashlib
        key_src = f"{self.llm_model}|{prompt_version}|{masked_sys}|{masked_user}".encode("utf-8")
        digest = hashlib.sha256(key_src).hexdigest()[:24]
        return Path(cache_dir) / "llm_cache" / f"{prompt_version or 'llm'}_{digest}.json"

    def call_text_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        prompt_version: str = "",
        max_tokens: int = 4096,
        cache_dir: Optional[str | Path] = None,
    ) -> tuple[dict[str, Any], dict[str, int]]:
        """结构化文本大模型调用：双向脱敏 + 内容指纹磁盘缓存 + 预算护栏 + 并发限流。"""
        masked_sys = self.desensitizer.mask_text(system_prompt)
        masked_user = self.desensitizer.mask_text(user_prompt)

        if self.text_mock_handler is not None:
            raw = self.text_mock_handler(prompt_version, masked_sys, masked_user)
            with self._stats_lock:
                self.text_calls_used += 1
            return self.desensitizer.unmask_obj(raw), {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

        if not self.text_configured:
            raise RuntimeError("Text LLM 未配置或处于 deterministic_only 模式")

        # 内容指纹缓存命中直接返回（0 Token / 毫秒级）
        cpath = self._text_cache_path(cache_dir, prompt_version, masked_sys, masked_user)
        if cpath is not None and cpath.is_file():
            try:
                cached = json.loads(cpath.read_text(encoding="utf-8"))
                if isinstance(cached, dict) and isinstance(cached.get("data"), dict):
                    with self._stats_lock:
                        self.text_cache_hits += 1
                    return self.desensitizer.unmask_obj(cached["data"]), {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "cached": 1}
            except (OSError, ValueError):
                pass

        with self._stats_lock:
            if self.text_calls_used >= self.max_text_calls:
                raise RuntimeError(f"单工程 Text LLM 调用已达预算上限（{self.max_text_calls} 次）")
            self.text_calls_used += 1

        messages = [
            {"role": "system", "content": masked_sys},
            {"role": "user", "content": masked_user},
        ]

        import llm_client  # 复用平台统一结构化请求与限速逻辑

        ep = self.llm_endpoint.rstrip("/")
        if ep and not ep.endswith("/chat/completions"):
            ep = ep + "/chat/completions"

        last_err: Optional[Exception] = None
        cur_max_tokens = int(max_tokens)
        with self._sem:
            for attempt in range(self.max_retries + 1):
                try:
                    res, usage = llm_client.request_json(
                        ep,
                        self.llm_model,
                        self.llm_api_key,
                        messages,
                        max_tokens=cur_max_tokens,
                        retries=1,
                        thinking=False,
                    )
                    norm_usage = {
                        "prompt_tokens": int((usage or {}).get("prompt_tokens") or 0),
                        "completion_tokens": int((usage or {}).get("completion_tokens") or 0),
                        "total_tokens": int((usage or {}).get("total_tokens") or 0),
                    }
                    with self._stats_lock:
                        self.text_successes += 1
                        self.total_text_tokens += norm_usage["total_tokens"]
                    if cpath is not None:
                        try:
                            cpath.parent.mkdir(parents=True, exist_ok=True)
                            cpath.write_text(json.dumps({"model": self.llm_model, "prompt_version": prompt_version, "data": res}, ensure_ascii=False), encoding="utf-8")
                        except OSError:
                            pass
                    return self.desensitizer.unmask_obj(res), norm_usage
                except Exception as exc:  # noqa: BLE001
                    last_err = exc
                    msg_low = str(exc).lower()
                    if any(k in msg_low for k in _NON_RETRYABLE_HTTP_MARKERS):
                        _LOG.warning("LlmGateway text non-retryable failure (%s): %s", self.llm_model, exc)
                        break
                    if "截断" in str(exc):
                        cur_max_tokens = min(cur_max_tokens * 2, 16384)
                    _LOG.warning("LlmGateway text call failed (attempt %d/%d, max_tokens=%d): %s", attempt + 1, self.max_retries + 1, cur_max_tokens, exc)
                    if attempt < self.max_retries:
                        time.sleep(min(4.0, 0.8 * (2 ** attempt)))
        raise RuntimeError(f"Text LLM 调用失败（模型={self.llm_model}）：{last_err}")

    def call_vision_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        image_paths: list[str | Path],
        prompt_version: str = "",
        max_tokens: int = 2048,
    ) -> tuple[dict[str, Any], dict[str, int]]:
        if not image_paths:
            raise ValueError("image_paths 不能为空")
        if len(image_paths) > MAX_CROPS_PER_CALL:
            raise ValueError(f"单次视觉调用最多允许 {MAX_CROPS_PER_CALL} 张裁切图，当前传入 {len(image_paths)}")

        masked_sys = self.desensitizer.mask_text(system_prompt)
        masked_user = self.desensitizer.mask_text(user_prompt)

        if self.mock_handler is not None:
            raw = self.mock_handler(prompt_version, [str(p) for p in image_paths], masked_user)
            return self.desensitizer.unmask_obj(raw), {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

        if not self.configured:
            raise RuntimeError("VLM 未配置（请设置 TIZI_VLM_ENDPOINT / TIZI_VLM_MODEL / TIZI_VLM_API_KEY 或在设置中配置视觉模型）")

        with self._stats_lock:
            self.vision_calls_used += 1
        content: list[dict[str, Any]] = [{"type": "text", "text": masked_user}]
        for ip in image_paths:
            data_url, _ = encode_bounded_image_data_url(ip, max_edge=MAX_IMAGE_EDGE_PX)
            content.append({"type": "image_url", "image_url": {"url": data_url}})

        messages = [
            {"role": "system", "content": masked_sys},
            {"role": "user", "content": content},
        ]

        import llm_client  # 复用平台统一结构化请求与限速逻辑

        ep = self.endpoint.rstrip("/")
        if ep and not ep.endswith("/chat/completions"):
            ep = ep + "/chat/completions"

        last_err: Optional[Exception] = None
        with self._sem:
            for attempt in range(self.max_retries + 1):
                try:
                    res, usage = llm_client.request_json(
                        ep,
                        self.model,
                        self.api_key,
                        messages,
                        max_tokens=max_tokens,
                        retries=1,
                        thinking=False,
                    )
                    norm_usage = {
                        "prompt_tokens": int((usage or {}).get("prompt_tokens") or 0),
                        "completion_tokens": int((usage or {}).get("completion_tokens") or 0),
                        "total_tokens": int((usage or {}).get("total_tokens") or 0),
                    }
                    with self._stats_lock:
                        self.vision_successes += 1
                        self.total_vision_tokens += norm_usage["total_tokens"]
                    return self.desensitizer.unmask_obj(res), norm_usage
                except Exception as exc:  # noqa: BLE001
                    last_err = exc
                    msg_low = str(exc).lower()
                    if any(k in msg_low for k in _NON_RETRYABLE_HTTP_MARKERS):
                        _LOG.warning("VlmGateway non-retryable failure (%s, %s): %s", self.model, ep, exc)
                        break
                    _LOG.warning("VlmGateway call failed (attempt %d/%d): %s", attempt + 1, self.max_retries + 1, exc)
                    if attempt < self.max_retries:
                        time.sleep(min(4.0, 0.8 * (2 ** attempt)))
        raise RuntimeError(f"VLM 调用失败（模型={self.model}）：{last_err}")


# 统一网关别名（兼顾历史 VlmGateway 引用与 Text LLM + VLM 双引擎语义）
LlmGateway = VlmGateway
