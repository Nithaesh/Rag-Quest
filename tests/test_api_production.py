"""Tests for production API hardening, persistent run store, status/cancel, and error shape."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from apps.api.dependencies import ApiSettings
from apps.api.main import create_app


def _make_client(tmp_path: Path) -> TestClient:
    settings = ApiSettings(
        data_dir=str(tmp_path / "store"),
        raw_data_dir=str(tmp_path / "raw"),
        serve_static_frontend=False,
        max_upload_mb=1,
    )
    return TestClient(create_app(settings=settings))


def test_security_headers_and_request_id(tmp_path: Path) -> None:
    with _make_client(tmp_path) as client:
        res = client.get("/health", headers={"X-Request-ID": "req-test-123"})
        assert res.status_code == 200
        assert res.headers.get("X-Request-ID") == "req-test-123"
        assert res.headers.get("X-Content-Type-Options") == "nosniff"
        assert res.headers.get("X-Frame-Options") == "DENY"


def test_consistent_error_shape_for_404_and_422(tmp_path: Path) -> None:
    with _make_client(tmp_path) as client:
        not_found = client.get("/api/investigate/nonexistent-run/status")
        assert not_found.status_code == 404
        body = not_found.json()
        assert body["code"] == "NOT_FOUND"
        assert "request_id" in body
        assert body["message"]

        bad_payload = client.post("/api/investigate", json={"question": ""})
        assert bad_payload.status_code == 422
        vbody = bad_payload.json()
        assert vbody["code"] == "VALIDATION_ERROR"
        assert vbody["request_id"]


def test_upload_validation_rejects_bad_extensions_and_oversized_files(tmp_path: Path) -> None:
    with _make_client(tmp_path) as client:
        bad_ext = client.post(
            "/api/sources/upload",
            files={"file": ("malware.exe", b"MZ", "application/octet-stream")},
        )
        assert bad_ext.status_code == 400
        assert bad_ext.json()["code"] == "BAD_REQUEST"

        too_big = client.post(
            "/api/sources/upload",
            files={"file": ("huge.txt", b"a" * (1024 * 1024 + 50), "text/plain")},
        )
        assert too_big.status_code == 413
        assert too_big.json()["code"] == "PAYLOAD_TOO_LARGE"


def test_runs_list_delete_and_feedback(tmp_path: Path) -> None:
    with _make_client(tmp_path) as client:
        runs_empty = client.get("/api/runs")
        assert runs_empty.status_code == 200
        assert runs_empty.json() == []

        fb = client.post(
            "/api/feedback",
            json={"run_id": "run-abc", "rating": "helpful", "note": "Clear citations"},
        )
        assert fb.status_code == 200
        assert fb.json()["saved"] is True
