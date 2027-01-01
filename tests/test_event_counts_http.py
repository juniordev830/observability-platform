import json
import unittest
from test_event_retention_summary import local_server, get_json


class EventCountTests(unittest.TestCase):
    def test_counts_retained_matches_without_payload_or_identifiers(self):
        with local_server() as server:
            events = server.observability["events"]
            for i in range(502):
                events.append("job" if i % 2 else "deploy", "SENSITIVE_DEMO", {"field": "SECRET_DEMO"})
            before = events.retention()
            status, body = get_json(server, "/events/count?category=job&after=3")
            self.assertEqual((status, body), (200, {"count": 250}))
            self.assertEqual(get_json(server, "/events/count"), (200, {"count": 500}))
            self.assertEqual(get_json(server, "/events/count?after=502"), (200, {"count": 0}))
            self.assertEqual(events.retention(), before)
            self.assertNotIn("SENSITIVE_DEMO", json.dumps(body))
            events.clear()
            self.assertEqual(get_json(server, "/events/count"), (200, {"count": 0}))

    def test_invalid_queries_return_generic_400(self):
        with local_server() as server:
            for query in ("after=-1", "after=1&after=2", "limit=2",
                          "category=%FF", "category=", "after=1.5", "after="):
                with self.subTest(query=query):
                    status, body = get_json(server, "/events/count?" + query)
                    self.assertEqual(status, 400)
                    self.assertEqual(body, {"error": "invalid event count query"})

    def test_bounded_range_matches_metadata_pages_without_new_events(self):
        with local_server() as server:
            events = server.observability["events"]
            for category in ("job", "deploy", "job", "job", "deploy"):
                events.append(category, "SENSITIVE_DEMO")
            bound = events.retention()["latest_sequence"]
            events.append("job", "NEW_DEMO")
            query = f"category=job&after=1&through={bound}"
            self.assertEqual(get_json(server, "/events/count?" + query), (200, {"count": 2}))
            self.assertEqual([item["sequence"] for item in
                              get_json(server, "/events?" + query + "&metadata_only=true&limit=5")[1]], [3, 4])
            self.assertEqual(get_json(server, "/events/count?after=5&through=5"), (200, {"count": 0}))
            self.assertEqual(events.count(), 6)

    def test_invalid_bounds_rejected_both_routes(self):
        with local_server() as server:
            for route in ("/events", "/events/count"):
                for params in ("through=-1", "through=3.5", "through=", "through=2&through=3",
                               "after=5&through=4", "through=%EF%BC%91"):
                    with self.subTest(route=route, params=params):
                        self.assertEqual(get_json(server, route + "?" + params)[0], 400)


class EventRangeUnitTests(unittest.TestCase):
    def test_retention_and_bounds(self):
        from telemetry import EventLog
        events = EventLog(capacity=3)
        for i in range(5):
            events.append("job", str(i))
        self.assertEqual(events.count_matching(through=4), 2)
        self.assertEqual([item["sequence"] for item in events.list(through=4)], [3, 4])
        self.assertEqual(events.count_matching(through=2), 0)
        self.assertEqual(events.list(after=4, through=4), [])
        for invalid in (True, -1, "4", 2.5):
            with self.subTest(invalid=invalid):
                for method in (events.list, events.count_matching):
                    with self.assertRaises(ValueError):
                        method(through=invalid)

class StrictEventParameterTests(unittest.TestCase):
    def test_shared_cursor_grammar(self):
        with local_server() as server:
            server.observability["events"].append("job", "synthetic")
            for route in ("/events", "/events/count"):
                for value in ("%2B0", "+0", "0+", "%EF%BC%90", "0_0", "-0", "%FF", "0%09"):
                    with self.subTest(route=route, value=value):
                        self.assertEqual(get_json(server, route + "?after=" + value)[0], 400)
                self.assertEqual(get_json(server, route + "?after=00")[0], 200)
            for value in ("%2B1", "+1", "1+", "%EF%BC%91", "0_1", "1%09"):
                with self.subTest(limit=value):
                    self.assertEqual(get_json(server, "/events?limit=" + value)[0], 400)
            self.assertEqual(get_json(server, "/events?after=0&limit=1")[0], 200)

    def test_category_validation_matches_direct_count(self):
        from telemetry import EventLog
        events = EventLog()
        events.append("job", "synthetic")
        for bad in ("", "JOB", "a/b", "a"*65, 42, True):
            for operation in (events.list, events.count_matching):
                with self.subTest(bad=bad, operation=operation), self.assertRaises(ValueError):
                    operation(category=bad)
        self.assertEqual(events.list(category="missing"), [])
        self.assertEqual(events.count_matching(category="missing"), 0)
        self.assertEqual(events.count(), 1)
