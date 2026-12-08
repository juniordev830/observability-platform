from contextlib import contextmanager
from http.client import HTTPConnection
import json
from threading import Thread
import unittest

from server import new_server


@contextmanager
def local_server():
    with new_server(port=0) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join(timeout=3)


def get_json(server, path):
    connection = HTTPConnection("127.0.0.1", server.server_port, timeout=3)
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()


class EventRetentionSummaryTest(unittest.TestCase):
    def assert_retention(self, server, retained, oldest, latest):
        status, body = get_json(server, "/summary")
        self.assertEqual(status, 200)
        self.assertEqual(body["events_retained"], retained)
        self.assertEqual(body["event_retention"], {
            "capacity": 500,
            "retained": retained,
            "oldest_sequence": oldest,
            "latest_sequence": latest,
        })
        self.assertNotIn("MARCADOR_FICTICIO", json.dumps(body))

    def test_empty_and_cleared_log_report_null_boundaries(self):
        with local_server() as server:
            events = server.observability["events"]
            self.assert_retention(server, 0, None, None)
            events.append("demo", "MARCADOR_FICTICIO")
            self.assert_retention(server, 1, 1, 1)
            events.clear()
            self.assert_retention(server, 0, None, None)
            events.append("demo", "MARCADOR_FICTICIO")
            self.assert_retention(server, 1, 2, 2)

    def test_summary_identifies_first_available_event_after_retention(self):
        with local_server() as server:
            events = server.observability["events"]
            for _ in range(502):
                events.append("demo", "MARCADOR_FICTICIO")
            self.assert_retention(server, 500, 3, 502)
            status, page = get_json(server, "/events?after=0&limit=1")
            self.assertEqual(status, 200)
            self.assertEqual([item["sequence"] for item in page], [3])
