"""Ensure the underlying SSE iterator always receives close on early termination."""
from __future__ import annotations

import sys
from typing import AsyncIterator


async def wrap_sse_stream(gen: AsyncIterator[str]) -> AsyncIterator[str]:
    try:
        async for frame in gen:
            yield frame
    finally:
        closing_under_error = sys.exc_info()[0] is not None
        close = getattr(gen, "aclose", None)
        if close is not None:
            try:
                await close()
            except BaseException:
                if not closing_under_error:
                    raise


SafeClosingStream = wrap_sse_stream
