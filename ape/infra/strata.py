"""Strata Inference Adapter (mission §3.4, ADR-001).

Stdlib HTTP over the verified llama.cpp-compatible API. Fails explicitly when
the gateway is unavailable; never reroutes to another backend.
"""

from __future__ import annotations

import http.client
import json
import socket
import threading
import time
import urllib.parse

from ape.domain.ports import (GatewayError, GatewayTimeout,
                              GatewayUnavailable, InferenceResult)


def _abort_connection(conn: http.client.HTTPConnection | None) -> None:
    if conn is None:
        return
    sock = getattr(conn, "sock", None)
    if sock is not None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            sock.close()
        except OSError:
            pass
    try:
        conn.close()
    except OSError:
        pass


class StrataAdapter:
    def __init__(self, base_url: str, api_key: str = "", timeout_s: float = 300.0,
                 max_context: int = 524288):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout_s = timeout_s
        self.max_context = max_context
        parsed = urllib.parse.urlsplit(self.base_url)
        self._scheme = parsed.scheme or "http"
        self._host = parsed.hostname or "127.0.0.1"
        self._port = parsed.port or (443 if self._scheme == "https" else 80)
        self._base_path = parsed.path.rstrip("/")
        self._cancel = threading.Event()
        self._conn_lock = threading.Lock()
        self._conn: http.client.HTTPConnection | None = None
        self._active_conn: http.client.HTTPConnection | None = None
        self._active_wake: threading.Event | None = None
        self._cached_model: str | None = None

    def close(self) -> None:
        with self._conn_lock:
            conn = self._conn
            self._conn = None
        _abort_connection(conn)
        _abort_connection(self._active_conn)

    # ------------------------------------------------------------- plumbing
    def _headers(self) -> dict:
        h = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Connection": "keep-alive",
        }
        if self.api_key:
            h["Authorization"] = f"Bearer {self.api_key}"
        return h

    def _new_connection(self, timeout: float) -> http.client.HTTPConnection:
        cls = (http.client.HTTPSConnection if self._scheme == "https"
               else http.client.HTTPConnection)
        return cls(self._host, self._port, timeout=timeout)

    def _checkout_conn(self, timeout: float) -> tuple[http.client.HTTPConnection, bool]:
        with self._conn_lock:
            conn = self._conn
            self._conn = None
        if conn is not None and getattr(conn, "sock", None) is not None:
            conn.timeout = timeout
            try:
                conn.sock.settimeout(timeout)
                return conn, True
            except OSError:
                _abort_connection(conn)
        return self._new_connection(timeout), False

    def _checkin_conn(self, conn: http.client.HTTPConnection,
                      keep_alive: bool) -> None:
        if keep_alive and not self._cancel.is_set() and getattr(conn, "sock", None) is not None:
            with self._conn_lock:
                if self._conn is None:
                    self._conn = conn
                    return
        _abort_connection(conn)

    def _do_request(self, method: str, full_path: str, data: bytes | None,
                    headers: dict, timeout: float) -> tuple[int, str]:
        for attempt in range(2):
            conn, reused = self._checkout_conn(timeout)
            self._active_conn = conn
            keep_alive = False
            try:
                if self._cancel.is_set():
                    raise GatewayTimeout(f"cancelled: {full_path}")
                conn.request(method, full_path, body=data, headers=headers)
                if self._cancel.is_set():
                    raise GatewayTimeout(f"cancelled: {full_path}")
                resp = conn.getresponse()
                raw_body = resp.read()
                status = resp.status
                keep_alive = not resp.will_close
                body = raw_body.decode("utf-8", errors="replace")
                return status, body
            except GatewayTimeout:
                raise
            except (http.client.RemoteDisconnected, ConnectionResetError,
                    BrokenPipeError) as exc:
                if self._cancel.is_set():
                    raise GatewayTimeout(f"cancelled: {full_path}")
                if reused and attempt == 0:
                    continue
                raise GatewayUnavailable(f"{full_path}: {exc}")
            except (TimeoutError, socket.timeout):
                if self._cancel.is_set():
                    raise GatewayTimeout(f"cancelled: {full_path}")
                raise GatewayTimeout(f"{full_path} exceeded {timeout}s")
            except OSError as exc:
                if self._cancel.is_set():
                    raise GatewayTimeout(f"cancelled: {full_path}")
                raise GatewayUnavailable(f"{full_path}: {exc}")
            except http.client.HTTPException as exc:
                if self._cancel.is_set():
                    raise GatewayTimeout(f"cancelled: {full_path}")
                if reused and attempt == 0:
                    continue
                raise GatewayError(f"{full_path}: {exc}")
            finally:
                if self._active_conn is conn:
                    self._active_conn = None
                self._checkin_conn(conn, keep_alive)

        raise GatewayUnavailable(f"{full_path}: connection failed")

    def _request(self, path: str, payload: dict | None = None,
                 timeout: float | None = None) -> dict:
        timeout = timeout if timeout is not None else self.timeout_s
        self._cancel.clear()
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        method = "POST" if data is not None else "GET"
        full_path = f"{self._base_path}{path}"
        headers = self._headers()

        wake = threading.Event()
        self._active_wake = wake
        outcome: dict = {}
        error: BaseException | None = None

        def work():
            nonlocal error
            try:
                status, body = self._do_request(method, full_path, data, headers, timeout)
                outcome["status"] = status
                outcome["body"] = body
            except BaseException as exc:  # noqa: BLE001 — re-raised below
                error = exc
            finally:
                wake.set()

        thread = threading.Thread(target=work, daemon=True)
        thread.start()
        finished = wake.wait(timeout=timeout)
        if self._active_wake is wake:
            self._active_wake = None

        if self._cancel.is_set():
            _abort_connection(self._active_conn)
            raise GatewayTimeout(f"cancelled: {path}")
        if not finished or thread.is_alive():
            if self._cancel.is_set():
                _abort_connection(self._active_conn)
                raise GatewayTimeout(f"cancelled: {path}")
            _abort_connection(self._active_conn)
            raise GatewayTimeout(f"{path} exceeded {timeout}s")
        if error is not None:
            raise error
        status = outcome["status"]
        body = outcome["body"]
        if status >= 400:
            if status in (400, 404):
                self._cached_model = None
            raise GatewayError(f"HTTP {status} on {path}: {body[:2000]}")
        parsed = json.loads(body)
        if not isinstance(parsed, dict):
            raise GatewayError(f"{path}: non-object response")
        return parsed

    def cancel(self) -> None:
        self._cancel.set()
        wake = self._active_wake
        if wake is not None:
            wake.set()
        _abort_connection(self._active_conn)

    # ----------------------------------------------------------- public API
    def health(self) -> dict:
        """GET /health — explicit failure when the gateway is down."""
        data = self._request("/health", timeout=min(10.0, self.timeout_s))
        if data.get("status") != "ok":
            raise GatewayUnavailable(f"/health status={data.get('status')!r}")
        if not data.get("loaded", False):
            raise GatewayUnavailable("/health reports model not loaded")
        self.max_context = int(data.get("max_context") or self.max_context)
        self._cached_model = None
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
        if self._cached_model:
            return self._cached_model
        try:
            models = self.models()
            if models:
                self._cached_model = models[0]["id"]
                return self._cached_model
        except GatewayError:
            pass
        raise GatewayUnavailable("no model listed and none specified")
