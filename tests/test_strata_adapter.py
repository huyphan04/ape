"""Strata adapter tests against a real fake HTTP server (verified protocol)."""

from __future__ import annotations

import unittest

from helpers import FakeStrataServer

from ape.infra.strata import (GatewayError, GatewayTimeout, GatewayUnavailable,
                        StrataAdapter)


class TestStrataAdapter(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = FakeStrataServer().start()

    @classmethod
    def tearDownClass(cls):
        cls.server.stop()

    def setUp(self):
        self.server.responses.clear()
        self.server.calls.clear()
        self.server.down = False
        self.adapter = StrataAdapter(self.server.url, api_key="sk-test",
                                     timeout_s=10)

    def test_health(self):
        health = self.adapter.health()
        self.assertEqual(health["status"], "ok")
        self.assertTrue(health["loaded"])
        self.assertEqual(self.adapter.context_limit(), 524288)

    def test_models(self):
        models = self.adapter.models()
        self.assertEqual(models[0]["id"], "fake-model")

    def test_chat(self):
        self.server.queue({"action": "run", "command": "go test ./..."})
        result = self.adapter.chat([{"role": "user", "content": "hi"}])
        self.assertIn("go test", result.content)
        self.assertEqual(result.prompt_tokens, 100)
        self.assertEqual(result.completion_tokens, 20)
        self.assertGreaterEqual(result.latency_ms, 0)
        sent = self.server.calls[-1]
        self.assertEqual(sent["model"], "fake-model")
        self.assertFalse(sent["stream"])

    def test_chat_default_model(self):
        self.server.queue("hello")
        result = self.adapter.chat([{"role": "user", "content": "hi"}])
        self.assertEqual(result.model, "fake-model")

    def test_chat_error_response(self):
        self.server.queue({"__error__": "boom"})
        with self.assertRaises(GatewayError):
            self.adapter.chat([{"role": "user", "content": "hi"}])

    def test_gateway_down_explicit(self):
        """Gateway unavailable fails explicitly — never reroutes (ADR-001)."""
        self.server.down = True
        with self.assertRaises(GatewayUnavailable):
            self.adapter.health()
        # chat also fails explicitly
        with self.assertRaises(GatewayError):
            self.adapter.chat([{"role": "user", "content": "hi"}])

    def test_gateway_fully_stopped(self):
        """Connection refused = GatewayUnavailable, not a silent fallback."""
        stopped = FakeStrataServer()
        stopped.start()
        stopped.stop()
        adapter = StrataAdapter(stopped.url, timeout_s=5)
        with self.assertRaises(GatewayUnavailable):
            adapter.health()

    def test_timeout(self):
        slow = FakeStrataServer().start()
        try:
            slow.latency_s = 3.0
            adapter = StrataAdapter(slow.url, timeout_s=0.5)
            with self.assertRaises(GatewayTimeout):
                adapter.chat([{"role": "user", "content": "hi"}],
                             model="fake-model")
        finally:
            slow.latency_s = 0.0
            slow.stop()

    def test_usage_logged_shape(self):
        self.server.queue("ok")
        result = self.adapter.chat([{"role": "user", "content": "hi"}])
        self.assertEqual(result.finish_reason, "stop")
        self.assertIn("usage", result.raw)

    def test_model_caching(self):
        """Repeated chat() calls hit GET /v1/models only once until invalidated."""
        import json
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import threading

        models_hits = 0

        class CountingHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _send(self, code: int, obj: dict) -> None:
                body = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                nonlocal models_hits
                if self.path == "/v1/models":
                    models_hits += 1
                    return self._send(200, {"object": "list", "data": [{
                        "id": "cached-model", "object": "model"}]})
                if self.path == "/health":
                    return self._send(200, {"status": "ok", "loaded": True,
                                            "max_context": 524288})
                return self._send(404, {"error": "not found"})

            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                self.rfile.read(length)
                return self._send(200, {
                    "id": "c1", "object": "chat.completion",
                    "model": "cached-model",
                    "choices": [{"index": 0, "message": {
                        "role": "assistant", "content": "ok"},
                        "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1}})

        srv = ThreadingHTTPServer(("127.0.0.1", 0), CountingHandler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            adapter = StrataAdapter(f"http://127.0.0.1:{srv.server_address[1]}",
                                    timeout_s=5)
            adapter.chat([{"role": "user", "content": "1"}])
            adapter.chat([{"role": "user", "content": "2"}])
            adapter.chat([{"role": "user", "content": "3"}])
            self.assertEqual(models_hits, 1)
            # health() clears the cached model
            adapter.health()
            adapter.chat([{"role": "user", "content": "4"}])
            self.assertEqual(models_hits, 2)
            adapter.close()
        finally:
            srv.shutdown()
            srv.server_close()

    def test_fast_cancel(self):
        """cancel() aborts an in-flight request immediately (<0.5s)."""
        import threading
        import time

        slow = FakeStrataServer().start()
        try:
            slow.latency_s = 5.0
            adapter = StrataAdapter(slow.url, timeout_s=10)
            adapter._cached_model = "fake-model"
            exc_holder: list[BaseException] = []
            started = time.monotonic()

            def call():
                try:
                    adapter.chat([{"role": "user", "content": "hi"}])
                except BaseException as exc:  # noqa: BLE001
                    exc_holder.append(exc)

            worker = threading.Thread(target=call, daemon=True)
            worker.start()
            time.sleep(0.1)
            cancel_at = time.monotonic()
            adapter.cancel()
            worker.join(timeout=1.0)
            abort_elapsed = time.monotonic() - cancel_at
            total_elapsed = time.monotonic() - started
            self.assertFalse(worker.is_alive(), "worker did not stop on cancel")
            self.assertTrue(exc_holder and isinstance(exc_holder[0], GatewayTimeout))
            self.assertLess(abort_elapsed, 0.5)
            self.assertLess(total_elapsed, 2.0)
        finally:
            slow.latency_s = 0.0
            slow.stop()


if __name__ == "__main__":
    unittest.main()
