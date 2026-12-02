import calendar
import os
from datetime import date, datetime, time, timedelta
from html import escape
from pathlib import Path

import pandas as pd
import schedule
import streamlit as st

st.set_page_config(
    page_title="Smart Timetable Assistant", page_icon="📅", layout="wide"
)
try:
    for key in (
        "DATABASE_PATH",
        "TIMEZONE",
        "OPENAI_API_KEY",
        "OPENAI_MODEL",
        "GOOGLE_CLIENT_ID",
        "GOOGLE_CLIENT_SECRET",
        "GOOGLE_REDIRECT_URI",
        "TOKEN_ENCRYPTION_KEY",
        "ENABLE_GMAIL",
    ):
        if key in st.secrets:
            os.environ.setdefault(key, str(st.secrets[key]))
except FileNotFoundError:
    pass

import auth
from ai_assistant import respond
from calendar_manager import sync, take_google
from conflict_detector import Conflict, check, series_alternatives, slots, stamp
from database import (
    agenda,
    init,
    login,
    now,
    profile,
    rows,
    transaction,
    workspace,
    zone,
)
from demo_data import seed
from reminder import email_pending, generate
from scheduler import DEFAULT_LEAD, KINDS, put, remove, series
from study_planner import plan

BASE = Path(__file__).parent
st.html("<style>" + (BASE / "assets/style.css").read_text() + "</style>")
init()
ss = st.session_state
if "uid" not in ss:
    ss.uid, ss.recovery = workspace()
    seed(ss.uid)
uid = ss.uid
user = profile(uid)
today = now().date()
week = today - timedelta(days=today.weekday())
DAYS = list(calendar.day_name)
COLORS = {
    "Class": "#6357b4",
    "Assignment": "#dc844b",
    "Exam": "#cd6089",
    "Study": "#319497",
    "Event": "#4885c4",
}
pages = [
    "Dashboard",
    "Calendar",
    "Class timetable",
    "Assignments",
    "Examinations",
    "AI assistant",
    "Study planner",
    "Notifications",
    "Settings",
]
connected = bool(rows("SELECT 1 FROM google_calendar_tokens WHERE user_id=?", (uid,)))


def switch(uid, key):
    ss.clear()
    ss.uid = uid
    ss.recovery = key
    st.rerun()


def refresh(message):
    ss.flash = message
    ss.pop("alt", None)
    ss.pop("series_alt", None)
    ss.pop("proposal", None)
    ss.pop("context", None)
    ss.pop("jobs", None)
    st.rerun()


def safe(fn, *args):
    try:
        return True, fn(*args)
    except ValueError as exc:
        if type(exc) in (ValueError, Conflict):
            st.warning(str(exc))
        else:
            st.warning(
                "The request could not be processed. Check the inputs and connection."
            )
    except Exception:
        st.error(
            "The service could not complete the request. Check credentials or connection, then retry."
        )
    return False, None


if st.query_params.get("code") and st.query_params.get("state"):
    st.info(
        "Return to your original workspace using its access key to finish connecting Google Calendar."
    )
    if st.button("Finish Google connection"):
        ok, _ = safe(
            auth.finish, uid, st.query_params["state"], st.query_params["code"]
        )
        if ok:
            st.query_params.clear()
            refresh("Google Calendar connected.")
    with st.expander("Return to workspace", expanded=True):
        token = st.text_input("Original workspace key", type="password")
        if st.button("Open original workspace") and token:
            found = login(token)
            if found:
                switch(found, token)
            st.warning("Workspace key not recognized.")
    st.stop()

if "jobs" not in ss:
    ss.jobs = schedule.Scheduler()
    ss.worker_status = ""

    def tick():
        generate(uid)
        try:
            messages = sync(uid) if connected else []
            recipients = rows(
                "SELECT address FROM email_settings WHERE user_id=?", (uid,)
            )
            if connected and os.getenv("ENABLE_GMAIL") == "1" and recipients:
                email_pending(uid, recipients[0]["address"])
            ss.worker_status = " · ".join(messages)
        except Exception:
            ss.worker_status = (
                "Connection needs attention. Local changes are queued for retry."
            )

    tick()
    ss.jobs.every(60).seconds.do(tick)


@st.fragment(run_every="30s")
def heartbeat():
    before = agenda(uid)
    ss.jobs.run_pending()
    if ss.worker_status:
        st.warning(ss.worker_status)
    if before != agenda(uid):
        st.rerun()


heartbeat()
records = agenda(uid)


def esc(s):
    return escape(str(s or ""), quote=True)


def entry(e, show_date=False):
    dt = datetime.fromisoformat(e["start"])
    label = dt.strftime("%d %b · %H:%M" if show_date else "%H:%M")
    if e.get("all_day"):
        label = dt.strftime("%d %b") + " · All day"
    elif e["kind"] != "Assignment" and not show_date:
        label += "–" + datetime.fromisoformat(e["end"]).strftime("%H:%M")
    subtitle = " · ".join(
        filter(None, [e["kind"], e.get("subject"), e.get("location"), e.get("faculty")])
    )
    priority = e.get("priority")
    badge = (
        f'<span class="pill {esc(priority)}">{esc(priority)}</span>' if priority else ""
    )
    st.html(
        f'<div class="entry stripe" style="--tone:{COLORS[e["kind"]]}"><div class="clock">{label}</div><div><strong>{esc(e["title"])}</strong><small>{esc(subtitle)}</small></div>{badge}</div>'
    )


def date_events(day):
    begin = stamp(datetime.combine(day, time()))
    finish = stamp(datetime.combine(day + timedelta(days=1), time()))
    return [e for e in records if e["start"] < finish and e["end"] > begin]


with st.sidebar:
    st.html('<div class="brand"><b>▦</b> Timetable</div>')
    page = st.radio("Workspace", pages, key="page")
    st.divider()
    st.caption("● Google Calendar connected" if connected else "○ Local calendar")
    st.caption("OpenAI enabled" if os.getenv("OPENAI_API_KEY") else "Offline assistant")
    st.caption(str(zone()))
if ss.get("flash"):
    st.success(ss.pop("flash"))


def write_item(d, ident=None):
    try:
        put(uid, d, ident)
    except Conflict as exc:
        ss.alt = (d, ident, str(exc))
        return
    except ValueError as exc:
        st.error(str(exc))
        return
    refresh("Saved to your timetable.")


def alternatives():
    if ss.get("series_alt"):
        draft, first, last, weekdays, faculty, ident, choices = ss.series_alt
        if choices:
            chosen = st.selectbox(
                "Alternative for every class in the series",
                choices,
                format_func=lambda t: " – ".join(t),
            )
            if st.button("Accept series alternative"):
                ok, _ = safe(
                    series,
                    uid,
                    dict(
                        draft, start=f"{first}T{chosen[0]}", end=f"{first}T{chosen[1]}"
                    ),
                    first,
                    last,
                    weekdays,
                    faculty,
                    ident,
                )
                if ok:
                    refresh("Class series saved.")
        else:
            st.info(
                "No common opening fits this series. Adjust the term, weekdays or duration."
            )
        if st.button("Reject series suggestion"):
            ss.pop("series_alt")
            st.rerun()
    if "alt" not in ss:
        return
    d, ident, msg = ss.alt
    st.warning(msg)
    if d.get("all_day"):
        st.info("Choose another date range in the calendar form.")
        if st.button("Dismiss all-day conflict"):
            ss.pop("alt")
            st.rerun()
        return
    start = datetime.fromisoformat(d["start"])
    duration = (
        1
        if d["kind"] == "Assignment"
        else int((datetime.fromisoformat(d["end"]) - start).total_seconds() / 60)
    )
    with transaction() as db:
        choices = slots(
            db,
            uid,
            start.date(),
            start.date() + timedelta(days=6),
            duration,
            max(start, now()),
            4,
            ident,
        )
    if choices:
        selected = st.selectbox(
            "Available alternative",
            choices,
            format_func=lambda s: s.strftime("%a %d %b · %H:%M"),
        )
        if st.button("Accept alternative", type="primary"):
            if d.get("task") is not None or d in ss.get("plan", []):
                ss.plan = [
                    p
                    for p in ss.get("plan", [])
                    if not (p.get("task") == d.get("task") and p["start"] == d["start"])
                ]
            write_item(
                dict(
                    d,
                    start=stamp(selected),
                    end=stamp(selected + timedelta(minutes=duration)),
                ),
                ident,
            )
    else:
        st.info(
            "No alternative fits in the next seven days. Adjust the duration or availability."
        )
    if st.button("Dismiss suggestion"):
        if page == "AI assistant":
            ss.pop("proposal", None)
        ss.pop("alt")
        st.rerun()


def editor(kind, item=None, repeat=False):
    e = item or {}
    ident = e.get("id")
    code = str(ident or "new") + kind + str(repeat)
    start = (
        datetime.fromisoformat(e["start"])
        if ident
        else datetime.combine(today, time(10))
    )
    end = datetime.fromisoformat(e["end"]) if ident else start + timedelta(hours=1)
    meta = {}
    if repeat and e.get("class_id"):
        meta = rows(
            "SELECT * FROM classes WHERE user_id=? AND id=?", (uid, e["class_id"])
        )[0]
    with st.form(code):
        title = st.text_input("Title", value=e.get("title", ""), max_chars=160)
        a, b = st.columns(2)
        subject = a.text_input("Subject", value=e.get("subject") or "")
        location = b.text_input("Location", value=e.get("location") or "")
        faculty = ""
        if repeat:
            faculty = st.text_input("Faculty", meta.get("faculty", ""))
            days = st.multiselect(
                "Class days",
                DAYS,
                default=[DAYS[int(i)] for i in meta["weekdays"].split(",")]
                if meta
                else [DAYS[today.weekday()]],
            )
            a, b = st.columns(2)
            day = a.date_input(
                "First date",
                value=date.fromisoformat(meta["first_day"]) if meta else today,
            )
            last = b.date_input(
                "Last date",
                value=date.fromisoformat(meta["last_day"])
                if meta
                else today + timedelta(weeks=8),
            )
        else:
            day = st.date_input(
                "Deadline date" if kind == "Assignment" else "Date", value=start.date()
            )
        a, b = st.columns(2)
        t = a.time_input(
            "Due time" if kind == "Assignment" else "Start time",
            value=start.time(),
            step=60,
        )
        finish = (
            b.time_input("End time", value=end.time(), step=60)
            if kind != "Assignment"
            else t
        )
        d = dict(
            title=title,
            kind=kind,
            subject=subject,
            location=location,
            start=stamp(datetime.combine(day, t)),
            end=stamp(datetime.combine(day, finish)),
        )
        if kind == "Event" and st.checkbox(
            "All-day event", value=bool(e.get("all_day"))
        ):
            through = st.date_input(
                "Last included date", max(day, end.date() - timedelta(days=1))
            )
            d.update(
                all_day=True,
                start=stamp(datetime.combine(day, time())),
                end=stamp(datetime.combine(through + timedelta(days=1), time())),
            )
        if kind == "Assignment":
            d["description"] = st.text_area("Description", e.get("description") or "")
            a, b = st.columns(2)
            for col, key, options, default in [
                (a, "priority", ["High", "Medium", "Low"], "Medium"),
                (b, "status", ["Pending", "In progress", "Completed"], "Pending"),
            ]:
                d[key] = col.selectbox(
                    key.capitalize(),
                    options,
                    index=options.index(e.get(key) or default),
                )
        if kind == "Exam":
            options = ["Not started", "Revising", "Ready"]
            d["preparation"] = st.selectbox(
                "Preparation",
                options,
                index=options.index(e.get("preparation") or options[0]),
            )
        d["lead"] = st.number_input(
            "Remind me this many minutes before",
            0,
            43200,
            int(e.get("lead", DEFAULT_LEAD[kind])),
            help="10 or 30 for a class, 60 for an event, 1440 for a day, 2880 for two days.",
        )
        if st.form_submit_button(
            "Save class series" if repeat else "Save item", type="primary"
        ):
            if repeat:
                try:
                    series(
                        uid,
                        d,
                        day,
                        last,
                        [DAYS.index(name) for name in days],
                        faculty,
                        e.get("class_id"),
                    )
                except Conflict as exc:
                    st.warning(str(exc))
                    weekdays = [DAYS.index(name) for name in days]
                    choices = series_alternatives(
                        uid, d, day, last, weekdays, e.get("class_id")
                    )
                    ss.series_alt = (
                        d,
                        day,
                        last,
                        weekdays,
                        faculty,
                        e.get("class_id"),
                        choices,
                    )
                except ValueError as exc:
                    st.warning(str(exc))
                else:
                    refresh("Class series saved.")
            else:
                write_item(d, ident)
    if ident:
        label = "Delete entire series" if repeat else "Delete item"
        if st.checkbox("Confirm deletion", key="delete" + code) and st.button(
            label, key="do" + code
        ):
            remove(uid, e["class_id"] if repeat else ident, repeat)
            refresh("Deleted from your timetable.")


def manager(kind):
    items = [e for e in records if e["kind"] == kind]
    if kind == "Class":
        chosen = st.date_input("Week containing", today)
        start = chosen - timedelta(days=chosen.weekday())
        for i in range(7):
            day = start + timedelta(days=i)
            dayitems = [e for e in date_events(day) if e["kind"] == "Class"]
            if dayitems:
                st.caption(day.strftime("%A · %d %B"))
                for e in dayitems:
                    entry(e)
        if not any(
            start.isoformat()
            <= e["start"][:10]
            <= (start + timedelta(days=6)).isoformat()
            for e in items
        ):
            st.info("No classes this week.")
    else:
        for e in items:
            entry(e, True)
            status = e.get("status") or e.get("preparation")
            delta = (datetime.fromisoformat(e["start"]).date() - today).days
            tag = (
                " · Overdue"
                if kind == "Assignment"
                and e["status"] != "Completed"
                and e["start"] < stamp(now())
                else (
                    " · Within two days"
                    if 0 <= delta <= 2 and status != "Completed"
                    else ""
                )
            )
            st.caption((status or "") + tag)
        if not items:
            st.info("Your tracker is empty. Add the first item below.")
    with st.expander("Add " + kind.lower(), expanded=not items):
        editor(kind, repeat=kind == "Class")
    if items:
        with st.expander("Edit or delete"):
            item = st.selectbox(
                "Select item",
                items,
                format_func=lambda e: e["title"] + " · " + e["start"].replace("T", " "),
            )
            repeat = bool(item.get("class_id")) and st.checkbox(
                "Apply to entire class series"
            )
            editor(kind, item, repeat)


if page == "Dashboard":
    daily = date_events(today)
    future = [
        e for e in records if e["start"] >= stamp(now()) and e["status"] != "Completed"
    ]
    pending = [
        e for e in records if e["kind"] == "Assignment" and e["status"] != "Completed"
    ]
    deadlines = [e for e in future if e["kind"] in ("Assignment", "Exam")]
    st.html(
        f'<div class="hero"><div><div class="eyebrow">Academic workspace</div><h1>Student dashboard</h1><p>{today.strftime("%A, %d %B %Y")} · {esc(user["name"])}</p></div><div class="datecard">{today.strftime("%b").upper()}<span>{today.day:02}</span></div></div>'
    )
    metrics = [
        ("Classes today", sum(e["kind"] == "Class" for e in daily), "#6259b4"),
        (
            "Upcoming assignments",
            sum(e["kind"] == "Assignment" for e in future),
            "#cd8443",
        ),
        ("Upcoming exams", sum(e["kind"] == "Exam" for e in future), "#ba557e"),
        ("Pending tasks", len(pending), "#368880"),
    ]
    st.html(
        '<div class="metrics">'
        + "".join(
            f'<div class="metric"><small>{label}</small><b style="color:{color}">{value}</b></div>'
            for label, value, color in metrics
        )
        + "</div>"
    )
    left, right = st.columns([1.35, 1])
    with left:
        st.subheader("Today’s schedule")
        for e in daily:
            entry(e)
        if not daily:
            st.caption("No events scheduled today.")
        st.subheader("Weekly study hours")
        totals = []
        for i in range(7):
            daily_study = [
                e for e in date_events(week + timedelta(days=i)) if e["kind"] == "Study"
            ]
            totals.append(
                round(
                    sum(
                        (
                            datetime.fromisoformat(e["end"])
                            - datetime.fromisoformat(e["start"])
                        ).total_seconds()
                        / 3600
                        for e in daily_study
                    ),
                    2,
                )
            )
        st.caption(f"{sum(totals):g} hours scheduled · week of {week:%d %B}")
        import altair as alt

        frame = pd.DataFrame({"Day": [s[:3] for s in DAYS], "Hours": totals})
        st.altair_chart(
            alt.Chart(frame)
            .mark_bar(color="#766bc5", cornerRadiusTopLeft=4, cornerRadiusTopRight=4)
            .encode(
                x=alt.X("Day:N", sort=frame.Day.tolist()),
                y="Hours:Q",
                tooltip=["Day", "Hours"],
            )
            .properties(height=170),
            width="stretch",
        )
    with right:
        st.subheader("Up next")
        if future:
            entry(future[0], True)
        else:
            st.caption("Your upcoming schedule is clear.")
        st.subheader("Upcoming deadlines")
        for e in deadlines[:5]:
            entry(e, True)
        if not deadlines:
            st.caption("No deadlines on the calendar.")
        st.subheader("This week")
        tiles = []
        for i in range(7):
            day = week + timedelta(days=i)
            count = len(date_events(day))
            tiles.append(
                f'<div class="week-tile {"active" if day == today else ""}" title="{count} scheduled items"><small>{day:%a}</small><b>{day.day}</b><span>{count or "–"}</span></div>'
            )
        st.html('<div class="week-strip">' + "".join(tiles) + "</div>")
        st.caption("Scheduled items per day")
        st.divider()
        st.caption(
            "Your workspace key is in Settings. Save it to return to this timetable."
        )
else:
    st.html('<div class="eyebrow">Academic workspace</div>')
    st.title(page)
if page in ["Class timetable", "Assignments", "Examinations"]:
    manager(
        {
            "Class timetable": "Class",
            "Assignments": "Assignment",
            "Examinations": "Exam",
        }[page]
    )
elif page == "Calendar":
    selected = st.date_input("Selected date", today)
    view = st.radio("Display", ["Month", "Week", "Day"], horizontal=True)
    if view == "Month":
        cells = "".join(f'<b class="weekday">{day[:3]}</b>' for day in DAYS)
        for day in calendar.Calendar().itermonthdates(selected.year, selected.month):
            items = date_events(day)
            labels = "".join(f"<i>{esc(e['title'])}</i>" for e in items[:2])
            cells += f'<div class="day {"today" if day == selected else ""}">{day.day}{labels}</div>'
        st.subheader(selected.strftime("%B %Y"))
        st.html('<div class="month">' + cells + "</div>")
    first = (
        selected - timedelta(days=selected.weekday()) if view == "Week" else selected
    )
    for i in range(7 if view == "Week" else 1):
        day = first + timedelta(days=i)
        st.caption(day.strftime("%A · %d %B"))
        for e in date_events(day):
            entry(e)
        if not date_events(day):
            st.caption("No events.")
    overlaps = rows(
        """SELECT a.title AS first,b.title AS second,max(a.start,b.start) AS moment
        FROM events a JOIN events b ON b.user_id=a.user_id AND a.id<b.id AND b.start<a.end AND b.end>a.start
        LEFT JOIN assignments x ON x.event_id=a.id LEFT JOIN assignments y ON y.event_id=b.id
        WHERE a.user_id=? AND a.deleted=0 AND b.deleted=0 AND coalesce(x.status,'')!='Completed'
        AND coalesce(y.status,'')!='Completed' AND min(a.end,b.end)>=? ORDER BY moment LIMIT 8""",
        (uid, stamp(now())),
    )
    for pair in overlaps:
        st.warning(
            f"Schedule conflict · {pair['first']} and {pair['second']} on {pair['moment'].replace('T', ' ')}. Select an item below to reschedule."
        )
    with st.expander("Add calendar item"):
        kind = st.selectbox("Event type", KINDS)
        editor(kind)
    if records:
        with st.expander("Edit or delete calendar item"):
            e = st.selectbox(
                "Item", records, format_func=lambda e: e["title"] + " · " + e["start"]
            )
            editor(e["kind"], e)
elif page == "AI assistant":
    st.caption(
        "OpenAI connected"
        if os.getenv("OPENAI_API_KEY")
        else "Demo mode · local scheduling rules"
    )
    st.write(
        "Try “Schedule Python class tomorrow at 10 AM” or “Find a free slot for studying Java.”"
    )
    if ss.get("context"):
        st.info(ss.context)
    with st.form("ask", clear_on_submit=True):
        request = st.text_input("What would you like to schedule?", max_chars=1500)
        sent = st.form_submit_button("Send request", type="primary")
    if sent and request.strip():
        ok, response = safe(respond, uid, request, ss.get("context", ""))
        if ok:
            ss.pop("alt", None)
            ss.proposal = response
            if "question" in response:
                ss.context = (ss.get("context", "") + " " + request).strip()
            else:
                ss.pop("context", None)
    p = ss.get("proposal", {})
    if "question" in p:
        st.info(p["question"])
    if "slots" in p:
        st.write(f"Available {p['minutes']}-minute slots")
        st.dataframe(pd.DataFrame({"Start": p["slots"]}), hide_index=True) if p[
            "slots"
        ] else st.info("No matching slots.")
    if "draft" in p:
        d = p["draft"]
        st.subheader("Review proposal")
        entry(d, True)
        st.caption(
            f"Ends {d['end'].replace('T', ' ')} · reminder {d['lead']} minutes before"
        )
        try:
            with transaction() as db:
                check(
                    db,
                    uid,
                    datetime.fromisoformat(d["start"]),
                    datetime.fromisoformat(d["end"]),
                    p.get("id"),
                )
        except Conflict as exc:
            ss.alt = (d, p.get("id"), str(exc))
        except ValueError as exc:
            st.warning(str(exc))
        else:
            if st.button("Confirm and save", type="primary"):
                write_item(d, p.get("id"))
    if p and st.button("Clear request"):
        refresh("Request cleared.")
elif page == "Study planner":
    st.write("Build a study plan around your available hours, assignments and exams.")
    a, b = st.columns(2)
    span = a.selectbox("Plan length", ["Today", "Next 7 days"])
    mins = b.number_input("Minutes per study session", 15, 240, 60, 15)
    difficult = st.text_input("Subject needing extra practice")
    if st.button("Generate study plan", type="primary"):
        ok, result = safe(plan, uid, 1 if span == "Today" else 7, mins, difficult)
        if ok:
            ss.plan = result
    for idx, item in enumerate(ss.get("plan", [])):
        with st.expander(
            item["title"] + " · " + item["start"].replace("T", " "), expanded=True
        ):
            with st.form(f"study{idx}{item['start']}"):
                title = st.text_input("Session name", item["title"])
                dt = datetime.fromisoformat(item["start"])
                day = st.date_input("Study date", dt.date())
                t = st.time_input("Start", dt.time())
                duration = st.number_input(
                    "Session minutes",
                    1,
                    600,
                    int(
                        (datetime.fromisoformat(item["end"]) - dt).total_seconds() / 60
                    ),
                )
                if st.form_submit_button("Confirm session"):
                    start = datetime.combine(day, t)
                    d = dict(
                        item,
                        title=title,
                        start=stamp(start),
                        end=stamp(start + timedelta(minutes=duration)),
                    )
                    try:
                        put(uid, d)
                    except Conflict as exc:
                        ss.alt = (d, None, str(exc))
                    except ValueError as exc:
                        st.warning(str(exc))
                    else:
                        ss.plan.pop(idx)
                        refresh("Study session scheduled.")
    if ss.get("plan") == []:
        st.info(
            "No remaining suggestions. Adjust the duration or choose a longer plan."
        )
elif page == "Notifications":
    generate(uid)
    items = rows(
        """SELECT r.*,e.title,e.start FROM reminders r JOIN events e ON e.id=r.event_id
                LEFT JOIN assignments a ON a.event_id=e.id WHERE e.user_id=? AND e.deleted=0
                AND coalesce(a.status,'')!='Completed' ORDER BY r.due DESC""",
        (uid,),
    )
    for item in items:
        st.write(("✓ " if item["seen"] else "● ") + item["title"])
        st.caption(
            "Starts "
            + item["start"].replace("T", " ")
            + " · Reminder "
            + item["due"].replace("T", " ")
        )
        if not item["seen"] and st.button(
            "Mark as read", key=item["event_id"] + item["due"]
        ):
            with transaction() as db:
                db.execute(
                    "UPDATE reminders SET seen=1 WHERE event_id=? AND due=?",
                    (item["event_id"], item["due"]),
                )
            st.rerun()
    if not items:
        st.info("You’re caught up. Due reminders will appear here.")
elif page == "Settings":
    st.subheader("Workspace")
    st.caption(
        "Keep your access key private. Use it to reopen this workspace on another visit."
    )
    if st.toggle("Show my workspace key"):
        st.code(ss.recovery, language=None)
    with st.expander("Open or create a workspace"):
        key = st.text_input("Existing access key", type="password")
        if st.button("Open workspace"):
            found = login(key)
            if found:
                switch(found, key)
            st.warning("Workspace key not recognized.")
        if st.button("Create empty workspace"):
            switch(*workspace())
    with st.form("settings"):
        name = st.text_input("Display name", user["name"], max_chars=60)
        a, b = st.columns(2)
        opens = a.time_input(
            "Available from", time(user["opens"] // 60, user["opens"] % 60)
        )
        closes = b.time_input(
            "Available until", time(user["closes"] // 60, user["closes"] % 60)
        )
        if st.form_submit_button("Save settings"):
            if not name.strip() or opens >= closes:
                st.warning("Enter a name and a valid availability window.")
            else:
                with transaction() as db:
                    db.execute(
                        "UPDATE users SET name=?,opens=?,closes=? WHERE id=?",
                        (
                            name.strip(),
                            opens.hour * 60 + opens.minute,
                            closes.hour * 60 + closes.minute,
                            uid,
                        ),
                    )
                refresh("Settings saved.")
    st.subheader("Google Calendar")
    if connected:
        st.success("Connected · primary calendar")
        if st.button("Synchronize now"):
            ok, messages = safe(sync, uid)
            if ok:
                ss.worker_status = " · ".join(messages)
                st.warning(ss.worker_status) if messages else st.success(
                    "Synchronized."
                )
        conflicts = rows(
            "SELECT id,title,start FROM events JOIN sync_conflicts ON event_id=id WHERE user_id=?",
            (uid,),
        )
        if conflicts:
            conflict = st.selectbox(
                "Conflicting Google edit",
                conflicts,
                format_func=lambda e: e["title"] + " · " + e["start"],
            )
            if st.button("Accept Google version for this item"):
                ok, _ = safe(take_google, uid, conflict["id"])
                if ok:
                    refresh("Google version accepted.")
        st.caption(
            "Disconnect removes stored credentials. Reconnect only to the same Google account, or create a separate workspace."
        )
        if st.button("Disconnect Google"):
            with transaction() as db:
                db.execute("DELETE FROM google_calendar_tokens WHERE user_id=?", (uid,))
            refresh("Disconnected.")
        if os.getenv("ENABLE_GMAIL") == "1":
            stored = rows("SELECT address FROM email_settings WHERE user_id=?", (uid,))
            email = st.text_input(
                "Email reminders to (leave blank to disable)",
                value=stored[0]["address"] if stored else "",
            )
            if st.button("Save email preference"):
                from email_validator import EmailNotValidError, validate_email

                try:
                    address = (
                        validate_email(email, check_deliverability=False).normalized
                        if email
                        else ""
                    )
                except EmailNotValidError:
                    st.warning("Enter a valid email address.")
                else:
                    with transaction() as db:
                        db.execute("DELETE FROM email_settings WHERE user_id=?", (uid,))
                        if address:
                            db.execute(
                                "INSERT INTO email_settings VALUES(?,?)", (uid, address)
                            )
                    refresh("Email preference saved.")
    elif auth.configured():
        st.info(
            "Connecting will synchronize all items in this workspace, including sample events. Create an empty workspace first if preferred."
        )
        if st.button("Prepare Google connection"):
            ok, url = safe(auth.begin, uid)
            if ok:
                st.link_button("Authorize with Google", url)
    else:
        st.info(
            "Local mode is active. Add Google OAuth credentials and an encryption key to enable calendar sync."
        )
    st.subheader("Project team")
    st.write("Project Lead · poojithagopishetty")
    st.write("Team Members · hasini.j and g.karthik")

if page in (
    "AI assistant",
    "Study planner",
    "Calendar",
    "Assignments",
    "Examinations",
    "Class timetable",
):
    alternatives()
