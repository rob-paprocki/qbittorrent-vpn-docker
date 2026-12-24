"""A stand-in for Discord's webhook endpoint, for the notification tests.

Records every request and answers as told. As a library: WebhookStub. As a
program (tests/notify-in-images.sh), it prints its port and webhook path,
serves until it is killed, and writes each request as one JSON line to
--log:

    python3 -I tests/webhook_stub.py --log FILE [--bind ADDRESS] [PLAN...]

PLAN is a list of answers, used in order; the last one repeats. An answer is
a status (204), a status with Retry-After (429:1), or "hang".
"""
import argparse
import http.server
import json
import secrets
import threading

# Made up anew each time, so that finding it somewhere proves a leak.
SECRET_PATH = "/api/webhooks/1234567890/" + secrets.token_hex(16)


class WebhookStub:
    def __init__(self, plan=("200",), bind="127.0.0.1", log=None):
        self.requests = []
        self.plan = list(plan)
        self.log = log
        self.release = threading.Event()   # ends every "hang"
        stub = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                stub._answer(self)

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer((bind, 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}{SECRET_PATH}"
        threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()

    def _answer(self, h):
        body = h.rfile.read(int(h.headers.get("Content-Length") or 0))
        request = {"path": h.path, "type": h.headers.get("Content-Type"),
                   "agent": h.headers.get("User-Agent"), "body": body.decode("ascii")}
        self.requests.append(request)
        if self.log:
            with open(self.log, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(request) + "\n")
        answer = self.plan.pop(0) if len(self.plan) > 1 else self.plan[0]
        if answer == "hang":
            self.release.wait(60)
            h.close_connection = True
            return
        status, _, retry = str(answer).partition(":")
        data = b'{"id": "1"}' if status == "200" else b""
        if status in ("400", "404"):
            data = b'{"message": "Stub says no", "code": 50035}'
        h.send_response(int(status))
        if retry:
            h.send_header("Retry-After", retry)
        if status != "204":
            h.send_header("Content-Length", str(len(data)))
        h.end_headers()
        h.wfile.write(data)

    def payloads(self):
        return [json.loads(r["body"]) for r in self.requests]

    def close(self):
        self.release.set()
        self.server.shutdown()
        self.server.server_close()


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--log", required=True)
    ap.add_argument("--bind", default="127.0.0.1")
    ap.add_argument("plan", nargs="*", default=["200"])
    args = ap.parse_args()
    stub = WebhookStub(args.plan, args.bind, args.log)
    print(stub.port, SECRET_PATH, flush=True)
    threading.Event().wait()


if __name__ == "__main__":
    main()
