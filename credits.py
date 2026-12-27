"""Authorize one fictional credit per appointment, once per booking."""

from common import DROP_REPLY, database, identifier, require, serve, transaction


DB = database("credits", """
    CREATE TABLE IF NOT EXISTS wallets (
        name TEXT PRIMARY KEY, balance INTEGER NOT NULL CHECK(balance >= 0)
    );
    INSERT OR IGNORE INTO wallets VALUES ('blue',1), ('green',1), ('empty',0);
    CREATE TABLE IF NOT EXISTS decisions (
        booking TEXT PRIMARY KEY, wallet TEXT NOT NULL, result TEXT NOT NULL
    );
""")


def handle(path, body, headers):
    if body is None and path == "/wallets":
        with transaction(DB, write=False) as db:
            return 200, dict(db.execute("SELECT name, balance FROM wallets").fetchall())

    require(body is not None and path == "/authorize", "Unknown route.", 404)
    key = identifier(body.get("booking"))
    wallet = identifier(body.get("wallet"))
    with transaction(DB) as db:
        saved = db.execute("SELECT * FROM decisions WHERE booking=?", (key,)).fetchone()
        if saved:
            require(saved["wallet"] == wallet, "Different wallet for this booking.", 409)
            return 200, {"result": saved["result"]}
        require(db.execute("SELECT 1 FROM wallets WHERE name=?", (wallet,)).fetchone(),
                "Unknown wallet.")
        updated = db.execute(
            "UPDATE wallets SET balance=balance-1 WHERE name=? AND balance>0", (wallet,))
        result = "authorized" if updated.rowcount else "declined"
        # Debit and receipt occupy a single transaction. No network call in this block.
        db.execute("INSERT INTO decisions VALUES (?,?,?)", (key, wallet, result))
    if headers.get("X-Lab-Drop") == "yes":
        return DROP_REPLY
    return 200, {"result": result}


if __name__ == "__main__":
    serve("credits", 7182, handle)
