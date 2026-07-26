try:
    # aws-cdk-lib is an optional dependency (see pyproject.toml) -- a
    # consumer that only wants specter_observability.testing (no CDK
    # involved at all, e.g. a Lambda validating payloads against
    # HEALTH_SCHEMA/READY_SCHEMA) must be able to import this package
    # without aws-cdk-lib installed. `from specter_observability.testing
    # import ...` still executes this file first (Python always runs a
    # package's __init__.py before any of its submodules), so this import
    # has to be guarded rather than assumed.
    from specter_observability.construct import (
        HEALTHSTATUS_METRIC_NAME,
        HEALTHSTATUS_NAMESPACE,
        ObservabilityConstruct,
    )

    __all__ = [
        "ObservabilityConstruct",
        "HEALTHSTATUS_NAMESPACE",
        "HEALTHSTATUS_METRIC_NAME",
    ]
except ImportError:
    __all__ = []
