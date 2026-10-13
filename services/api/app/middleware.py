"""Reject NUL characters at the edge. PostgreSQL text cannot store U+0000, so without this a NUL in a path,
query string or JSON body would surface as a 500 on Postgres while silently succeeding on SQLite."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import unquote

from starlette.types import ASGIApp, Message, Receive, Scope, Send

MAX_BODY_BYTES = 1_000_000


class RejectNulMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        target = unquote(scope.get("path", "")) + unquote(scope.get("query_string", b"").decode("latin-1"))
        if "\x00" in target:
            await _reject(send)
            return
        if scope.get("method") not in ("POST", "PUT", "PATCH"):
            await self.app(scope, receive, send)
            return
        chunks: list[bytes] = []
        more = True
        while more:
            message = await receive()
            chunks.append(message.get("body", b""))
            more = message.get("more_body", False)
            if sum(map(len, chunks)) > MAX_BODY_BYTES:
                await _reject(send, 413, "BODY_TOO_LARGE", "Request body too large")
                return
        body = b"".join(chunks)
        if b"\x00" in body or b"\\u0000" in body.lower():
            await _reject(send)
            return
        replayed = False

        async def replay() -> Message:
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        await self.app(scope, replay, send)


async def _reject(
    send: Send, status: int = 422, code: str = "INVALID_CHARACTERS", message: str = "Input contains a NUL character"
) -> None:
    payload: dict[str, Any] = {"detail": {"code": code, "message": message}}
    data = json.dumps(payload).encode()
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(data)).encode())],
        }
    )
    await send({"type": "http.response.body", "body": data})
