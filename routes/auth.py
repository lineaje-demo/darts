"""Sign-in: pick a persona and prove it with that user's password."""

from flask import Blueprint, flash, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash

from lib.db import get_db

bp = Blueprint("auth", __name__)


@bp.route("/login", methods=["GET", "POST"])
def login():
    users = get_db().execute("SELECT * FROM users ORDER BY id").fetchall()
    if request.method == "POST":
        chosen = request.form.get("user_id", type=int)
        password = request.form.get("password", "")
        user = next((u for u in users if u["id"] == chosen), None)
        # A session is only established after the credential check passes; a
        # missing/legacy hash column fails closed instead of raising.
        stored = user["password_hash"] if user is not None and "password_hash" in user.keys() else None
        if stored and check_password_hash(stored, password):
            session.clear()
            session["user_id"] = user["id"]
            return redirect(url_for("expenses.index"))
        flash("Unknown user or wrong password.", "error")
    return render_template("login.html", users=users)


@bp.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("auth.login"))
