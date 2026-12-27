"""The appointments service owns capacity. Each sample slot has one place."""

from common import DROP_REPLY, database, identifier, require, serve, transaction


DB = database("slots", """
    CREATE TABLE IF NOT EXISTS reservations (
        booking TEXT PRIMARY KEY,
        slot TEXT NOT NULL,
        result TEXT NOT NULL CHECK(result IN ('reserved','full')),
        active INTEGER NOT NULL CHECK(active IN (0,1))
    );
    CREATE UNIQUE INDEX IF NOT EXISTS one_active_reservation
    ON reservations(slot) WHERE active = 1;
""")


def handle(path, body, headers):
    if body is None and path == "/slots":
        with transaction(DB, write=False) as db:
            return 200, {row["slot"]: row["booking"] for row in db.execute(
                "SELECT slot, booking FROM reservations WHERE active=1")}
    require(body is not None and path in ("/reserve", "/release"), "Unknown route.", 404)
    key = identifier(body.get("booking"))
    slot = identifier(body.get("slot"))
    require(slot in ("dawn", "noon"), "Choose dawn or noon.")
    with transaction(DB) as db:
        previous = db.execute("SELECT * FROM reservations WHERE booking=?", (key,)).fetchone()
        require(not previous or previous["slot"] == slot, "Booking refers to another slot.", 409)

        if path == "/reserve":
            if previous:
                # Replay the original decision, even after a compensation.
                # In particular a delayed reserve must never reopen a released slot.
                return 200, {"result": previous["result"]}
            busy = db.execute("SELECT 1 FROM reservations WHERE slot=? AND active=1",
                              (slot,)).fetchone()
            result = "full" if busy else "reserved"
            db.execute("INSERT INTO reservations VALUES (?,?,?,?)",
                       (key, slot, result, int(not busy)))
        else:
            require(previous and previous["result"] == "reserved", "No reservation to release.", 409)
            result = "released"
            if not previous["active"]:
                return 200, {"result": result}
            db.execute("UPDATE reservations SET active=0 WHERE booking=?", (key,))

    if headers.get("X-Lab-Drop") == "yes":
        return DROP_REPLY
    return 200, {"result": result}


if __name__ == "__main__":
    serve("slots", 7181, handle)
