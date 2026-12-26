"""One size limit on every request body.

FastAPI receives the whole body before it runs a dependency or the handler: a JSON body is held in memory and an
uploaded file goes to a temporary file, neither with a limit of its own. So a check in a handler, including the
owner check, comes too late to stop a huge request filling the memory or the disk.
"""

from __future__ import annotations

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from shortlist.server.services.rows.poster_service import MAX_UPLOAD_BYTES

#: A poster upload is the largest body any route accepts; the rest is room for the multipart boundaries and headers.
MAX_BODY_BYTES = MAX_UPLOAD_BYTES + 64 * 1024

_TOO_LARGE = f"The upload is over {MAX_UPLOAD_BYTES // (1024 * 1024)} MB. Use a smaller one."


class BodyLimitMiddleware:
    """Answer 413 to a body over ``max_bytes``, from its declared length or else as the bytes arrive."""

    def __init__(self, app: ASGIApp, max_bytes: int = MAX_BODY_BYTES) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        too_large = JSONResponse({"detail": _TOO_LARGE}, status_code=413)
        declared = Headers(scope=scope).get("content-length", "")
        if declared.isdecimal() and int(declared) > self.max_bytes:
            await too_large(scope, receive, send)
            return

        # The length can be left out (a chunked request), so the bytes are counted too.
        received = 0
        refused = started = False

        async def counted_receive() -> Message:
            nonlocal received, refused
            if refused:
                return {"type": "http.disconnect"}
            message = await receive()
            received += len(message.get("body", b""))
            if received <= self.max_bytes:
                return message
            refused = True
            if not started:
                await too_large(scope, receive, send)
            # The app sees a client that went away, so it stops reading whatever it was doing with the body.
            return {"type": "http.disconnect"}

        async def guarded_send(message: Message) -> None:
            nonlocal started
            if refused:
                return  # the 413 is the answer
            started = True
            await send(message)

        try:
            await self.app(scope, counted_receive, guarded_send)
        except Exception:
            if not refused:
                raise
