"""DEMO ONLY: test server that plays the "bank app" to receive JMeter's traffic.

It is not the real app: it answers everything with a JSON (GET -> 200 with {}; POST -> 201 with {"id": 100, 101...},
as if it had created something, to be able to test the correlation). It is used to:
  1. See live each request JMeter sends (with its pause, its ids and its body).
  2. When stopping (Ctrl+C), compare the % of each received request with the % there was in the log:
     if the model works, they should look alike (without a log, only the received % is shown).

Usage (from src/2-processing):
    .venv/Scripts/python.exe tools/demo_server.py --logs samples/access_sample.log --jar samples/demo-bankapp.jar
    add --stop-after 70 so that it stops by itself after 70 s (otherwise, Ctrl+C)
And in another terminal, JMeter against http://localhost:8080 (see DEMO.md).
"""
import argparse
import json
import re
import sys
import threading
import time
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# To import log_parser when running it as a script
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from jar_parser.parser import parse_jar  # noqa: E402
from log_parser.parser import parse_logs  # noqa: E402

received = Counter()
next_id = [100]  # ids the server "creates" (like the real app, it starts at 100)
lock = threading.Lock()
start_time = time.time()


def to_endpoint(path, endpoints):
    """'/api/accounts/3/deposit' -> '/api/accounts/{id}/deposit' (using the endpoints of the log)."""
    path = path.split("?")[0]
    for endpoint in endpoints:
        pattern = "^" + re.sub(r"\\\{\w+\\\}", "[^/]+", re.escape(endpoint)) + "$"
        if re.match(pattern, path):
            return endpoint
    return path


class Handler(BaseHTTPRequestHandler):
    endpoints = []
    require_session = False  # --require-session: like the bank app, without X-Session-Id -> 400

    def reply(self, status, response):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)

    def handle_request(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length).decode("utf-8") if length else ""
        try:  # so that the accents can be seen: {"name":"Laura Martí"} -> {"name":"Laura Martí"}
            body = json.dumps(json.loads(body), ensure_ascii=False)
        except ValueError:
            pass
        # Session start (POST /api/sessions): returns a session identifier
        if self.path.startswith("/api/sessions"):
            with lock:
                session_id = f"sess-{next_id[0]}"
                next_id[0] += 1
                print(f"          session start  {body}  ->  {session_id}", flush=True)
            self.reply(201, json.dumps({"sessionId": session_id}).encode())
            return
        # The "doorman": without a session you do not get in (like the real app)
        if self.require_session and not self.headers.get("X-Session-Id"):
            with lock:
                received["NO SESSION (400)"] += 1
            self.reply(400, b'{"error": "Missing X-Session-Id"}')
            return

        key = self.command + " " + to_endpoint(self.path, self.endpoints)
        with lock:  # several users at once: one line at a time so that they do not get mixed
            received[key] += 1
            total = sum(received.values())
            seconds = time.time() - start_time
            print(f"[{seconds:6.1f}s] #{total:<4} {self.command:6} {self.path:32} {body}", flush=True)

        if self.command == "POST":
            with lock:
                response = json.dumps({"id": next_id[0]}).encode()
                next_id[0] += 1
            self.reply(201, response)
        else:
            self.reply(200, b"{}")

    do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = handle_request

    def log_message(self, *args):
        pass  # without http.server's default log


def print_summary(df):
    """Table: % of each request in the log (if there is one) vs % received from JMeter."""
    in_log = {}
    if df is not None:
        in_log = (df["method"] + " " + df["endpoint"]).value_counts(normalize=True).to_dict()
    total = sum(received.values())
    print("\n" + "=" * 78)
    print(f"SUMMARY: {total} requests received from JMeter")
    print("=" * 78)
    print(f"{'Request':48} {'% in the log':>12} {'% received':>12}")  # without a log: 0.0% in the log
    for key in sorted(set(in_log) | set(received)):
        log_pct = in_log.get(key, 0) * 100
        received_pct = received[key] / total * 100 if total else 0
        print(f"{key:48} {log_pct:11.1f}% {received_pct:11.1f}%")


def main():
    args = argparse.ArgumentParser(description="Test server for the demo (it plays the bank app).")
    args.add_argument("--logs", help="log the .jmx was generated with (to compare the %%)")
    args.add_argument("--jar", help=".jar the .jmx was generated with (to recognise its endpoints)")
    args.add_argument("--port", type=int, default=8080)
    args.add_argument("--stop-after", type=int, help="stop by itself after these seconds (otherwise, Ctrl+C)")
    args.add_argument("--require-session", action="store_true",
                      help="like the bank app: rejects (400) the requests without an X-Session-Id header")
    opts = args.parse_args()

    df = parse_logs(opts.logs) if opts.logs else None
    known = set(df["endpoint"]) if df is not None else set()
    if opts.jar:
        known |= {e["endpoint"] for e in parse_jar(opts.jar)}
    # The longest ones first, so that /api/accounts/{id}/deposit is not confused with /api/accounts/{id}
    Handler.endpoints = sorted(known, key=len, reverse=True)
    Handler.require_session = opts.require_session

    server = ThreadingHTTPServer(("127.0.0.1", opts.port), Handler)
    print(f"Test server listening on http://localhost:{opts.port}  (Ctrl+C to stop and see the summary)")
    if opts.stop_after:
        threading.Timer(opts.stop_after, server.shutdown).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        print_summary(df)


if __name__ == "__main__":
    main()
