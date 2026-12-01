"""Disposable real-process harnesses; no matching behavior is mocked here."""

from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import subprocess
import time
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
CORE = ROOT / "build/matchledger-core"
FAULT_CORE = ROOT / "build/matchledger-test-core"


def native_run(commands=(), *, journal=None, binary=CORE, env=None, raw=None, timeout=10):
    arguments = [str(binary), "--journal", str(journal)] if journal is not None else [str(binary), "--memory"]
    payload = raw if raw is not None else ("\n".join(commands) + ("\n" if commands else "")).encode("ascii")
    result = subprocess.run(arguments, input=payload, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            env={**os.environ, **(env or {})}, cwd=ROOT, timeout=timeout)
    objects = [json.loads(line) for line in result.stdout.decode("utf-8").splitlines() if line.strip()]
    return result, objects


def request(port, path, *, method="GET", body=None, raw=None, headers=None, timeout=5):
    actual_headers = dict(headers or {})
    if body is not None:
        raw = json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        actual_headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=raw, method=method, headers=actual_headers)
    try:
        response = urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as error:
        response = error
    with response:
        payload = response.read()
        result = json.loads(payload) if payload else None
        return response.status, result, dict(response.headers)


def order(request_id="r1", order_id="o1", side="BUY", price=100, quantity=10, time_in_force="GTC"):
    return {"request_id": request_id, "order_id": order_id, "side": side,
            "price": price, "quantity": quantity, "time_in_force": time_in_force}


def mutation_request(gateway, command):
    """Send an already validated canonical ADD/CANCEL through the real HTTP API."""
    parts = command.split("\t")
    if parts[0] == "ADD" and len(parts) == 7:
        return gateway.post("/v1/orders", order(parts[1], parts[2], parts[3], int(parts[4]), int(parts[5]), parts[6]))
    if parts[0] == "CANCEL" and len(parts) == 3:
        return gateway.post("/v1/cancels", {"request_id": parts[1], "order_id": parts[2]})
    raise ValueError("Expected an already validated ADD/CANCEL command")


class Gateway:
    def __init__(self, journal, *, binary=CORE, queue_capacity=64, max_in_flight=128, timeout_ms=2000, env=None):
        self.journal = Path(journal)
        with socket.socket() as reserved:
            reserved.bind(("127.0.0.1", 0))
            self.port = reserved.getsockname()[1]
        self.stdout_path = self.journal.parent / (self.journal.name + ".gateway.stdout")
        self.stderr_path = self.journal.parent / (self.journal.name + ".gateway.stderr")
        self._stdout = self.stdout_path.open("wb")
        self._stderr = self.stderr_path.open("wb")
        arguments = ["java", "-XX:-UsePerfData", "--add-modules", "jdk.httpserver", "-cp", str(ROOT / "build/java"),
                     "matchledger.Main", "--engine", str(binary), "--journal", str(self.journal), "--port", str(self.port),
                     "--queue-capacity", str(queue_capacity), "--max-in-flight", str(max_in_flight), "--timeout-ms", str(timeout_ms)]
        try:
            self.process = subprocess.Popen(arguments, cwd=ROOT, env={**os.environ, **(env or {})},
                                            stdout=self._stdout, stderr=self._stderr)
        except OSError:
            self._stdout.close()
            self._stderr.close()
            raise
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                self.stop()
                raise RuntimeError("Gateway exited during startup: " + self.stderr_path.read_text(errors="replace")[-4000:])
            try:
                status, health, _ = self.get("/health", timeout=0.2)
                if status == 200 and health.get("ready") is True:
                    self.health = health
                    break
            except (OSError, ValueError):
                pass
            time.sleep(0.025)
        else:
            self.stop()
            raise RuntimeError("Gateway did not become ready within 10 seconds.")

    def get(self, path, **kwargs):
        return request(self.port, path, **kwargs)

    def post(self, path, body=None, **kwargs):
        return request(self.port, path, method="POST", body=body, **kwargs)

    def stop(self):
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=2)
        self._stdout.close()
        self._stderr.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.stop()
