from __future__ import annotations

import http.client
import socket
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the worker inherits the listening socket fd"
)

SERVICE = """
import bentoml


@bentoml.service(traffic={{"timeout_keep_alive": {keep_alive}}})
class Dependency:
    @bentoml.api
    def ping(self) -> str:
        return "pong"


@bentoml.service
class Entry:
    dependency = bentoml.depends(Dependency)

    @bentoml.api
    def ping(self) -> str:
        return "pong"
"""


def _start_worker(tmp_path: Path, keep_alive: int):
    """Start a worker for the dependency, the way `bentoml serve` does."""
    (tmp_path / "keep_alive_service.py").write_text(
        textwrap.dedent(SERVICE.format(keep_alive=keep_alive))
    )
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    with (tmp_path / "worker.log").open("wb") as log:
        worker = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "_bentoml_impl.worker.service",
                "keep_alive_service:Entry",
                "--service-name",
                "Dependency",
                "--fd",
                str(listener.fileno()),
                "--worker-id",
                "1",
            ],
            cwd=tmp_path,
            pass_fds=[listener.fileno()],
            stdout=log,
            stderr=log,
        )
    return worker, listener


def _get_livez(conn: http.client.HTTPConnection) -> int:
    conn.request("GET", "/livez")
    response = conn.getresponse()
    response.read()
    return response.status


def _wait_until_serving(port: int, deadline: float, log: Path) -> None:
    while time.monotonic() < deadline:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
        try:
            if _get_livez(conn) == 200:
                return
        except (http.client.HTTPException, OSError):
            pass
        finally:
            conn.close()
        time.sleep(0.2)
    raise TimeoutError(f"worker did not start serving:\n{log.read_text()[-2000:]}")


def _connection_survives_idle(port: int, idle_seconds: float) -> bool:
    """Reuse one keep-alive connection after it has sat idle."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        assert _get_livez(conn) == 200
        time.sleep(idle_seconds)
        try:
            return _get_livez(conn) == 200
        except (http.client.HTTPException, OSError):
            return False
    finally:
        conn.close()


@pytest.mark.parametrize(
    ("keep_alive", "idle_seconds", "survives"),
    [
        # uvicorn's default keep-alive is 5 s, so an ignored config key closes the
        # connection before the second request.
        (9, 6.5, True),
        (1, 3.0, False),
    ],
)
def test_service_honors_traffic_timeout_keep_alive(
    tmp_path: Path, keep_alive: int, idle_seconds: float, survives: bool
) -> None:
    worker, listener = _start_worker(tmp_path, keep_alive)
    try:
        port = listener.getsockname()[1]
        _wait_until_serving(port, time.monotonic() + 60, tmp_path / "worker.log")
        assert _connection_survives_idle(port, idle_seconds) is survives
    finally:
        worker.terminate()
        try:
            worker.wait(timeout=20)
        except subprocess.TimeoutExpired:
            worker.kill()
            worker.wait()
        listener.close()
