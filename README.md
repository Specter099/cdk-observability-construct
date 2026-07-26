# cdk-observability-construct

Shared AWS CDK Python construct for the Specter099 web-app observability
standard: a consistent `/health` + `/ready` contract, CloudWatch log group
wiring, alarms, per-route throttling, and a per-app dashboard for Lambda +
API Gateway apps.

See
[docs/superpowers/specs/2026-07-26-web-app-observability-standard-design.md](docs/superpowers/specs/2026-07-26-web-app-observability-standard-design.md)
for the full design, rationale, and the cross-repo strategy this repo is
part of (a central `observability-aggregator` service and per-app
retrofits are separate, later sub-projects).

## Install

Pin to a tagged release — an untagged `git+https` install tracks `main`,
so a breaking change would silently propagate to every consuming stack's
next `cdk deploy`:

```
pip install git+https://github.com/Specter099/cdk-observability-construct.git@v1.0.0
```

## Usage

Your app implements `GET /health` (liveness) and `GET /ready` (readiness)
per the contract in the spec doc, then wires the construct into its own
CDK stack:

```python
from specter_observability import ObservabilityConstruct

ObservabilityConstruct(
    self, "Observability",
    service_name="fileshare",
    environment="prod",
    function=self.handler_fn,   # aws_lambda.Function
    api=self.http_api,          # aws_apigatewayv2.HttpApi or aws_apigateway.RestApi
)
```

This provisions, for that app:

- A CloudWatch Log Group (`/specter099/{service_name}/{environment}`) with
  the function's logs actually redirected into it (not left on the
  Lambda-default, never-expiring group).
- An access-log group for the API Gateway stage.
- Per-route throttling on `/health` and `/ready` with different defaults
  (see the spec — `/health` is throttled generously since it's what an
  aggregator polls to determine "is this app up").
- 5xx-rate and p99-latency alarms.
- An opt-in per-app alarm (`enable_aggregator_alarm=True`) once this app
  is registered with `observability-aggregator`.
- A per-app CloudWatch Dashboard.
- Standard tags (`observability:managed=true`, `service={service_name}`).

## Testing your app's contract compliance

```python
from specter_observability.testing import assert_health_contract

def test_health_contract():
    assert_health_contract("https://fileshare.example.com")
```

Validates both `/health` and `/ready` responses against the JSON Schemas
in `specter_observability/testing.py`.

## Development

```
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
pytest
```
