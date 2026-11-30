"""Viewing and exporting attendance records."""

import csv
import datetime
import io

from flask import Blueprint, Response, render_template, request

from .. import ask
from ..attendance_db import (
    PAGE_SIZE,
    archive_summary,
    get_all_attendance,
    get_todays_attendance,
)
from ..audit import audit
from ..clock import local_date
from ..decorators import admin_required, login_required
from ..ratelimit import rate_limit

records_bp = Blueprint("records", __name__)


@records_bp.route("/attendance/today")
@login_required
def attendance_today():
    records = get_todays_attendance()
    # the template shows today's date in the subtitle, so pass it in as a second variable.
    # anything passed here becomes a normal variable inside the html: {{ today }}
    today = local_date()

    # a row is (name, date, time_in, time_out, confidence, course). counting the ones with no
    # time_out here rather than in the template, because jinja cannot index a plain tuple
    # by position from inside a filter like selectattr
    still_here = sum(1 for row in records if not row[3])

    return render_template(
        "attendance_today.html", records=records, today=today, still_here=still_here
    )


@records_bp.route("/attendance/all")
@login_required
def attendance_all():
    # type=int makes Flask hand back None rather than raising on "?page=banana", so a
    # mangled url shows page one instead of a 500
    page = request.args.get("page", default=1, type=int) or 1
    query = (request.args.get("q") or "").strip()

    total, people, days = archive_summary(query)
    # ceiling division without importing math: how many pages of PAGE_SIZE this needs,
    # and at least one so an empty archive still renders "page 1 of 1"
    pages = max(1, -(-total // PAGE_SIZE))
    # clamped rather than 404'd: ?page=999 on a shrinking archive is a stale bookmark,
    # not an error worth blocking someone with
    page = min(max(page, 1), pages)

    records = get_all_attendance(
        limit=PAGE_SIZE, offset=(page - 1) * PAGE_SIZE, query=query
    )

    return render_template(
        "attendance_all.html",
        records=records,
        page=page,
        pages=pages,
        total=total,
        people=people,
        days=days,
        query=query,
        page_size=PAGE_SIZE,
    )


@records_bp.route("/attendance/export")
@admin_required
def export_attendance():
    records = get_all_attendance()

    # build the file in memory rather than writing it to disk. writing to disk would
    # raise questions this avoids entirely: where the temp file lives, what happens when
    # two people export at once, and who deletes it afterwards.
    output = io.StringIO()
    writer = csv.writer(output)
    # "Distance", not "Confidence": it is the face distance, so lower means a closer match
    writer.writerow(["Name", "Date", "Time In", "Time Out", "Distance", "Class"])  # header
    # a cell starting with = + - or @ is run as a formula by Excel: a quote in front keeps it text
    writer.writerows([[f"'{cell}" if isinstance(cell, str) and cell[:1] in "=+-@" else cell
                       for cell in record] for record in records])

    return Response(
        output.getvalue(),  # the entire in-memory file as a string
        mimetype="text/csv",  # tells the browser what kind of file this is
        # Content-Disposition: attachment is the standard http mechanism that makes the
        # browser download the response as a file instead of displaying it
        headers={"Content-Disposition": "attachment; filename=attendance.csv"},
    )


@records_bp.route("/attendance/ask", methods=["GET", "POST"])
@admin_required
# Gemini's free tier allows only a few requests a minute, so this stays well inside it
@rate_limit(limit=10, per_seconds=60, template="attendance_ask.html")
def ask_register():
    """A question in plain English, answered from the register (see attendance/ask.py)."""
    if not ask.enabled():
        return render_template("attendance_ask.html", disabled=True)
    if request.method == "GET":
        return render_template("attendance_ask.html")

    question = request.form.get("question", "").strip()[:300]
    if not question:
        return render_template("attendance_ask.html", error="Type a question first.")
    audit("register.asked", question=question)
    try:
        sql, explanation = ask.ask_gemini(question, datetime.date.fromisoformat(local_date()))
        if not sql:
            raise ask.AskError(explanation or "That can't be answered from the register.")
        columns, rows = ask.run_query(sql)
    except ask.AskError as error:
        return render_template("attendance_ask.html", question=question, error=str(error))
    return render_template("attendance_ask.html", question=question, sql=sql,
                           explanation=explanation, columns=columns, rows=rows,
                           max_rows=ask.MAX_ROWS)
