"""Serve only the public local CA certificate over HTTP for initial iPhone installation."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROFILE = ROOT / ".runtime" / "stt_pwa_tls" / "local_ca.mobileconfig"


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/local-ca.mobileconfig" or not PROFILE.is_file():
            self.send_error(404)
            return
        payload = PROFILE.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "application/x-apple-aspen-config")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Content-Disposition", 'attachment; filename="local-ca.mobileconfig"')
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format, *args):
        print("CA download:", self.address_string(), format % args)


if __name__ == "__main__":
    server = ThreadingHTTPServer(("0.0.0.0", 8764), Handler)
    print("Serving only the local public CA certificate on port 8764.")
    print("Press Ctrl+C to stop; do not expose/forward this port to the Internet.")
    server.serve_forever()
