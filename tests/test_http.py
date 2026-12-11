import httpx
import pytest

from wholesaler.extract.errors import SourceRequestError, SourceSchemaError, SourceUnavailableError
from wholesaler.extract.http import HttpClient


def client_for(responses, sleeps):
    calls = iter(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        item = next(calls)
        if isinstance(item, Exception):
            raise item
        return item

    return HttpClient(
        transport=httpx.MockTransport(handler),
        max_attempts=3,
        backoff_base_s=0.5,
        sleep=sleeps.append,
    )


def test_retries_transient_failures_then_succeeds():
    sleeps = []
    c = client_for(
        [httpx.Response(503), httpx.ConnectError("boom"), httpx.Response(200, json={"ok": 1})],
        sleeps,
    )
    assert c.get_json("s", "https://x/y", {}) == {"ok": 1}
    assert len(sleeps) == 2


def test_gives_up_with_typed_error_instead_of_returning_empty():
    sleeps = []
    c = client_for([httpx.Response(503)] * 3, sleeps)
    with pytest.raises(SourceUnavailableError, match="after 3 attempts"):
        c.get_json("s", "https://x/y", {})
    assert len(sleeps) == 2  # no sleep after the last attempt


def test_honours_retry_after():
    sleeps = []
    c = client_for(
        [httpx.Response(429, headers={"Retry-After": "7"}), httpx.Response(200, json=[])], sleeps
    )
    c.get_json("s", "https://x/y", {})
    assert sleeps == [7.0]


def test_client_errors_fail_fast():
    sleeps = []
    c = client_for([httpx.Response(404)], sleeps)
    with pytest.raises(SourceRequestError):
        c.get_json("s", "https://x/y", {})
    assert sleeps == []


def test_non_json_is_schema_error():
    c = client_for([httpx.Response(200, text="<html>maintenance</html>")], [])
    with pytest.raises(SourceSchemaError):
        c.get_json("s", "https://x/y", {})
