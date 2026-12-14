import asyncio

import httpx
import pytest

from easykube.rest import AsyncClient
from easykube.tests.conftest import BASE_URL, RecordingStream


@pytest.mark.asyncio
async def test_cancelled_request_closes_undelivered_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request_started = asyncio.Event()
    release_response = asyncio.Event()
    response_closed = asyncio.Event()
    stream = RecordingStream([b"response"])

    async def close_stream() -> None:
        response_closed.set()

    async def handle_request(request: httpx.Request) -> httpx.Response:
        request_started.set()
        await release_response.wait()
        return httpx.Response(200, stream=stream)

    monkeypatch.setattr(stream, "aclose", close_stream)
    async with AsyncClient(
        base_url=BASE_URL, transport=httpx.MockTransport(handle_request)
    ) as client:
        request = asyncio.create_task(client.get("/status"))
        try:
            await asyncio.wait_for(request_started.wait(), 2)
            request.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(request, 2)
            assert not response_closed.is_set()
        finally:
            release_response.set()
        await asyncio.wait_for(response_closed.wait(), 2)


@pytest.mark.asyncio
async def test_streamed_response_remains_open_for_caller() -> None:
    stream = RecordingStream([b"response"])
    transport = httpx.MockTransport(lambda request: httpx.Response(200, stream=stream))
    async with (
        AsyncClient(base_url=BASE_URL, transport=transport) as client,
        client.stream("GET", "/watch") as response,
    ):
        assert not stream.closed
        assert await response.aread() == b"response"
    assert stream.closed
