"""Regression tests for the additive-not-destructive requirement: an app
that already configures stage-wide throttling and its own access logging
(like fileshare) must keep that configuration when ObservabilityConstruct
adds /health and /ready. A naive add_property_override("MethodSettings",
[...]) / ("AccessLogSetting", ...) would silently wipe out an existing
app's settings for every other route -- this is exactly the class of
regression the "additive" retrofit decision was meant to prevent.
"""

from aws_cdk.assertions import Match, Template

from specter_observability import ObservabilityConstruct


def test_preserves_existing_default_throttle_alongside_new_routes(
    rest_api_stack_with_existing_stage_config,
):
    stack, function, api, _existing_access_log_group = (
        rest_api_stack_with_existing_stage_config
    )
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
        "AWS::ApiGateway::Stage",
        {
            "MethodSettings": Match.array_with(
                [
                    # The app's pre-existing default ("/*", "*") throttle
                    # must survive, correctly cased (not the camelCase a
                    # raw struct object would silently serialize as).
                    Match.object_like(
                        {
                            "ResourcePath": "/*",
                            "HttpMethod": "*",
                            "ThrottlingRateLimit": 100,
                            "ThrottlingBurstLimit": 200,
                        }
                    ),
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


def test_does_not_replace_existing_access_log_destination(
    rest_api_stack_with_existing_stage_config,
):
    stack, function, api, existing_access_log_group = (
        rest_api_stack_with_existing_stage_config
    )
    construct = ObservabilityConstruct(
        stack,
        "Observability",
        service_name="fileshare",
        environment="prod",
        function=function,
        api=api,
    )

    # The construct must not create its own access-log group when one
    # already exists -- there'd be nothing to attach it to.
    assert construct.access_log_group is None

    template = Template.from_stack(stack)
    existing_log_group_logical_id = stack.get_logical_id(
        existing_access_log_group.node.default_child
    )
    (stage_props,) = template.find_resources("AWS::ApiGateway::Stage").values()
    access_log_setting = stage_props["Properties"]["AccessLogSetting"]

    assert (
        access_log_setting["DestinationArn"]["Fn::GetAtt"][0]
        == existing_log_group_logical_id
    ), "existing access-log destination must be preserved, not overridden"
    assert "caller" in access_log_setting["Format"], (
        "fileshare's richer existing access-log format must survive, not "
        "be downgraded to the construct's simpler default format"
    )


def test_new_app_without_existing_config_still_gets_managed_access_logs(
    rest_api_stack,
):
    stack, function, api = rest_api_stack
    construct = ObservabilityConstruct(
        stack,
        "Observability",
        service_name="fileshare",
        environment="prod",
        function=function,
        api=api,
    )
    assert construct.access_log_group is not None
    template = Template.from_stack(stack)
    template.has_resource_properties(
        "AWS::Logs::LogGroup",
        {"LogGroupName": "/specter099/fileshare/prod-access"},
    )
