"""Echo server: tools/demo_server.py as is + a record of the received traffic in the project's log format.

    python -m bench.echo_server --out rebut.jsonl  <the arguments of tools/demo_server.py>

Each received request is a JSON line like those of the bankapp log (timestamp, requestId, sessionId,
method, endpoint, path, status, durationMs, sizes, body), which `parse_logs` reads back.

timestamp: the time the request STARTS, and that is why each line carries "timestampKind": "start" (without
that field, parse_logs would take it as the end time, as in the bankapp log).

sessionId: the X-Storm-Bench header, if the plan is instrumented (see run.instrument), which identifies
each JMeter session (thread + iteration); otherwise, X-Session-Id; otherwise, null.
"""
import argparse
import io
import json
import sys
import threading
import time
import uuid
from datetime import datetime, timezone

from tools import demo_server

BENCH_HEADER = "X-Storm-Bench"
_write_lock = threading.Lock()


class EchoHandler(demo_server.Handler):
    out = None  # open file where the traffic is written

    def handle_request(self):
        self._started = time.time()
        length = int(self.headers.get("Content-Length") or 0)
        self._raw_body = self.rfile.read(length) if length else b""
        self.rfile = io.BytesIO(self._raw_body)   # demo_server reads it again
        super().handle_request()

    do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = handle_request

    def reply(self, status, response):
        super().reply(status, response)
        self.record(status, response)

    def record(self, status, response):
        try:
            body = json.loads(self._raw_body) if self._raw_body else None
        except ValueError:
            body = None
        line = {
            "timestamp": datetime.fromtimestamp(self._started, timezone.utc).isoformat(timespec="milliseconds")
                         .replace("+00:00", "Z"),
            "timestampKind": "start",
            "requestId": str(uuid.uuid4()),
            "sessionId": self.headers.get(BENCH_HEADER) or self.headers.get("X-Session-Id"),
            "userId": None,
            "method": self.command,
            "endpoint": demo_server.to_endpoint(self.path, self.endpoints),
            "path": self.path,
            "status": status,
            "durationMs": round((time.time() - self._started) * 1000),
            "requestSizeBytes": len(self._raw_body),
            "responseSizeBytes": len(response),
            "body": body if isinstance(body, dict) else None,
            "appSessionId": self.headers.get("X-Session-Id"),
        }
        with _write_lock:
            self.out.write(json.dumps(line, ensure_ascii=False) + "\n")
            self.out.flush()


def main(argv=None):
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--out", required=True)
    opts, rest = parser.parse_known_args(argv)
    with open(opts.out, "w", encoding="utf-8") as out:
        EchoHandler.out = out
        demo_server.Handler = EchoHandler   # demo_server's main() uses this name
        sys.argv = ["demo_server.py", *rest]
        demo_server.main()


if __name__ == "__main__":
    main()
