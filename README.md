# Reservation Saga Lab

[![Build and test](https://github.com/saddamazab/reservation-saga-lab/actions/workflows/ci.yml/badge.svg)](https://github.com/saddamazab/reservation-saga-lab/actions/workflows/ci.yml)

**A wallet spent its last credit. The connection closed before the booking service heard the answer. Is the appointment still available?**

In this lab the slot stays reserved. The booking waits for a confirmed decision, then asks the wallet again with the same booking key. The wallet returns the saved answer, even if its balance is now zero.

This is a starter microservices project. Three Python processes talk over HTTP and own separate SQLite databases. Every appointment and credit is fictional.

## Try a lost reply in 30 seconds

With Python 3.12 installed, run the following from this directory. No third-party packages are required.

```sh
python run_lab.py --demo
```

The demo starts three servers on ephemeral loopback ports, restarts the coordinator and cleans up its temporary databases. Two replies disappear **after** the receiving service commits its change.

| Booking | What the remote service did | Before recovery | After recovery |
| --- | --- | --- | --- |
| A | Released dawn after a credit decline | RELEASING | DECLINED |
| B | Took the newly freed dawn slot and spent the blue credit | AUTHORIZING | CONFIRMED |

Look for `Final ownership {'dawn': 'B'}`. Retrying A’s release must leave B’s appointment intact. The slot service releases by original booking key. A command that simply cleared the slot named dawn could cancel the wrong appointment.

## Where the transactions end

```mermaid
sequenceDiagram
    participant C as Client
    participant B as Booking
    participant S as Slots
    participant W as Credits
    C->>B: Create booking B
    B->>B: Store key and RESERVING
    B->>S: Reserve dawn for B
    S-->>B: Reserved
    B->>B: Record AUTHORIZING
    B->>W: Authorize B
    W->>W: Commit debit and decision together
    W--xB: Reply lost
    B-->>C: 202 pending
    C->>B: Resume B
    B->>W: Authorize B again
    W-->>B: Return prior authorization
    B-->>C: CONFIRMED
```

A saga links local transactions with explicit follow-up actions. Here, an explicit decline starts a compensating release. An unknown outcome leaves the current action pending. No network request holds a coordinator database lock.

| Service | Owns | Guarantee |
| --- | --- | --- |
| [Booking](booking.py) | Workflow and event history | A conditional update moves each state forward once, even when two resumes overlap. |
| [Slots](slots.py) | Reservation decisions and occupancy | A partial unique index permits one active reservation per slot. Historical decisions survive release. |
| [Credits](credits.py) | Wallet balances and authorization receipts | A repeated booking key replays a saved decision without spending again. |

[common.py](common.py) provides HTTP and SQLite helpers. The processes never query each other’s tables. [run_lab.py](run_lab.py) starts all three locally. In Docker Compose, only the coordinator publishes a host port.

## Run it yourself

Start the interactive lab in one terminal. The local launcher keeps the databases in `state/` across restarts. Use `--state another-directory` for a fresh experiment.

```sh
python run_lab.py
```

Alternatively, run `docker compose up --build` with the included [Compose file](compose.yaml). Choose one launch method at a time. The containers use three distinct named volumes. Stop them with `docker compose down`. Stopping preserves state.

In a second terminal, try these requests against a fresh lab.

```sh
base=http://127.0.0.1:7180

# Drop the reply after spending the only blue credit.
curl -i "$base/bookings" -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: B' \
  -d '{"slot":"dawn","wallet":"blue","fault":"authorize"}'

# Inspect the saved step. Restart the booking process here if you like.
curl -sS "$base/pending"
curl -sS "$base/bookings/B"

# The repeated command returns the original authorization.
curl -sS -X POST "$base/bookings/B/resume"

# A second appointment using that empty wallet must release noon.
curl -sS "$base/bookings" -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: C' \
  -d '{"slot":"noon","wallet":"blue"}'
```

Expect B to move from `AUTHORIZING` to `CONFIRMED`. C ends in `DECLINED` and noon becomes available again. In local launcher mode, you can also inspect `http://127.0.0.1:7181/slots` and `http://127.0.0.1:7182/wallets`.

### Contract

- Choose a slot (`dawn` or `noon`) and wallet (`blue` and `green` start with one credit each, `empty` with zero).
- The optional `fault` is `none`, `reserve`, `authorize` or `release`. The first new decision for the selected step closes the connection without replying. A release happens only after a decline.
- `POST /bookings` needs an `Idempotency-Key` of 1–64 letters, digits, hyphens or underscores. The key also identifies the booking. An identical submission reads its current result. A changed payload with the same key returns 409.
- HTTP 201 means a new workflow reached a terminal outcome. Read the state to distinguish `CONFIRMED`, `FULL` and `DECLINED`. A terminal replay returns 200. A pending submission or resume returns 202.
- `GET /pending` lists unfinished work. `GET /bookings/{key}` returns the history. `POST /bookings/{key}/resume` retries the outstanding step without accepting new parameters.

## Verify

```sh
python -m unittest -v
```

[Eleven integration tests](test_saga.py) run against fresh processes and real HTTP connections. They cover service downtime, concurrent recovery, conflicting keys, lost replies, restart after authorization, delayed compensation and contention for the final slot or credit.

## What this lab leaves open

Recovery here is manual. A production coordinator would need scheduled retries with backoff, an escalation path for unresolved work and a reconciliation policy for long-held slots. Expiring a hold without checking an outstanding authorization risks a charge without an appointment.

These demonstration endpoints trust one another and allow fault injection. Use loopback and fictional inputs only. A deployed service would need authenticated callers, scoped permissions, controlled retention and operational monitoring. Idempotency depends on keeping the original decision available throughout the retry window.
