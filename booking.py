"""A persistent, forward-only coordinator with an explicit resume action."""

from http.client import HTTPException
import os
import re

from common import (database, identifier, request, require, serve, transaction)


SLOTS = os.getenv("SLOTS_ADDRESS", "127.0.0.1:7181")
CREDITS = os.getenv("CREDITS_ADDRESS", "127.0.0.1:7182")
STEPS = {
    "RESERVING": (SLOTS, "/reserve", "slot", {"reserved": "AUTHORIZING", "full": "FULL"}),
    "AUTHORIZING": (CREDITS, "/authorize", "wallet",
                    {"authorized": "CONFIRMED", "declined": "RELEASING"}),
    "RELEASING": (SLOTS, "/release", "slot", {"released": "DECLINED"}),
}
DB = database("bookings", """
    CREATE TABLE IF NOT EXISTS bookings (
        booking TEXT PRIMARY KEY, slot TEXT NOT NULL, wallet TEXT NOT NULL,
        fault TEXT NOT NULL, state TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS history (
        seq INTEGER PRIMARY KEY, booking TEXT NOT NULL, event TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS by_booking ON history(booking,seq);
""")


def add_event(db, key, event):
    db.execute("INSERT INTO history (booking,event) VALUES (?,?)", (key, event))


def create(key, body):
    require(body.keys() <= {"slot", "wallet", "fault"}, "Unknown field.")
    slot, wallet, fault = body.get("slot"), body.get("wallet"), body.get("fault", "none")
    require(slot in ("dawn", "noon"), "Choose dawn or noon.")
    require(wallet in ("blue", "green", "empty"), "Choose blue, green or empty.")
    require(fault in ("none", "reserve", "authorize", "release"), "Unknown fault.")
    with transaction(DB) as db:
        prior = db.execute("SELECT slot,wallet,fault FROM bookings WHERE booking=?", (key,)).fetchone()
        if prior:
            require(tuple(prior) == (slot, wallet, fault), "Key reused with a different request.", 409)
            return False
        db.execute("INSERT INTO bookings VALUES (?,?,?,?,'RESERVING')", (key, slot, wallet, fault))
        add_event(db, key, "RESERVING")
        return True


def read(key):
    with transaction(DB, write=False) as db:
        row = db.execute("SELECT * FROM bookings WHERE booking=?", (key,)).fetchone()
        require(row, "Unknown booking.", 404)
        events = db.execute("SELECT event FROM history WHERE booking=? ORDER BY seq", (key,))
        return {**dict(row), "events": [event[0] for event in events]}


def advance(key):
    while True:
        booking = read(key)
        current = booking["state"]
        if current not in STEPS:
            return booking
        host, path, field, transitions = STEPS[current]
        headers = {"X-Lab-Drop": "yes"} if path == "/" + booking["fault"] else {}
        payload = {"booking": key, field: booking[field]}

        # The remote side may have committed before the connection failed.
        # Leave the command pending unless it returns a recognized decision.
        try:
            status, reply = request(host, path, payload, headers)
            decision = reply.get("result") if isinstance(reply, dict) else None
            next_state = transitions.get(decision) if status == 200 and isinstance(decision, str) else None
        except (OSError, HTTPException, ValueError):
            next_state = None

        with transaction(DB) as db:
            if next_state:
                updated = db.execute(
                    "UPDATE bookings SET state=? WHERE booking=? AND state=?",
                    (next_state, key, current))
                if updated.rowcount:
                    add_event(db, key, next_state)
            elif db.execute("SELECT 1 FROM bookings WHERE booking=? AND state=?",
                            (key, current)).fetchone():
                add_event(db, key, "Unconfirmed reply from " + path)
        if not next_state:
            return read(key)
        # Another caller can win the update. Always re-read the committed state.


def response(snapshot, created=False):
    if snapshot["state"] in STEPS:
        return 202, snapshot
    return (201 if created else 200), snapshot


def handle(path, body, headers):
    if path == "/pending" and body is None:
        with transaction(DB, write=False) as db:
            return 200, [dict(row) for row in db.execute(
                "SELECT booking,state FROM bookings WHERE state IN (?,?,?) ORDER BY booking",
                tuple(STEPS))]
    if path == "/bookings" and body is not None:
        key = identifier(headers.get("Idempotency-Key"))
        if create(key, body):
            return response(advance(key), created=True)
        return response(read(key))

    action = re.fullmatch(r"/bookings/([^/]+)(/resume)?", path)
    require(action and bool(action[2]) == (body is not None), "Unknown route.", 404)
    key = identifier(action[1])
    if body is not None:
        require(not body, "Resume does not accept new parameters.")
        return response(advance(key))
    return 200, read(key)


if __name__ == "__main__":
    serve("booking", 7180, handle)
