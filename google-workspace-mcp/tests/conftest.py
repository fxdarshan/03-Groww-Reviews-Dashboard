"""Shared fakes. Tests never call Google and never read real credentials."""

from __future__ import annotations

import json
from typing import Any

import httplib2
import pytest
from googleapiclient.errors import HttpError


@pytest.fixture(autouse=True)
def isolated_credentials(tmp_path, monkeypatch):
    """Point both credential paths at an empty temp folder for every test."""
    monkeypatch.setenv("GWS_MCP_CLIENT_SECRET", str(tmp_path / "client_secret.json"))
    monkeypatch.setenv("GWS_MCP_TOKEN", str(tmp_path / "token.json"))
    for name in ("GOOGLE_TOKEN_JSON", "GOOGLE_CLIENT_SECRET_JSON", "MCP_AUTH_TOKEN", "PUBLIC_HOST"):
        monkeypatch.delenv(name, raising=False)
    import google_auth

    google_auth.reset_env_credentials()
    yield tmp_path
    google_auth.reset_env_credentials()


def make_http_error(
    status: int, reason: str | None = None, message: str = "Something went wrong", api_status=None
) -> HttpError:
    error: dict[str, Any] = {"code": status, "message": message}
    if api_status:
        error["status"] = api_status
    if reason:
        error["errors"] = [{"reason": reason, "message": message}]
    content = json.dumps({"error": error}).encode("utf-8")
    return HttpError(httplib2.Response({"status": status}), content, uri="https://example.test")


class FakeRequest:
    """Stands in for a googleapiclient HttpRequest."""

    def __init__(self, outcome: Any, calls: list, name: str, kwargs: dict) -> None:
        self._outcome = outcome
        self._calls = calls
        self.name = name
        self.kwargs = kwargs
        self.num_retries: int | None = None

    def execute(self, num_retries: int = 0):
        self.num_retries = num_retries
        self._calls.append(self)
        if isinstance(self._outcome, BaseException):
            raise self._outcome
        return self._outcome


class FakeGmail:
    def __init__(self, outcome: Any = None) -> None:
        self.outcome = {"id": "msg-123", "threadId": "thr-123"} if outcome is None else outcome
        self.calls: list[FakeRequest] = []

    def users(self):
        return self

    def messages(self):
        return self

    def send(self, **kwargs):
        return FakeRequest(self.outcome, self.calls, "send", kwargs)

    def drafts(self):
        return _FakeDrafts(self)


class _FakeDrafts:
    def __init__(self, gmail: FakeGmail) -> None:
        self.gmail = gmail

    def create(self, **kwargs):
        outcome = getattr(self.gmail, "draft_outcome", None)
        if outcome is None:
            outcome = {"id": "r-draft-1", "message": {"id": "msg-d1", "threadId": "thr-d1"}}
        return FakeRequest(outcome, self.gmail.calls, "drafts.create", kwargs)


class FakeDocs:
    DOC_ID = "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789_-abcd"

    def __init__(self, get_outcome: Any = None, update_outcome: Any = None, end_index: int = 40):
        self.get_outcome = (
            {
                "documentId": self.DOC_ID,
                "title": "Test doc",
                "body": {"content": [{"endIndex": 1}, {"endIndex": end_index}]},
            }
            if get_outcome is None
            else get_outcome
        )
        self.update_outcome = (
            {"documentId": self.DOC_ID, "replies": [{}]}
            if update_outcome is None
            else update_outcome
        )
        self.calls: list[FakeRequest] = []

    def documents(self):
        return self

    def get(self, **kwargs):
        return FakeRequest(self.get_outcome, self.calls, "get", kwargs)

    def batchUpdate(self, **kwargs):  # noqa: N802 - Google's method name
        return FakeRequest(self.update_outcome, self.calls, "batchUpdate", kwargs)

    def create(self, **kwargs):
        outcome = getattr(self, "create_outcome", None)
        if outcome is None:
            outcome = {"documentId": self.DOC_ID, "title": kwargs["body"]["title"]}
        return FakeRequest(outcome, self.calls, "create", kwargs)

    def writes(self) -> list[FakeRequest]:
        return [call for call in self.calls if call.name == "batchUpdate"]


class FakeDrive:
    def __init__(self, files: list[dict] | None = None, update_outcome: Any = None) -> None:
        self.list_outcome = {"files": files or []}
        self.update_outcome = {"id": FakeDocs.DOC_ID} if update_outcome is None else update_outcome
        self.calls: list[FakeRequest] = []

    def files(self):
        return self

    def list(self, **kwargs):
        return FakeRequest(self.list_outcome, self.calls, "list", kwargs)

    def update(self, **kwargs):
        return FakeRequest(self.update_outcome, self.calls, "update", kwargs)
