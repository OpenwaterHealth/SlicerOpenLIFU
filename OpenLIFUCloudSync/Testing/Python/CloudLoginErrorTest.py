"""Check that a failed cloud sign-in is explained plainly and never exposes the API key."""

from contextlib import ExitStack
import json
import sys
import unittest
from unittest.mock import patch

import requests
import slicer

SECRET_KEY = "SECRET-API-KEY"
URL = f"https://identitytoolkit.example/v1/accounts:signInWithPassword?key={SECRET_KEY}"


def http_error(status_code, payload):
    """A genuine requests HTTPError, whose text includes the request address."""
    response = requests.Response()
    response.status_code = status_code
    response.url = URL
    response.reason = "Bad Request"
    response._content = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    try:
        response.raise_for_status()
    except requests.exceptions.HTTPError as error:
        return response, error
    raise AssertionError("expected an HTTP error")


def service_error(code):
    return {"error": {"code": 400, "message": code, "errors": [{"message": code}]}}


class CloudLoginErrorTest(unittest.TestCase):
    def setUp(self):
        widget = slicer.util.getModuleWidget("OpenLIFUCloudSync")
        self.module = sys.modules[type(widget).__module__]
        self.logic = widget.logic
        self.describe = self.module.describe_cloud_login_error

    def _assert_safe(self, message):
        self.assertNotIn(SECRET_KEY, message)
        self.assertNotIn("http", message.lower().replace("(http ", "("))
        self.assertNotIn("key=", message)

    def test_wrong_credentials_are_reported_as_such(self):
        for code in ("INVALID_LOGIN_CREDENTIALS", "INVALID_PASSWORD", "EMAIL_NOT_FOUND"):
            with self.subTest(code=code):
                _, error = http_error(400, service_error(code))
                self.assertIn(SECRET_KEY, str(error)) # the raw text is what must not be shown
                message = self.describe(error)
                self.assertEqual("The email or password is incorrect.", message)
                self._assert_safe(message)

    def test_other_known_reasons_have_their_own_message(self):
        _, error = http_error(400, service_error("TOO_MANY_ATTEMPTS_TRY_LATER : Access temporarily disabled"))
        self.assertIn("Too many failed attempts", self.describe(error))
        _, error = http_error(400, service_error("USER_DISABLED"))
        self.assertIn("disabled", self.describe(error))

    def test_unrecognised_responses_do_not_leak_the_address(self):
        for payload in (service_error("SOMETHING_NEW"), {"unexpected": True}, b"<html>not json</html>"):
            with self.subTest(payload=payload):
                _, error = http_error(503, payload)
                message = self.describe(error)
                self.assertIn("503", message)
                self._assert_safe(message)

    def test_network_problems_say_to_check_the_connection(self):
        for error in (
            requests.exceptions.ConnectionError(f"Max retries exceeded with url: {URL}"),
            requests.exceptions.Timeout(f"Read timed out: {URL}"),
        ):
            with self.subTest(error=type(error).__name__):
                message = self.describe(error)
                self.assertIn("internet connection", message)
                self._assert_safe(message)

    def test_any_other_error_is_named_without_its_text(self):
        message = self.describe(ValueError(f"bad value from {URL}"))
        self.assertIn("ValueError", message)
        self._assert_safe(message)

    def test_login_returns_and_logs_only_the_plain_message(self):
        response, _ = http_error(400, service_error("INVALID_LOGIN_CREDENTIALS"))
        with ExitStack() as stack:
            stack.enter_context(patch.object(self.logic, "apiKey", SECRET_KEY, create=True))
            post = stack.enter_context(patch.object(requests, "post", return_value=response))
            logs = stack.enter_context(self.assertLogs(self.module.logger, level="ERROR"))
            success, message = self.logic.login("someone@example.com", "wrong")
        post.assert_called_once()
        self.assertFalse(success)
        self.assertEqual("The email or password is incorrect.", message)
        for line in logs.output:
            self.assertNotIn(SECRET_KEY, line)

    def _assert_key_sent_only_as_a_header(self, post):
        post.assert_called_once()
        address = post.call_args.args[0]
        self.assertNotIn(SECRET_KEY, address)
        self.assertNotIn("key=", address)
        self.assertNotIn("params", post.call_args.kwargs)
        self.assertEqual(SECRET_KEY, post.call_args.kwargs["headers"]["X-Goog-Api-Key"])

    def test_login_keeps_the_api_key_out_of_the_request_address(self):
        response, _ = http_error(400, service_error("INVALID_LOGIN_CREDENTIALS"))
        with ExitStack() as stack:
            stack.enter_context(patch.object(self.logic, "apiKey", SECRET_KEY, create=True))
            post = stack.enter_context(patch.object(requests, "post", return_value=response))
            stack.enter_context(self.assertLogs(self.module.logger, level="ERROR"))
            self.logic.login("someone@example.com", "wrong")
        self._assert_key_sent_only_as_a_header(post)

    def test_token_refresh_keeps_the_api_key_out_of_the_request_address_and_the_log(self):
        response, _ = http_error(400, service_error("INVALID_REFRESH_TOKEN"))
        response.url = "https://securetoken.example/v1/token"
        with ExitStack() as stack:
            stack.enter_context(patch.object(self.logic, "apiKey", SECRET_KEY, create=True))
            stack.enter_context(patch.object(self.logic, "_cloudTokens", {"refreshToken": "old", "expiresAt": 0}, create=True))
            post = stack.enter_context(patch.object(requests, "post", return_value=response))
            logs = stack.enter_context(self.assertLogs(self.module.logger, level="ERROR"))
            self.logic.refreshCloudToken()
        self._assert_key_sent_only_as_a_header(post)
        for line in logs.output:
            self.assertNotIn(SECRET_KEY, line)
