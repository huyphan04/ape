"""Strata Inference Adapter (mission §3.4, ADR-001).

Stdlib HTTP over the verified llama.cpp-compatible API. Fails explicitly when
the gateway is unavailable; never reroutes to another backend.
"""

from __future__ import annotations

import json
import socket
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field


class GatewayError(Exception):
    """Strata returned an error / bad payload."""


class GatewayUnavailable(GatewayError):
    """Health/model endpoint unreachable or not reporting loaded."""


class GatewayTimeout(GatewayError):
    """Request exceeded its timeout (also used for cancellation)."""


@dataclass
class InferenceResult:
    content: str
    reasoning: str = ""
    finish_reason: str = ""
    model: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_ms: int = 0
    raw: dict = field(default_factory=dict)


class StrataAdapter:
    def __init__(self, base_url: str, api_key: str = "", timeout_s: float = 300.0,
                 max_context: int = 524288):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout_s = timeout_s
        self.max_context = max_context
        self._cancel = threading.Event()

    # ------------------------------------------------------------- plumbing
    def _headers(self) -> dict:
        h = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.api_key:
            h["Authorization"] = f"Bearer {self.api_key}"
        return h

    def _request(self, path: str, payload: dict | None = None,
                 timeout: float | None = None) -> dict:
        url = f"{self.base_url}{path}"
        timeout = timeout if timeout is not None else self.timeout_s
        self._cancel.clear()
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        result: dict = {}
        error: BaseException | None = None

        def work():
            nonlocal result, error
            req = urllib.request.Request(url, data=data, headers=self._headers(),
                                         method="POST" if data else "GET")
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    result["status"] = resp.status
                    result["body"] = resp.read().decode("utf-8", errors="replace")
            except BaseException as exc:  # noqa: BLE001 — re-raised below
                error = exc

        thread = threading.Thread(target=work, daemon=True)
        thread.start()
        deadline = time.monotonic() + timeout
        while thread.is_alive():
            if self._cancel.is_set():
                self._cancel.set()
                raise GatewayTimeout(f"cancelled: {path}")
            if time.monotonic() > deadline:
                raise GatewayTimeout(f"{path} exceeded {timeout}s")
            thread.join(timeout=0.2)
        if error is not None:
            if isinstance(error, urllib.error.HTTPError):
                body = ""
                try:
                    body = error.read().decode("utf-8", errors="replace")[:2000]
                except Exception:
                    pass
                raise GatewayError(f"HTTP {error.code} on {path}: {body}")
            # socket-level timeout (possibly wrapped by URLError)
            reason = getattr(error, "reason", None)
            if isinstance(error, TimeoutError) or isinstance(reason, TimeoutError) \
                    or isinstance(error, socket.timeout):
                raise GatewayTimeout(f"{path} exceeded {timeout}s")
            if isinstance(error, (urllib.error.URLError, OSError)):
                raise GatewayUnavailable(f"{path}: {error}")
            raise GatewayError(f"{path}: {error}")
        parsed = json.loads(result["body"])
        if not isinstance(parsed, dict):
            raise GatewayError(f"{path}: non-object response")
        return parsed

    def cancel(self) -> None:
        self._cancel.set()

    # ----------------------------------------------------------- public API
    def health(self) -> dict:
        """GET /health — explicit failure when the gateway is down."""
        data = self._request("/health", timeout=min(10.0, self.timeout_s))
        if data.get("status") != "ok":
            raise GatewayUnavailable(f"/health status={data.get('status')!r}")
        if not data.get("loaded", False):
            raise GatewayUnavailable("/health reports model not loaded")
        self.max_context = int(data.get("max_context") or self.max_context)
        return data

    def models(self) -> list[dict]:
        data = self._request("/v1/models", timeout=min(10.0, self.timeout_s))
        return data.get("data", [])

    def context_limit(self) -> int:
        try:
            health = self.health()
            return int(health.get("max_context") or self.max_context)
        except GatewayError:
            return self.max_context

    def chat(self, messages: list[dict], max_tokens: int = 4096,
             temperature: float = 0.2, model: str | None = None) -> InferenceResult:
        """POST /v1/chat/completions. Raises Gateway* on failure."""
        if not model:
            model = self._default_model()
        payload = {
            "model": model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": False,
        }
        start = time.monotonic()
        data = self._request("/v1/chat/completions", payload)
        latency_ms = int((time.monotonic() - start) * 1000)
        choices = data.get("choices") or []
        if not choices:
            raise GatewayError(f"no choices in response: {json.dumps(data)[:500]}")
        choice = choices[0]
        message = choice.get("message") or {}
        usage = data.get("usage") or {}
        return InferenceResult(
            content=message.get("content") or "",
            reasoning=message.get("reasoning_content") or "",
            finish_reason=choice.get("finish_reason") or "",
            model=data.get("model") or model,
            prompt_tokens=int(usage.get("prompt_tokens") or 0),
            completion_tokens=int(usage.get("completion_tokens") or 0),
            latency_ms=latency_ms,
            raw=data,
        )

    def _default_model(self) -> str:
        try:
            models = self.models()
            if models:
                return models[0]["id"]
        except GatewayError:
            pass
        raise GatewayUnavailable("no model listed and none specified")