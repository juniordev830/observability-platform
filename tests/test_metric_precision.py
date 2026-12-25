"""Boundary regressions for distinct series identities and finite summaries."""
import json
import unittest
from math import isfinite

from telemetry import MetricError, MetricRegistry, RollingWindow


class MetricPrecisionTests(unittest.TestCase):
    def test_distinct_histogram_boundaries_are_distinct_wire_labels(self):
        registry = MetricRegistry()
        low, high = 1.0000000000001, 1.0000000000002
        registry.register_histogram("duration", "Duration", buckets=(low, high, 2))
        registry.observe("duration", 1.00000000000015)
        output = registry.render()
        self.assertIn(f'duration_bucket{{le="{low}"}} 0', output)
        self.assertIn(f'duration_bucket{{le="{high}"}} 1', output)
        self.assertIn('duration_bucket{le="2"} 1', output)

    def test_metric_value_round_trips_precise_float(self):
        registry = MetricRegistry()
        registry.register_gauge("ratio", "Ratio")
        value = 1.000000000000123
        registry.set_gauge("ratio", value)
        rendered = next(line for line in registry.render().splitlines() if line.startswith("ratio "))
        self.assertEqual(float(rendered.split()[1]), value)

    def test_percentiles_interpolate_opposite_extreme_values(self):
        window = RollingWindow(60)
        window.add(-1e308)
        window.add(1e308)
        self.assertEqual(window.percentile(0), -1e308)
        self.assertEqual(window.percentile(50), 0)
        self.assertEqual(window.percentile(100), 1e308)
        self.assertTrue(isfinite(window.percentile(95)))
        json.dumps(window.summary(), allow_nan=False)

    def test_opposite_sample_cancels_intermediate_sum_overflow(self):
        window = RollingWindow(60)
        for value in (1e308, 1e308, -1e308):
            window.add(value)
        self.assertEqual(window.total(), 1e308)
        json.dumps(window.summary(), allow_nan=False)

    def test_unrepresentable_total_raises_domain_error_without_losing_samples(self):
        window = RollingWindow(60)
        window.add(1e308)
        window.add(1e308)
        before = window.values()
        for operation in (window.total, window.average, window.summary):
            with self.subTest(operation=operation.__name__):
                with self.assertRaises(MetricError):
                    operation()
        self.assertEqual(window.values(), before)

    def test_unrepresentable_rate_raises_domain_error(self):
        window = RollingWindow(5e-324, clock=lambda: 0.0)
        window.add(1)
        for operation in (window.rate, window.summary):
            with self.subTest(operation=operation.__name__):
                with self.assertRaises(MetricError):
                    operation()
