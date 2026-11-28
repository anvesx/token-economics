"""The P0 fake provider plus one more scenario, for the P1 labs: "lab_scenario": "slow".

A slow stream stays open for a while (one event every `lab_delay` seconds, default 3), so a lab can look at the
gateway, the budget store and the health tracker while a request is still in flight. Every other request is handled
by the unchanged P0 fake (docs/labs/p0/fake_provider.py), which this file imports.

    uv run python docs/labs/p1/slow_provider.py --port 8801
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid
from pathlib import Path
from typing import Any

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response, StreamingResponse
from starlette.routing import Route

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "p0"))
import fake_provider as p0  # noqa: E402  (the shared fake, reused from its p0 path)


async def messages(request: Request) -> Response:
    raw = await request.body()
    try:
        spec: Any = json.loads(raw or b"{}")
    except ValueError:
        spec = {}
    if not isinstance(spec, dict) or spec.get("lab_scenario") != "slow":
        return await p0.messages(request)
    p0.remember(request, raw)
    delay = float(spec.get("lab_delay", 3))
    message_id = spec.get("lab_message_id") or f"msg_lab_{uuid.uuid4().hex[:12]}"
    usage = {**p0.DEFAULT_USAGE, **spec.get("lab_usage", {})}
    print(f"fake provider: slow stream id={message_id} delay={delay}s", flush=True)
    chunks = [
        p0.sse(
            "message_start",
            {
                "type": "message_start",
                "message": {
                    "id": message_id,
                    "type": "message",
                    "role": "assistant",
                    "model": spec.get("model", "claude-opus-5-5"),
                    "content": [],
                    "usage": usage,
                },
            },
        ),
        p0.sse(
            "content_block_start",
            {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        ),
        p0.sse(
            "content_block_delta",
            {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": p0.REPLY}},
        ),
        p0.sse("content_block_stop", {"type": "content_block_stop", "index": 0}),
        p0.sse(
            "message_delta",
            {
                "type": "message_delta",
                "delta": {"stop_reason": "end_turn"},
                "usage": {"output_tokens": p0.FINAL_OUTPUT},
            },
        ),
        p0.sse("message_stop", {"type": "message_stop"}),
    ]

    async def body() -> Any:
        for chunk in chunks:
            yield chunk
            await asyncio.sleep(delay)

    return StreamingResponse(body(), media_type="text/event-stream", headers={"request-id": "req_lab_slow"})


app = Starlette(
    routes=[
        Route("/v1/messages", messages, methods=["POST"]),
        *[r for r in p0.app.routes if getattr(r, "path", "") != "/v1/messages"],
    ]
)

if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="fake model provider for the P1 lab (P0 fake plus a slow stream)")
    ap.add_argument("--port", type=int, default=8801)
    port = ap.parse_args().port
    print(f"fake provider on http://127.0.0.1:{port} (adds lab_scenario=slow)", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
