"""The specter_observability CDK construct.

Provisions the CloudWatch side of the Specter099 observability standard
(log group, alarms, per-route throttling, dashboard) for a Lambda + API
Gateway app. See docs/superpowers/specs/2026-07-26-web-app-observability-
standard-design.md for the full design and rationale.
"""

from __future__ import annotations

import typing

import aws_cdk as cdk
from aws_cdk import Duration, RemovalPolicy
from aws_cdk import aws_apigateway as apigw
from aws_cdk import aws_apigatewayv2 as apigwv2
from aws_cdk import aws_cloudwatch as cloudwatch
from aws_cdk import aws_lambda as _lambda
from aws_cdk import aws_logs as logs
from constructs import Construct

DEFAULT_LOG_RETENTION = logs.RetentionDays.ONE_MONTH

DEFAULT_READY_THROTTLE_RATE = 5
DEFAULT_READY_THROTTLE_BURST = 10
DEFAULT_HEALTH_THROTTLE_RATE = 20
DEFAULT_HEALTH_THROTTLE_BURST = 40

HEALTHSTATUS_NAMESPACE = "Specter099/Observability"
HEALTHSTATUS_METRIC_NAME = "HealthStatus"

_HEALTH_ROUTE_KEY = "GET /health"
_READY_ROUTE_KEY = "GET /ready"

# Explicit field maps (not naive snake_case->PascalCase or reliance on
# private jsii internals) for converting an existing CfnStage struct back
# into the raw CloudFormation property dict shape, so it can be merged
# with new entries via add_property_override without corrupting casing.
# Passing a mix of dicts and struct objects to add_property_override does
# NOT go through the normal L2->L1 name translation, so an unconverted
# struct silently serializes with the wrong (camelCase) key casing.
_METHOD_SETTING_FIELD_MAP = {
    "http_method": "HttpMethod",
    "resource_path": "ResourcePath",
    "throttling_burst_limit": "ThrottlingBurstLimit",
    "throttling_rate_limit": "ThrottlingRateLimit",
    "data_trace_enabled": "DataTraceEnabled",
    "logging_level": "LoggingLevel",
    "metrics_enabled": "MetricsEnabled",
    "caching_enabled": "CachingEnabled",
    "cache_ttl_in_seconds": "CacheTtlInSeconds",
    "cache_data_encrypted": "CacheDataEncrypted",
    "require_authorization_for_cache_control": "RequireAuthorizationForCacheControl",
    "unauthorized_cache_control_header_strategy": "UnauthorizedCacheControlHeaderStrategy",
}

_ROUTE_SETTING_FIELD_MAP = {
    "data_trace_enabled": "DataTraceEnabled",
    "detailed_metrics_enabled": "DetailedMetricsEnabled",
    "logging_level": "LoggingLevel",
    "throttling_burst_limit": "ThrottlingBurstLimit",
    "throttling_rate_limit": "ThrottlingRateLimit",
}


def _struct_to_cfn_dict(setting: typing.Any, field_map: dict) -> dict:
    """Convert an existing CfnStage struct (already-set MethodSettings or
    RouteSettings entry) into a plain dict with correct CloudFormation
    (PascalCase) keys, using only its public attributes. `setting` may
    already be a plain dict (one of our own entries on a second pass) --
    passed through unchanged in that case.
    """
    if isinstance(setting, dict):
        return setting
    result = {}
    for attr_name, cfn_name in field_map.items():
        value = getattr(setting, attr_name, None)
        if value is not None:
            result[cfn_name] = value
    return result


class ObservabilityConstruct(Construct):
    """Wires a Lambda + API Gateway app into the Specter099 observability
    standard.

    A single ``compute=`` prop can't work here: rewiring the function's
    logs requires a plain ``aws_lambda.Function`` (to reach its L1 and
    override ``LoggingConfig``), while per-route throttling, the
    access-log group, and the API-side alarms all need a handle on the
    API Gateway resource. ``function`` and ``api`` are therefore taken
    separately.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        service_name: str,
        environment: str,
        function: _lambda.Function,
        api: typing.Union[apigwv2.HttpApi, apigw.RestApi],
        log_retention: logs.RetentionDays = DEFAULT_LOG_RETENTION,
        enable_aggregator_alarm: bool = False,
        ready_throttle_rate: int = DEFAULT_READY_THROTTLE_RATE,
        ready_throttle_burst: int = DEFAULT_READY_THROTTLE_BURST,
        health_throttle_rate: int = DEFAULT_HEALTH_THROTTLE_RATE,
        health_throttle_burst: int = DEFAULT_HEALTH_THROTTLE_BURST,
        alarm_action: typing.Optional[cloudwatch.IAlarmAction] = None,
    ) -> None:
        super().__init__(scope, construct_id)

        if not isinstance(function, _lambda.Function):
            raise TypeError(
                "ObservabilityConstruct requires `function` to be a plain "
                "aws_lambda.Function so it can rewire LoggingConfig via its "
                f"L1 CfnFunction; got {type(function)!r}."
            )
        if not isinstance(api, (apigwv2.HttpApi, apigw.RestApi)):
            raise TypeError(
                "ObservabilityConstruct requires `api` to be an "
                "aws_apigatewayv2.HttpApi or aws_apigateway.RestApi; got "
                f"{type(api)!r}."
            )

        self.service_name = service_name
        self.environment_name = environment

        self.log_group = self._create_and_wire_log_group(function)
        # Set by _configure_throttling: a LogGroup if this app didn't
        # already have its own access-log destination, or None if the
        # app's existing access logging was left untouched (see below).
        self.access_log_group: typing.Optional[logs.LogGroup] = None

        cdk.Tags.of(self).add("observability:managed", "true")
        cdk.Tags.of(self).add("service", service_name)

        self._configure_throttling(
            api,
            ready_rate=ready_throttle_rate,
            ready_burst=ready_throttle_burst,
            health_rate=health_throttle_rate,
            health_burst=health_throttle_burst,
        )

        self.alarms = self._create_alarms(api, alarm_action)
        if enable_aggregator_alarm:
            self.alarms.append(self._create_aggregator_alarm(alarm_action))

        self.dashboard = self._create_dashboard(function, api)

    # -- naming ------------------------------------------------------

    def _log_group_name(self, suffix: str = "") -> str:
        return f"/specter099/{self.service_name}/{self.environment_name}{suffix}"

    # -- log group -----------------------------------------------------

    def _create_and_wire_log_group(self, function: _lambda.Function) -> logs.LogGroup:
        log_group = logs.LogGroup(
            self,
            "LogGroup",
            log_group_name=self._log_group_name(),
            retention=DEFAULT_LOG_RETENTION,
            removal_policy=RemovalPolicy.DESTROY,
        )

        cfn_function = typing.cast(_lambda.CfnFunction, function.node.default_child)
        cfn_function.add_property_override(
            "LoggingConfig.LogGroup", log_group.log_group_name
        )
        cfn_function.add_property_override("LoggingConfig.LogFormat", "JSON")

        # Without this, an app whose execution role is narrower than the
        # AWSLambdaBasicExecutionRole default fails to deliver logs
        # *silently at runtime* — the exact class of failure this
        # construct exists to eliminate.
        if function.role is not None:
            log_group.grant_write(function.role)

        return log_group

    def _create_access_log_group(self) -> logs.LogGroup:
        return logs.LogGroup(
            self,
            "AccessLogGroup",
            log_group_name=self._log_group_name("-access"),
            retention=DEFAULT_LOG_RETENTION,
            removal_policy=RemovalPolicy.DESTROY,
        )

    def _wire_managed_access_log_group(self) -> logs.LogGroup:
        access_log_group = self._create_access_log_group()
        access_log_group.grant_write(
            cdk.aws_iam.ServicePrincipal("apigateway.amazonaws.com")
        )
        return access_log_group

    # -- throttling ------------------------------------------------------

    def _configure_throttling(
        self,
        api,
        *,
        ready_rate: int,
        ready_burst: int,
        health_rate: int,
        health_burst: int,
    ) -> None:
        if isinstance(api, apigwv2.HttpApi):
            self._configure_http_api_throttling(
                api, ready_rate, ready_burst, health_rate, health_burst
            )
        else:
            self._configure_rest_api_throttling(
                api, ready_rate, ready_burst, health_rate, health_burst
            )

    def _configure_http_api_throttling(
        self, api, ready_rate, ready_burst, health_rate, health_burst
    ) -> None:
        stage = api.default_stage
        if stage is None:
            raise ValueError(
                "ObservabilityConstruct requires the HttpApi to have a "
                "default stage (create_default_stage=True, the default) "
                "so per-route throttling can be applied."
            )
        cfn_stage = typing.cast(apigwv2.CfnStage, stage.node.default_child)

        # RouteSettings is a map keyed by route key -- merge, don't
        # replace, so an app that already throttles other routes doesn't
        # lose that configuration when /health and /ready are added.
        existing_routes = cfn_stage.route_settings or {}
        merged_routes = {
            route_key: _struct_to_cfn_dict(setting, _ROUTE_SETTING_FIELD_MAP)
            for route_key, setting in dict(existing_routes).items()
        }
        merged_routes[_READY_ROUTE_KEY] = {
            "ThrottlingRateLimit": ready_rate,
            "ThrottlingBurstLimit": ready_burst,
        }
        merged_routes[_HEALTH_ROUTE_KEY] = {
            "ThrottlingRateLimit": health_rate,
            "ThrottlingBurstLimit": health_burst,
        }
        cfn_stage.add_property_override("RouteSettings", merged_routes)

        # AccessLogSettings is a single destination, not a list -- an app
        # can only have one. If it already configured its own, leave it
        # alone entirely rather than silently redirecting (and
        # downgrading the format of) its existing access logs.
        if cfn_stage.access_log_settings is None:
            self.access_log_group = self._wire_managed_access_log_group()
            cfn_stage.add_property_override(
                "AccessLogSettings.DestinationArn",
                self.access_log_group.log_group_arn,
            )
            cfn_stage.add_property_override(
                "AccessLogSettings.Format",
                '{"requestId":"$context.requestId","routeKey":"$context.routeKey",'
                '"status":"$context.status","integrationLatency":"$context.integrationLatency"}',
            )

    def _configure_rest_api_throttling(
        self, api, ready_rate, ready_burst, health_rate, health_burst
    ) -> None:
        stage = api.deployment_stage
        if stage is None:
            raise ValueError(
                "ObservabilityConstruct requires the RestApi to have a "
                "deployment stage so per-route throttling can be applied."
            )
        cfn_stage = typing.cast(apigw.CfnStage, stage.node.default_child)

        # MethodSettings is a list, not a map -- merge, don't replace, so
        # an app's existing default ("/*", "*") throttle (or any other
        # per-resource entry) survives alongside /health and /ready.
        # Passing existing struct objects straight through
        # add_property_override would serialize them with the wrong
        # (camelCase) key casing, so each is converted explicitly first.
        existing_settings = [
            _struct_to_cfn_dict(setting, _METHOD_SETTING_FIELD_MAP)
            for setting in (cfn_stage.method_settings or [])
        ]
        merged_settings = existing_settings + [
            {
                "ResourcePath": "/ready",
                "HttpMethod": "GET",
                "ThrottlingRateLimit": ready_rate,
                "ThrottlingBurstLimit": ready_burst,
            },
            {
                "ResourcePath": "/health",
                "HttpMethod": "GET",
                "ThrottlingRateLimit": health_rate,
                "ThrottlingBurstLimit": health_burst,
            },
        ]
        cfn_stage.add_property_override("MethodSettings", merged_settings)

        # AccessLogSetting is a single destination, not a list -- if the
        # app already configured its own (as fileshare does, with a
        # richer field set than ours), leave it alone rather than
        # silently downgrading it.
        if cfn_stage.access_log_setting is None:
            self.access_log_group = self._wire_managed_access_log_group()
            cfn_stage.add_property_override(
                "AccessLogSetting.DestinationArn",
                self.access_log_group.log_group_arn,
            )
            cfn_stage.add_property_override(
                "AccessLogSetting.Format",
                '{"requestId":"$context.requestId","resourcePath":"$context.resourcePath",'
                '"status":"$context.status","responseLatency":"$context.responseLatency"}',
            )

    # -- alarms ------------------------------------------------------

    def _api_metric(self, api, metric_name: str, statistic: str) -> cloudwatch.Metric:
        if isinstance(api, apigwv2.HttpApi):
            dimensions = {"ApiId": api.api_id}
        else:
            dimensions = {
                "ApiName": api.rest_api_name,
                "Stage": api.deployment_stage.stage_name,
            }
        return cloudwatch.Metric(
            namespace="AWS/ApiGateway",
            metric_name=metric_name,
            dimensions_map=dimensions,
            statistic=statistic,
            period=Duration.minutes(1),
        )

    def _create_alarms(
        self, api, alarm_action: typing.Optional[cloudwatch.IAlarmAction]
    ) -> list:
        error_metric_name = "5xx" if isinstance(api, apigwv2.HttpApi) else "5XXError"
        error_alarm = cloudwatch.Alarm(
            self,
            "ServerErrorAlarm",
            alarm_name=f"{self.service_name}-{self.environment_name}-5xx",
            metric=self._api_metric(api, error_metric_name, statistic="Sum"),
            threshold=1,
            evaluation_periods=1,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )
        latency_metric_name = "Latency" if isinstance(api, apigwv2.HttpApi) else "Latency"
        latency_alarm = cloudwatch.Alarm(
            self,
            "P99LatencyAlarm",
            alarm_name=f"{self.service_name}-{self.environment_name}-p99-latency",
            metric=self._api_metric(api, latency_metric_name, statistic="p99"),
            threshold=3000,
            evaluation_periods=3,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )

        alarms = [error_alarm, latency_alarm]
        if alarm_action is not None:
            for alarm in alarms:
                alarm.add_alarm_action(alarm_action)
        return alarms

    def _create_aggregator_alarm(
        self, alarm_action: typing.Optional[cloudwatch.IAlarmAction]
    ) -> cloudwatch.Alarm:
        metric = cloudwatch.Metric(
            namespace=HEALTHSTATUS_NAMESPACE,
            metric_name=HEALTHSTATUS_METRIC_NAME,
            dimensions_map={
                "service": self.service_name,
                "environment": self.environment_name,
            },
            statistic="Minimum",
            period=Duration.minutes(2),
        )
        alarm = cloudwatch.Alarm(
            self,
            "AggregatorHealthAlarm",
            alarm_name=f"{self.service_name}-{self.environment_name}-aggregator-health",
            metric=metric,
            threshold=1,
            evaluation_periods=3,
            comparison_operator=cloudwatch.ComparisonOperator.LESS_THAN_THRESHOLD,
            # Aggregator downtime is the dead-man's-switch's job to
            # surface, not a reason to redden every app's alarm at once.
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )
        if alarm_action is not None:
            alarm.add_alarm_action(alarm_action)
        return alarm

    # -- dashboard ------------------------------------------------------

    def _create_dashboard(self, function: _lambda.Function, api) -> cloudwatch.Dashboard:
        dashboard = cloudwatch.Dashboard(
            self,
            "Dashboard",
            dashboard_name=f"{self.service_name}-{self.environment_name}",
        )
        dashboard.add_widgets(
            cloudwatch.GraphWidget(
                title="API errors",
                left=[
                    self._api_metric(
                        api,
                        "5xx" if isinstance(api, apigwv2.HttpApi) else "5XXError",
                        statistic="Sum",
                    ),
                    self._api_metric(
                        api,
                        "4xx" if isinstance(api, apigwv2.HttpApi) else "4XXError",
                        statistic="Sum",
                    ),
                ],
            ),
            cloudwatch.GraphWidget(
                title="API latency (p99)",
                left=[self._api_metric(api, "Latency", statistic="p99")],
            ),
            cloudwatch.GraphWidget(
                title="Lambda invocations / errors",
                left=[function.metric_invocations(), function.metric_errors()],
            ),
            cloudwatch.GraphWidget(
                title="Lambda duration (p99)",
                left=[function.metric_duration(statistic="p99")],
            ),
        )
        return dashboard
