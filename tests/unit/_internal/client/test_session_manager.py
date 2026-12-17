from __future__ import annotations

import asyncio
import socket
import threading
import time
import typing as t

import pytest
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse
from starlette.routing import Route

import bentoml
from _bentoml_impl.client.proxy2 import AsyncClient
from _bentoml_impl.client.proxy2 import SessionManager


@pytest.mark.asyncio
async def test_session_refresh_creates_new_connector() -> None:
    # Regression test: fresh connector created on session refresh.
    # Before fix: closing old session closed shared connector, causing
    # "Session is closed" on subsequent requests.
    app = Starlette(
        routes=[Route("/", lambda r: PlainTextResponse("ok"))],
    )
    manager = SessionManager(
        url="http://127.0.0.1:3000",
        timeout=30.0,
        headers={},
        app=app,
        max_requests=1,
    )
    try:
        async with manager.request("GET", "/") as resp:
            assert resp.status == 200
        async with manager.request("GET", "/") as resp:
            assert resp.status == 200
    finally:
        await manager.close()


@pytest.fixture
def server_url() -> t.Iterator[str]:
    async def slow(_: Request) -> PlainTextResponse:
        await asyncio.sleep(1.0)
        return PlainTextResponse("slow")

    async def fast(_: Request) -> PlainTextResponse:
        return PlainTextResponse("fast")

    app = Starlette(routes=[Route("/slow", slow), Route("/fast", fast)])
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        assert time.monotonic() < deadline, "test server did not start"
        time.sleep(0.05)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=10)


async def _get(manager: SessionManager, path: str) -> str:
    async with manager.request("GET", path) as resp:
        assert resp.status == 200
        return await resp.text()


@pytest.mark.asyncio
async def test_refresh_does_not_fail_requests_in_flight(server_url: str) -> None:
    manager = SessionManager(url=server_url, timeout=30.0, headers={}, max_requests=1)
    try:
        slow = asyncio.create_task(_get(manager, "/slow"))
        await asyncio.sleep(0.2)
        # Each request past max_requests replaces the session the slow request uses.
        assert await _get(manager, "/fast") == "fast"
        assert await _get(manager, "/fast") == "fast"
        assert await slow == "slow"
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_replaced_session_closes_when_its_requests_finish(
    server_url: str,
) -> None:
    manager = SessionManager(url=server_url, timeout=30.0, headers={}, max_requests=1)
    try:
        async with manager.lease() as first:
            async with manager.lease():
                pass
            async with manager.lease():
                pass
            # replaced, but still in use
            assert not first.closed
        assert first.closed
        async with manager.lease() as current:
            assert current is not first
            assert not current.closed
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_close_closes_sessions_still_in_use(server_url: str) -> None:
    manager = SessionManager(url=server_url, timeout=30.0, headers={}, max_requests=1)
    leases = [manager.lease() for _ in range(3)]
    sessions = [await lease.__aenter__() for lease in leases]
    await manager.close()
    assert all(session.closed for session in sessions)


@bentoml.service
class Counter:
    @bentoml.api
    async def count(self, n: int) -> t.AsyncGenerator[str, None]:
        for i in range(n):
            yield str(i)

    @bentoml.api
    def add(self, a: int, b: int) -> int:
        return a + b


@pytest.fixture
def counter_url() -> t.Iterator[str]:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(
            Counter.to_asgi(is_main=True),
            host="127.0.0.1",
            port=port,
            log_level="error",
        )
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 30
    while not server.started:
        assert time.monotonic() < deadline, "test server did not start"
        time.sleep(0.05)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=10)


@pytest.mark.asyncio
async def test_client_releases_sessions_after_calls_and_streams(
    counter_url: str,
) -> None:
    client = AsyncClient(counter_url, service=Counter, max_requests=1)
    await client._setup()
    manager = client._session_manager
    try:
        assert [await client.add(a=1, b=2), await client.add(a=2, b=3)] == [3, 5]
        assert [item async for item in client.count(n=3)] == ["0", "1", "2"]
        assert manager._current is not None
        assert manager._current.in_flight == 0
        assert not manager._retired

        # A stream that is abandoned part-way also gives its session back.
        stream = client.count(n=5)
        # Items can arrive merged into one chunk.
        assert (await stream.__anext__()).startswith("0")
        assert manager._current.in_flight == 1
        await stream.aclose()
        assert manager._current.in_flight == 0
    finally:
        await client.close()
