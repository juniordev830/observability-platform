"""Thread-safe, dependency-free metrics and event primitives for local services.

The registry intentionally bounds label cardinality: unlimited metric labels can
exhaust memory even on otherwise healthy services.
"""
from __future__ import annotations

from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass
from fractions import Fraction
from math import fsum, isfinite
from re import fullmatch
from threading import RLock
from time import monotonic, time
from typing import Callable, Iterator, Mapping


class MetricError(ValueError):
    """Invalid metric configuration, label set, or observation."""


def validate_name(name: str, *, label: bool = False) -> str:
    if not isinstance(name, str):
        raise MetricError("metric and label names must be strings")
    pattern = r"[a-zA-Z_][a-zA-Z0-9_]*" if label else r"[a-zA-Z_:][a-zA-Z0-9_:]*"
    if not fullmatch(pattern, name):
        raise MetricError(f"invalid {'label' if label else 'metric'} name: {name!r}")
    if label and name.startswith("__"):
        raise MetricError("reserved label prefix")
    return name


def valid_unicode(value: str) -> bool:
    """Reject surrogate code points that cannot be serialized as UTF-8."""
    return not any(0xD800 <= ord(char) <= 0xDFFF for char in value)


def escape_label(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _number(value: float | int, *, nonnegative: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise MetricError("observations must be numeric")
    try:
        result = float(value)
    except OverflowError as exc:
        raise MetricError("observations must fit a finite float") from exc
    if not isfinite(result):
        raise MetricError("observations must be finite")
    if nonnegative and result < 0:
        raise MetricError("value cannot be negative")
    return result


def validated_timestamp(value: float | int) -> float:
    """Validate a clock sample before storing a JSON-visible timestamp."""
    try:
        return _number(value)
    except MetricError as exc:
        raise ValueError("clock must return a finite number") from exc


def _format_number(value: float) -> str:
    # Distinct representable bounds must never serialize to the same label.
    # repr uses shortest round-trip precision; keep integral labels unchanged.
    if isinstance(value, int) or value.is_integer():
        return str(int(value))
    return repr(value)


@dataclass(frozen=True)
class MetricDefinition:
    name: str
    kind: str
    help: str
    labels: tuple[str, ...] = ()
    buckets: tuple[float, ...] = ()

    def __post_init__(self) -> None:
        validate_name(self.name)
        if self.kind not in {"counter", "gauge", "histogram"}:
            raise MetricError("unknown metric kind")
        if not isinstance(self.help, str) or not self.help.strip() or not valid_unicode(self.help):
            raise MetricError("metric help must be nonempty valid Unicode")
        if len(set(self.labels)) != len(self.labels):
            raise MetricError("duplicate label names")
        for label in self.labels:
            validate_name(label, label=True)
        if self.kind == "histogram":
            if "le" in self.labels:
                raise MetricError("histograms reserve the le label")
            if not self.buckets:
                raise MetricError("histograms require finite buckets")
            values = tuple(_number(bucket) for bucket in self.buckets)
            if values != tuple(sorted(set(values))):
                raise MetricError("buckets must be strictly increasing")
        elif self.buckets:
            raise MetricError("only histograms accept buckets")


class MetricRegistry:
    """Stores a bounded set of labelled time-series, exposing Prometheus 0.0.4."""

    def __init__(self, max_series: int = 1000):
        if not isinstance(max_series, int) or isinstance(max_series, bool) or max_series < 1:
            raise MetricError("max_series must be a positive integer")
        self.max_series = max_series
        self._definitions: dict[str, MetricDefinition] = {}
        self._values: dict[tuple[str, tuple[str, ...]], object] = {}
        self._lock = RLock()

    def register_counter(self, name: str, help: str, labels: tuple[str, ...] = ()) -> None:
        self._register(MetricDefinition(name, "counter", help, tuple(labels)))

    def register_gauge(self, name: str, help: str, labels: tuple[str, ...] = ()) -> None:
        self._register(MetricDefinition(name, "gauge", help, tuple(labels)))

    def register_histogram(
        self, name: str, help: str, labels: tuple[str, ...] = (),
        buckets: tuple[float, ...] = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10),
    ) -> None:
        self._register(MetricDefinition(name, "histogram", help, tuple(labels), tuple(buckets)))

    def _register(self, definition: MetricDefinition) -> None:
        with self._lock:
            if definition.name in self._definitions:
                raise MetricError("metric already registered")
            names = set(self._definitions)
            generated = {definition.name, definition.name + "_bucket",
                         definition.name + "_count", definition.name + "_sum"}
            if names.intersection(generated):
                raise MetricError("metric collides with another series name")
            for existing in self._definitions.values():
                if existing.kind == "histogram" and existing.name in generated:
                    raise MetricError("histogram series name collision")
                if existing.kind == "histogram" and definition.name in {
                    existing.name + "_bucket", existing.name + "_count", existing.name + "_sum"
                }:
                    raise MetricError("reserved histogram series name")
            self._definitions[definition.name] = definition

    def _key(self, name: str, labels: Mapping[str, str] | None) -> tuple[MetricDefinition, tuple[str, tuple[str, ...]]]:
        definition = self._definitions.get(name)
        if definition is None:
            raise MetricError(f"unregistered metric: {name}")
        labels = {} if labels is None else labels
        if not isinstance(labels, Mapping) or set(labels) != set(definition.labels):
            raise MetricError("label names do not match metric definition")
        values = tuple(labels[label] for label in definition.labels)
        if any(not isinstance(value, str) for value in values):
            raise MetricError("label values must be strings")
        if any(len(value) > 200 for value in values):
            raise MetricError("label value too long")
        if any(not valid_unicode(value) for value in values):
            raise MetricError("label values must be valid Unicode")
        return definition, (name, values)

    def _series(self, key: tuple[str, tuple[str, ...]], definition: MetricDefinition):
        if key not in self._values:
            if len(self._values) >= self.max_series:
                raise MetricError("metric series cardinality limit exceeded")
            if definition.kind == "histogram":
                self._values[key] = {"count": 0, "sum": 0.0,
                                     "buckets": [0] * len(definition.buckets)}
            else:
                self._values[key] = 0.0
        return self._values[key]

    def increment(self, name: str, amount: float = 1, labels: Mapping[str, str] | None = None) -> None:
        amount = _number(amount, nonnegative=True)
        with self._lock:
            definition, key = self._key(name, labels)
            if definition.kind != "counter":
                raise MetricError("increment requires a counter")
            self._values[key] = _number(self._series(key, definition) + amount)

    def set_gauge(self, name: str, value: float, labels: Mapping[str, str] | None = None) -> None:
        value = _number(value)
        with self._lock:
            definition, key = self._key(name, labels)
            if definition.kind != "gauge":
                raise MetricError("set_gauge requires a gauge")
            self._series(key, definition)
            self._values[key] = value

    def adjust_gauge(self, name: str, delta: float, labels: Mapping[str, str] | None = None) -> None:
        delta = _number(delta)
        with self._lock:
            definition, key = self._key(name, labels)
            if definition.kind != "gauge":
                raise MetricError("adjust_gauge requires a gauge")
            self._values[key] = _number(self._series(key, definition) + delta)

    def observe(self, name: str, value: float, labels: Mapping[str, str] | None = None) -> None:
        value = _number(value)
        with self._lock:
            definition, key = self._key(name, labels)
            if definition.kind != "histogram":
                raise MetricError("observe requires a histogram")
            data = self._series(key, definition)
            new_sum = _number(data["sum"] + value)
            data["count"] += 1
            data["sum"] = new_sum
            for index, bound in enumerate(definition.buckets):
                if value <= bound:
                    data["buckets"][index] += 1

    @contextmanager
    def time(self, name: str, labels: Mapping[str, str] | None = None,
             clock: Callable[[], float] = monotonic) -> Iterator[None]:
        started = clock()
        try:
            yield
        finally:
            self.observe(name, max(0.0, clock() - started), labels)

    def reset(self, name: str | None = None) -> None:
        with self._lock:
            if name is not None and name not in self._definitions:
                raise MetricError("unregistered metric")
            if name is None:
                self._values.clear()
            else:
                for key in list(self._values):
                    if key[0] == name:
                        del self._values[key]

    def _ordered_series(self):
        """Group lexicographically ordered series once; caller holds the lock."""
        grouped = {}
        for (name, labels), data in sorted(self._values.items()):
            grouped.setdefault(name, []).append((labels, data))
        return grouped

    def snapshot(self) -> dict:
        with self._lock:
            output = {}
            grouped = self._ordered_series()
            for name, definition in sorted(self._definitions.items()):
                series = []
                for values, data in grouped.get(name, ()):
                    record = {"labels": dict(zip(definition.labels, values))}
                    if definition.kind == "histogram":
                        record.update(count=data["count"], sum=data["sum"],
                                      buckets=dict(zip(map(str, definition.buckets), data["buckets"])))
                    else:
                        record["value"] = data
                    series.append(record)
                output[name] = {"type": definition.kind, "help": definition.help, "series": series}
            return output

    def render(self) -> str:
        with self._lock:
            lines: list[str] = []
            grouped = self._ordered_series()
            for name, definition in sorted(self._definitions.items()):
                description = definition.help.replace("\\", "\\\\").replace("\n", "\\n")
                lines.extend((f"# HELP {name} {description}", f"# TYPE {name} {definition.kind}"))
                for values, data in grouped.get(name, ()):
                    labels = dict(zip(definition.labels, values))
                    if definition.kind != "histogram":
                        lines.append(f"{name}{_render_labels(labels)} {_format_number(data)}")
                        continue
                    for index, bound in enumerate(definition.buckets):
                        bucket_labels = {**labels, "le": _format_number(bound)}
                        lines.append(f"{name}_bucket{_render_labels(bucket_labels)} {data['buckets'][index]}")
                    lines.append(f"{name}_bucket{_render_labels({**labels, 'le': '+Inf'})} {data['count']}")
                    lines.append(f"{name}_sum{_render_labels(labels)} {_format_number(data['sum'])}")
                    lines.append(f"{name}_count{_render_labels(labels)} {data['count']}")
            return "\n".join(lines) + ("\n" if lines else "")


def _render_labels(labels: Mapping[str, str]) -> str:
    if not labels:
        return ""
    return "{" + ",".join(f'{key}="{escape_label(value)}"' for key, value in sorted(labels.items())) + "}"


class RollingWindow:
    """Bounded event samples in monotonic time for rates and percentiles."""

    def __init__(self, seconds: float, capacity: int = 10000,
                 clock: Callable[[], float] = monotonic):
        self.seconds = _number(seconds)
        if self.seconds <= 0:
            raise ValueError("seconds must be positive")
        if not isinstance(capacity, int) or isinstance(capacity, bool) or capacity < 1:
            raise ValueError("capacity must be positive")
        self.capacity = capacity
        self.clock = clock
        self._samples: deque[tuple[float, float]] = deque()
        self._lock = RLock()

    def _trim(self, now: float) -> None:
        cutoff = now - self.seconds
        while self._samples and self._samples[0][0] < cutoff:
            self._samples.popleft()

    def add(self, value: float = 1) -> None:
        value = _number(value)
        with self._lock:
            now = self.clock()
            self._trim(now)
            self._samples.append((now, value))
            while len(self._samples) > self.capacity:
                self._samples.popleft()

    def values(self) -> list[float]:
        with self._lock:
            self._trim(self.clock())
            return [value for _, value in self._samples]

    def count(self) -> int:
        return len(self.values())

    @staticmethod
    def _finite_total(values: list[float]) -> float:
        try:
            return _number(fsum(values))
        except OverflowError:
            # fsum can overflow an intermediate partial sum even if later
            # opposing samples cancel it. Use exact arithmetic on this rare path.
            try:
                return _number(float(sum(map(Fraction, values))))
            except OverflowError as exc:
                raise MetricError("window total exceeds finite float range") from exc

    def total(self) -> float:
        return self._finite_total(self.values())

    def average(self) -> float | None:
        values = self.values()
        return self._finite_total(values) / len(values) if values else None

    def rate(self) -> float:
        return _number(self.count() / self.seconds)

    def percentile(self, percent: float) -> float | None:
        percent = _number(percent)
        if not 0 <= percent <= 100:
            raise ValueError("percent must be between 0 and 100")
        return self._interpolated_percentile(sorted(self.values()), percent)

    @staticmethod
    def _interpolated_percentile(values: list[float], percent: float) -> float | None:
        if not values:
            return None
        position = (len(values) - 1) * percent / 100
        lower = int(position)
        upper = min(lower + 1, len(values) - 1)
        left, right = values[lower], values[upper]
        weight = position - lower
        if weight == 0 or left == right:
            return left
        # Opposite signs can overflow the difference despite a finite result.
        if left < 0 < right:
            return left * (1 - weight) + right * weight
        return left + (right - left) * weight

    def summary(self) -> dict:
        values = self.values()
        count = len(values)
        total = self._finite_total(values)
        ordered = sorted(values)
        return {"count": count, "total": total,
                "average": total / count if count else None,
                "p50": self._interpolated_percentile(ordered, 50),
                "p95": self._interpolated_percentile(ordered, 95),
                "rate_per_second": _number(count / self.seconds)}


@dataclass(frozen=True)
class Event:
    sequence: int
    timestamp: float
    category: str
    message: str
    attributes: dict[str, str]

    def to_dict(self) -> dict:
        return {"sequence": self.sequence, "timestamp": self.timestamp,
                "category": self.category, "message": self.message,
                "attributes": dict(self.attributes)}


def validate_event_category(category: str) -> None:
    if not isinstance(category, str) or not fullmatch(r"[a-z][a-z0-9_.-]{0,63}", category):
        raise ValueError("invalid event category")


def _validate_event_range(after: int, through: int | None) -> None:
    if not isinstance(after, int) or isinstance(after, bool) or after < 0:
        raise ValueError("after must be nonnegative")
    if through is not None and (not isinstance(through, int) or
                                isinstance(through, bool) or through < after):
        raise ValueError("through must be at least after")


class EventLog:
    """In-memory audit events with bounded retention and defensive copies."""

    def __init__(self, capacity: int = 500, clock: Callable[[], float] = time):
        if not isinstance(capacity, int) or isinstance(capacity, bool) or capacity < 1:
            raise ValueError("capacity must be positive")
        self.capacity = capacity
        self.clock = clock
        self._events: deque[Event] = deque(maxlen=capacity)
        self._sequence = 0
        self._lock = RLock()

    def append(self, category: str, message: str,
               attributes: Mapping[str, str] | None = None) -> Event:
        validate_event_category(category)
        if not isinstance(message, str) or not message.strip() or len(message) > 500 or not valid_unicode(message):
            raise ValueError("invalid event message")
        attributes = {} if attributes is None else attributes
        if not isinstance(attributes, Mapping) or len(attributes) > 16:
            raise ValueError("invalid event attributes")
        if any(not isinstance(k, str) or not isinstance(v, str) or len(k) > 64 or len(v) > 200
               or not valid_unicode(k) or not valid_unicode(v)
               for k, v in attributes.items()):
            raise ValueError("event attributes must be bounded strings")
        with self._lock:
            timestamp = validated_timestamp(self.clock())
            event = Event(self._sequence + 1, timestamp, category,
                          message.strip(), dict(attributes))
            self._events.append(event)
            self._sequence = event.sequence
            return Event(event.sequence, event.timestamp, event.category,
                         event.message, dict(event.attributes))

    def list(self, *, category: str | None = None, after: int = 0,
             limit: int | None = None, metadata_only: bool = False,
             through: int | None = None) -> list[dict]:
        if type(metadata_only) is not bool:
            raise ValueError("metadata_only must be boolean")
        if category is not None:
            validate_event_category(category)
        _validate_event_range(after, through)
        if limit is None:
            limit = min(100, self.capacity)
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= self.capacity:
            raise ValueError("invalid event limit")
        page: list[Event] = []
        with self._lock:
            for event in self._events:
                if through is not None and event.sequence > through:
                    break
                if event.sequence <= after or (category is not None and event.category != category):
                    continue
                page.append(event)
                if len(page) == limit:
                    break
        if metadata_only:
            return [{"sequence": event.sequence, "timestamp": event.timestamp,
                     "category": event.category} for event in page]
        return [event.to_dict() for event in page]

    def count(self) -> int:
        with self._lock:
            return len(self._events)

    def count_matching(self, *, category: str | None = None, after: int = 0,
                       through: int | None = None) -> int:
        """Count retained events without creating event representations."""
        if category is not None:
            validate_event_category(category)
        _validate_event_range(after, through)
        with self._lock:
            return sum(event.sequence > after and (through is None or event.sequence <= through)
                       and (category is None or event.category == category)
                       for event in self._events)

    def retention(self) -> dict[str, int | None]:
        """Summarize the current sequence range without copying any event payload."""
        with self._lock:
            return {
                "capacity": self.capacity,
                "retained": len(self._events),
                "oldest_sequence": self._events[0].sequence if self._events else None,
                "latest_sequence": self._events[-1].sequence if self._events else None,
            }

    def clear(self) -> None:
        with self._lock:
            self._events.clear()

