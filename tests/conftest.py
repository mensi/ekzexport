import json
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest

from ekzexport.session import Session


@dataclass
class CapturedRequest:
    method: str
    path: str
    query_params: dict[str, list[str]]
    headers: dict[str, str]
    body: bytes

    @property
    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8")) if self.body else None

    @property
    def form(self) -> dict[str, list[str]]:
        return parse_qs(self.body.decode("utf-8"), keep_blank_values=True) if self.body else {}


@dataclass
class ResponseRule:
    predicate: Callable[[str, str, dict[str, list[str]]], bool]
    status: int = 200
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""
    once: bool = False


class LoopbackServer:
    def __init__(self, host: str = "127.0.0.1", port: int = 0):
        self.host = host
        self.port = port
        self.requests: list[CapturedRequest] = []
        self._rules: list[ResponseRule] = []
        self._lock = threading.Lock()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def add_rule(
        self,
        method: str,
        path: str,
        status: int = 200,
        json_data: Any = None,
        html: str | None = None,
        body: bytes = b"",
        headers: dict[str, str] | None = None,
        query: dict[str, list[str]] | None = None,
        once: bool = False,
    ) -> None:
        resp_headers = headers.copy() if headers else {}
        if json_data is not None:
            body = json.dumps(json_data).encode("utf-8")
            resp_headers.setdefault("Content-Type", "application/json")
        elif html is not None:
            body = html.encode("utf-8")
            resp_headers.setdefault("Content-Type", "text/html; charset=utf-8")

        def _match(m: str, p: str, q: dict[str, list[str]]) -> bool:
            if m != method or p != path:
                return False
            return not (query is not None and q != query)

        with self._lock:
            self._rules.append(
                ResponseRule(
                    predicate=_match,
                    status=status,
                    headers=resp_headers,
                    body=body,
                    once=once,
                )
            )

    def start(self) -> None:
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def handle_all(self, method: str) -> None:
                parsed = urlparse(self.path)
                length = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(length) if length > 0 else b""
                query_params = parse_qs(parsed.query)

                captured = CapturedRequest(
                    method=method,
                    path=parsed.path,
                    query_params=query_params,
                    headers=dict(self.headers),
                    body=body,
                )

                with parent._lock:
                    parent.requests.append(captured)
                    matched_idx = next(
                        (i for i, r in enumerate(parent._rules) if r.predicate(method, parsed.path, query_params)),
                        None,
                    )
                    matched = parent._rules[matched_idx] if matched_idx is not None else None
                    if matched is not None and matched.once and matched_idx is not None:
                        parent._rules.pop(matched_idx)

                if matched:
                    self.send_response(matched.status)
                    for k, v in matched.headers.items():
                        self.send_header(k, v)
                    self.send_header("Content-Length", str(len(matched.body)))
                    self.end_headers()
                    self.wfile.write(matched.body)
                else:
                    self.send_response(404)
                    self.end_headers()

            def do_GET(self) -> None:
                self.handle_all("GET")

            def do_POST(self) -> None:
                self.handle_all("POST")

            def log_message(self, format: str, *args: Any) -> None:
                # Suppress standard HTTP server logging to stderr in test output
                pass

        self._server = ThreadingHTTPServer((self.host, self.port), Handler)
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        if self._server:
            self._server.shutdown()
            self._server.server_close()


@pytest.fixture
def mock_server():
    server = LoopbackServer()
    server.start()
    yield server
    server.stop()


@pytest.fixture
def session(mock_server: LoopbackServer):
    with Session(
        username="testuser",
        password="secretpassword",
        base_url=mock_server.base_url,
    ) as s:
        yield s
