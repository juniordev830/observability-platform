"""Local-only HTTP observability server with Prometheus and JSON diagnostics.

No third-party dependencies. Do not expose to untrusted networks: endpoints
intentionally have no authentication and the stores are process-local.
"""
from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import BoundedSemaphore, Lock
from time import monotonic
from urllib.parse import parse_qs, urlsplit

from monitoring import AlertManager, HealthRegistry, IncidentStore, SLOTracker
from telemetry import EventLog, MetricRegistry, validate_event_category


def _parse_query(query: str, max_fields: int) -> dict[str, list[str]]:
    """An absent query has no filters; validate actual fields strictly.

    Some supported Python versions reject an empty string in strict mode.
    """
    if not query:
        return {}
    return parse_qs(query, keep_blank_values=True, strict_parsing=True,
                    max_num_fields=max_fields)


def _decimal_parameter(value: str) -> int:
    """Use a single ASCII decimal grammar for all event cursor and limit fields."""
    if not value.isascii() or not value.isdecimal():
        raise ValueError("invalid decimal parameter")
    return int(value)


def _through_parameter(parameters: dict[str, list[str]]) -> int | None:
    if "through" not in parameters:
        return None
    return _decimal_parameter(parameters["through"][0])


class Metrics:
    """Preserves the original demo counters and uptime exposition format."""

    def __init__(self):
        self.started = monotonic()
        self.calls = {"/health": 0, "/ready": 0, "/metrics": 0, "/other": 0}
        self.responses = {200: 0, 404: 0}
        self.lock = Lock()

    def observe(self, path: str, status: int | None = None) -> None:
        key = path if path in {"/health", "/ready", "/metrics"} else "/other"
        if status is None:
            status = 404 if key == "/other" else 200
        with self.lock:
            self.calls[key] += 1
            self.responses[status] = self.responses.get(status, 0) + 1

    def render(self) -> str:
        with self.lock:
            calls = dict(self.calls)
            responses = dict(self.responses)
        lines = ["# HELP demo_requests_total HTTP requests served",
                 "# TYPE demo_requests_total counter"]
        for path, count in sorted(calls.items()):
            lines.append(f'demo_requests_total{{path="{path}"}} {count}')
        lines += ["# HELP demo_responses_total HTTP responses by status",
                  "# TYPE demo_responses_total counter"]
        for status, count in sorted(responses.items()):
            lines.append(f'demo_responses_total{{status="{status}"}} {count}')
        lines += ["# HELP demo_uptime_seconds Time since process started",
                  "# TYPE demo_uptime_seconds gauge",
                  f"demo_uptime_seconds {monotonic()-self.started:.3f}"]
        return "\n".join(lines) + "\n"


_MAX_CONNECTIONS = 32
_SOCKET_TIMEOUT = 5.0


class _LocalHTTPServer(ThreadingHTTPServer):
    """Bound active handlers and close excess connections before spawning."""

    def __init__(self, address, handler):
        self._slots = BoundedSemaphore(_MAX_CONNECTIONS)
        super().__init__(address, handler)

    def get_request(self):
        request, address = super().get_request()
        try:
            request.settimeout(_SOCKET_TIMEOUT)
        except OSError:
            request.close()
            raise
        return request, address

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            # No request has been parsed yet; do not write an HTTP response.
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


def new_server(host="127.0.0.1", port=9091, health_checks: HealthRegistry | None = None):
    """Create a server. The caller owns serve_forever(), shutdown() and close()."""
    if host not in ("127.0.0.1", "localhost"):
        raise ValueError("server requires IPv4 loopback (127.0.0.1 or localhost)")
    # A numeric bind avoids depending on local hostname resolution.
    host = "127.0.0.1"
    metrics = Metrics()
    registry = MetricRegistry(max_series=64)
    registry.register_counter("http_responses_total", "HTTP responses by status",
                              labels=("method", "status"))
    registry.register_histogram("http_request_duration_seconds", "HTTP request duration",
                                labels=("method",), buckets=(0.001, 0.005, 0.01, 0.05, 0.1, 0.5, 1, 5))
    events = EventLog(capacity=500)
    alerts = AlertManager()
    incidents = IncidentStore()
    slo = SLOTracker(target=0.99, window_seconds=3600)
    health = health_checks if health_checks is not None else HealthRegistry()
    observability = {"metrics": registry, "events": events, "alerts": alerts,
                     "incidents": incidents, "slo": slo, "health": health}

    class Handler(BaseHTTPRequestHandler):
        def _json(self, data) -> bytes:
            return json.dumps(data, ensure_ascii=False, sort_keys=True,
                              separators=(",", ":")).encode("utf-8")

        def _route(self, path: str, query: str) -> tuple[int, str, bytes]:
            if path == "/health":
                return 200, "application/json", b'{"status":"ok"}'
            if path == "/ready":
                ready = health.evaluate().healthy
                return (200 if ready else 503, "application/json",
                        b'{"status":"ready"}' if ready else b'{"status":"not_ready"}')
            if path == "/metrics":
                return 200, "text/plain; version=0.0.4; charset=utf-8", b""
            if path == "/health/details":
                report = health.evaluate()
                return (200 if report.healthy else 503, "application/json",
                        self._json(report.to_dict()))
            if path == "/summary":
                retention = events.retention()
                return 200, "application/json", self._json({
                    "uptime_seconds": max(0.0, monotonic() - metrics.started),
                    "slo": slo.snapshot().to_dict(),
                    "incidents": incidents.summary(),
                    "alerts": alerts.active(),
                    "events_retained": retention["retained"],
                    "event_retention": retention,
                    "metrics": registry.snapshot(),
                })
            if path == "/alerts":
                return 200, "application/json", self._json(alerts.status())
            if path == "/incidents":
                try:
                    filters = _parse_query(query, max_fields=2)
                    if set(filters) - {"state", "severity"} or any(len(values) != 1 for values in filters.values()):
                        raise ValueError("invalid filters")
                    items = incidents.list(**{key: values[0] for key, values in filters.items()})
                except ValueError:
                    return 400, "application/json", self._json({"error": "invalid incident filter"})
                return 200, "application/json", self._json(items)
            if path == "/events/count":
                try:
                    parameters = _parse_query(query, max_fields=3)
                    if set(parameters) - {"category", "after", "through"} or any(len(values) != 1 for values in parameters.values()):
                        raise ValueError("invalid query")
                    category = parameters.get("category", [None])[0]
                    after = _decimal_parameter(parameters.get("after", ["0"])[0])
                    count = events.count_matching(category=category, after=after,
                                                  through=_through_parameter(parameters))
                except (ValueError, TypeError):
                    return 400, "application/json", self._json({"error": "invalid event count query"})
                return 200, "application/json", self._json({"count": count})
            if path == "/events":
                try:
                    parameters = _parse_query(query, max_fields=5)
                except ValueError:
                    return 400, "application/json", self._json({"error": "invalid query"})
                allowed = {"category", "after", "limit", "metadata_only", "through"}
                if set(parameters) - allowed or any(len(values) != 1 for values in parameters.values()):
                    return 400, "application/json", self._json({"error": "invalid query"})
                category = parameters.get("category", [None])[0]
                if category is not None:
                    try:
                        validate_event_category(category)
                    except ValueError:
                        return 400, "application/json", self._json({"error": "invalid event category"})
                metadata = parameters.get("metadata_only", ["false"])[0]
                if metadata not in ("true", "false"):
                    return 400, "application/json", self._json({"error": "invalid metadata flag"})
                try:
                    after = _decimal_parameter(parameters.get("after", ["0"])[0])
                    limit = _decimal_parameter(parameters.get("limit", ["100"])[0])
                    items = events.list(category=category, after=after, limit=limit,
                                        metadata_only=metadata == "true",
                                        through=_through_parameter(parameters))
                except (ValueError, TypeError):
                    return 400, "application/json", self._json({"error": "invalid pagination"})
                return 200, "application/json", self._json(items)
            return 404, "text/plain", b"Not found"

        def _valid_local_request(self) -> bool:
            # Validate the browser/request authority before accessing telemetry.
            # Compare the raw origin-form target: BaseHTTPRequestHandler may
            # normalize a leading double slash in self.path.
            target = self.requestline.split()[1]
            if (not target.startswith("/") or target.startswith("//") or
                    "#" in target or any(not 33 <= ord(c) <= 126 for c in target)):
                return False
            hosts = self.headers.get_all("Host", [])
            port = self.server.server_port
            allowed = {f"127.0.0.1:{port}", f"localhost:{port}"}
            if port == 80:
                allowed.update(("127.0.0.1", "localhost"))
            return len(hosts) == 1 and hosts[0].strip(" \t").lower() in allowed

        def respond(self, include_body: bool) -> None:
            started = monotonic()
            if self._valid_local_request():
                path_parts = urlsplit(self.path)
                path = path_parts.path
                status, content_type, body = self._route(path, path_parts.query)
            else:
                path = "/other"
                status, content_type, body = (400, "application/json",
                                              self._json({"error": "invalid local request"}))
            metrics.observe(path, status)
            method = "GET" if include_body else "HEAD"
            registry.increment("http_responses_total", labels={
                "method": method, "status": str(status)})
            if path == "/metrics":
                # Both response counters include this scrape. Its duration is
                # only observed after rendering, so it appears in later scrapes.
                body = (metrics.render() + registry.render()).encode("utf-8")
            registry.observe("http_request_duration_seconds",
                             max(0.0, monotonic() - started), labels={"method": method})
            slo.record(status < 500)
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if include_body:
                self.wfile.write(body)

        def do_GET(self):
            self.respond(include_body=True)

        def do_HEAD(self):
            self.respond(include_body=False)

        def log_message(self, format, *args):
            pass  # Avoid logging potentially sensitive paths by default.

    server = _LocalHTTPServer((host, port), Handler)
    server.observability = observability
    return server


if __name__ == "__main__":
    server = new_server()
    print("Metrics at http://127.0.0.1:9091/metrics")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
