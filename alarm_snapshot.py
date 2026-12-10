"""Track events in tables without a monotonically increasing record ID."""


def poll_snapshot(state, stream, rows, start_mode, make_payload, send, stopped):
    """Scan one ordered source snapshot. The caller owns the connection and worker lock."""
    state.execute("CREATE TABLE IF NOT EXISTS snapshot_stream (stream TEXT PRIMARY KEY)")
    state.execute(
        "CREATE TABLE IF NOT EXISTS snapshot_seen (stream TEXT, event_key TEXT, "
        "PRIMARY KEY (stream, event_key)) WITHOUT ROWID"
    )
    initialized = state.execute(
        "SELECT 1 FROM snapshot_stream WHERE stream = ?", (stream,)
    ).fetchone()
    remember = "INSERT OR IGNORE INTO snapshot_seen (stream, event_key) VALUES (?, ?)"
    if not initialized and start_mode == "latest":
        # A partial baseline must never be interpreted as a completed scan on restart.
        state.execute("BEGIN")
        try:
            for row in rows:
                if stopped():
                    return 0
                state.execute(remember, (stream, make_payload(row)["strRandomKey"]))
            if not stopped():
                state.execute("INSERT INTO snapshot_stream VALUES (?)", (stream,))
                state.commit()
        finally:
            if state.in_transaction:
                state.rollback()
        return 0

    if not initialized:
        state.execute("INSERT INTO snapshot_stream VALUES (?)", (stream,))
    accepted = 0
    for row in rows:
        if stopped():
            break
        payload = make_payload(row)
        key = (stream, payload["strRandomKey"])
        if state.execute(
            "SELECT 1 FROM snapshot_seen WHERE stream = ? AND event_key = ?", key
        ).fetchone():
            continue
        send(payload)
        state.execute(remember, key)
        accepted += 1
    return accepted
