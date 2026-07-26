import pytest
from aws_cdk.assertions import Match, Template

from specter_observability import ObservabilityConstruct


class NotAFunction:
    """Stands in for a construct that isn't a plain aws_lambda.Function."""


def test_rejects_non_function_compute(http_api_stack):
    stack, _function, api = http_api_stack
    with pytest.raises(TypeError, match="plain aws_lambda.Function"):
        ObservabilityConstruct(
            stack,
            "Observability",
            service_name="fileshare",
            environment="prod",
            function=NotAFunction(),
            api=api,
        )


def test_rejects_unsupported_api_type(http_api_stack):
    stack, function, _api = http_api_stack
    with pytest.raises(TypeError, match="HttpApi or aws_apigateway.RestApi"):
        ObservabilityConstruct(
            stack,
            "Observability",
            service_name="fileshare",
            environment="prod",
            function=function,
            api=object(),
        )


def test_creates_log_group_with_standard_name_and_lifecycle(http_api_stack):
    stack, function, api = http_api_stack
    ObservabilityConstruct(
        stack,
        "Observability",
        service_name="fileshare",
        environment="prod",
        function=function,
        api=api,
    )
    template = Template.from_stack(stack)
    template.has_resource_properties(
        "AWS::Logs::LogGroup",
        {
            "LogGroupName": "/specter099/fileshare/prod",
            "RetentionInDays": 30,
        },
    )
    template.has_resource(
        "AWS::Logs::LogGroup",
        {
            "Properties": Match.object_like({"LogGroupName": "/specter099/fileshare/prod"}),
            "DeletionPolicy": "Delete",
        },
    )


def test_creates_access_log_group(http_api_stack):
    stack, function, api = http_api_stack
    ObservabilityConstruct(
        stack,
        "Observability",
        service_name="fileshare",
        environment="prod",
        function=function,
        api=api,
    )
    template = Template.from_stack(stack)
    template.has_resource_properties(
        "AWS::Logs::LogGroup",
        {"LogGroupName": "/specter099/fileshare/prod-access"},
    )


@pytest.mark.parametrize(
    ("service_name", "environment"),
    [
        ("fileshare", "prod"),
        ("claude-dashboard", "staging"),
        ("a", "b"),
        ("claude-code-web-agent-on-bedrock-agentcore", "prod"),
    ],
)
def test_log_group_naming_convention(http_api_stack, service_name, environment):
    stack, function, api = http_api_stack
    ObservabilityConstruct(
        stack,
        "Observability",
        service_name=service_name,
        environment=environment,
        function=function,
        api=api,
    )
    template = Template.from_stack(stack)
    template.has_resource_properties(
        "AWS::Logs::LogGroup",
        {"LogGroupName": f"/specter099/{service_name}/{environment}"},
    )


def test_creates_unconditional_alarms(http_api_stack):
    stack, function, api = http_api_stack
    construct = ObservabilityConstruct(
        stack,
        "Observability",
        service_name="fileshare",
        environment="prod",
        function=function,
        api=api,
    )
    assert len(construct.alarms) == 2
    template = Template.from_stack(stack)
    template.resource_count_is("AWS::CloudWatch::Alarm", 2)


def test_aggregator_alarm_is_opt_in(http_api_stack):
    stack, function, api = http_api_stack
    construct = ObservabilityConstruct(
        stack,
        "Observability",
        service_name="fileshare",
        environment="prod",
        function=function,
        api=api,
        enable_aggregator_alarm=True,
    )
    assert len(construct.alarms) == 3
    template = Template.from_stack(stack)
    template.resource_count_is("AWS::CloudWatch::Alarm", 3)
    template.has_resource_properties(
        "AWS::CloudWatch::Alarm",
        {
            "Namespace": "Specter099/Observability",
            "MetricName": "HealthStatus",
            "TreatMissingData": "notBreaching",
        },
    )


def test_creates_dashboard(http_api_stack):
    stack, function, api = http_api_stack
    ObservabilityConstruct(
        stack,
        "Observability",
        service_name="fileshare",
        environment="prod",
        function=function,
        api=api,
    )
    template = Template.from_stack(stack)
    template.has_resource_properties(
        "AWS::CloudWatch::Dashboard", {"DashboardName": "fileshare-prod"}
    )


def test_http_api_per_route_throttling(http_api_stack):
    stack, function, api = http_api_stack
    ObservabilityConstruct(
        stack,
        "Observability",
        service_name="fileshare",
        environment="prod",
        function=function,
        api=api,
    )
    template = Template.from_stack(stack)
    template.has_resource_properties(
        "AWS::ApiGatewayV2::Stage",
        {
            "RouteSettings": {
                "GET /ready": {
                    "ThrottlingRateLimit": 5,
                    "ThrottlingBurstLimit": 10,
                },
                "GET /health": {
                    "ThrottlingRateLimit": 20,
                    "ThrottlingBurstLimit": 40,
                },
            }
        },
    )


def test_standard_tags_applied(http_api_stack):
    stack, function, api = http_api_stack
    ObservabilityConstruct(
        stack,
        "Observability",
        service_name="fileshare",
        environment="prod",
        function=function,
        api=api,
    )
    template = Template.from_stack(stack)
    template.has_resource_properties(
        "AWS::Logs::LogGroup",
        {
            "Tags": Match.array_with(
                [
                    {"Key": "observability:managed", "Value": "true"},
                    {"Key": "service", "Value": "fileshare"},
                ]
            )
        },
    )


def test_rest_api_supported_end_to_end(rest_api_stack):
    stack, function, api = rest_api_stack
    construct = ObservabilityConstruct(
        stack,
        "Observability",
        service_name="fileshare",
        environment="prod",
        function=function,
        api=api,
    )
    assert len(construct.alarms) == 2
    template = Template.from_stack(stack)
    template.has_resource_properties(
        "AWS::Logs::LogGroup",
        {"LogGroupName": "/specter099/fileshare/prod"},
    )
    template.has_resource_properties(
        "AWS::ApiGateway::Stage",
        {
            "MethodSettings": Match.array_with(
                [
                    Match.object_like(
                        {"ResourcePath": "/ready", "HttpMethod": "GET"}
                    ),
                    Match.object_like(
                        {"ResourcePath": "/health", "HttpMethod": "GET"}
                    ),
                ]
            )
        },
    )
