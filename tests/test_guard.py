import contextlib
import datetime as dt
import io
import json
import os
import unittest
import urllib.error
from decimal import Decimal
from unittest import mock

from runpod_guard.api import ApiError, PodClient, classify
from runpod_guard.cli import main
from runpod_guard.guard import guarded_start, worst_case_cost

NOW = dt.datetime(2030, 1, 1, 12, 0, tzinfo=dt.timezone.utc)
STOPPED = {"id": "pod1", "status": "EXITED", "cost": 0.60, "stopAt": None}
RUNNING = dict(STOPPED, status="RUNNING", stopAt="2030-01-01T13:00:00Z")
NO_DEADLINE = dict(RUNNING, stopAt=None)


class FakeClient:
    pod_id = "pod1"

    def __init__(self, reads, start=None, stop=None):
        self.reads, self.outcomes, self.calls = list(reads), {"start": start, "stop": stop}, []

    def get(self):
        self.calls.append("get")
        value = self.reads.pop(0) if len(self.reads) > 1 else self.reads[0]
        if isinstance(value, Exception):
            raise value
        return value

    def _act(self, name):
        self.calls.append(name)
        if self.outcomes[name]:
            raise self.outcomes[name]

    def start(self, stop_at):
        self.stop_at = stop_at
        self._act("start")

    def stop(self):
        self._act("stop")


def run(client, cost="1.00", rate=None):
    return guarded_start(
        client, 60, Decimal(cost), rate and Decimal(rate), now=lambda: NOW, sleep=lambda _: None
    )


class GuardTests(unittest.TestCase):
    def assert_refused(self, status, client, **limits):
        self.assertEqual(run(client, **limits).status, status)
        self.assertNotIn("start", client.calls)

    def test_refusals_never_start(self):
        self.assert_refused("OVER_BUDGET", FakeClient([STOPPED]), cost="0.61")
        self.assert_refused("RATE_TOO_HIGH", FakeClient([STOPPED]), rate="0.59")
        self.assert_refused("NOT_STOPPED", FakeClient([RUNNING]))
        self.assert_refused("POD_MISMATCH", FakeClient([dict(STOPPED, id="other")]))
        self.assert_refused("PREFLIGHT_FAILED", FakeClient([ApiError("TIMEOUT")]))
        for cost in (None, 0, -1, "NaN", "free"):
            self.assert_refused("UNKNOWN_RATE", FakeClient([dict(STOPPED, cost=cost)]))

    def test_budget_includes_shutdown_grace(self):
        self.assertEqual(worst_case_cost(Decimal("0.60"), 60), Decimal("0.62"))
        self.assertEqual(run(FakeClient([STOPPED, RUNNING]), cost="0.62").status, "STARTED")

    def test_start_sends_and_confirms_deadline(self):
        client = FakeClient([STOPPED, RUNNING])
        self.assertEqual(run(client).code, 0)
        self.assertEqual(client.stop_at, "2030-01-01T13:00:00Z")
        self.assertEqual(client.calls, ["get", "start", "get"])

    def test_slow_readback_is_retried(self):
        self.assertEqual(run(FakeClient([STOPPED, STOPPED, RUNNING])).status, "STARTED")

    def test_missing_deadline_triggers_stop(self):
        client = FakeClient([STOPPED] + [NO_DEADLINE] * 3 + [STOPPED])
        self.assertEqual(run(client).status, "STOPPED_FOR_SAFETY")
        self.assertEqual(client.calls.count("stop"), 1)

    def test_unconfirmed_stop_needs_attention(self):
        client = FakeClient([STOPPED, NO_DEADLINE], stop=ApiError("TIMEOUT"))
        result = run(client)
        self.assertEqual((result.status, result.code), ("STOP_UNCONFIRMED", 3))

    def test_failed_start_is_never_retried_or_stopped(self):
        for after, status, code in (
            (STOPPED, "START_FAILED", 1),
            (RUNNING, "STARTED_AFTER_ERROR", 0),
            (NO_DEADLINE, "UNKNOWN_STATE", 3),
            (ApiError("TIMEOUT"), "UNKNOWN_STATE", 3),
        ):
            client = FakeClient([STOPPED, after], start=ApiError("TIMEOUT"))
            result = run(client)
            self.assertEqual((result.status, result.code), (status, code))
            self.assertEqual(client.calls, ["get", "start", "get"])


class ApiTests(unittest.TestCase):
    def test_classification(self):
        for status, body, label in (
            (401, b"", "AUTH_OR_SCOPE"), (404, b"", "POD_NOT_FOUND"),
            (409, b"", "STATE_CONFLICT"), (429, b"", "RATE_LIMITED"),
            (503, b"", "PROVIDER_ERROR"), (422, b"stopAt invalid", "STOP_TIME_REJECTED"),
            (400, b"There are not enough free GPUs", "HOST_CAPACITY"),
            (400, b"\xff", "BAD_REQUEST"),
        ):
            self.assertEqual(classify(status, body), label)

    def test_request_shape(self):
        opener = mock.Mock()
        opener.open.return_value = io.BytesIO(b"{}")
        PodClient("pod1", "k", opener=opener).start("2030-01-01T13:00:00Z")
        request = opener.open.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.runpod.io/v2/pods/pod1/action")
        self.assertEqual(
            json.loads(request.data), {"action": "start", "stopAt": "2030-01-01T13:00:00Z"}
        )

    def test_errors_do_not_leak_key_or_body(self):
        opener = mock.Mock()
        opener.open.side_effect = urllib.error.HTTPError(
            "u", 403, "m", {}, io.BytesIO(b"echo sekret")
        )
        with self.assertRaises(ApiError) as caught:
            PodClient("pod1", "sekret", opener=opener).get()
        self.assertNotIn("sekret", str(caught.exception))

    def test_bad_pod_id(self):
        for value in ("../x", "a/b", "", "a?b"):
            with self.assertRaises(ValueError):
                PodClient(value, "k")


class CliTests(unittest.TestCase):
    def call(self, argv, key="k", reads=(STOPPED,)):
        self.client = FakeClient(reads)
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"RUNPOD_API_KEY": key}), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            return main(argv, client_factory=lambda *_: self.client), out.getvalue()

    def test_check_is_read_only(self):
        code, out = self.call(["check", "pod1", "--minutes", "60", "--max-cost", "1"])
        self.assertEqual((code, self.client.calls), (0, ["get"]))
        self.assertIn("WITHIN_LIMITS", out)

    def test_missing_key_sends_nothing(self):
        code, _ = self.call(["start", "pod1", "--minutes", "60", "--max-cost", "1"], key="")
        self.assertEqual((code, self.client.calls), (2, []))

    def test_bad_limits_rejected(self):
        for minutes, cost in (("1", "1"), ("60", "0"), ("60", "NaN"), ("x", "1")):
            with self.assertRaises(SystemExit):
                self.call(["start", "pod1", "--minutes", minutes, "--max-cost", cost])


if __name__ == "__main__":
    unittest.main()
