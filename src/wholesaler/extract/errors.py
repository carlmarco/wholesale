"""Typed extraction errors. Extraction never returns an empty result to hide a failure."""


class ExtractError(Exception):
    """Base class for extraction failures."""

    def __init__(self, source: str, message: str):
        super().__init__(f"[{source}] {message}")
        self.source = source


class SourceUnavailableError(ExtractError):
    """Network failure or retryable HTTP status persisted after all retry attempts."""


class SourceRequestError(ExtractError):
    """Non-retryable HTTP error (4xx other than 408/429): the request itself is wrong."""


class SourceSchemaError(ExtractError):
    """The response did not have the expected shape (schema drift or an error payload)."""


class SourceIncompleteError(ExtractError):
    """Paged extraction returned a different number of records than the server reported."""
