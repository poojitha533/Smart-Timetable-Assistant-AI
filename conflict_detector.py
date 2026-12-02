from datetime import datetime, time, timedelta


class Conflict(ValueError):
    pass


def stamp(dt):
    return dt.isoformat(timespec="minutes")


def check(db, uid, start, end, exclude=None):
    if end <= start or start.date() != (end - timedelta(microseconds=1)).date():
        raise ValueError("Choose an end after the start on the same day.")
    opens, closes = db.execute(
        "SELECT opens,closes FROM users WHERE id=?", (uid,)
    ).fetchone()
    midnight = datetime.combine(start.date(), time())
    if start < midnight + timedelta(minutes=opens) or end > midnight + timedelta(
        minutes=closes
    ):
        raise Conflict("Outside your available hours in Settings.")
    check_overlap(db, uid, start, end, exclude)


def check_overlap(db, uid, start, end, exclude=None):
    found = db.execute(
        """SELECT title,start FROM events WHERE user_id=? AND deleted=0 AND id!=?
       AND start<? AND end>? AND NOT EXISTS(SELECT 1 FROM assignments a WHERE a.event_id=events.id
       AND a.status='Completed') ORDER BY start LIMIT 1""",
        (uid, exclude or "", stamp(end), stamp(start)),
    ).fetchone()
    if found:
        raise Conflict(f"Conflicts with {found[0]} at {found[1].replace('T', ' ')}.")


def slots(db, uid, first, last, duration, earliest=None, limit=8, exclude=None):
    if not 1 <= duration <= 1440:
        raise ValueError("Choose a duration between 1 minute and 24 hours.")
    opens, closes = db.execute(
        "SELECT opens,closes FROM users WHERE id=?", (uid,)
    ).fetchone()
    day = first
    results = []
    while day <= last and len(results) < limit:
        base = datetime.combine(day, time())
        cursor = base + timedelta(minutes=opens)
        finish = base + timedelta(minutes=closes)
        while cursor + timedelta(minutes=duration) <= finish and len(results) < limit:
            end = cursor + timedelta(minutes=duration)
            if earliest is None or cursor >= earliest:
                try:
                    check(db, uid, cursor, end, exclude)
                    results.append(cursor)
                    cursor = end
                    continue
                except Conflict:
                    pass
            cursor += timedelta(minutes=15)
        day += timedelta(days=1)
    return results


def series_alternatives(uid, draft, first, last, weekdays, ident=None):
    """Find a common time that fits every selected weekday in the term."""
    from database import transaction

    duration = datetime.fromisoformat(draft["end"]) - datetime.fromisoformat(
        draft["start"]
    )
    if duration <= timedelta() or not weekdays or not 0 <= (last - first).days <= 366:
        return []
    dates = [
        first + timedelta(days=i)
        for i in range((last - first).days + 1)
        if (first + timedelta(days=i)).weekday() in weekdays
    ]
    if not dates:
        return []
    with transaction() as db:
        opens, closes = db.execute(
            "SELECT opens,closes FROM users WHERE id=?", (uid,)
        ).fetchone()
        busy = list(
            db.execute(
                """SELECT start,end FROM events e WHERE user_id=? AND deleted=0
            AND (? IS NULL OR class_id IS NULL OR class_id!=?) AND start<? AND end>?
            AND NOT EXISTS(SELECT 1 FROM assignments a WHERE a.event_id=e.id AND status='Completed')""",
                (
                    uid,
                    ident,
                    ident,
                    (last + timedelta(days=1)).isoformat(),
                    first.isoformat(),
                ),
            )
        )
    out = []
    for minute in range(opens, closes - int(duration.total_seconds() / 60) + 1, 15):
        starts = [
            datetime.combine(d, time()) + timedelta(minutes=minute) for d in dates
        ]
        if all(
            not any(lo < stamp(s + duration) and hi > stamp(s) for lo, hi in busy)
            for s in starts
        ):
            out.append(
                (starts[0].strftime("%H:%M"), (starts[0] + duration).strftime("%H:%M"))
            )
        if len(out) == 4:
            break
    return out
