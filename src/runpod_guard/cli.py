import argparse
import os
import sys
from decimal import Decimal, InvalidOperation

from . import __version__
from .api import ApiError, PodClient
from .guard import OK, REFUSED, check, guarded_start, hourly_rate, worst_case_cost


def money(value):
    try:
        amount = Decimal(value)
    except InvalidOperation:
        amount = None
    if amount is None or not amount.is_finite() or amount <= 0:
        raise argparse.ArgumentTypeError("must be an amount above zero")
    return amount


def whole_minutes(value):
    try:
        minutes = int(value)
    except ValueError:
        minutes = 0
    if not 2 <= minutes <= 10080:
        raise argparse.ArgumentTypeError("must be a whole number from 2 to 10080")
    return minutes


def build_parser():
    parser = argparse.ArgumentParser(
        prog="runpod-guard",
        description="Start a Runpod Pod only with a spending cap and a verified stop time.",
    )
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, text in (
        ("check", "test the limits without starting anything"),
        ("start", "start the Pod if it is within the limits"),
    ):
        command = commands.add_parser(name, help=text)
        command.add_argument("pod_id")
        command.add_argument("--minutes", type=whole_minutes, required=True)
        command.add_argument("--max-cost", type=money, required=True, help="USD cap for this run")
        command.add_argument("--max-rate", type=money, help="optional USD per hour limit")
    return parser


def main(argv=None, client_factory=PodClient):
    args = build_parser().parse_args(argv)
    key = os.environ.get("RUNPOD_API_KEY", "").strip()
    if not key:
        print("Set RUNPOD_API_KEY first. No request was sent.", file=sys.stderr)
        return 2
    try:
        client = client_factory(args.pod_id, key)
    except ValueError as error:
        print(f"{error}. No request was sent.", file=sys.stderr)
        return 2

    if args.command == "check":
        try:
            pod = client.get()
        except ApiError as error:
            print(f"CHECK_FAILED: {error}", file=sys.stderr)
            return REFUSED
        refusal = check(pod, args.pod_id, args.minutes, args.max_cost, args.max_rate)
        if refusal is None:
            cost = worst_case_cost(hourly_rate(pod), args.minutes)
            print(f"WITHIN_LIMITS: worst case ${cost:.4f}. Nothing was started.")
            return OK
        result = refusal
    else:
        result = guarded_start(client, args.minutes, args.max_cost, args.max_rate)
    print(f"{result.status}: {result.message}", file=sys.stdout if result.code == OK else sys.stderr)
    return result.code
