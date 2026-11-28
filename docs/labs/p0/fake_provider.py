"""A fake model provider for the Token Economics labs: answers like Anthropic and OpenAI, costs nothing.

Run it, then point the gateway at it:

    uv run python docs/labs/p0/fake_provider.py --port 8791
    TOKEN_ECONOMICS_UPSTREAM_ANTHROPIC=http://127.0.0.1:8791 TOKEN_ECONOMICS_UPSTREAM_OPENAI=http://127.0.0.1:8791 \
        uv run token-economics-gateway --port 8790

The request body steers the answer (a real provider would refuse these extra fields; the fake ignores the rest):
    "lab_scenario": "stream" (default) | "json" | "gzip" | "unknown_key" | "error" | "rate_limited"
    "lab_message_id": fixed response id, to try a duplicate (default: a new id per request)
    "lab_usage": usage numbers to report, e.g. {"input_tokens": 10, "cache_read_input_tokens": 9000}

GET /_lab/last shows the last model request exactly as the fake received it (headers and body), so a lab can see
what the gateway changed before sending.
"""

from __future__ import annotations

import argparse
import gzip
import json
import uuid
from typing import Any

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

REPLY = "Hello from the fake provider. This reply text must never appear in the state folder."
DEFAULT_USAGE: dict[str, Any] = {
    "input_tokens": 12,
    "cache_creation_input_tokens": 3000,
    "cache_read_input_tokens": 50_000,
    "cache_creation": {"ephemeral_5m_input_tokens": 1000, "ephemeral_1h_input_tokens": 2000},
    "output_tokens": 1,
    "service_tier": "standard",
    "inference_geo": "global",
    "speed": "standard",
}
FINAL_OUTPUT = 420


def sse(event: str, data: dict[str, Any]) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n".encode()


LAST: dict[str, Any] = {}


def remember(request: Request, raw: bytes) -> dict[str, Any]:
    """Keep the last request exactly as it arrived, so a lab can see what the gateway sent (rewrites, routing)."""
    try:
        body: Any = json.loads(raw or b"{}")
    except ValueError:
        body = raw.decode("utf-8", "replace")
    LAST.clear()
    LAST.update(
        {
            "method": request.method,
            "path": request.url.path,
            "headers": [[k.decode("latin-1"), v.decode("latin-1")] for k, v in request.headers.raw],
            "body": body,
        }
    )
    return body if isinstance(body, dict) else {}


async def last(_: Request) -> Response:
    """GET /_lab/last: the last model request this fake received (headers and body)."""
    return JSONResponse(LAST or {"note": "no request received yet"})


async def messages(request: Request) -> Response:
    spec = remember(request, await request.body())
    scenario = spec.get("lab_scenario", "stream")
    model = spec.get("model", "claude-opus-5-5")
    message_id = spec.get("lab_message_id") or f"msg_lab_{uuid.uuid4().hex[:12]}"
    usage = {**DEFAULT_USAGE, **spec.get("lab_usage", {})}
    print(f"fake provider: {request.method} {request.url.path} scenario={scenario} id={message_id}", flush=True)

    if scenario == "error":
        return JSONResponse({"type": "error", "error": {"type": "api_error", "message": "boom"}}, status_code=500)
    if scenario == "rate_limited":
        return JSONResponse(
            {"type": "error", "error": {"type": "rate_limit_error", "message": "slow down"}},
            status_code=429,
            headers={"retry-after": "30"},
        )
    if scenario == "unknown_key":
        usage["brand_new_token_field"] = 9
    if scenario in ("json", "gzip"):
        payload = {
            "id": message_id,
            "type": "message",
            "role": "assistant",
            "model": model,
            "content": [{"type": "text", "text": REPLY}],
            "stop_reason": "end_turn",
            "usage": {**usage, "output_tokens": spec.get("lab_usage", {}).get("output_tokens", FINAL_OUTPUT)},
        }
        raw = json.dumps(payload).encode()
        if scenario == "gzip":
            return Response(
                gzip.compress(raw),
                media_type="application/json",
                headers={"content-encoding": "gzip", "request-id": "req_lab_gz"},
            )
        return Response(raw, media_type="application/json", headers={"request-id": "req_lab_json"})

    start = {
        "type": "message_start",
        "message": {
            "id": message_id,
            "type": "message",
            "role": "assistant",
            "model": model,
            "content": [],
            "usage": usage,
        },
    }
    chunks = [
        sse("message_start", start),
        sse(
            "content_block_start",
            {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        ),
        sse(
            "content_block_delta",
            {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": REPLY}},
        ),
        sse("content_block_stop", {"type": "content_block_stop", "index": 0}),
        sse(
            "message_delta",
            {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": FINAL_OUTPUT}},
        ),
        sse("message_stop", {"type": "message_stop"}),
    ]

    async def body() -> Any:
        for chunk in chunks:
            yield chunk

    return StreamingResponse(body(), media_type="text/event-stream", headers={"request-id": "req_lab_stream"})


async def responses(request: Request) -> Response:
    """OpenAI Responses API shape (what the Codex CLI calls). No OpenAI prices exist, so its rows are unpriced."""
    spec = remember(request, await request.body())
    rid = spec.get("lab_message_id") or f"resp_lab_{uuid.uuid4().hex[:12]}"
    print(f"fake provider: {request.method} {request.url.path} id={rid}", flush=True)
    return JSONResponse(
        {
            "id": rid,
            "object": "response",
            "model": spec.get("model", "gpt-5"),
            "status": "completed",
            "output": [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": REPLY}]}],
            "usage": {
                "input_tokens": 2000,
                "input_tokens_details": {"cached_tokens": 1500},
                "output_tokens": 300,
                "output_tokens_details": {"reasoning_tokens": 100},
                "total_tokens": 2300,
            },
        },
        headers={"x-request-id": "req_lab_openai"},
    )


app = Starlette(
    routes=[
        Route("/v1/messages", messages, methods=["POST"]),
        Route("/v1/responses", responses, methods=["POST"]),
        Route("/_lab/last", last, methods=["GET"]),
    ]
)

if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="fake model provider for the P0 lab")
    ap.add_argument("--port", type=int, default=8791)
    port = ap.parse_args().port
    print(f"fake provider on http://127.0.0.1:{port}", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
