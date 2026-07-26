"""JSON Schema + a reusable pytest helper for the /health and /ready
contract, so a retrofit PR can prove compliance instead of eyeballing it.
"""

from __future__ import annotations

import typing

import jsonschema
import requests

HEALTH_SCHEMA: dict = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "Specter099 /health response",
    "type": "object",
    "required": ["status", "service", "environment"],
    "properties": {
        "status": {"const": "ok"},
        "service": {"type": "string", "minLength": 1},
        "version": {"type": "string"},
        "git_sha": {"type": "string"},
        "environment": {"type": "string", "minLength": 1},
        "uptime_seconds": {"type": "number", "minimum": 0},
    },
    "additionalProperties": False,
}

READY_SCHEMA: dict = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "Specter099 /ready response",
    "type": "object",
    "required": ["status", "service", "environment", "checks"],
    "properties": {
        "status": {"enum": ["ok", "degraded"]},
        "service": {"type": "string", "minLength": 1},
        "version": {"type": "string"},
        "git_sha": {"type": "string"},
        "environment": {"type": "string", "minLength": 1},
        "checks": {
            "type": "object",
            "additionalProperties": {"enum": ["ok", "degraded", "down"]},
        },
    },
    "additionalProperties": False,
}


def assert_health_contract(base_url: str, *, timeout: float = 5.0) -> None:
    """Assert that an app at `base_url` implements the /health + /ready
    contract from the observability standard design doc.

    Raises AssertionError with a message identifying which part of the
    contract failed. Intended to be called from a retrofit PR's own test
    suite, e.g.:

        def test_health_contract():
            assert_health_contract("https://fileshare.example.com")
    """
    _assert_health(base_url.rstrip("/"), timeout)
    _assert_ready(base_url.rstrip("/"), timeout)


def _assert_health(base_url: str, timeout: float) -> None:
    response = requests.get(f"{base_url}/health", timeout=timeout)
    assert response.status_code == 200, (
        f"/health must always return 200 (liveness only, never checks "
        f"dependencies); got {response.status_code}"
    )
    _validate(response.json(), HEALTH_SCHEMA, "/health")


def _assert_ready(base_url: str, timeout: float) -> None:
    response = requests.get(f"{base_url}/ready", timeout=timeout)
    assert response.status_code in (200, 503), (
        f"/ready must return 200 (ready) or 503 (degraded); got "
        f"{response.status_code}"
    )
    body = response.json()
    _validate(body, READY_SCHEMA, "/ready")
    if response.status_code == 200:
        assert body["status"] == "ok", "/ready 200 responses must have status=ok"
    else:
        assert body["status"] == "degraded", (
            "/ready 503 responses must have status=degraded"
        )


def _validate(payload: typing.Any, schema: dict, route: str) -> None:
    try:
        jsonschema.validate(payload, schema)
    except jsonschema.ValidationError as exc:
        raise AssertionError(f"{route} payload violates the contract: {exc.message}") from exc
