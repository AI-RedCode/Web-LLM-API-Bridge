from __future__ import annotations

import unittest
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
from starlette.requests import Request

from app.main import app, require_api_key
from app.settings import settings


def make_request(authorization: str | None = None) -> Request:
    headers = []
    if authorization is not None:
        headers.append((b"authorization", authorization.encode()))
    return Request({"type": "http", "headers": headers})


class RequireApiKeyTests(unittest.IsolatedAsyncioTestCase):
    async def test_allows_when_api_key_not_configured(self) -> None:
        with patch.object(settings, "api_key", ""):
            await require_api_key(make_request())

    async def test_allows_matching_bearer_token(self) -> None:
        with patch.object(settings, "api_key", "secret"):
            await require_api_key(make_request("Bearer secret"))

    async def test_rejects_missing_token(self) -> None:
        with (
            patch.object(settings, "api_key", "secret"),
            self.assertRaises(HTTPException) as context,
        ):
            await require_api_key(make_request())

        self.assertEqual(context.exception.status_code, 401)

    async def test_rejects_wrong_token(self) -> None:
        with (
            patch.object(settings, "api_key", "secret"),
            self.assertRaises(HTTPException) as context,
        ):
            await require_api_key(make_request("Bearer wrong"))

        self.assertEqual(context.exception.status_code, 401)

    async def test_rejects_non_ascii_token_without_crashing(self) -> None:
        with (
            patch.object(settings, "api_key", "secret"),
            self.assertRaises(HTTPException) as context,
        ):
            await require_api_key(make_request("Bearer s\u00e9cret"))

        self.assertEqual(context.exception.status_code, 401)


class ProtectedRouteTests(unittest.TestCase):
    def test_v1_models_requires_key_when_configured(self) -> None:
        with patch.object(settings, "api_key", "secret"):
            client = TestClient(app)

            unauthorized = client.get("/v1/models")
            authorized = client.get("/v1/models", headers={"Authorization": "Bearer secret"})

        self.assertEqual(unauthorized.status_code, 401)
        self.assertEqual(authorized.status_code, 200)

    def test_v1_models_open_when_key_not_configured(self) -> None:
        with patch.object(settings, "api_key", ""):
            client = TestClient(app)

            response = client.get("/v1/models")

        self.assertEqual(response.status_code, 200)

    def test_dashboard_is_not_protected(self) -> None:
        with patch.object(settings, "api_key", "secret"):
            client = TestClient(app)

            response = client.get("/")

        self.assertEqual(response.status_code, 200)


if __name__ == "__main__":
    unittest.main()