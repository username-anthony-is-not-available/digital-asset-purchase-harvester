"""Dependency-free Prometheus exposition-format metrics.

The harvester has no ``prometheus_client`` dependency, and adding one would
mean a new entry in ``requirements.txt`` for a single endpoint. This module
is a small, stdlib-only registry that renders the Prometheus text exposition
format (``text/plain; version=0.0.4``) for the series this app actually
emits:

- ``http_requests_total{method, path, status}`` — API request counts
- ``http_request_duration_seconds{method, path}`` — response-time histogram
- ``app_uptime_seconds`` — seconds since this process started

It is intentionally separate from :class:`MetricsTracker` in
:mod:`digital_asset_harvester.telemetry.metrics`, which tracks per-task
harvesting counters (emails processed, purchases found, ...) as plain
in-memory snapshots. Those task metrics stay available as JSON at
``GET /api/metrics``; this module is the Prometheus scrape surface for
request counts and response times.
"""

from __future__ import annotations

import re
import threading
import time
from typing import Dict, List, Sequence, Tuple

# Default histogram buckets (seconds), matching prometheus_client defaults.
DEFAULT_BUCKETS: Tuple[float, ...] = (
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1.0,
    2.5,
    5.0,
    10.0,
)

_START_TIME = time.monotonic()

_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def normalize_path(path: str) -> str:
    """Collapse high-cardinality path segments so label sets stay bounded.

    UUID and integer segments (ids, task ids, ...) become ``{id}``; every
    other segment is kept verbatim. ``/api/tasks/3fa85f64-...`` and
    ``/status/abc123`` therefore render as one series each instead of one
    series per id.
    """
    parts = []
    for segment in path.split("/"):
        if not segment:
            parts.append(segment)
            continue
        if segment.isdigit() or _UUID_RE.match(segment):
            parts.append("{id}")
        else:
            parts.append(segment)
    return "/".join(parts)


def _escape_label(value: str) -> str:
    return value.replace("\\", r"\\").replace('"', r"\"").replace("\n", r"\n")


def _format_labels(labels: Dict[str, str]) -> str:
    if not labels:
        return ""
    inner = ",".join(f'{k}="{_escape_label(v)}"' for k, v in sorted(labels.items()))
    return "{" + inner + "}"


class Counter:
    """A monotonically increasing counter, labelled."""

    def __init__(self, name: str, documentation: str) -> None:
        self.name = name
        self.documentation = documentation
        self._values: Dict[Tuple[Tuple[str, str], ...], float] = {}
        self._lock = threading.Lock()

    def inc(self, amount: float = 1.0, **labels: str) -> None:
        key = tuple(sorted(labels.items()))
        with self._lock:
            self._values[key] = self._values.get(key, 0.0) + amount

    def render(self) -> List[str]:
        lines = [
            f"# HELP {self.name}_total {self.documentation}",
            f"# TYPE {self.name}_total counter",
        ]
        with self._lock:
            items = sorted(self._values.items())
        for key, value in items:
            labels = dict(key)
            lines.append(f"{self.name}_total{_format_labels(labels)} {value:g}")
        return lines


class Gauge:
    """A value that can go up and down, labelled."""

    def __init__(self, name: str, documentation: str) -> None:
        self.name = name
        self.documentation = documentation
        self._values: Dict[Tuple[Tuple[str, str], ...], float] = {}
        self._lock = threading.Lock()

    def set(self, value: float, **labels: str) -> None:
        key = tuple(sorted(labels.items()))
        with self._lock:
            self._values[key] = value

    def render(self) -> List[str]:
        lines = [
            f"# HELP {self.name} {self.documentation}",
            f"# TYPE {self.name} gauge",
        ]
        with self._lock:
            items = sorted(self._values.items())
        for key, value in items:
            labels = dict(key)
            lines.append(f"{self.name}{_format_labels(labels)} {value:g}")
        return lines


class Histogram:
    """A cumulative-bucket histogram, labelled."""

    def __init__(
        self,
        name: str,
        documentation: str,
        buckets: Sequence[float] = DEFAULT_BUCKETS,
    ) -> None:
        self.name = name
        self.documentation = documentation
        self.buckets = tuple(sorted(buckets))
        # Per label-set: cumulative count per bucket (counts[i] = number of
        # observations <= buckets[i]), plus the overall observation count
        # (observations above the largest bucket still count toward +Inf).
        self._counts: Dict[Tuple[Tuple[str, str], ...], List[int]] = {}
        self._totals: Dict[Tuple[Tuple[str, str], ...], int] = {}
        self._sums: Dict[Tuple[Tuple[str, str], ...], float] = {}
        self._lock = threading.Lock()

    def observe(self, value: float, **labels: str) -> None:
        key = tuple(sorted(labels.items()))
        with self._lock:
            counts = self._counts.setdefault(key, [0] * len(self.buckets))
            for i, upper in enumerate(self.buckets):
                if value <= upper:
                    counts[i] += 1
            self._totals[key] = self._totals.get(key, 0) + 1
            self._sums[key] = self._sums.get(key, 0.0) + value

    def render(self) -> List[str]:
        lines = [
            f"# HELP {self.name} {self.documentation}",
            f"# TYPE {self.name} histogram",
        ]
        with self._lock:
            items = sorted(self._counts.items())
            totals = dict(self._totals)
            sums = dict(self._sums)
        for key, counts in items:
            labels = dict(key)
            for upper, count in zip(self.buckets, counts):
                bucket_labels = dict(labels)
                bucket_labels["le"] = _format_le(upper)
                lines.append(f"{self.name}_bucket{_format_labels(bucket_labels)} {count}")
            total_count = totals.get(key, 0)
            inf_labels = dict(labels)
            inf_labels["le"] = "+Inf"
            lines.append(f"{self.name}_bucket{_format_labels(inf_labels)} {total_count}")
            lines.append(f"{self.name}_sum{_format_labels(labels)} {sums.get(key, 0.0):g}")
            lines.append(f"{self.name}_count{_format_labels(labels)} {total_count}")
        return lines


def _format_le(value: float) -> str:
    if value == int(value):
        return str(int(value))
    return f"{value:g}"


class PrometheusRegistry:
    """A small registry of Prometheus series with exposition rendering."""

    def __init__(self) -> None:
        self.http_requests_total = Counter(
            "http_requests",
            "Total number of HTTP requests, by method, path and status code.",
        )
        self.http_request_duration_seconds = Histogram(
            "http_request_duration_seconds",
            "HTTP request duration in seconds, by method and path.",
        )
        self.app_uptime_seconds = Gauge(
            "app_uptime_seconds",
            "Seconds since this process started.",
        )
        self._series = [
            self.http_requests_total,
            self.http_request_duration_seconds,
            self.app_uptime_seconds,
        ]

    def record_http_request(self, method: str, path: str, status: int, duration: float) -> None:
        """Record one completed HTTP request (path is normalized)."""
        normalized = normalize_path(path)
        self.http_requests_total.inc(method=method, path=normalized, status=str(status))
        self.http_request_duration_seconds.observe(duration, method=method, path=normalized)

    def render(self) -> str:
        """Render all series in Prometheus text exposition format."""
        self.app_uptime_seconds.set(time.monotonic() - _START_TIME)
        lines: List[str] = []
        for series in self._series:
            lines.extend(series.render())
        return "\n".join(lines) + "\n"

    def reset(self) -> None:
        """Clear all recorded values (tests only)."""
        for series in self._series:
            if isinstance(series, Counter):
                with series._lock:
                    series._values.clear()
            elif isinstance(series, Gauge):
                with series._lock:
                    series._values.clear()
            elif isinstance(series, Histogram):
                with series._lock:
                    series._counts.clear()
                    series._totals.clear()
                    series._sums.clear()


#: Process-wide registry used by the web app middleware.
prometheus_registry = PrometheusRegistry()


def record_http_request(method: str, path: str, status: int, duration: float) -> None:
    """Record one completed HTTP request on the process-wide registry."""
    prometheus_registry.record_http_request(method, path, status, duration)


def render_prometheus() -> str:
    """Render the process-wide registry in exposition format."""
    return prometheus_registry.render()
