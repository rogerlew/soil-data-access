"""Run in an isolated Linux network namespace with loopback port 8080 free."""
import argparse
import json
import os
from pathlib import Path
import socket
import subprocess


def check(binary, expected, should_pass):
    body = json.dumps({"ready": True, "active_release": {"id": "fixture"}}).encode()
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", 8080))
        listener.listen(1)
        listener.settimeout(5)
        with subprocess.Popen([binary, "--healthcheck"], env={**os.environ,
                              "SOIL_DATA_RELEASE": expected}) as child:
            try:
                with listener.accept()[0] as conn:
                    conn.settimeout(3)
                    with conn.makefile("rb") as stream:
                        assert stream.readline() == b"GET /v1/metadata HTTP/1.0\r\n"
                    tasks = len(list(Path(f"/proc/{child.pid}/task").iterdir()))
                    conn.sendall(b"HTTP/1.0 200 OK\r\nContent-Length: " +
                                 str(len(body)).encode() + b"\r\n\r\n" + body)
                status = child.wait(timeout=4)
            finally:
                if child.poll() is None:
                    child.kill()
    print(f"expected_release={expected} tasks={tasks} status={status}", flush=True)
    assert (status == 0) == should_pass
    assert tasks == 1, f"health probe created {tasks} tasks"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary")
    binary = parser.parse_args().binary
    check(binary, "fixture", True)
    check(binary, "different", False)
