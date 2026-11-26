#!/usr/bin/env python3
import collections
import http.server
import json
import re
import threading
import time
import urllib.request

WINDOW_SECONDS = 60
POLL_SECONDS = 2
STATUS_URL = "http://127.0.0.1/server-status?auto"


class RequestWindow:
    def __init__(self):
        self.lock = threading.Lock()
        self.previous = None
        self.samples = collections.deque()
        self.last_success = 0.0

    def observe(self, total, now=None):
        now = time.monotonic() if now is None else now
        with self.lock:
            if self.previous is not None:
                delta = total - self.previous
                if delta < 0:
                    self.samples.clear()
                elif delta > 1:
                    self.samples.append((now, delta - 1))
            self.previous = total
            self.last_success = now
            self._prune(now)

    def _prune(self, now):
        cutoff = now - WINDOW_SECONDS
        while self.samples and self.samples[0][0] <= cutoff:
            self.samples.popleft()

    def snapshot(self, now=None):
        now = time.monotonic() if now is None else now
        with self.lock:
            self._prune(now)
            return sum(count for _, count in self.samples), now - self.last_success


window = RequestWindow()


def scrape():
    while True:
        try:
            with urllib.request.urlopen(STATUS_URL, timeout=5) as response:
                body = response.read(64 * 1024).decode("ascii", "replace")
            match = re.search(r"^Total Accesses:\s*(\d+)\s*$", body, re.MULTILINE)
            if not match:
                raise ValueError("Apache status response has no Total Accesses counter")
            window.observe(int(match.group(1)))
        except (OSError, ValueError) as error:
            print(f"Apache status scrape failed: {error}", flush=True)
        time.sleep(POLL_SECONDS)


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/livez":
            self.send_response(200)
            self.end_headers()
            return
        if self.path == "/readyz":
            _, age = window.snapshot()
            self.send_response(200 if age <= 15 else 503)
            self.end_headers()
            return
        if self.path != "/requests":
            self.send_error(404)
            return

        requests, age = window.snapshot()
        if age > 15:
            self.send_error(503, "Apache status is unavailable")
            return
        payload = json.dumps(
            {"requests": requests, "windowSeconds": WINDOW_SECONDS}
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, _format, *_args):
        return


if __name__ == "__main__":
    threading.Thread(target=scrape, daemon=True).start()
    http.server.ThreadingHTTPServer(("0.0.0.0", 9100), Handler).serve_forever()
