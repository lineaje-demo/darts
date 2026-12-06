"""Spend summaries, CSV export and the month-end pack."""

import csv
import os
import re
import shutil
import subprocess
import tempfile

from flask import current_app

from lib.db import get_db
from services import receipts

STATUSES = ("approved", "submitted", "flagged", "rejected", "draft")
# Pack names must be plain file names: no path separators, no leading dot
# (so no absolute paths, no ".." traversal, no hidden files).
PACK_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
CSV_HEADER = ["id", "employee", "date", "merchant", "category", "amount", "status", "description"]


def fetch_expenses(status: str | None = None, month: str | None = None):
    sql = "SELECT e.*, u.name AS employee FROM expenses e JOIN users u ON u.id = e.user_id WHERE 1 = 1"
    params: list = []
    if status:
        sql += " AND e.status = ?"
        params.append(status)
    if month:
        sql += " AND substr(e.spent_on, 1, 7) = ?"
        params.append(month)
    return get_db().execute(sql + " ORDER BY e.spent_on", params).fetchall()


def approved_totals(group_by: str):
    queries = {
        "category": "SELECT category AS label, COUNT(*) AS n, SUM(amount_cents) AS total FROM expenses"
                    " WHERE status = 'approved' GROUP BY category ORDER BY total DESC",
        "employee": "SELECT u.name AS label, COUNT(*) AS n, SUM(e.amount_cents) AS total FROM expenses e"
                    " JOIN users u ON u.id = e.user_id WHERE e.status = 'approved' GROUP BY u.id ORDER BY total DESC",
    }
    return get_db().execute(queries[group_by]).fetchall()


def write_csv(out, expenses) -> None:
    writer = csv.writer(out)
    writer.writerow(CSV_HEADER)
    for e in expenses:
        writer.writerow([e["id"], e["employee"], e["spent_on"], e["merchant"], e["category"],
                         f"{e['amount_cents'] / 100:.2f}", e["status"], e["description"]])


def build_month_end_pack(month: str, pack_name: str) -> str:
    """Bundle the month's approved expenses (CSV + receipts) into ``<pack_name>.tar.gz``."""
    if not PACK_NAME.fullmatch(pack_name):
        raise ValueError("Invalid pack name")
    reports_dir = current_app.config["REPORTS_DIR"]
    workdir = tempfile.mkdtemp(dir=reports_dir)
    try:
        expenses = fetch_expenses("approved", month)
        with open(os.path.join(workdir, "expenses.csv"), "w", newline="", encoding="utf-8") as fh:
            write_csv(fh, expenses)
        os.makedirs(os.path.join(workdir, "receipts"))
        for e in expenses:
            if not e["receipt"]:
                continue
            try:
                src = receipts.receipt_path(e["receipt"])
            except receipts.ReceiptError:
                continue
            if os.path.isfile(src):
                shutil.copy(src, os.path.join(workdir, "receipts"))

        archive = f"{pack_name}.tar.gz"
        subprocess.run(f"tar -czf {os.path.join(reports_dir, archive)} -C {workdir} .", shell=True, check=True)
        return archive
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
