"""Decision logic, kept free of networking so every path can be tested offline."""

import datetime as dt
import time
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from .api import ApiError

UTC = dt.timezone.utc
# Runpod says a Pod usually stops within about 90 seconds of stopAt.
STOP_GRACE_SECONDS = 120
ACTIVE = ("STARTING", "PROVISIONING", "RUNNING")
STOPPED = "EXITED"

OK, REFUSED, NEEDS_ATTENTION = 0, 1, 3


@dataclass(frozen=True)
class Result:
    code: int
    status: str
    message: str


def parse_utc(value):
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else None


def format_utc(value):
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def hourly_rate(pod):
    try:
        rate = Decimal(str(pod.get("cost")))
    except InvalidOperation:
        return None
    return rate if rate.is_finite() and rate > 0 else None


def worst_case_cost(rate, minutes):
    return rate * (Decimal(minutes) * 60 + STOP_GRACE_SECONDS) / 3600


def check(pod, pod_id, minutes, max_cost, max_rate=None):
    """Return a refusal, or None when the Pod is safe to start."""
    if pod.get("id") != pod_id:
        return Result(REFUSED, "POD_MISMATCH", "Runpod returned a different Pod.")
    if pod.get("status") != STOPPED:
        return Result(REFUSED, "NOT_STOPPED", "The Pod is not stopped, so it was left alone.")
    rate = hourly_rate(pod)
    if rate is None:
        return Result(REFUSED, "UNKNOWN_RATE", "Runpod gave no usable hourly rate.")
    if max_rate is not None and rate > max_rate:
        return Result(REFUSED, "RATE_TOO_HIGH", f"${rate}/hr is over your ${max_rate}/hr limit.")
    cost = worst_case_cost(rate, minutes)
    if cost > max_cost:
        return Result(
            REFUSED, "OVER_BUDGET", f"Worst case is ${cost:.4f}, over your ${max_cost} cap."
        )
    return None


def _deadline_is_set(pod, pod_id, deadline):
    return (
        pod.get("id") == pod_id
        and pod.get("status") in ACTIVE
        and parse_utc(pod.get("stopAt")) == deadline
    )


def guarded_start(client, minutes, max_cost, max_rate=None, now=None, sleep=time.sleep):
    now = now or (lambda: dt.datetime.now(UTC))
    try:
        pod = client.get()
    except ApiError as error:
        return Result(REFUSED, "PREFLIGHT_FAILED", f"Nothing was started: {error}.")
    refusal = check(pod, client.pod_id, minutes, max_cost, max_rate)
    if refusal:
        return refusal

    deadline = now().replace(microsecond=0) + dt.timedelta(minutes=minutes)
    try:
        client.start(format_utc(deadline))
    except ApiError as error:
        return _after_failed_start(client, deadline, error)

    for attempt in range(3):
        if attempt:
            sleep(2)
        try:
            if _deadline_is_set(client.get(), client.pod_id, deadline):
                return Result(OK, "STARTED", f"Started. Stop time confirmed: {format_utc(deadline)}.")
        except ApiError:
            pass
    return _stop_unverified(client, sleep)


def _after_failed_start(client, deadline, error):
    """The request may still have worked. Never retry, and never stop a run we can't claim."""
    try:
        pod = client.get()
    except ApiError:
        pod = {}
    if _deadline_is_set(pod, client.pod_id, deadline):
        return Result(
            OK, "STARTED_AFTER_ERROR",
            f"The start request reported {error}, but the Pod is up with stop time "
            f"{format_utc(deadline)}.",
        )
    if pod.get("id") == client.pod_id and pod.get("status") == STOPPED:
        return Result(REFUSED, "START_FAILED", f"The Pod is still stopped: {error}.")
    return Result(
        NEEDS_ATTENTION, "UNKNOWN_STATE",
        f"Start failed ({error}) and the Pod may be running. Check the Runpod console now.",
    )


def _stop_unverified(client, sleep):
    try:
        client.stop()
    except ApiError:
        pass  # The read-back below decides, whatever the request reported.
    for attempt in range(5):
        if attempt:
            sleep(2)
        try:
            pod = client.get()
        except ApiError:
            continue
        if pod.get("id") == client.pod_id and pod.get("status") == STOPPED:
            return Result(
                REFUSED, "STOPPED_FOR_SAFETY",
                "The stop time could not be confirmed, so the Pod was stopped.",
            )
    return Result(
        NEEDS_ATTENTION, "STOP_UNCONFIRMED",
        "The stop time and the emergency stop are both unconfirmed. "
        "Check the Runpod console now: the Pod may be billing.",
    )
