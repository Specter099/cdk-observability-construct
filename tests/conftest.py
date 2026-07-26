import aws_cdk as cdk
import pytest
from aws_cdk import aws_apigateway as apigw
from aws_cdk import aws_apigatewayv2 as apigwv2
from aws_cdk import aws_apigatewayv2_integrations as apigwv2_int
from aws_cdk import aws_lambda as _lambda


def _make_function(stack: cdk.Stack, construct_id: str = "Fn") -> _lambda.Function:
    return _lambda.Function(
        stack,
        construct_id,
        runtime=_lambda.Runtime.PYTHON_3_12,
        handler="app.handler",
        code=_lambda.Code.from_inline(
            "def handler(event, context):\n    return {'statusCode': 200}\n"
        ),
    )


@pytest.fixture
def http_api_stack():
    app = cdk.App()
    stack = cdk.Stack(app, "TestHttpApiStack")
    function = _make_function(stack)
    api = apigwv2.HttpApi(
        stack,
        "Api",
        default_integration=apigwv2_int.HttpLambdaIntegration("Integration", function),
    )
    return stack, function, api


@pytest.fixture
def rest_api_stack():
    app = cdk.App()
    stack = cdk.Stack(app, "TestRestApiStack")
    function = _make_function(stack)
    api = apigw.LambdaRestApi(stack, "Api", handler=function, proxy=True)
    return stack, function, api


@pytest.fixture
def rest_api_stack_with_existing_stage_config():
    """Mirrors a real app (e.g. fileshare) that already configures
    stage-wide throttling and its own access-log destination/format
    before ObservabilityConstruct ever runs.
    """
    from aws_cdk import aws_logs as logs

    app = cdk.App()
    stack = cdk.Stack(app, "TestRestApiExistingConfigStack")
    function = _make_function(stack)
    existing_access_log_group = logs.LogGroup(stack, "ExistingAccessLogs")
    api = apigw.LambdaRestApi(
        stack,
        "Api",
        handler=function,
        proxy=True,
        deploy_options=apigw.StageOptions(
            stage_name="prod",
            throttling_rate_limit=100,
            throttling_burst_limit=200,
            access_log_destination=apigw.LogGroupLogDestination(
                existing_access_log_group
            ),
            access_log_format=apigw.AccessLogFormat.json_with_standard_fields(
                caller=True,
                http_method=True,
                ip=True,
                protocol=True,
                request_time=True,
                resource_path=True,
                response_length=True,
                status=True,
                user=True,
            ),
        ),
    )
    return stack, function, api, existing_access_log_group
