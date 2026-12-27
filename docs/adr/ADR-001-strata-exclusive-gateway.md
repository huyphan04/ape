# ADR-001 — Strata as the exclusive inference gateway

Status: Accepted · 2026-12-27

## Context
APE needs LLM inference. The target environment runs Strata (terminal 0.1.93,
engine 0.1.94, CUDA) serving `qwen4-35b-a3b-ad-uncensored-iq3_s` on a RTX 3060
12 GB. llama.cpp-style engines could also be driven directly, risking a second,
parallel gateway.

## Decision
- Strata is the **only** inference path. The adapter speaks the verified HTTP API
  (`/health`, `/v1/models`, `/v1/chat/completions`, llama.cpp-compatible with
  OpenAI surface) over stdlib `urllib`.
- No llama.cpp client library, no second gateway, no cloud fallback. If Strata is
  unavailable the adapter fails explicitly (`GatewayUnavailable`); the orchestrator
  handles it — it never reroutes.
- Base URL + API key come from config/env (default `http://192.168.1.200:8080`,
  key from `E:\strata_llm\api.txt` via env `APE_STRATA_KEY` or config file).

## Consequences
- One protocol to verify (done: real inference probe, 61.8 tok/s gen, 15.6 tok/s
  prompt, prompt caching, reasoning_content, draft tokens — see audit §2.3).
- Reasoning tokens consume `max_tokens`; budgets account for them.
- Slot count 1 matches agent concurrency 1; concurrent inference requests capped
  at 1 by policy.
