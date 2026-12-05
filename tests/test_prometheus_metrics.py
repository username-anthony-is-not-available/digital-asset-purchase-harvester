"""Tests for the dependency-free Prometheus metrics surface (issue #215).

Covers the exposition-format registry in
``digital_asset_harvester.telemetry.prometheus`` and the HTTP middleware +
``GET /metrics`` content negotiation wired into the web app.
"""

import pytest
from fastapi.testclient import TestClient

from digital_asset_harvester.telemetry.prometheus import (
    PrometheusRegistry,
    normalize_path,
    prometheus_registry,
    render_prometheus,
)
from digital_asset_harvester.web.main import app


@pytest.fixture(autouse=True)
def _reset_prometheus_registry():
    prometheus_registry.reset()
    yield
    prometheus_registry.reset()


def test_counter_renders_with_total_suffix_and_labels():
    registry = PrometheusRegistry()
    registry.record_http_request("GET", "/api/metrics", 200, 0.05)
    registry.record_http_request("GET", "/api/metrics", 200, 0.5)

    rendered = registry.render()

    assert "# TYPE http_requests_total counter" in rendered
    assert 'http_requests_total{method="GET",path="/api/metrics",status="200"} 2' in rendered


def test_path_normalization_bounds_cardinality():
    registry = PrometheusRegistry()
    registry.record_http_request("POST", "/api/tasks/3fa85f64-5717-4562-b3fc-2c963f66afa6", 201, 0.1)
    registry.record_http_request("GET", "/status/123", 404, 0.01)

    rendered = registry.render()

    assert 'path="/api/tasks/{id}"' in rendered
    assert 'path="/status/{id}"' in rendered
    assert "3fa85f64" not in rendered
    assert normalize_path("/api/tasks/abc") == "/api/tasks/abc"
    assert normalize_path("/api/tasks/123") == "/api/tasks/{id}"
    assert normalize_path("/") == "/"


def test_histogram_buckets_are_cumulative():
    registry = PrometheusRegistry()
    registry.record_http_request("GET", "/api/metrics", 200, 0.05)
    registry.record_http_request("GET", "/api/metrics", 200, 0.5)
    # Above the largest bucket: still counted in +Inf / _count / _sum.
    registry.record_http_request("GET", "/api/metrics", 200, 12.0)

    rendered = registry.render()

    assert 'http_request_duration_seconds_bucket{le="0.05",method="GET",path="/api/metrics"} 1' in rendered
    assert 'http_request_duration_seconds_bucket{le="0.5",method="GET",path="/api/metrics"} 2' in rendered
    assert 'http_request_duration_seconds_bucket{le="+Inf",method="GET",path="/api/metrics"} 3' in rendered
    assert 'http_request_duration_seconds_sum{method="GET",path="/api/metrics"} 12.55' in rendered
    assert 'http_request_duration_seconds_count{method="GET",path="/api/metrics"} 3' in rendered


def test_label_values_are_escaped():
    registry = PrometheusRegistry()
    registry.http_requests_total.inc(method='GE"T', path="/x\ny", status="200")

    rendered = registry.render()

    assert 'method="GE\\"T"' in rendered
    assert 'path="/x\\ny"' in rendered


def test_registry_reset_clears_all_series():
    registry = PrometheusRegistry()
    registry.record_http_request("GET", "/", 200, 0.01)
    registry.reset()

    assert "http_requests_total{method" not in registry.render()


def test_metrics_endpoint_serves_prometheus_text_when_requested():
    with TestClient(app) as client:
        client.get("/api/metrics")
        response = client.get("/metrics", headers={"Accept": "text/plain"})

    assert response.status_code == 200
    assert "text/plain" in response.headers["content-type"]
    assert "# TYPE http_requests_total counter" in response.text
    assert 'http_requests_total{method="GET",path="/api/metrics",status="200"} 1' in response.text
    # The scrape itself is not recorded.
    assert 'path="/metrics"' not in response.text


def test_metrics_endpoint_serves_html_dashboard_by_default():
    with TestClient(app) as client:
        response = client.get("/metrics")

    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    assert "System Metrics Dashboard" in response.text


def test_render_prometheus_includes_uptime():
    assert "app_uptime_seconds" in render_prometheus()
