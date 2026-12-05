"""`lantern serve` end to end: a real process, Zensical and a local bare repo, stopped by SIGTERM (DESIGN.md §13)."""

import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from helpers import note, project_file, push_from_elsewhere


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def test_serve_builds_the_site_and_stops_on_sigterm(tmp_path: Path, remote: Path) -> None:
    push_from_elsewhere(remote, tmp_path, {"orbit/.lantern.json": project_file("Orbit"), "orbit/a.md": note()})
    port = free_port()
    env = {**os.environ, "LANTERN_REPO_URL": str(remote)}
    command = [
        str(Path(sys.executable).parent / "lantern"),
        "serve",
        "--data",
        str(tmp_path / "data"),
        "--port",
        str(port),
    ]
    process = subprocess.Popen(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)  # noqa: S603 - the test's own command
    try:
        base = f"http://127.0.0.1:{port}"
        status: dict[str, object] = {}
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and not status.get("commit"):
            time.sleep(0.2)
            try:
                with urllib.request.urlopen(f"{base}/api/status", timeout=5) as response:  # noqa: S310 - a local URL
                    status = json.load(response)
            except OSError:
                continue
        assert status.get("ok") is True, status
        with urllib.request.urlopen(f"{base}/orbit/a/", timeout=5) as response:  # noqa: S310 - a local URL
            page = response.read().decode()
        assert 'data-lantern-note="orbit/01JF3K8V2M"' in page
        process.send_signal(signal.SIGTERM)
        assert process.wait(timeout=10) == 0
    finally:
        if process.poll() is None:
            process.kill()
        output = process.communicate()[0]
    assert "built commit" in output
