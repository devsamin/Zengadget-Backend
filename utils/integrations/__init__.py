"""
Optional third-party integrations.

Each module imports its SDK lazily and raises ImproperlyConfigured with a clear message
when the SDK is missing or credentials are not set, so projects that don't use an
integration never need to install or configure it.
"""
