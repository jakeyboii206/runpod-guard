"""Minimal Runpod REST API v2 client. Never logs headers or response bodies."""

import json
import re
import urllib.error
import urllib.request

BASE_URL = "https://api.runpod.io/v2/pods/"
MAX_RESPONSE_BYTES = 1_000_000
POD_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")

CAPACITY_PHRASES = (
    "not enough free gpu",
    "insufficient gpu capacity",
    "not enough free vcpu",
    "not enough free memory",
)


class ApiError(Exception):
    """A failed request, reduced to a fixed label that is safe to print."""

    def __init__(self, category, status=None):
        self.category = category
        self.status = status
        super().__init__(f"{category} (HTTP {status})" if status else category)


def classify(status, body):
    if status in (401, 403):
        return "AUTH_OR_SCOPE"
    if status == 404:
        return "POD_NOT_FOUND"
    if status == 409:
        return "STATE_CONFLICT"
    if status == 429:
        return "RATE_LIMITED"
    if status >= 500:
        return "PROVIDER_ERROR"
    text = body.decode("utf-8", "replace").lower()
    if any(phrase in text for phrase in CAPACITY_PHRASES):
        return "HOST_CAPACITY"
    if "stopat" in text:
        return "STOP_TIME_REJECTED"
    return "BAD_REQUEST" if status in (400, 422) else "OTHER_HTTP_ERROR"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect could carry the API key to another host, so refuse it."""

    def redirect_request(self, *args, **kwargs):
        return None


class PodClient:
    def __init__(self, pod_id, api_key, timeout=15, opener=None):
        if not POD_ID.fullmatch(pod_id):
            raise ValueError("Invalid Pod ID")
        self.pod_id = pod_id
        self._key = api_key
        self._timeout = timeout
        self._opener = opener or urllib.request.build_opener(_NoRedirect)

    def get(self):
        return self._request("GET", "")

    def start(self, stop_at):
        return self._request("POST", "/action", {"action": "start", "stopAt": stop_at})

    def stop(self):
        return self._request("POST", "/action", {"action": "stop"})

    def _request(self, method, suffix, body=None):
        request = urllib.request.Request(
            BASE_URL + self.pod_id + suffix,
            data=None if body is None else json.dumps(body).encode(),
            method=method,
            headers={
                "Authorization": f"Bearer {self._key}",
                "Accept": "application/json",
                "Content-Type": "application/json",
                "User-Agent": "runpod-guard",
            },
        )
        try:
            with self._opener.open(request, timeout=self._timeout) as response:
                raw = response.read(MAX_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as error:
            try:
                detail = error.read(4096)
            except OSError:
                detail = b""
            raise ApiError(classify(error.code, detail), error.code) from None
        except TimeoutError:
            raise ApiError("TIMEOUT") from None
        except OSError:
            raise ApiError("NETWORK_ERROR") from None
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ApiError("RESPONSE_TOO_LARGE")
        try:
            result = json.loads(raw) if raw.strip() else {}
        except ValueError:
            raise ApiError("INVALID_RESPONSE") from None
        if not isinstance(result, dict):
            raise ApiError("INVALID_RESPONSE")
        return result
