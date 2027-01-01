"""HTTP integration coverage: compatibility, JSON diagnostics and isolation."""
import json
import socket
from time import monotonic
import threading
import unittest
from contextlib import contextmanager
from http.client import HTTPConnection, RemoteDisconnected
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs
from urllib.request import Request, urlopen

from monitoring import AlertRule, HealthRegistry
from server import new_server


@contextmanager
def running_server(**kwargs):
    server = new_server(port=0, **kwargs)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server, f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def read_json(url, method="GET"):
    with urlopen(Request(url, method=method), timeout=3) as response:
        return response, json.loads(response.read())


class DiagnosticsHttpTests(unittest.TestCase):

    def test_invalid_unicode_cannot_poison_diagnostics(self):
        health = HealthRegistry()
        with running_server(health_checks=health) as (server, base):
            stores = server.observability
            metrics = stores["metrics"]
            metrics.register_counter("synthetic_total", "Métrica 🚲", ("fixture",))
            events = stores["events"]
            incidents = stores["incidents"]
            before = metrics.snapshot()
            with self.assertRaises(ValueError):
                metrics.register_counter("invalid_total", "bad\ud800")
            with self.assertRaises(ValueError):
                metrics.increment("synthetic_total", labels={"fixture": "bad\udfff"})
            self.assertEqual(metrics.snapshot(), before)
            for message, attributes in (
                ("bad\ud800", {}), ("fixture", {"bad\ud800": "value"}),
                ("fixture", {"key": "bad\udfff"}),
            ):
                with self.assertRaises(ValueError):
                    events.append("demo", message, attributes)
            self.assertEqual(events.count(), 0)
            self.assertEqual(events.append("demo", "Válido 🚲", {"key": "ação"}).sequence, 1)
            with self.assertRaises(ValueError):
                incidents.create("bad\ud800")
            item = incidents.create("Válido 🚲")
            self.assertEqual(item["id"], 1)
            with self.assertRaises(ValueError):
                incidents.resolve(item["id"], note="bad\udfff")
            self.assertEqual(incidents.get(item["id"]), item)
            with self.assertRaises(ValueError):
                stores["alerts"].register(AlertRule("bad\ud800", 1))
            with self.assertRaises(ValueError):
                health.register("bad\ud800", lambda: True)
            health.register("fixture", lambda: (True, "bad\ud800"))
            metrics.increment("synthetic_total", labels={"fixture": "ação 🚲"})
            with urlopen(base + "/metrics", timeout=3) as response:
                self.assertIn("ação 🚲", response.read().decode("utf-8"))
            for endpoint in ("/summary", "/alerts", "/events", "/incidents"):
                self.assertEqual(read_json(base + endpoint)[0].status, 200)
            with self.assertRaises(HTTPError) as error:
                read_json(base + "/health/details")
            self.assertEqual(error.exception.code, 503)
            details = json.loads(error.exception.read())
            self.assertEqual(details["checks"][0]["detail"], "invalid check response")

    def test_invalid_event_and_incident_timestamps_preserve_state(self):
        with running_server() as (server, base):
            events = server.observability["events"]
            incidents = server.observability["incidents"]
            events.clock = incidents.clock = lambda: 1000
            events.append("demo", "Synthetic first")
            first = incidents.create("Synthetic first")
            before_events = events.list()
            for invalid in (float("nan"), float("inf"), float("-inf"), True,
                            "1000", 10 ** 1000):
                with self.subTest(invalid=type(invalid).__name__):
                    events.clock = incidents.clock = lambda: invalid
                    with self.assertRaises(ValueError):
                        events.append("demo", "Invalid fixture")
                    with self.assertRaises(ValueError):
                        incidents.create("Invalid fixture")
                    with self.assertRaises(ValueError):
                        incidents.acknowledge(first["id"])
                    with self.assertRaises(ValueError):
                        incidents.resolve(first["id"], "Synthetic note")
                    self.assertEqual(events.list(), before_events)
                    self.assertEqual(incidents.list(), [first])
            def failed_clock():
                raise RuntimeError("synthetic clock failure")
            events.clock = incidents.clock = failed_clock
            for operation in (lambda: events.append("demo", "Fixture"),
                              lambda: incidents.create("Fixture"),
                              lambda: incidents.acknowledge(first["id"]),
                              lambda: incidents.resolve(first["id"], "Fixture")):
                with self.assertRaises(RuntimeError):
                    operation()
            self.assertEqual(events.list(), before_events)
            self.assertEqual(incidents.list(), [first])
            events.clock = incidents.clock = lambda: 1001.5
            self.assertEqual(events.append("demo", "Synthetic second").sequence, 2)
            self.assertEqual(incidents.create("Synthetic second")["id"], 2)
            self.assertEqual(incidents.acknowledge(first["id"])["acknowledged_at"], 1001.5)
            self.assertEqual(incidents.resolve(first["id"], "Synthetic note")["resolved_at"], 1001.5)
            def reject_constant(value):
                self.fail("Nonstandard JSON constant: " + value)
            for endpoint in ("/events", "/events?metadata_only=true", "/incidents"):
                with urlopen(base + endpoint, timeout=3) as response:
                    self.assertEqual(response.status, 200)
                    self.assertEqual(len(json.loads(response.read(), parse_constant=reject_constant)), 2)

    def test_nonlocal_bind_is_rejected_before_socket_creation(self):
        for host in ("0.0.0.0", "", "::", "192.0.2.1", "example.invalid"):
            with self.subTest(host=host), patch("server._LocalHTTPServer") as constructor:
                with self.assertRaises(ValueError):
                    new_server(host=host, port=0)
                constructor.assert_not_called()

    def test_connection_budget_recovers_after_busy_callback(self):
        entered = threading.Event()
        release = threading.Event()
        completed = threading.Event()
        result = []
        registry = HealthRegistry()

        def slow_check():
            entered.set()
            return release.wait(3)

        def ready(base):
            try:
                result.append(read_json(base + "/ready")[0].status)
            finally:
                completed.set()

        registry.register("fixture", slow_check)
        with patch("server._MAX_CONNECTIONS", 1), running_server(health_checks=registry) as (_, base):
            worker = threading.Thread(target=ready, args=(base,), daemon=True)
            worker.start()
            try:
                self.assertTrue(entered.wait(2))
                with self.assertRaises((RemoteDisconnected, ConnectionResetError)):
                    read_json(base + "/health")
            finally:
                release.set()
                self.assertTrue(completed.wait(3))
                worker.join(timeout=3)
            self.assertEqual(result, [200])
            self.assert_eventual_health(base)

    def assert_eventual_health(self, base):
        # A client can finish reading before the handler releases its slot.
        deadline = monotonic() + 2
        while monotonic() < deadline:
            try:
                self.assertEqual(read_json(base + "/health")[0].status, 200)
                return
            except (RemoteDisconnected, ConnectionResetError):
                threading.Event().wait(0.01)
        self.fail("connection slot was not released")

    def test_idle_partial_request_releases_connection(self):
        with patch("server._MAX_CONNECTIONS", 1), patch("server._SOCKET_TIMEOUT", 0.15), running_server() as (server, base):
            with socket.create_connection(("127.0.0.1", server.server_port), timeout=2) as client:
                client.sendall(b"GET /health HTTP/1.1\r\n")
                self.assertEqual(client.recv(1), b"")
            self.assert_eventual_health(base)

    def test_local_authority_required_before_diagnostics(self):
        with running_server() as (server, base):
            server.observability["events"].append("demo", "SYNTHETIC PRIVATE EVENT")
            port = server.server_port
            local = f"127.0.0.1:{port}"
            def get(target, hosts, method="GET"):
                conn = HTTPConnection("127.0.0.1", port, timeout=3)
                try:
                    conn.putrequest(method, target, skip_host=True)
                    for host in hosts:
                        conn.putheader("Host", host)
                    conn.endheaders()
                    response = conn.getresponse()
                    return response.status, response.getheader("Cache-Control"), response.read()
                finally:
                    conn.close()
            for target, hosts in (
                ("/events", ["fixture.invalid"]),
                ("/events", [f"127.0.0.1:{1 if port != 1 else 2}"]),
                ("/events", []),
                ("/events", [local, "fixture.invalid"]),
                ("http://fixture.invalid/events", [local]),
                ("//fixture.invalid/events", [local]),
                ("/events#fragment", [local]),
            ):
                with self.subTest(target=target, hosts=hosts):
                    status, cache, body = get(target, hosts)
                    self.assertEqual(status, 400)
                    self.assertEqual(cache, "no-store")
                    self.assertEqual(json.loads(body), {"error": "invalid local request"})
                    self.assertNotIn(b"SYNTHETIC PRIVATE EVENT", body)
            status, cache, body = get("/events", ["fixture.invalid"], "HEAD")
            self.assertEqual((status, cache, body), (400, "no-store", b""))
            for host in (local, f"LOCALHOST:{port}"):
                status, cache, body = get("/events", [host])
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(body)[0]["message"], "SYNTHETIC PRIVATE EVENT")

    def test_localhost_alias_binds_numeric_loopback(self):
        with new_server(host="localhost", port=0) as server:
            self.assertEqual(server.server_address[0], "127.0.0.1")

    def test_unfiltered_routes_do_not_parse_absent_query(self):
        # Python 3.10.22 rejects the empty string with strict_parsing=True.
        # Exercise that runtime behavior even when this test runs on 3.12.
        def strict_parse(query, **kwargs):
            if not query and kwargs.get("strict_parsing"):
                raise ValueError("empty field")
            return parse_qs(query, **kwargs)

        with patch("server.parse_qs", side_effect=strict_parse), running_server() as (server, base):
            server.observability["events"].append("demo", "Synthetic event")
            server.observability["incidents"].create("Synthetic incident")
            for path in ("/events", "/incidents"):
                with self.subTest(path=path):
                    response, data = read_json(base + path)
                    self.assertEqual(response.status, 200)
                    self.assertEqual(len(data), 1)
                    with urlopen(Request(base + path, method="HEAD"), timeout=3) as head:
                        self.assertEqual(head.status, 200)
                        self.assertEqual(head.headers["Content-Length"], response.headers["Content-Length"])
                        self.assertEqual(head.read(), b"")
                    with self.assertRaises(HTTPError) as error:
                        urlopen(base + path + "?invalid", timeout=3)
                    with error.exception as rejected:
                        self.assertEqual(rejected.status, 400)

    def test_summary_contains_slo_and_telemetry(self):
        with running_server() as (server, base):
            response, data = read_json(base + "/summary")
            self.assertEqual(response.status, 200)
            self.assertIn("uptime_seconds", data)
            self.assertIn("slo", data)
            self.assertIn("metrics", data)
            self.assertIn("incidents", data)
            self.assertIn("events_retained", data)
            self.assertIn("http_responses_total", data["metrics"])

    def test_events_endpoint_supports_cursor_category_and_limit(self):
        with running_server() as (server, base):
            events = server.observability["events"]
            events.append("deploy", "First")
            events.append("incident", "Second")
            events.append("deploy", "Third")
            _, data = read_json(base + "/events?category=deploy&after=1&limit=2")
            self.assertEqual([item["message"] for item in data], ["Third"])

    def test_event_metadata_only_omits_payload_after_filter_and_limit(self):
        with running_server() as (server, base):
            events = server.observability["events"]
            events.append("deploy", "First private fixture", {"private": "value"})
            events.append("incident", "Other private fixture")
            expected = events.append("deploy", "Last private fixture", {"secret": "sample"})
            events.append("deploy", "Another private fixture")
            path = "/events?category=deploy&after=1&limit=1&metadata_only=true"
            with patch("telemetry.Event.to_dict", side_effect=AssertionError("payload copied")):
                response, data = read_json(base + path)
                self.assertEqual(response.status, 200)
                self.assertEqual(data, [{"sequence": expected.sequence, "timestamp": expected.timestamp,
                                         "category": "deploy"}])
                with urlopen(Request(base + path, method="HEAD"), timeout=3) as head:
                    self.assertEqual(head.headers["Content-Length"], response.headers["Content-Length"])
                    self.assertEqual(head.read(), b"")
            _, full = read_json(base + "/events?category=deploy&after=1&limit=1&metadata_only=false")
            self.assertEqual(full, [expected.to_dict()])
            for query in ("metadata_only=", "metadata_only=1", "metadata_only=True",
                          "metadata_only=true&metadata_only=false"):
                with self.subTest(query=query), self.assertRaises(HTTPError) as error:
                    read_json(base + "/events?" + query)
                self.assertEqual(error.exception.code, 400)

    def test_invalid_event_query_returns_400(self):
        with running_server() as (_, base):
            for query in ("limit=0", "after=-1", "limit=notanumber", "unknown=1",
                          "after=1&after=2", "limit=999999"):
                with self.subTest(query=query):
                    with self.assertRaises(HTTPError) as error:
                        urlopen(base + "/events?" + query, timeout=3)
                    self.assertEqual(error.exception.code, 400)

    def test_events_distinguishes_invalid_category_from_no_matches(self):
        with running_server() as (server, base):
            server.observability["events"].append("deploy.local", "Synthetic event")
            _, present = read_json(base + "/events?category=deploy.local")
            self.assertEqual([entry["message"] for entry in present], ["Synthetic event"])
            _, absent = read_json(base + "/events?category=unknown")
            self.assertEqual(absent, [])
            for query in ("category", "category=", "category=Deploy.local"):
                with self.subTest(query=query):
                    with self.assertRaises(HTTPError) as error:
                        urlopen(base + "/events?" + query, timeout=3)
                    with error.exception as response:
                        self.assertEqual(response.code, 400)

    def test_alerts_endpoint_reflects_registered_rules(self):
        with running_server() as (server, base):
            alerts = server.observability["alerts"]
            alerts.register(AlertRule("high_error_rate", 0.1))
            alerts.evaluate("high_error_rate", 0.5)
            _, data = read_json(base + "/alerts")
            self.assertEqual(data["high_error_rate"]["state"], "firing")

    def test_incidents_endpoint_returns_created_incidents(self):
        with running_server() as (server, base):
            store = server.observability["incidents"]
            store.create("Demo outage", "critical")
            _, data = read_json(base + "/incidents")
            self.assertEqual(data[0]["title"], "Demo outage")

    def test_incidents_filters_compose_without_changing_the_unfiltered_list(self):
        with running_server() as (server, base):
            store = server.observability["incidents"]
            first = store.create("Acompanhamento", "critical")
            store.acknowledge(first["id"])
            store.create("Pendente crítico", "critical")
            store.create("Pendente leve", "info")
            _, data = read_json(base + "/incidents?state=open&severity=critical")
            self.assertEqual([item["title"] for item in data], ["Pendente crítico"])
            _, all_items = read_json(base + "/incidents")
            self.assertEqual(len(all_items), 3)
            _, empty = read_json(base + "/incidents?state=resolved")
            self.assertEqual(empty, [])
            with urlopen(Request(base + "/incidents?state=resolved", method="HEAD"), timeout=3) as response:
                self.assertEqual(response.headers["Content-Length"], "2")
                self.assertEqual(response.read(), b"")

    def test_incidents_rejects_invalid_filters(self):
        with running_server() as (_, base):
            for query in ("state=other", "severity=", "state=open&state=open", "unknown=1"):
                with self.subTest(query=query):
                    with self.assertRaises(HTTPError) as error:
                        urlopen(base + "/incidents?" + query, timeout=3)
                    with error.exception as response:
                        self.assertEqual(response.code, 400)
                        self.assertEqual(json.loads(response.read()), {"error": "invalid incident filter"})

    def test_detailed_health_with_optional_failure_stays_healthy(self):
        health = HealthRegistry()
        health.register("cache", lambda: False, required=False)
        with running_server(health_checks=health) as (_, base):
            response, data = read_json(base + "/health/details")
            self.assertEqual(response.status, 200)
            self.assertEqual(data["status"], "healthy")
            self.assertFalse(data["checks"][0]["healthy"])
            self.assertEqual(data["summary"]["failed_optional"], 1)
            self.assertEqual(data["summary"]["failed_required"], 0)

    def test_failed_required_dependency_changes_readiness(self):
        health = HealthRegistry()
        health.register("database", lambda: (False, "down"))
        with running_server(health_checks=health) as (_, base):
            with self.assertRaises(HTTPError) as error:
                urlopen(base + "/ready", timeout=3)
            self.assertEqual(error.exception.code, 503)
            self.assertEqual(error.exception.read(), b'{"status":"not_ready"}')
            with self.assertRaises(HTTPError) as error:
                urlopen(base + "/health/details", timeout=3)
            self.assertEqual(error.exception.code, 503)

    def test_head_has_no_body_but_correct_content_length(self):
        with running_server() as (_, base):
            with urlopen(Request(base + "/alerts", method="HEAD"), timeout=3) as response:
                self.assertEqual(response.status, 200)
                self.assertGreater(int(response.headers["Content-Length"]), 0)
                self.assertEqual(response.read(), b"")

    def test_prometheus_has_original_and_new_metrics(self):
        with running_server() as (_, base):
            urlopen(base + "/health", timeout=3).read()
            urlopen(base + "/summary", timeout=3).read()
            with urlopen(base + "/metrics", timeout=3) as response:
                body = response.read().decode()
            self.assertIn('demo_requests_total{path="/health"} 1', body)
            self.assertIn("demo_uptime_seconds", body)
            self.assertIn("# TYPE http_responses_total counter", body)
            self.assertIn('http_responses_total{method="GET",status="200"}', body)
            self.assertIn("http_request_duration_seconds_bucket", body)

    def test_response_counters_include_the_current_scrape_on_first_read(self):
        health = HealthRegistry()
        health.register("database", lambda: False)
        with running_server(health_checks=health) as (_, base):
            for path, status in (("/missing", 404), ("/ready", 503)):
                with self.assertRaises(HTTPError) as error:
                    urlopen(base + path, timeout=3)
                with error.exception as response:
                    self.assertEqual(response.code, status)
            with urlopen(Request(base + "/health", method="HEAD"), timeout=3) as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(response.read(), b"")
            with urlopen(base + "/metrics", timeout=3) as response:
                lines = response.read().decode().splitlines()
            for line in (
                'demo_responses_total{status="200"} 2',
                'http_responses_total{method="GET",status="200"} 1',
                'http_responses_total{method="HEAD",status="200"} 1',
                'http_responses_total{method="GET",status="404"} 1',
                'http_responses_total{method="GET",status="503"} 1',
                'http_request_duration_seconds_count{method="GET"} 2',
            ):
                self.assertIn(line, lines)

    def test_slo_tracks_failed_readiness(self):
        health = HealthRegistry()
        health.register("database", lambda: False)
        with running_server(health_checks=health) as (_, base):
            try:
                urlopen(base + "/ready", timeout=3)
            except HTTPError:
                pass
            _, data = read_json(base + "/summary")
            self.assertEqual(data["slo"]["errors"], 1)
            self.assertEqual(data["slo"]["total"], 1)

    def test_server_instances_do_not_share_state(self):
        with running_server() as (first, first_url):
            first.observability["events"].append("deploy", "First")
            with running_server() as (second, second_url):
                _, events = read_json(second_url + "/events")
                self.assertEqual(events, [])
                _, events = read_json(first_url + "/events")
                self.assertEqual(len(events), 1)

    def test_no_store_security_headers(self):
        with running_server() as (_, base):
            with urlopen(base + "/summary", timeout=3) as response:
                self.assertEqual(response.headers["Cache-Control"], "no-store")
                self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")

    def test_unknown_endpoint_remains_404(self):
        with running_server() as (_, base):
            with self.assertRaises(HTTPError) as error:
                urlopen(base + "/does-not-exist", timeout=3)
            self.assertEqual(error.exception.code, 404)


if __name__ == "__main__":
    unittest.main()
