# runpod-guard

Start a Runpod Pod only when the run fits your budget, then confirm that its automatic stop time was really set.

> **Early version.** The tests run offline against a simulated API. This release has not yet been tested on a live Pod, so watch your first run in the Runpod console.

Unofficial project, not affiliated with Runpod.

## What it does

1. Reads the Pod and refuses if it isn't stopped, or its hourly rate is missing or over your limit.
2. Works out the worst-case compute cost, including two extra minutes for shutdown, and refuses if that is over your cap.
3. Starts the Pod with Runpod's `stopAt` stop time.
4. Reads the Pod back to confirm the stop time. If it can't, it stops the Pod.

A failed start is never retried automatically, because the first request may have worked.

## Install

Needs Python 3.11 or later and has no other dependencies. From a copy of this repository:

```bash
pip install .
export RUNPOD_API_KEY=...   # never commit this
```

## Use

Check the limits without starting anything:

```bash
runpod-guard check POD_ID --minutes 60 --max-cost 1.00
```

Start the Pod for up to an hour:

```bash
runpod-guard start POD_ID --minutes 60 --max-cost 1.00 --max-rate 0.80
```

| Exit code | Meaning |
| --- | --- |
| 0 | Within limits, or started with the stop time confirmed |
| 1 | Refused or failed; no start by this tool is left running |
| 2 | Bad arguments or missing API key |
| 3 | State unknown: check the Runpod console now |

## Limits

- The cap covers compute for one run. Storage is extra, and stopped Pods can still be charged for disk.
- It is not an account-wide spending limit. Someone else can still restart the Pod or change its stop time.
- Stopping relies on Runpod honouring `stopAt`.

## Test

```bash
pip install .
python -m unittest discover -s tests
```

## Licence

MIT
