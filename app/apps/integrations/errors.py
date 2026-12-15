from django.core.exceptions import ValidationError


class RetryableIntegrationError(ValidationError):
    """An integration request failed transiently, so an automation can retry it."""
