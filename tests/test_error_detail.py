from jarvis.llm.client import error_detail
from jarvis.llm.router import classify


class FakeStatusError(Exception):
    def __init__(self, status, body):
        super().__init__(f"Error code: {status}")
        self.status_code = status
        self.body = body


def test_gemini_list_body_message_is_surfaced():
    e = FakeStatusError(404, [{"error": {"code": 404, "status": "NOT_FOUND",
                                         "message": "models/gemini-2.0-flash is no longer available to new users"}}])
    d = error_detail(e)
    assert "no longer available to new users" in d and "NOT_FOUND" in d


def test_dict_body_and_plain_errors_unchanged():
    assert error_detail(ValueError("boom")) == "boom"
    e = FakeStatusError(401, {"error": {"message": "Invalid API Key"}})
    assert "Invalid API Key" in error_detail(e)


def test_gemini_rate_limit_retry_delay_read_from_list_body():
    e = FakeStatusError(429, [{"error": {"status": "RESOURCE_EXHAUSTED",
                                         "details": [{"retryDelay": "31s"}]}}])
    kind, retry = classify(e)
    assert kind == "rate_limit" and retry == 31.0
