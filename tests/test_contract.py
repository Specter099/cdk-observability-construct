from unittest.mock import MagicMock, patch

import jsonschema
import pytest

from specter_observability.testing import (
    HEALTH_SCHEMA,
    READY_SCHEMA,
    assert_health_contract,
)


def test_health_schema_accepts_minimal_payload():
    jsonschema.validate(
        {"status": "ok", "service": "fileshare", "environment": "prod"},
        HEALTH_SCHEMA,
    )


def test_health_schema_accepts_full_payload():
    jsonschema.validate(
        {
            "status": "ok",
            "service": "fileshare",
            "version": "1.4.2",
            "git_sha": "a1b2c3d",
            "environment": "prod",
            "uptime_seconds": 48213,
        },
        HEALTH_SCHEMA,
    )


def test_health_schema_rejects_non_ok_status():
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(
            {"status": "down", "service": "fileshare", "environment": "prod"},
            HEALTH_SCHEMA,
        )


def test_ready_schema_accepts_degraded_with_checks():
    jsonschema.validate(
        {
            "status": "degraded",
            "service": "fileshare",
            "environment": "prod",
            "checks": {"database": "down", "s3": "ok"},
        },
        READY_SCHEMA,
    )


def test_ready_schema_rejects_unknown_check_value():
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(
            {
                "status": "ok",
                "service": "fileshare",
                "environment": "prod",
                "checks": {"database": "not-a-valid-state"},
            },
            READY_SCHEMA,
        )


def _mock_response(status_code: int, payload: dict) -> MagicMock:
    response = MagicMock()
    response.status_code = status_code
    response.json.return_value = payload
    return response


@patch("specter_observability.testing.requests.get")
def test_assert_health_contract_passes_for_compliant_app(mock_get):
    mock_get.side_effect = [
        _mock_response(
            200,
            {"status": "ok", "service": "fileshare", "environment": "prod"},
        ),
        _mock_response(
            200,
            {
                "status": "ok",
                "service": "fileshare",
                "environment": "prod",
                "checks": {"database": "ok"},
            },
        ),
    ]
    assert_health_contract("https://fileshare.example.com")


@patch("specter_observability.testing.requests.get")
def test_assert_health_contract_fails_when_health_returns_503(mock_get):
    mock_get.return_value = _mock_response(
        503, {"status": "ok", "service": "fileshare", "environment": "prod"}
    )
    with pytest.raises(AssertionError, match="/health must always return 200"):
        assert_health_contract("https://fileshare.example.com")


@patch("specter_observability.testing.requests.get")
def test_assert_health_contract_fails_on_schema_violation(mock_get):
    mock_get.return_value = _mock_response(200, {"status": "ok"})
    with pytest.raises(AssertionError, match="violates the contract"):
        assert_health_contract("https://fileshare.example.com")


@patch("specter_observability.testing.requests.get")
def test_assert_health_contract_fails_when_503_body_says_ok(mock_get):
    mock_get.side_effect = [
        _mock_response(
            200,
            {"status": "ok", "service": "fileshare", "environment": "prod"},
        ),
        _mock_response(
            503,
            {
                "status": "ok",
                "service": "fileshare",
                "environment": "prod",
                "checks": {"database": "down"},
            },
        ),
    ]
    with pytest.raises(AssertionError, match="status=degraded"):
        assert_health_contract("https://fileshare.example.com")
