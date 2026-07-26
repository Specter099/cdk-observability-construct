"""Regression test for the specific bug flagged in advisor review: a test
that only checks "a LogGroup resource exists" would pass even if the
construct never actually redirected the function's logs into it, leaving
the Lambda writing to its unmanaged /aws/lambda/<name> default group
instead. This test asserts the redirection itself.
"""

from aws_cdk.assertions import Match, Template

from specter_observability import ObservabilityConstruct


def test_function_logging_config_points_at_managed_log_group(http_api_stack):
    stack, function, api = http_api_stack
    construct = ObservabilityConstruct(
        stack,
        "Observability",
        service_name="fileshare",
        environment="prod",
        function=function,
        api=api,
    )
    template = Template.from_stack(stack)

    template.has_resource_properties(
        "AWS::Lambda::Function",
        {
            "LoggingConfig": Match.object_like(
                {
                    "LogGroup": {"Ref": Match.string_like_regexp("Observability.*LogGroup.*")},
                    "LogFormat": "JSON",
                }
            )
        },
    )

    # The override must reference the construct's own managed LogGroup
    # resource, not merely set LogFormat while leaving the default group.
    log_group_logical_id = stack.get_logical_id(construct.log_group.node.default_child)
    function_resources = template.find_resources("AWS::Lambda::Function")
    (function_props,) = function_resources.values()
    assert (
        function_props["Properties"]["LoggingConfig"]["LogGroup"]["Ref"]
        == log_group_logical_id
    )


def test_function_role_granted_write_to_managed_log_group(http_api_stack):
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
        "AWS::IAM::Policy",
        {
            "PolicyDocument": {
                "Statement": Match.array_with(
                    [
                        Match.object_like(
                            {
                                "Action": Match.array_with(
                                    ["logs:CreateLogStream", "logs:PutLogEvents"]
                                ),
                                "Effect": "Allow",
                            }
                        )
                    ]
                )
            }
        },
    )
