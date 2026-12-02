from datetime import datetime, time, timedelta

from conflict_detector import stamp
from database import now, transaction
from scheduler import save, series


def seed(uid):
    today = now().date()
    examples = [
        ("Class", "Database Management Systems", "DBMS", today, 9, 0, 60, "B-204"),
        (
            "Class",
            "Python Programming Lab",
            "Python",
            today,
            11,
            15,
            90,
            "Computer Lab 2",
        ),
        ("Class", "Computer Networks", "Networks", today, 14, 0, 60, "A-102"),
        ("Study", "Practice SQL joins", "DBMS", today, 16, 0, 60, "Library"),
        (
            "Assignment",
            "Normalization worksheet",
            "DBMS",
            today + timedelta(days=1),
            17,
            0,
            1,
            "",
        ),
        (
            "Assignment",
            "Network topology report",
            "Networks",
            today + timedelta(days=3),
            18,
            0,
            1,
            "",
        ),
        (
            "Exam",
            "Data Structures midterm",
            "Data Structures",
            today + timedelta(days=5),
            10,
            0,
            90,
            "Hall 3",
        ),
        (
            "Study",
            "Binary tree revision",
            "Data Structures",
            today + timedelta(days=2),
            16,
            0,
            45,
            "Library",
        ),
    ]
    for k, title, sub, day, h, m, duration, loc in examples:
        start = datetime.combine(day, time(h, m))
        draft = dict(
            kind=k,
            title=title,
            subject=sub,
            start=stamp(start),
            end=stamp(start + timedelta(minutes=duration)),
            location=loc,
            priority="High" if sub == "DBMS" else "Medium",
        )
        if k == "Class":
            series(uid, draft, day, day + timedelta(weeks=5), [day.weekday()], "")
        else:
            with transaction() as db:
                save(db, uid, draft)
