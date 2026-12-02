import os
from datetime import datetime, timedelta

from pydantic import BaseModel

from conflict_detector import slots, stamp
from database import agenda, now, transaction


class Ranking(BaseModel):
    ids: list[str]


def plan(uid, days, minutes, difficult="", clock=None):
    base = clock or now()
    tasks = [
        e
        for e in agenda(uid)
        if e["kind"] in ("Assignment", "Exam")
        and e["start"] > stamp(base)
        and e["status"] != "Completed"
        and e["preparation"] != "Ready"
    ]

    def weight(e):
        hours = (datetime.fromisoformat(e["start"]) - base).total_seconds() / 3600
        priority = {"High": 2, "Medium": 1.4}.get(e["priority"], 1)
        difficulty = (
            2
            if difficult and difficult.lower() in (e["subject"] or e["title"]).lower()
            else 1
        )
        return hours / (priority * difficulty)

    tasks.sort(key=weight)
    if tasks and os.getenv("OPENAI_API_KEY"):
        from ai_assistant import model

        ranked = (
            model()
            .with_structured_output(Ranking)
            .invoke(
                [
                    (
                        "system",
                        "Rank supplied task ids for studying by deadline, difficulty and priority. Return ids only.",
                    ),
                    (
                        "human",
                        repr(
                            (
                                str(base),
                                difficult,
                                [
                                    (
                                        e["id"],
                                        e["title"],
                                        e["subject"],
                                        e["start"],
                                        e["priority"],
                                    )
                                    for e in tasks
                                ],
                            )
                        ),
                    ),
                ]
            )
        )
        order = {key: i for i, key in enumerate(ranked.ids)}
        tasks.sort(key=lambda e: order.get(e["id"], len(order)))
    result = []
    with transaction() as db:
        for i in range(days):
            day = base.date() + timedelta(days=i)
            free = slots(db, uid, day, day, minutes, base, limit=5)
            for start in free:
                available = [
                    e
                    for e in tasks
                    if datetime.fromisoformat(e["start"])
                    >= start + timedelta(minutes=minutes)
                ]
                if tasks and not available:
                    continue
                task = (
                    min(
                        available,
                        key=lambda e: sum(p.get("task") == e["id"] for p in result),
                    )
                    if available
                    else None
                )
                title = (
                    "Review " + task["title"]
                    if task
                    else (difficult or "Independent study")
                )
                result.append(
                    dict(
                        kind="Study",
                        title=title,
                        subject=(task["subject"] if task else difficult),
                        start=stamp(start),
                        end=stamp(start + timedelta(minutes=minutes)),
                        task=task["id"] if task else None,
                    )
                )
                break
    return result
