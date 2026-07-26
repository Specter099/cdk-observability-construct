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
