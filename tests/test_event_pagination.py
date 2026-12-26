import unittest
from unittest.mock import patch

from telemetry import Event, EventLog


class EventPaginationTests(unittest.TestCase):
    def test_pages_do_not_skip_events(self):
        events = EventLog(capacity=10)
        for index in range(7):
            events.append('job', str(index))
        seen, cursor = [], 0
        while page := events.list(after=cursor, limit=2):
            seen.extend(item['sequence'] for item in page)
            cursor = page[-1]['sequence']
        self.assertEqual(seen, list(range(1, 8)))

    def test_filtered_pages_do_not_skip_events(self):
        events = EventLog(capacity=10)
        for index in range(8):
            events.append('job' if index % 2 == 0 else 'deploy', str(index))
        first = events.list(category='job', limit=2)
        second = events.list(category='job', after=first[-1]['sequence'], limit=2)
        self.assertEqual([item['sequence'] for item in first + second], [1, 3, 5, 7])

    def test_only_selected_page_events_are_serialized(self):
        events = EventLog(capacity=10)
        for index in range(8):
            events.append('job' if index % 2 == 0 else 'deploy', str(index))
        original = Event.to_dict
        with patch.object(Event, 'to_dict', autospec=True, side_effect=original) as serialized:
            page = events.list(category='job', after=0, limit=2)
            self.assertEqual([item['sequence'] for item in page], [1, 3])
            self.assertEqual(serialized.call_count, 2)
        page[0]['attributes']['temporary'] = 'caller only'
        self.assertEqual(events.list(limit=1)[0]['attributes'], {})

    def test_append_result_cannot_mutate_history(self):
        events = EventLog()
        event = events.append('job', 'Started', {'state': 'original'})
        event.attributes['state'] = 'changed'
        self.assertEqual(events.list()[0]['attributes'], {'state': 'original'})

    def test_boolean_cursor_is_rejected(self):
        with self.assertRaises(ValueError):
            EventLog().list(after=True)

    def test_pagination_starts_at_oldest_retained_event(self):
        events = EventLog(capacity=3)
        for index in range(5):
            events.append('job', str(index))
        self.assertEqual([item['sequence'] for item in events.list(limit=2)], [3, 4])

    def test_metadata_page_does_not_modify_retained_events(self):
        events = EventLog(capacity=2)
        events.append("job", "Synthetic old")
        expected = events.append("job", "Synthetic kept", {"field": "value"})
        events.append("job", "Synthetic last")
        with patch.object(Event, "to_dict", side_effect=AssertionError("payload copied")):
            page = events.list(metadata_only=True, limit=1)
            self.assertEqual(page, [{"sequence": expected.sequence, "timestamp": expected.timestamp,
                                     "category": "job"}])
            self.assertEqual(events.list(after=3, metadata_only=True), [])
        page[0]["category"] = "changed"
        self.assertEqual(events.list(limit=1), [expected.to_dict()])
        for invalid in ("true", 1, None):
            with self.subTest(value=invalid), self.assertRaises(ValueError):
                events.list(metadata_only=invalid)
