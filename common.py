"""Transport and transaction helpers. No business tables are shared."""

from contextlib import closing, contextmanager
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import sqlite3


class Problem(Exception):
    def __init__(self, status, detail):
        self.status = status
        super().__init__(detail)


def require(valid, message, status=400):
    if not valid:
        raise Problem(status, message)


def identifier(value):
    require(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value),
            "Expected an identifier of 1 to 64 ASCII letters, digits, _ or -.")
    return value


def database(name, schema):
    directory = Path(os.environ.get("DATA_DIR", "state"))
    directory.mkdir(exist_ok=True, parents=True)
    path = directory / (name + ".sqlite")
    with closing(sqlite3.connect(path)) as db:
        db.executescript(schema)
    return path


@contextmanager
def transaction(path, *, write=True):
    with closing(sqlite3.connect(path, isolation_level=None, timeout=5)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        try:
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise


def request(address, path, body=None, headers=None):
    with closing(HTTPConnection(address, timeout=3)) as conn:
        conn.request("GET" if body is None else "POST", path,
                     body=None if body is None else json.dumps(body),
                     headers={"Content-Type": "application/json", **(headers or {})})
        response = conn.getresponse()
        return response.status, json.loads(response.read())


# A handler may deliberately close a socket after committing its local transaction.
DROP_REPLY = object()


def serve(name, port, handler):
    class API(BaseHTTPRequestHandler):
        def do_GET(self):
            self.respond(None)

        def do_POST(self):
            try:
                value = self.headers.get("Content-Length", "0")
                require(value.isascii() and value.isdecimal() and len(value) <= 5,
                        "Invalid Content-Length.")
                require(int(value) <= 2048, "Limit requests to 2048 bytes.", 413)
                raw = self.rfile.read(int(value))
                body = json.loads(raw) if raw else {}
                require(isinstance(body, dict), "Send a JSON object.")
            except Problem as exc:
                return self.send_json(exc.status, {"error": str(exc)})
            except (ValueError, RecursionError):
                return self.send_json(400, {"error": "Invalid JSON."})
            self.respond(body)

        def respond(self, body):
            try:
                if self.path == "/health" and body is None:
                    return self.send_json(200, {"service": name})
                result = handler(self.path, body, self.headers)
                if result is DROP_REPLY:
                    self.close_connection = True
                    return
                self.send_json(*result)
            except Problem as exc:
                self.send_json(exc.status, {"error": str(exc)})
            except sqlite3.OperationalError:
                self.send_json(503, {"error": "Local storage unavailable."})

        def send_json(self, status, body):
            raw = json.dumps(body, indent=2).encode() + b"\n"
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, fmt, *args):
            pass

    host = os.environ.get("HOST", "127.0.0.1")
    with ThreadingHTTPServer((host, int(os.getenv("PORT", port))), API) as server:
        print(f"{name} listening at {host}:{server.server_port}", flush=True)
        server.serve_forever()
