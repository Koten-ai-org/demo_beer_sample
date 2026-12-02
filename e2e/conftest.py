"""Boot the catalog page for Playwright, or use a server that is already up.

E2E_BASE_URL points at a page that is already listening, which is how the
release job drives the built image. Without it, this starts main.py.

The stubbed suite points that process at a closed port and a temp catalog
directory. load_dotenv does not override variables already set in the
environment, so the developer's .env is left untouched. Live and Pour select
the real ZEUS_URL from the environment and from .env.
"""

from __future__ import annotations

import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _selects(expr: str, name: str) -> bool:
    return re.search(rf"(?<!not\s)\b{name}\b", expr) is not None


def _uses_real_zeus(pytestconfig) -> bool:
    expr = (pytestconfig.getoption("markexpr") or "").strip()
    return _selects(expr, "live") or _selects(expr, "pour")


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_for_health(url: str, proc: subprocess.Popen[str] | None, log_path: Path | None) -> None:
    deadline = time.time() + 120
    last = ""
    health = url.rstrip("/") + "/healthz"
    while time.time() < deadline:
        if proc is not None and proc.poll() is not None:
            detail = log_path.read_text(encoding="utf-8")[-4000:] if log_path else ""
            raise RuntimeError(f"app exited {proc.returncode}\n{detail}")
        try:
            with urllib.request.urlopen(health, timeout=1) as response:
                body = response.read().decode("utf-8")
            if "ok" in body and "beer" in body:
                return
            last = body
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last = str(exc)
        time.sleep(0.3)
    detail = log_path.read_text(encoding="utf-8")[-4000:] if log_path else ""
    raise RuntimeError(f"timed out waiting for {health}: {last}\n{detail}")


@pytest.fixture(scope="session")
def base_url(tmp_path_factory, pytestconfig):
    external = os.environ.get("E2E_BASE_URL", "").strip().rstrip("/")
    if external:
        _wait_for_health(external, None, None)
        yield external
        return

    port = _free_port()
    work = tmp_path_factory.mktemp("beer-e2e")
    log_path = work / "server.log"
    env = os.environ.copy()
    env["HOST"] = "127.0.0.1"
    env["PORT"] = str(port)
    env["PYTHONUNBUFFERED"] = "1"
    if not _uses_real_zeus(pytestconfig):
        closed = "http://127.0.0.1:9"
        env["ZEUS_URL"] = closed
        env["ZEUS_CLIENT_URL"] = closed
        env["LLM_API_KEY"] = ""
        env["XAI_API_KEY"] = ""
        env["OPENAI_API_KEY"] = ""
        env["ZEUS_CHAT_REQUESTS_DIR"] = str(work / "chat_requests")
    handle = log_path.open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "main.py"],
        cwd=ROOT,
        env=env,
        stdout=handle,
        stderr=subprocess.STDOUT,
        text=True,
    )
    url = f"http://127.0.0.1:{port}"
    try:
        _wait_for_health(url, proc, log_path)
    except Exception:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        handle.close()
        raise
    yield url
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)
    handle.close()


@pytest.fixture(scope="session")
def browser_context_args(browser_context_args, base_url):
    args = dict(browser_context_args)
    args["base_url"] = base_url
    args["viewport"] = {"width": 1280, "height": 800}
    return args


@pytest.fixture
def stub(page):
    from catalog import Stub

    board = Stub()
    board.install(page)
    return board
