# Specter099 Web App Observability Standard — Design

Status: approved (Fable advisor sign-off, 3 revision rounds)
Date: 2026-07-26
Owner: brianlauer

## Problem

Across the Specter099 GitHub org, web-app-style repos have grown independent,
inconsistent monitoring:

| Repo | Stack | Health endpoint | Observability |
|---|---|---|---|
| claude-dashboard | FastAPI on Lambda + API Gateway v2 (HTTP + WebSocket) | none | CloudWatch alarms/dashboard (API GW 5xx, latency) |
| fileshare | Lambda + API Gateway (REST), S3/CloudFront, DynamoDB | none | CloudWatch dashboard + alarms |
| yopass | Go (net/http/gorilla), ECS-style deploy | `/health` (liveness), `/ready` (checks backend) | Prometheus client, not CloudWatch |
| bitwarden-cdk | Off-the-shelf Bitwarden, single EC2 + Docker Compose | none | Partial: CDK sets up log groups, no app metrics |
| claude-code-web-agent-on-bedrock-agentcore | FastAPI on Bedrock AgentCore + Amplify frontend | `/ping` | X-Ray IAM grants, `logging.basicConfig` |

No two apps agree on a health-check path, response shape, or logging format,
and only two have real dashboards. There is no cross-repo view of "are my
apps up right now" — checking status means visiting each repo/console
individually.

## Goals

- One consistent liveness/readiness contract every web app implements.
- One reusable CDK construct that provisions the CloudWatch side (log
  groups, alarms, dashboards) for any app, regardless of compute type.
- One central service that polls every app's health contract and gives a
  single aggregate view + alerting, without requiring push/outbound code in
  each app.
- Retrofit the 5 existing web apps onto the standard; make it the default
  for anything built after.

## Non-goals

- Replacing yopass's internal Prometheus metrics (kept for its own use;
  only the external JSON shape is standardized).
- Building a custom app-level health check into bitwarden-cdk — it runs
  off-the-shelf Bitwarden on a single EC2 instance with no app code of
  ours. It's covered by infra-level EC2/Docker monitoring (CloudWatch
  agent + the existing `bitwarden-status` skill), not this contract.
- A general-purpose APM/tracing platform. Alarms and a status dashboard are
  in scope; distributed tracing beyond what Lambda Powertools/X-Ray gives
  for free is not.
- WebSocket routes. claude-dashboard's WebSocket API is not probed by this
  contract — only its HTTP surface is. Known gap, acceptable at this
  scale; revisit if WebSocket-specific outages become a recurring problem.

## Architecture

Three pieces, built in this order because each depends on the last:

```
1. cdk-observability-construct  (this repo)
   - The health/readiness contract every app implements.
   - A CDK construct (`specter_observability`) that wraps an app's compute
     (Lambda+API GW today; ECS+ALB documented as a follow-on) and
     provisions: log group, alarms, per-app dashboard, standard tags.
   - Per-language logging guidance (Powertools for Python, structured
     JSON/slog for Go).

2. observability-aggregator  (separate repo, built second)
   - EventBridge (rate: 2 min) -> Lambda polls every app's /health and
     /ready from a static registry, concurrently, ~5s timeout per app so
     the poller's own Lambda timeout comfortably covers 10+ apps ->
     DynamoDB (latest status + TTL'd history) -> EMF HealthStatus metric
     per app (see the CDK construct section for the metric contract) ->
     aggregate CloudWatch dashboard -> alarm after 3 consecutive failures
     (~6 min at a 2-min rate) -> SNS -> email.
   - DynamoDB table: fully re-derivable data (it's a cache of the last N
     polls, not a system of record), so on-demand billing, no PITR/backup,
     RemovalPolicy.DESTROY, and a 30-day TTL on history items — all
     intentional, not an oversight to flag in a later review. Explicit
     table name (not CDK-auto-generated):
     `observability-health-451645558365-us-east-1-an`.
   - Aggregator Lambda IAM: least-privilege is smaller than the polling
     description implies. It needs DynamoDB read/write scoped to that one
     table's ARN, and its own log group — nothing else. `HealthStatus` is
     emitted via EMF (structured stdout the CloudWatch Logs pipeline
     parses into a metric), so no `cloudwatch:PutMetricData` grant is
     needed; SNS publish is performed by the CloudWatch alarm action, not
     by the Lambda, so no `sns:Publish` grant is needed either. The
     function runs outside a VPC (it only needs public-internet egress to
     poll each app's public endpoint) — stated explicitly so nobody later
     drops it into a VPC without a NAT gateway and silently breaks every
     poll.
   - Dead-man's-switch: a separate alarm on the aggregator's own heartbeat
     metric (e.g. incremented once per successful EventBridge-triggered
     run) with `treat_missing_data=BREACHING`, notifying via an SNS topic
     that does not depend on any aggregator-owned resource being healthy
     to deliver the notification.

3. Retrofit  (rolling, one PR per repo, after 1 exists)
   - fileshare, claude-dashboard, yopass — each adopts the contract +
     construct + registers with the aggregator.
   - claude-code-web-agent-on-bedrock-agentcore — **feasibility unverified**.
     Bedrock AgentCore's invoke path is typically IAM/SigV4-authenticated,
     not a plain public HTTPS route; whether this app can expose an
     unauthenticated `/health`/`/ready` the way the other three can is an
     open question, not an assumption. Must be verified against that
     repo's actual CDK/auth setup before `observability-aggregator`'s
     "plain GET, no credentials" design freezes. If it can't, the options
     are (a) a small separate publicly-reachable health route decoupled
     from the IAM-authenticated agent-invoke surface, or (b) treat this
     app as a documented exception alongside bitwarden-cdk. Do not build
     the aggregator assuming (a) works without confirming it first.
   - bitwarden-cdk — explicitly out of scope for the app contract (see
     Non-goals).
```

This repo (`cdk-observability-construct`) is sub-project 1. The aggregator
and the retrofits are separate specs/PRs that build on the contract defined
here.

## The health contract

Every app implements two routes:

```
GET /health   — liveness only. No dependency checks. Must respond <100ms.
                Always 200 if the process can respond at all — never 503.
                This is what load balancers / target groups should point at.

200 OK
{
  "status": "ok",
  "service": "fileshare",
  "version": "1.4.2",
  "git_sha": "a1b2c3d",
  "environment": "prod",
  "uptime_seconds": 48213
}
```

`uptime_seconds` is optional and, on Lambda, means "seconds since this
execution environment was created" — it resets on every cold start/recycle
and is near-meaningless as a proxy for "how long has this app been up."
It's still useful for container/EC2-hosted apps (yopass) where it means
what it sounds like. Don't alarm on it; it's informational only.

```
GET /ready    — readiness. Checks real dependencies (DB, S3, downstream
                APIs). Independent of /health so a dependency outage
                doesn't take the app out of the load balancer, only out of
                "ready to serve".

200 OK / 503 Service Unavailable
{
  "status": "ok",              // or "degraded"
  "service": "fileshare",
  "version": "1.4.2",
  "checks": {
    "database": "ok",
    "s3": "ok"
  }
}
```

Both routes are public/unauthenticated and excluded from any app-level auth
middleware — the payload carries no secrets, and the aggregator (and any
external uptime monitor) needs to reach them with a plain GET.

Pointing the load balancer / API Gateway health check at `/health` (rather
than `/ready`) is a deliberate choice, not an oversight: these are
single-instance personal apps, so ejecting the only target because a
downstream dependency blipped makes an outage worse, not better. `/ready`
is for the aggregator and on-call triage, not for taking the app out of
rotation.

Version/git SHA is injected at deploy time by CI (`APP_VERSION` env var set
from `git rev-parse --short HEAD`), not baked in at CDK synth — it reflects
what's actually running, independent of how the CDK app was invoked.

**`/ready` cost and disclosure controls.** Unlike `/health`, `/ready` does
real work (DB query, S3 call, downstream API call) on every hit, and it's
public — an unauthenticated caller can loop it and run up your Lambda
invocations and dependency calls for free. Two mitigations are required,
not optional:

- Each app caches its own readiness result in-process for ~10s, so probe
  cost is bounded regardless of request rate. (Caveat: on Lambda this
  cache is per-execution-environment, so it doesn't help much against a
  flood that spreads across many concurrent environments — throttling
  below is the real control.)
- API Gateway throttling is applied **per route, with different
  defaults** — this distinction matters and was not in the original
  draft: `/ready` gets a conservative default (5 req/s, burst 10) since
  it does real dependency work per call; `/health` gets a much higher
  default (e.g. 20 req/s, burst 40) since it's O(1) by design and, more
  importantly, is what the aggregator polls to decide "is this app up" —
  throttling it as tightly as `/ready` would let anyone trip a false
  "unhealthy" reading by generating a burst of ordinary traffic, handing
  an attacker a cheap trigger for the paging path. Both are overridable
  per app. As defense in depth, `observability-aggregator`'s spec must
  treat an HTTP 429 from either route as "throttled" and exclude it from
  the consecutive-failure count, rather than counting it as a failed
  health check. Excluding 429 from the failure count has its own downside
  worth naming: a sustained flood that keeps an app's `/health` throttled
  would also suppress detection of a *real* concurrent outage, since API
  Gateway returns 429 regardless of backend health. The aggregator must
  not exclude 429 indefinitely and silently — persistent 429 across
  several consecutive polls should surface as its own "unobservable"
  status on the dashboard rather than simply not counting toward failure,
  so a masked outage is still visible somewhere.

On disclosure: `version`/`git_sha` are mild fingerprinting, acceptable for
internal apps. The one case where this is non-theoretical is yopass — an
open-source product where the version string maps directly to public CVE
databases. `version` and `git_sha` are therefore **optional** fields in the
contract; an app may omit them from the public payload if version
disclosure is a real risk for that app; when omitted, they belong in the
CloudWatch Logs record for that request instead of the public shape. Per-
dependency check *names* (`"database"`, `"s3"`) are minor architecture
disclosure but low value to an attacker and stay required.

## The CDK construct (`specter_observability`)

Importable as a package (installed via
`pip install git+https://github.com/Specter099/cdk-observability-construct.git`),
used from each app's own CDK stack:

```python
from specter_observability import ObservabilityConstruct

ObservabilityConstruct(
    self, "Observability",
    service_name="fileshare",
    environment="prod",
    function=self.handler_fn,   # aws_lambda.Function — for logs + Lambda-side alarms
    api=self.http_api,          # HttpApi/RestApi — for throttling, access logs, API-side alarms
)
```

A single `compute=` prop cannot work here: the log-group fix below requires a
plain `aws_lambda.Function` to reach its L1 and override `LoggingConfig`,
while per-route throttling, the access-log group, and the 5xx/p99 alarms all
need a handle on the API Gateway resource — a `Function` doesn't expose one
and an `HttpApi`/`RestApi` isn't a `Function`. The constructor therefore
takes both explicitly for the Lambda+API Gateway compute type; a future
ECS+ALB variant takes its own equivalent pair (e.g. `service=`/`load_balancer=`).

Given `function` and `api`, it provisions:

- A CloudWatch Log Group named `/specter099/{service_name}/{environment}`,
  retention 30 days by default, `RemovalPolicy.DESTROY` (application logs
  are not backed up — they're operational data, not a system of record;
  anything worth keeping longer belongs in a metric or an alarm history).
  This deliberately deviates from the org's `{purpose}-{account-id}-
  {region}-an` S3 bucket-naming convention — that convention is S3-shaped
  (global bucket namespace); `/specter099/...` is the CloudWatch Logs
  convention and the two are not meant to match.
- **The construct must point the function's own logs at this group** — it
  is not enough to create the group and leave the Lambda's default
  `/aws/lambda/<function-name>` group (never-expiring retention) as the
  de facto destination. Since the documented usage passes in a `Function`
  the caller already built (`function=self.handler_fn`), the construct
  cannot rely on a constructor-time `log_group=` prop — that only works
  if the LogGroup exists *before* the Function is created, which inverts
  the one-call usage pattern this construct is for. Instead, the
  construct creates the LogGroup, then reaches into the passed Function's
  L1 (`function.node.default_child`, a `CfnFunction`) and sets its
  `LoggingConfig.LogGroup` property directly via `add_property_override`
  — this works identically whether the Function was just built or already
  existed, and requires no change to how callers construct their stack.
  If `function` isn't a plain `aws_lambda.Function` (or equivalent with an
  accessible L1), construct synthesis fails with a clear error naming
  what was expected, rather than silently leaving logs on the default
  group. Without this, apps end up with two log groups —
  the managed one (empty) and the auto-created one (unmanaged,
  unretained) — the exact inconsistency this project exists to remove.
  The construct also grants the function's execution role write access to
  the new log group (`log_group.grant_write(function.role)`) — CDK's
  default `AWSLambdaBasicExecutionRole` covers any log group so most apps
  won't notice, but an app with a custom, narrowly-scoped role would
  otherwise fail *silently at runtime* (log delivery just stops), which is
  exactly the failure mode this project exists to eliminate. API Gateway
  access logs get the same treatment: wired to a
  `/specter099/{service_name}/{environment}-access` group with the same
  retention/removal policy, not left on API Gateway's default.
- Alarms: 5xx error rate and p99 latency on the compute's own metrics.
  These are created unconditionally.
- An **optional** alarm (`enable_aggregator_alarm: bool = False`) wired to
  the per-app `HealthStatus` custom metric that `observability-aggregator`
  will emit once it exists (see Architecture, item 2, for the metric
  contract). It defaults to off because every app in the retrofit order
  adopts this construct *before* the aggregator exists — an alarm against
  a metric nothing is emitting yet would sit `INSUFFICIENT_DATA` (or
  flap red under `treat_missing_data=BREACHING`) for every app from day
  one. An app flips this on once it's registered in the aggregator's
  registry and the metric is confirmed flowing. When enabled, this alarm
  uses `treat_missing_data=NOT_BREACHING`: if the aggregator itself is
  having a bad day and stops emitting the metric, that's the aggregator's
  own dead-man's-switch's job to surface (see Architecture, item 2), not a
  reason to redden every single app's per-app alarm at once.

  **Ownership boundary, to avoid duplicate paging:** this construct-level
  alarm is the *only* place a per-app "this specific app is unhealthy"
  alarm lives, and it's opt-in per app. `observability-aggregator`'s own
  "alarm after 3 consecutive failures" (Architecture, item 2) is an
  **aggregate-level** alarm — it and the dead-man's-switch are the only
  alarms the aggregator repo owns. Both may fire notifications for the
  same outage if an app has opted into its own alarm — that's honest, not
  eliminated: they have different owners (the app's own SNS topic vs. the
  aggregator's), and at personal/single-operator scale both likely land in
  the same inbox regardless. The aggregate alarm's real purpose is
  covering apps that *haven't* opted into their own per-app alarm yet, not
  deduplication.
- Per-route API Gateway request throttling on `/health` and `/ready`, with
  the different defaults specified in the health contract section above.
- A per-app CloudWatch Dashboard, generalizing the pattern already used by
  claude-dashboard's and fileshare's own `monitoring_stack.py`.
- Standard resource tags (`observability:managed=true`,
  `service={service_name}`) for cost/ops visibility. (Not used for
  aggregator discovery — that's a static registry, see the aggregator
  spec.)

**The `HealthStatus` metric contract** (defined here, in the contract's
source-of-truth repo, even though `observability-aggregator` is the thing
that emits it): namespace `Specter099/Observability`, metric name
`HealthStatus`, dimensions `service` and `environment`, value `1` (healthy)
or `0` (unhealthy), emitted via EMF from the aggregator's polling Lambda
(log-based, not a direct `PutMetricData` call — see Architecture, item 2).

Compute-type support:

- **Lambda + API Gateway** — full support in v1 (covers claude-dashboard,
  fileshare, claude-code-web-agent-on-bedrock-agentcore).
- **ECS + ALB** — documented extension point for yopass; not required for
  v1 since yopass already has working `/health`/`/ready` and only needs
  its CDK stack wired to this construct's log-group/alarm/dashboard
  provisioning once that variant lands.
- **EC2** — explicitly not built; bitwarden-cdk is out of scope (see
  Non-goals).

The construct does not write application code. Each app still implements
`/health`/`/ready` itself, using the per-language logging convention below.

## Versioning

This repo ships tagged semver releases (`v1.0.0`, `v1.1.0`, ...). Consuming
apps pin their install to a tag, never to a branch HEAD:

```
pip install git+https://github.com/Specter099/cdk-observability-construct.git@v1.0.0
```

An untagged install (`...git.git` with no `@ref`) tracks `main`, meaning a
breaking construct change would silently propagate to every consuming
stack on its next `cdk deploy` — the single biggest "can the next engineer
safely change this" risk in the design otherwise. Breaking changes bump
the major version; each consuming repo upgrades its pin deliberately, in
its own PR.

## Per-language logging convention

The construct only owns the CDK/infra side. Application-level structured
logging differs by language and is a convention, not enforced code:

- **Python** (claude-dashboard, fileshare, claude-code-web-agent-on-bedrock-agentcore):
  [AWS Lambda Powertools](https://docs.powertools.aws.dev/lambda/python/)
  `Logger`/`Metrics`/`Tracer`, service name matching `service_name` passed
  to the construct.

  ```python
  from aws_lambda_powertools import Logger, Metrics, Tracer

  logger = Logger(service="fileshare")
  metrics = Metrics(namespace="Specter099", service="fileshare")
  tracer = Tracer(service="fileshare")
  ```

- **Go** (yopass): structured JSON to stdout (`log/slog` with a JSON
  handler), captured by the ECS `awslogs` log driver. Field names must
  match the Python convention (`service`, `version`, `level`, `message`,
  `trace_id`) so both land in CloudWatch Logs Insights queryable the same
  way.

## Error handling / operational behavior

- `/health` never calls a dependency. A dependency outage must not make the
  load balancer pull a perfectly-alive process out of rotation.
- `/ready` failures return 503 with which check(s) failed in the body, so
  on-call can triage from the aggregator's last-polled payload without
  re-querying the app directly.
- The construct's alarms fire to whatever SNS topic the consuming app
  wires in (out of scope for this repo to own — each app's stack owns its
  own alerting destination). The aggregator (sub-project 2) owns the
  cross-app alarm and SNS -> email notification.

## Testing

- CDK-assertions unit tests verifying the construct synths the expected
  Log Group, Alarms, and Dashboard resources for the Lambda+API Gateway
  compute type.
- A snapshot/property test asserting resource naming matches the
  `/specter099/{service}/{environment}` convention for arbitrary
  service/environment inputs.
- A test asserting the construct actually rewires the compute's log
  destination (not just that a `LogGroup` resource exists) — this is the
  specific bug class flagged in review; a test that only checks "a log
  group was created" would pass even with the bug present.
- The contract ships as more than prose: a JSON Schema for the `/health`
  and `/ready` payloads, plus a small reusable pytest helper
  (`assert_health_contract(base_url)`) that each retrofit PR runs against
  its own running app to prove compliance instead of eyeballing it.
- No integration tests against a live AWS account in this repo — that's
  covered per-consuming-app once retrofitted.

## Open follow-ups (tracked, not blocking this repo)

- `observability-aggregator` repo: design + build after this construct
  ships.
- ECS + ALB compute-type support in this construct: needed before the
  yopass retrofit.
- Verify claude-code-web-agent-on-bedrock-agentcore can expose an
  unauthenticated `/health`/`/ready` before the aggregator's polling model
  is finalized (see Architecture, item 3).
- Retrofit PRs for fileshare, claude-dashboard,
  claude-code-web-agent-on-bedrock-agentcore (pending the verification
  above), yopass.
