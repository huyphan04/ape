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


if __name__ == "__main__":
    unittest.main()
