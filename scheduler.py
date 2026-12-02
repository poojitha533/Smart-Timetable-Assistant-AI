"""All local writes use one conflict-checked transaction."""

from datetime import datetime, timedelta
from uuid import uuid4

from conflict_detector import check, check_overlap, stamp
from database import transaction

KINDS = ["Class", "Assignment", "Exam", "Study", "Event"]
DEFAULT_LEAD = {"Class": 10, "Assignment": 1440, "Exam": 2880, "Study": 30, "Event": 60}


def save(db, uid, draft, event_id=None, class_id=None):
    d = dict(draft)
    kind = d["kind"]
    title = str(d["title"]).strip()
    if kind not in KINDS or not title or len(title) > 160:
        raise ValueError("Enter a title of 1–160 characters and a valid event type.")
    start = datetime.fromisoformat(d["start"])
    end = (
        start + timedelta(minutes=1)
        if kind == "Assignment"
        else datetime.fromisoformat(d["end"])
    )
    lead = int(d.get("lead", DEFAULT_LEAD[kind]))
    if not 0 <= lead <= 43200:
        raise ValueError("Reminder must be 0–43,200 minutes before the event.")
    if (
        event_id
        and not db.execute(
            "SELECT 1 FROM events WHERE id=? AND user_id=? AND kind=? AND deleted=0",
            (event_id, uid, kind),
        ).fetchone()
    ):
        raise ValueError("This item has changed. Reopen it.")
    all_day = bool(d.get("all_day")) and kind == "Event"
    if all_day:
        if end <= start or start.hour or start.minute or end.hour or end.minute:
            raise ValueError("Choose a valid all-day date range.")
        check_overlap(db, uid, start, end, event_id)
    elif kind != "Assignment" or d.get("status") != "Completed":
        check(db, uid, start, end, event_id)
    ident = event_id or uuid4().hex
    fields = (
        title,
        str(d.get("subject") or "").strip(),
        str(d.get("location") or "").strip(),
        stamp(start),
        stamp(end),
        lead,
        int(all_day),
    )
    if event_id:
        db.execute(
            """UPDATE events SET title=?,subject=?,location=?,start=?,end=?,lead=?,dirty=1,
                   all_day=?,updated_at=CURRENT_TIMESTAMP WHERE id=?""",
            (*fields, ident),
        )
    else:
        db.execute(
            """INSERT INTO events(title,subject,location,start,end,lead,all_day,id,user_id,kind,class_id)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (*fields, ident, uid, kind, class_id),
        )
    if kind == "Assignment":
        priority, status = d.get("priority", "Medium"), d.get("status", "Pending")
        if priority not in ["High", "Medium", "Low"] or status not in [
            "Pending",
            "In progress",
            "Completed",
        ]:
            raise ValueError("Invalid assignment priority or status.")
        db.execute(
            "INSERT OR REPLACE INTO assignments(event_id,description,priority,status) VALUES(?,?,?,?)",
            (ident, d.get("description", ""), priority, status),
        )
    if kind == "Exam":
        prep = d.get("preparation", "Not started")
        if prep not in ["Not started", "Revising", "Ready"]:
            raise ValueError("Invalid preparation status.")
        db.execute(
            "INSERT OR REPLACE INTO examinations(event_id,preparation) VALUES(?,?)",
            (ident, prep),
        )
    if kind == "Study":
        db.execute(
            "INSERT OR REPLACE INTO study_sessions(event_id,difficulty) VALUES(?,?)",
            (ident, d.get("difficulty", "Medium")),
        )
    due = stamp(start - timedelta(minutes=lead))
    db.execute("DELETE FROM reminders WHERE event_id=? AND due!=?", (ident, due))
    return ident


def put(uid, draft, event_id=None):
    with transaction() as db:
        return save(db, uid, draft, event_id)


def remove(uid, ident, series=False):
    with transaction() as db:
        scope = "class_id" if series else "id"
        db.execute(
            f"UPDATE events SET deleted=1, dirty=1 WHERE user_id=? AND {scope}=?",
            (uid, ident),
        )


def series(uid, draft, first, last, weekdays, faculty, ident=None):
    if not weekdays or last < first or (last - first).days > 366:
        raise ValueError("Choose weekdays and a term of up to one year.")
    dates = [
        first + timedelta(days=i)
        for i in range((last - first).days + 1)
        if (first + timedelta(days=i)).weekday() in weekdays
    ]
    if not dates:
        raise ValueError("No selected weekday occurs in this term.")
    values = (
        faculty,
        ",".join(map(str, sorted(weekdays))),
        first.isoformat(),
        last.isoformat(),
    )
    with transaction() as db:
        if ident:
            if not db.execute(
                "SELECT 1 FROM classes WHERE id=? AND user_id=?", (ident, uid)
            ).fetchone():
                raise ValueError("Class series unavailable.")
            db.execute(
                "UPDATE classes SET faculty=?,weekdays=?,first_day=?,last_day=? WHERE id=?",
                (*values, ident),
            )
            db.execute(
                "UPDATE events SET deleted=1,dirty=1 WHERE user_id=? AND class_id=?",
                (uid, ident),
            )
        else:
            ident = db.execute(
                "INSERT INTO classes(faculty,weekdays,first_day,last_day,user_id) VALUES(?,?,?,?,?)",
                (*values, uid),
            ).lastrowid
        for day in dates:
            item = dict(
                draft,
                kind="Class",
                start=f"{day}T{draft['start'][-5:]}",
                end=f"{day}T{draft['end'][-5:]}",
            )
            save(db, uid, item, class_id=ident)
    return ident
