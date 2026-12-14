"""CENTRAL-04B1 explicit loopback diagnostic dashboard; independent of daemon."""
import argparse
import hmac
import io
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import secrets
import re
import socket
import threading
import sys
import time

from czjLLM.job_manager.central_dashboard_assets import HTML, CSS, JS, LAN_HTML, LAN_CSS, LAN_JS
from czjLLM.job_manager.web_monitor_tls import MonitorTLS, tls_from_environ
from czjLLM.job_manager.central_operator_gate import OperatorRegistryTLS
from czjLLM.job_manager.central_pki import PKIUnavailable, maintain_server_identity


from czjLLM.job_manager.central_lan_tls import LanMonitorTLS, lan_from_environment
from czjLLM.job_manager.central_browser_session import BrowserSessions


class DashboardServer(HTTPServer):
    allow_reuse_address = False
    request_queue_size = 8

    def __init__(self, runtime_dir, port, *, snapshot_provider=None, diagnostic_provider=None,
                 comparison_provider=None, quality_provider=None, worker_activity_provider=None,
                 tls=None, operator_registry=None, maintenance_days=None, maintenance_interval=3600,
                 _history_writer=None, _history_health=None):
        if sys.platform != "linux" or type(port) is not int or not 0 <= port <= 65535:
            raise ValueError("Linux dashboard only")
        if tls is not None and type(tls) not in (MonitorTLS, LanMonitorTLS):
            raise ValueError("invalid TLS configuration")
        if operator_registry is not None and (type(operator_registry) is not OperatorRegistryTLS or tls is not None):
            raise ValueError("registry TLS and manual TLS are mutually exclusive")
        if (type(maintenance_interval) is not int or not 1 <= maintenance_interval <= 86400
                or (maintenance_days is not None and (
                    operator_registry is None or type(maintenance_days) is not int
                    or not 1 <= maintenance_days <= 90))):
            raise ValueError("invalid explicit TLS maintenance policy")
        if _history_writer is not None:
            from czjLLM.job_manager.central_history_writer import DisposableHistoryWriter
            if (type(_history_writer) is not DisposableHistoryWriter
                    or not _history_writer.queries_enabled):
                raise ValueError("explicit query-enabled history fixture required")
        if _history_health is not None:
            from czjLLM.job_manager.central_history_health import HistoryHealth
            if type(_history_health) is not HistoryHealth:
                raise ValueError("invalid history health provider")
        self._history_health = _history_health
        self._history_writer = _history_writer
        self._operator_registry = operator_registry
        self._lan_tls = tls if type(tls) is LanMonitorTLS else None
        self._lan_ca_pin = None
        self._browser_sessions = BrowserSessions() if self._lan_tls is not None else None
        # LAN uses a fixed automatic policy; existing mTLS policy is unchanged.
        self._maintenance_days = 30 if self._lan_tls is not None else maintenance_days
        self._maintenance_interval = maintenance_interval
        self._maintenance_thread = None
        self._refresh_lock = threading.Lock()
        self._tls_ready = True
        self._leaf_pin = None
        self._leaf_expiry = None
        transport = operator_registry if operator_registry is not None else tls
        if operator_registry is not None:
            self._tls_context, self._leaf_pin, self._leaf_expiry = operator_registry.context_state()
        elif self._lan_tls is not None:
            (self._tls_context, self._leaf_pin, self._leaf_expiry,
             self._lan_ca_pin) = self._lan_tls.context_state()
        else:
            self._tls_context = transport.context() if transport is not None else None
        self._advertised_host = transport.host if transport is not None else "127.0.0.1"
        self._bind_host = self._lan_tls.bind_host if self._lan_tls is not None else self._advertised_host
        self.runtime_dir = runtime_dir
        self.snapshot_provider = snapshot_provider
        self.diagnostic_provider = diagnostic_provider
        self.comparison_provider = comparison_provider
        self.quality_provider = quality_provider
        self.worker_activity_provider = worker_activity_provider
        self._stop = threading.Event()
        self._active_lock = threading.Lock()
        self._active = None
        self._thread = None
        self.access = secrets.token_urlsafe(32)
        self._cached_at = None
        self._cached = None
        # Linux LAN listener may be restarted on the same fixed port while
        # closed TCP connections remain in TIME_WAIT. SO_REUSEADDR does not
        # allow a second live listener; SO_REUSEPORT is deliberately unused.
        # Keep legacy loopback/manual/mTLS binding policy unchanged.
        self.allow_reuse_address = self._lan_tls is not None
        super().__init__((self._bind_host, port), _Handler)

    @property
    def origin(self):
        scheme = "https" if self._tls_context is not None else "http"
        authority = self._advertised_host if scheme == "https" and self.server_port == 443 else self._advertised_host + ":" + str(self.server_port)
        return scheme + "://" + authority

    @property
    def authorities(self):
        values = [self._advertised_host + ":" + str(self.server_port)]
        if self._tls_context is not None and self.server_port == 443:
            values.append(self._advertised_host)
        return tuple(values)

    @property
    def browser_cookie_name(self):
        # Cookie names avoid accidental collisions across GLM ports, not a
        # security boundary: the HTTPS host must not run untrusted services.
        return "__Host-glm-central-session-" + str(self.server_port)

    @property
    def operator_url(self):
        return self.origin + "/#" + self.access

    def _tls_available_locked(self):
        return (not self._stop.is_set() and self._tls_ready
                and (self._leaf_expiry is None or time.time() < self._leaf_expiry))

    @property
    def available_operator_url(self):
        """Discovery is unavailable when new TLS admissions are blocked."""
        with self._active_lock:
            return self.operator_url if self._tls_available_locked() else None

    def refresh_registry_tls(self):
        """Revalidate and publish a new context; never mutate an active context."""
        if self._operator_registry is None or self._stop.is_set():
            return False
        with self._refresh_lock:
            if self._stop.is_set():
                return False
            try:
                registry = self._operator_registry
                if self._maintenance_days is not None:
                    maintain_server_identity(registry.directory, registry.host,
                                             registry.server_pin, renewal_days=self._maintenance_days)
                context, pin, expiry = registry.context_state()
            except (PKIUnavailable, OSError, ValueError):
                with self._active_lock:
                    self._tls_ready = False
                return False
            with self._active_lock:
                if self._stop.is_set():
                    return False
                if pin != self._leaf_pin or not self._tls_ready:
                    self._tls_context = context
                    self._leaf_pin = pin
                    self._leaf_expiry = expiry
                self._tls_ready = True
                return True

    def refresh_lan_tls(self):
        """Renew valid near-expiry leaf; preserve trust and never recreate a CA."""
        if self._lan_tls is None or self._stop.is_set():
            return False
        with self._refresh_lock:
            if self._stop.is_set():
                return False
            try:
                lan = self._lan_tls
                maintain_server_identity(lan.directory, lan.host, self._lan_ca_pin,
                                         renewal_days=30)
                context, pin, expiry, _ = lan.context_state(expected_ca=self._lan_ca_pin)
            except (PKIUnavailable, OSError, ValueError):
                with self._active_lock:
                    self._tls_ready = False
                return False
            with self._active_lock:
                if self._stop.is_set():
                    return False
                if pin != self._leaf_pin or not self._tls_ready:
                    self._tls_context = context
                    self._leaf_pin = pin
                    self._leaf_expiry = expiry
                self._tls_ready = True
                return True

    def _maintain_managed(self):
        if self._lan_tls is not None:
            self.refresh_lan_tls()
        while not self._stop.wait(self._maintenance_interval):
            if self._lan_tls is not None:
                self.refresh_lan_tls()
            else:
                self.refresh_registry_tls()

    def _start_tls_maintenance(self):
        if self._maintenance_days is not None and self._maintenance_thread is None:
            self._maintenance_thread = threading.Thread(target=self._maintain_managed,
                name="glm-central-tls-maintenance", daemon=True)
            self._maintenance_thread.start()

    def get_request(self):
        conn, addr = super().get_request()
        conn.settimeout(1)
        # Track the actual TLS socket before bounded handshake.
        try:
            with self._active_lock:
                if not self._tls_available_locked():
                    raise OSError("dashboard admission unavailable")
                context = self._tls_context
                if context is not None:
                    conn = context.wrap_socket(conn, server_side=True,
                                               do_handshake_on_connect=False)
                self._active = conn
            if context is not None:
                conn.do_handshake()
            return conn, addr
        except (OSError, ValueError):
            conn.close()
            with self._active_lock:
                if self._active is conn:
                    self._active = None
            raise OSError("dashboard connection unavailable") from None

    def handle_error(self, request, client_address):
        # Do not log traceback or peer address.
        pass

    def shutdown_request(self, request):
        try:
            super().shutdown_request(request)
        finally:
            with self._active_lock:
                if self._active is request:
                    self._active = None

    def start_managed(self):
        """One HTTP worker, separate from registration admission."""
        self.timeout = 0.2
        self.socket.settimeout(0.2)
        self._thread = threading.Thread(target=self._serve_managed,
                                        name="glm-central-http", daemon=True)
        self._thread.start()
        self._start_tls_maintenance()

    def _serve_managed(self):
        while not self._stop.is_set():
            self.handle_request()

    def close_managed(self):
        self._stop.set()
        with self._active_lock:
            if self._active is not None:
                try:
                    self._active.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2)
        if self._maintenance_thread is not None and self._maintenance_thread.is_alive():
            self._maintenance_thread.join(timeout=2)
        self.server_close()

    def server_close(self):
        # Also cover the inherited context manager / direct listener close.
        # A permanently retired store cannot issue after an in-flight login
        # reaches its admission lock. Managed shutdown still owns thread joins.
        if self._browser_sessions is not None:
            self._browser_sessions.close()
        super().server_close()

    def diagnostic(self, run_id):
        if self.diagnostic_provider is not None:
            return self.diagnostic_provider(run_id)
        from czjLLM.job_manager.central_service import query_diagnostic
        return query_diagnostic(self.runtime_dir, run_id)

    def comparison(self, run_id):
        if self.comparison_provider is not None:
            return self.comparison_provider(run_id)
        from czjLLM.job_manager.central_service import query_comparison
        return query_comparison(self.runtime_dir, run_id)

    def quality(self, run_id):
        if self.quality_provider is not None:
            return self.quality_provider(run_id)
        from czjLLM.job_manager.central_service import query_quality
        return query_quality(self.runtime_dir, run_id)

    def worker_activity(self, run_id):
        if self.worker_activity_provider is not None:
            return self.worker_activity_provider(run_id)
        from czjLLM.job_manager.central_service import query_worker_activity
        return query_worker_activity(self.runtime_dir, run_id)

    def snapshot(self):
        now = time.monotonic()
        if self._cached_at is None or now - self._cached_at >= 1:
            if self.snapshot_provider is not None:
                self._cached = self.snapshot_provider()
            else:
                from czjLLM.job_manager.central_service import query_service_snapshot
                self._cached = query_service_snapshot(self.runtime_dir)
            self._cached_at = time.monotonic()
        return self._cached


# Separate from the existing one-second socket inactivity timeout. A
# continuously progressing peer still has a finite LAN admission budget.
_LAN_HEADER_DEADLINE_SECONDS = 2.0


class _LANHeaderReader(io.RawIOBase):
    """Owned request-reader only; no new thread, no change to socket ownership."""

    def __init__(self, connection):
        super().__init__()
        self._connection = connection
        self._deadline = time.monotonic() + _LAN_HEADER_DEADLINE_SECONDS

    def readable(self):
        return True

    def readinto(self, buffer):
        remaining = self._deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("LAN request header deadline exceeded")
        conn = self._connection
        original_timeout = conn.gettimeout()
        timeout = remaining if original_timeout is None else min(remaining, original_timeout)
        conn.settimeout(timeout)
        try:
            return conn.recv_into(buffer)
        finally:
            # Preserve the existing response timeout; do not change TLS
            # context, provider execution, or socket lifetime.
            conn.settimeout(original_timeout)


class _Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        if self.server._lan_tls is not None:
            # Setup precedes the first read. The old file has no buffered
            # request bytes, and closing it leaves the owned socket open.
            self.rfile.close()
            self.rfile = io.BufferedReader(_LANHeaderReader(self.connection))

    def log_message(self, *args):
        pass

    def version_string(self):
        if self.server._lan_tls is not None:
            return "GLM-Central"
        return super().version_string()

    def send_error(self, code, message=None, explain=None):
        if self.server._lan_tls is None:
            return super().send_error(code, message, explain)
        # The stdlib dispatches unknown methods and parser errors here.
        # Keep the status, close the connection and never echo request text,
        # method names, parser details or a Python version in the response.
        return self._send(code, "request rejected")

    def _send(self, status, content, content_type="text/plain; charset=utf-8", *, session_cookie=None):
        body = content if type(content) is bytes else content.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; script-src 'self'; style-src 'self'; "
                         "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        if session_cookie is not None:
            self.send_header("Set-Cookie", session_cookie)
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        if self.command != "HEAD":
            self.wfile.write(body)

    def _local_headers(self):
        hosts = self.server.authorities
        scheme = "https" if self.server._tls_context is not None else "http"
        origins = tuple([scheme + "://" + host] for host in hosts)
        return (self.headers.get_all("Host") in tuple([host] for host in hosts)
                and self.headers.get_all("Origin") in (None, *origins)
                and self.headers.get_all("Sec-Fetch-Site") in (None, ["same-origin"], ["none"])
                and self.headers.get_all("Transfer-Encoding") is None
                and self.headers.get_all("Content-Length") in (None, ["0"]))

    def _bearer_matches(self):
        supplied = self.headers.get_all("Authorization")
        return (supplied is not None and len(supplied) == 1
                and supplied[0].isascii()
                and hmac.compare_digest(supplied[0], "Bearer " + self.server.access))

    def _browser_cookie(self):
        """Return (well formed, token or None); never accept duplicate names."""
        headers = self.headers.get_all("Cookie")
        if headers is None:
            return True, None
        # Bound work below the HTTP parser's line limit. Cookies from other
        # trusted HTTPS services on this host may legitimately exceed 8 KiB.
        if len(headers) != 1 or len(headers[0]) > 32768 or not headers[0].isascii():
            return False, None
        name = self.server.browser_cookie_name
        values = []
        for part in headers[0].split(";"):
            key, sep, value = part.strip().partition("=")
            if key.strip() == name:
                if not sep or key != name:
                    return False, None
                values.append(value)
        if not values:
            return True, None
        if len(values) != 1 or re.fullmatch(r"[A-Za-z0-9_-]{43}", values[0], re.ASCII) is None:
            return False, None
        return True, values[0]

    def _read_authorized(self):
        if self.server._browser_sessions is None:
            return self._bearer_matches()
        valid, token = self._browser_cookie()
        if not valid:
            return False
        if self.headers.get_all("Authorization") is not None:
            # Never fall back from an explicitly supplied invalid credential,
            # or silently choose between two credentials.
            return token is None and self._bearer_matches()
        return (token is not None
                and self.headers.get_all("Sec-Fetch-Site") == ["same-origin"]
                and self.server._browser_sessions.allows(token))

    def _session_cookie_header(self, token=None):
        value = token if token is not None else ""
        # Browser cookie is session-only; server enforces the absolute TTL.
        expiry = "" if token is not None else "; Max-Age=0"
        return (self.server.browser_cookie_name + "=" + value
                + "; Path=/; Secure; HttpOnly; SameSite=Strict" + expiry)

    def do_POST(self):
        sessions = self.server._browser_sessions
        if sessions is None or self.path not in ("/api/auth/login", "/api/auth/logout"):
            return self._method_not_allowed()
        # Narrow exception to read-only HTTP. Browser must send exact Origin,
        # same-origin fetch metadata, and no request body. No CORS.
        if (not self._local_headers()
                or self.headers.get_all("Origin") != [self.server.origin]
                or self.headers.get_all("Sec-Fetch-Site") != ["same-origin"]):
            return self._send(403, "forbidden")
        logging_out = self.path == "/api/auth/logout"
        if logging_out:
            if self.headers.get_all("Authorization") is not None:
                return self._send(400, "invalid credentials")
        elif not self._bearer_matches():
            return self._send(401, "unauthorized")
        valid, old = self._browser_cookie()
        if not valid:
            # Only expire our own browser cookie, after the normal request
            # gates (and bearer for login). Never guess which server token
            # to revoke; 409 explicitly does NOT confirm revocation.
            return self._send(409, "cookie recovery; revocation unconfirmed",
                              session_cookie=self._session_cookie_header())
        if logging_out:
            if old is not None:
                sessions.revoke(old)
            return self._send(204, "", session_cookie=self._session_cookie_header())
        token = sessions.issue(replace=old)
        if token is None:
            return self._send(503, "session unavailable")
        return self._send(204, "", session_cookie=self._session_cookie_header(token))

    def do_GET(self):
        if not self._local_headers():
            return self._send(403, "forbidden")
        registry = self.server._operator_registry
        if registry is not None and not registry.allows(self.connection, cancel_event=self.server._stop):
            return self._send(403, "forbidden")
        html, css, js = ((LAN_HTML, LAN_CSS, LAN_JS)
                         if self.server._lan_tls is not None else (HTML, CSS, JS))
        if self.server._history_writer is not None:
            from czjLLM.job_manager.central_history_dashboard_assets import history_assets
            html, css, js = history_assets(html, css, js)
        if self.server._history_health is not None:
            from czjLLM.job_manager.central_history_health_assets import history_health_assets
            html, css, js = history_health_assets(html, css, js)
        if self.server._browser_sessions is not None:
            from czjLLM.job_manager.central_session_dashboard_assets import session_assets
            html, css, js = session_assets(html, css, js)
        assets = {"/": (html, "text/html; charset=utf-8"),
                  "/dashboard.css": (css, "text/css; charset=utf-8"),
                  "/dashboard.js": (js, "text/javascript; charset=utf-8")}
        if self.path in assets:
            return self._send(200, *assets[self.path])
        detail = re.fullmatch(r"/api/runs/([0-9a-f]{32})", self.path)
        diagnostic = re.fullmatch(r"/api/runs/([0-9a-f]{32})/diagnostics", self.path)
        grouped = re.fullmatch(r"/api/runs/([0-9a-f]{32})/comparison", self.path)
        quality_view = re.fullmatch(r"/api/runs/([0-9a-f]{32})/quality", self.path)
        activity_view = re.fullmatch(r"/api/runs/([0-9a-f]{32})/worker-activity", self.path)
        history_page = (re.fullmatch(r"/api/history(?:/([0-9a-f]{32}))?", self.path)
                        if self.server._history_writer is not None else None)
        history_health = self.path == "/api/history-health" and self.server._history_health is not None
        if self.path != "/api/runs" and detail is None and diagnostic is None and grouped is None and quality_view is None and activity_view is None and history_page is None and not history_health:
            return self._send(404, "not found")
        if not self._read_authorized():
            return self._send(401, "unauthorized")
        if history_health:
            try:
                body = json.dumps(self.server._history_health.snapshot(), ensure_ascii=True,
                                  allow_nan=False, separators=(",", ":"))
                if len(body) > 4096:
                    raise ValueError("health response over budget")
            except Exception:
                return self._send(503, '{"status":"unavailable"}', "application/json")
            return self._send(200, body, "application/json")
        if history_page is not None:
            from czjLLM.job_manager.central_history_query import MAX_HISTORY_VIEW_BYTES
            status, payload = self.server._history_writer.request_history_page(
                after=history_page.group(1))
            if status == "ready" and type(payload) is bytes and 0 < len(payload) <= MAX_HISTORY_VIEW_BYTES:
                return self._send(200, payload, "application/json")
            if status == "pending":
                return self._send(202, '{"status":"pending"}', "application/json")
            if status == "busy":
                return self._send(503, '{"status":"busy"}', "application/json")
            return self._send(503, '{"status":"unavailable"}', "application/json")
        if diagnostic is not None or grouped is not None or quality_view is not None or activity_view is not None:
            if activity_view is not None:
                data = self.server.worker_activity(activity_view.group(1))
            elif quality_view is not None:
                data = self.server.quality(quality_view.group(1))
            else:
                data = (self.server.diagnostic(diagnostic.group(1)) if diagnostic is not None
                        else self.server.comparison(grouped.group(1)))
            if data is None:
                return self._send(503, '{"status":"unavailable"}', "application/json")
            status = 404 if data["status"] == "not_observed" else 200
            return self._send(status, json.dumps(data, ensure_ascii=True, allow_nan=False,
                                                 separators=(",", ":")), "application/json")
        snap = self.server.snapshot()
        if snap is None:
            return self._send(503, '{"status":"unavailable"}', "application/json")
        if detail is not None:
            row = next((r for r in snap["runs"] if r["run_id"] == detail.group(1)), None)
            if row is None:
                return self._send(404, '{"status":"not_observed"}', "application/json")
            snap = {"schema": 1, "scope": snap["scope"], "run": row}
        return self._send(200, json.dumps(snap, ensure_ascii=True, allow_nan=False,
                                         separators=(",", ":")), "application/json")

    def _method_not_allowed(self):
        return self._send(405, "method not allowed")

    do_HEAD = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = _method_not_allowed


def main():
    parser = argparse.ArgumentParser(description="Local read-only central dashboard candidate")
    parser.add_argument("runtime_dir")
    parser.add_argument("--port", type=int, default=9010)
    parser.add_argument("--link", action="store_true", help="retrieve existing managed link only")
    parser.add_argument("--mtls", action="store_true", help="explicit standalone private-interface mTLS")
    parser.add_argument("--lan", action="store_true", help="explicit standalone private-interface server TLS")
    parser.add_argument("--lan-pki-dir", help="dedicated persistent LAN server PKI directory")
    parser.add_argument("--operator-pki-dir")
    parser.add_argument("--expected-server-ca-sha256")
    parser.add_argument("--expected-client-ca-sha256")
    args = parser.parse_args()
    if not sys.stdout.isatty():
        parser.error("interactive terminal required for private access link")
    registry_args = (args.operator_pki_dir, args.expected_server_ca_sha256, args.expected_client_ca_sha256)
    if any(value is not None for value in registry_args) and (
            not args.mtls or not all(value is not None for value in registry_args)):
        parser.error("registry mode requires --mtls, PKI directory and both CA fingerprints")
    if sum((args.link, args.mtls, args.lan)) > 1:
        parser.error("--link, --mtls and --lan are mutually exclusive")
    if args.lan_pki_dir is not None and not args.lan:
        parser.error("--lan-pki-dir requires --lan")
    if args.link:
        from czjLLM.job_manager.central_service import query_dashboard_link
        link = query_dashboard_link(args.runtime_dir)
        if link is None:
            print("Managed dashboard unavailable", file=sys.stderr)
            return 3
        print("Private local access URL (do not share):", link, flush=True)
        return 0
    try:
        registry = None
        if args.lan:
            tls = lan_from_environment(os.environ, args.runtime_dir, args.lan_pki_dir)
        elif args.operator_pki_dir is not None:
            if os.environ.get("GLM_WEB_REMOTE") != "mtls" or any(
                    os.environ.get(key) for key in ("GLM_WEB_TLS_CERT", "GLM_WEB_TLS_KEY", "GLM_WEB_CLIENT_CA")):
                raise ValueError("explicit registry mTLS requires no manual TLS locators")
            registry = OperatorRegistryTLS(args.operator_pki_dir, os.environ.get("GLM_WEB_HOST", "127.0.0.1"),
                                           args.expected_server_ca_sha256, args.expected_client_ca_sha256)
            tls = None
        else:
            tls = tls_from_environ(os.environ)
            if args.mtls != (tls is not None):
                raise ValueError("explicit mTLS mode and configuration must agree")
        with DashboardServer(args.runtime_dir, args.port, tls=tls, operator_registry=registry) as server:
            if args.lan:
                print("LAN public CA certificate:", tls.directory / "identity-v1" / "ca.pem", flush=True)
                print("Distribute only to authorized users after verifying the CA fingerprint.", flush=True)
            print("Private local access URL (do not share):", server.operator_url, flush=True)
            if args.lan:
                server._start_tls_maintenance()
            try:
                server.serve_forever(poll_interval=0.2)
            except KeyboardInterrupt:
                pass
            finally:
                if args.lan:
                    server.close_managed()
    except (OSError, ValueError, PKIUnavailable):
        print("Dashboard unavailable", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
