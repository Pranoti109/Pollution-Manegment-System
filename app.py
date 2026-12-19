"""PollutionWatch - citizen pollution complaint portal (Flask + SQLite).

Citizen flow : photo + location + description  ->  ticket ID  ->  track status
Officer flow : login -> dashboard (scoped to department) -> verify / inspect /
               act / resolve, each step logged with remark (+ optional photo)
Admin flow   : sees everything, assigns department / officer, exports CSV
"""
import csv
import io
import os
import re
import secrets
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from functools import wraps

import click
from flask import (Flask, Response, abort, flash, g, jsonify, redirect,
                   render_template, request, send_from_directory, session,
                   url_for)
from PIL import Image, ImageOps
from werkzeug.security import check_password_hash, generate_password_hash

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
DB_PATH = os.environ.get("DB_PATH", os.path.join(BASE_DIR, "pollution.db"))
UPLOAD_DIR = os.environ.get("UPLOAD_DIR", os.path.join(BASE_DIR, "uploads"))
RATE_LIMIT = int(os.environ.get("RATE_LIMIT", "5"))  # complaints / IP / hour
IST = timezone(timedelta(hours=5, minutes=30))

Image.MAX_IMAGE_PIXELS = 50_000_000

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "dev-secret-change-me")
app.config["MAX_CONTENT_LENGTH"] = 12 * 1024 * 1024  # 12 MB upload cap
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

os.makedirs(UPLOAD_DIR, exist_ok=True)

# --------------------------------------------------------------------------
# Domain config - edit these to match your real departments / workflow
# --------------------------------------------------------------------------
DEPARTMENTS = {
    "MPCB": "MPCB Regional Office",
    "MUNICIPAL": "Municipal Corporation - Health Dept",
    "POLICE": "Police (Noise Cell)",
}

CATEGORIES = {
    "air": {"label": "Air pollution (smoke, dust, fumes)", "dept": "MPCB", "priority": "medium"},
    "waste_burning": {"label": "Garbage / waste burning", "dept": "MUNICIPAL", "priority": "medium"},
    "water": {"label": "Water pollution (river, lake, drain)", "dept": "MPCB", "priority": "high"},
    "industrial": {"label": "Industrial discharge / chemical", "dept": "MPCB", "priority": "high"},
    "construction": {"label": "Construction dust / debris", "dept": "MUNICIPAL", "priority": "medium"},
    "noise": {"label": "Noise pollution", "dept": "POLICE", "priority": "low"},
    "other": {"label": "Other pollution", "dept": "MUNICIPAL", "priority": "low"},
}

STATUSES = [
    ("submitted", "Submitted"),
    ("under_review", "Under review"),
    ("inspection", "Inspection ongoing"),
    ("action_taken", "Action taken"),
    ("resolved", "Resolved"),
    ("rejected", "Rejected"),
]
STATUS_LABEL = dict(STATUSES)
PROGRESS_STEPS = ["submitted", "under_review", "inspection", "action_taken", "resolved"]

# --------------------------------------------------------------------------
# Database
# --------------------------------------------------------------------------
SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    full_name TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('admin','officer')),
    department TEXT
);
CREATE TABLE IF NOT EXISTS citizen_accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL COLLATE NOCASE UNIQUE,
    password_hash TEXT NOT NULL,
    full_name TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS complaints (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket TEXT UNIQUE NOT NULL,
    category TEXT NOT NULL,
    description TEXT NOT NULL,
    address TEXT,
    city TEXT,
    lat REAL,
    lng REAL,
    photo TEXT NOT NULL,
    reporter_name TEXT,
    reporter_phone TEXT,
    status TEXT NOT NULL DEFAULT 'submitted',
    priority TEXT NOT NULL DEFAULT 'medium',
    department TEXT NOT NULL,
    assigned_to INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS updates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    complaint_id INTEGER NOT NULL REFERENCES complaints(id),
    status TEXT NOT NULL,
    remark TEXT NOT NULL,
    action_photo TEXT,
    by_name TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_c_status ON complaints(status);
CREATE INDEX IF NOT EXISTS idx_c_dept ON complaints(department);
CREATE INDEX IF NOT EXISTS idx_u_complaint ON updates(complaint_id);
"""

def now():
    return datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S")


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    db = sqlite3.connect(DB_PATH)
    db.executescript(SCHEMA)
    db.commit()
    db.close()


init_db()


def create_staff_account(username, password, full_name, role, department=None):
    db = sqlite3.connect(DB_PATH)
    try:
        db.execute(
            "INSERT INTO users (username, password_hash, full_name, role, department) "
            "VALUES (?,?,?,?,?)",
            (username, generate_password_hash(password), full_name, role, department),
        )
        db.commit()
    except sqlite3.IntegrityError as exc:
        raise click.ClickException(f"Username '{username}' already exists.") from exc
    finally:
        db.close()


@app.cli.command("create-admin")
@click.option("--username", prompt=True)
@click.option("--full-name", prompt=True)
@click.password_option()
def create_admin(username, full_name, password):
    """Create an admin account without exposing admin registration publicly."""
    create_staff_account(username, password, full_name, "admin")
    click.echo(f"Admin account '{username}' created.")


@app.cli.command("create-officer")
@click.option("--username", prompt=True)
@click.option("--full-name", prompt=True)
@click.option("--department", type=click.Choice(sorted(DEPARTMENTS)), required=True)
@click.password_option()
def create_officer(username, full_name, department, password):
    """Create an officer account for a department."""
    create_staff_account(username, password, full_name, "officer", department)
    click.echo(f"Officer account '{username}' created for {department}.")


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------


def csrf_token():
    if "_csrf" not in session:
        session["_csrf"] = secrets.token_hex(16)
    return session["_csrf"]


@app.before_request
def csrf_protect():
    if request.method == "POST":
        sent = request.form.get("_csrf", "")
        if not sent or not secrets.compare_digest(sent, session.get("_csrf", "")):
            abort(400, "Invalid or missing form token. Please go back and retry.")


@app.context_processor
def inject_globals():
    return {
        "csrf_token": csrf_token,
        "STATUSES": STATUSES,
        "CATEGORIES": CATEGORIES,
        "DEPARTMENTS": DEPARTMENTS,
        "PROGRESS_STEPS": PROGRESS_STEPS,
        "STATUS_LABEL": STATUS_LABEL,
        "current_user": session.get("username"),
        "current_name": session.get("full_name"),
        "current_role": session.get("role"),
    }


@app.template_filter("cat")
def cat_label(key):
    return CATEGORIES.get(key, {}).get("label", key)


@app.template_filter("status")
def status_label(key):
    return STATUS_LABEL.get(key, key)


@app.template_filter("dept")
def dept_label(key):
    return DEPARTMENTS.get(key, key or "-")


@app.template_filter("when")
def when(value):
    try:
        return datetime.strptime(value, "%Y-%m-%d %H:%M:%S").strftime("%d %b %Y, %I:%M %p")
    except (TypeError, ValueError):
        return value or ""


def to_float(value, lo, hi):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if lo <= v <= hi else None


def save_photo(file_storage):
    """Validate, auto-rotate, shrink and store an uploaded image as JPEG."""
    try:
        img = Image.open(file_storage.stream)
        img = ImageOps.exif_transpose(img).convert("RGB")
    except Exception:
        raise ValueError("That file is not a valid image. Please upload a JPG or PNG photo.")
    img.thumbnail((1600, 1600))
    name = f"{secrets.token_hex(10)}.jpg"
    img.save(os.path.join(UPLOAD_DIR, name), "JPEG", quality=82, optimize=True)
    return name


_hits = {}


def rate_limited(ip):
    t = time.time()
    recent = [x for x in _hits.get(ip, []) if t - x < 3600]
    if len(recent) >= RATE_LIMIT:
        _hits[ip] = recent
        return True
    recent.append(t)
    _hits[ip] = recent
    return False


def new_ticket(db):
    while True:
        ticket = f"PW{datetime.now(IST):%y}-{secrets.token_hex(3).upper()}"
        if not db.execute("SELECT 1 FROM complaints WHERE ticket=?", (ticket,)).fetchone():
            return ticket


def login_required(role=None):
    def deco(fn):
        @wraps(fn)
        def wrapper(*a, **kw):
            if "uid" not in session:
                account_type = "user" if role == "user" else "admin"
                return redirect(url_for("login", account_type=account_type, next=request.path))
            allowed_roles = role or ("admin", "officer")
            if isinstance(allowed_roles, str):
                allowed_roles = (allowed_roles,)
            if session.get("role") not in allowed_roles:
                abort(403)
            return fn(*a, **kw)
        return wrapper
    return deco


def scope():
    """SQL fragment limiting complaints to what this user may see."""
    if session.get("role") == "admin":
        return "1=1", []
    return "c.department = ?", [session.get("department")]


def get_allowed_complaint(cid):
    clause, params = scope()
    row = get_db().execute(
        f"SELECT c.*, u.full_name AS officer_name FROM complaints c "
        f"LEFT JOIN users u ON u.id = c.assigned_to WHERE c.id = ? AND {clause}",
        [cid] + params,
    ).fetchone()
    if row is None:
        abort(404)
    return row


# --------------------------------------------------------------------------
# Citizen routes
# --------------------------------------------------------------------------


@app.route("/")
def index():
    if "uid" in session:
        if session.get("role") == "user":
            return redirect(url_for("report"))
        return redirect(url_for("dashboard"))
    return render_template("index.html")


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "GET":
        return render_template("register.html", form={})

    f = request.form
    full_name = f.get("full_name", "").strip()
    username = f.get("username", "").strip()
    password = f.get("password", "")
    confirm_password = f.get("confirm_password", "")

    errors = []
    if len(full_name) < 2 or len(full_name) > 80:
        errors.append("Enter your name (2 to 80 characters).")
    if not re.fullmatch(r"[A-Za-z0-9_.-]{3,32}", username):
        errors.append("Username must be 3 to 32 characters: letters, numbers, dot, dash or underscore.")
    if len(password) < 8 or len(password) > 128:
        errors.append("Password must be between 8 and 128 characters.")
    if password != confirm_password:
        errors.append("Passwords do not match.")

    if errors:
        for error in errors:
            flash(error, "error")
        return render_template("register.html", form=f), 400

    db = get_db()
    try:
        cursor = db.execute(
            "INSERT INTO citizen_accounts (username, password_hash, full_name, created_at) "
            "VALUES (?,?,?,?)",
            (username, generate_password_hash(password), full_name, now()),
        )
        db.commit()
    except sqlite3.IntegrityError:
        flash("That username is already registered. Choose another one.", "error")
        return render_template("register.html", form=f), 409

    session.clear()
    session.update(uid=cursor.lastrowid, username=username, full_name=full_name, role="user")
    flash("Your account has been created.", "ok")
    return redirect(url_for("report"))


@app.route("/report", methods=["GET", "POST"])
@login_required("user")
def report():
    if request.method == "GET":
        return render_template("report.html", form={})

    f = request.form
    category = f.get("category", "")
    description = f.get("description", "").strip()
    address = f.get("address", "").strip()[:300]
    city = f.get("city", "").strip()[:80] or "Nagpur"
    name = f.get("name", "").strip()[:80]
    phone = f.get("phone", "").strip()[:20]
    lat = to_float(f.get("lat"), -90, 90)
    lng = to_float(f.get("lng"), -180, 180)
    photo_file = request.files.get("photo")

    errors = []
    if category not in CATEGORIES:
        errors.append("Please choose the type of pollution.")
    if len(description) < 10:
        errors.append("Please describe the problem in at least 10 characters.")
    if len(description) > 1500:
        errors.append("Description is too long (max 1500 characters).")
    if not address and (lat is None or lng is None):
        errors.append("Please type the address/landmark or tap 'Use my location'.")
    if phone and not re.fullmatch(r"[0-9+\- ]{7,20}", phone):
        errors.append("Phone number looks invalid.")
    if not photo_file or not photo_file.filename:
        errors.append("A photo of the pollution is required.")

    photo = None
    if not errors:
        if rate_limited(request.remote_addr or "?"):
            errors.append("Too many complaints from this device. Please try again later.")
        else:
            try:
                photo = save_photo(photo_file)
            except ValueError as exc:
                errors.append(str(exc))

    if errors:
        for e in errors:
            flash(e, "error")
        return render_template("report.html", form=f), 400

    db = get_db()
    ticket = new_ticket(db)
    ts = now()
    cat = CATEGORIES[category]
    cur = db.execute(
        "INSERT INTO complaints (ticket, category, description, address, city, lat, lng, photo, "
        "reporter_name, reporter_phone, status, priority, department, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (ticket, category, description, address, city, lat, lng, photo, name, phone,
         "submitted", cat["priority"], cat["dept"], ts, ts),
    )
    db.execute(
        "INSERT INTO updates (complaint_id, status, remark, by_name, created_at) VALUES (?,?,?,?,?)",
        (cur.lastrowid, "submitted",
         f"Complaint received and routed to {DEPARTMENTS[cat['dept']]}.", "System", ts),
    )
    db.commit()
    return redirect(url_for("success", ticket=ticket))


@app.route("/success/<ticket>")
def success(ticket):
    row = get_db().execute("SELECT ticket, department FROM complaints WHERE ticket=?", (ticket,)).fetchone()
    if not row:
        abort(404)
    return render_template("success.html", c=row)


@app.route("/track", methods=["GET"])
def track():
    ticket = request.args.get("ticket", "").strip().upper()
    if not ticket:
        return render_template("track.html", c=None, updates=[], searched=False)
    db = get_db()
    c = db.execute("SELECT * FROM complaints WHERE ticket=?", (ticket,)).fetchone()
    updates = []
    if c:
        updates = db.execute(
            "SELECT * FROM updates WHERE complaint_id=? ORDER BY id DESC", (c["id"],)
        ).fetchall()
    return render_template("track.html", c=c, updates=updates, searched=True, ticket=ticket)


@app.route("/map")
def public_map():
    return render_template("map.html")


@app.route("/api/map")
def api_map():
    """Public, privacy-safe feed: no names, phones or free-text addresses."""
    rows = get_db().execute(
        "SELECT ticket, category, status, lat, lng, city, created_at FROM complaints "
        "WHERE lat IS NOT NULL AND lng IS NOT NULL AND status != 'rejected' "
        "ORDER BY id DESC LIMIT 500"
    ).fetchall()
    return jsonify([
        {"ticket": r["ticket"], "category": cat_label(r["category"]), "status": r["status"],
         "status_label": status_label(r["status"]), "lat": r["lat"], "lng": r["lng"],
         "city": r["city"], "date": when(r["created_at"])}
        for r in rows
    ])


@app.route("/uploads/<path:filename>")
def uploaded(filename):
    return send_from_directory(UPLOAD_DIR, filename, max_age=86400)


# --------------------------------------------------------------------------
# Officer / admin routes
# --------------------------------------------------------------------------


@app.route("/login", defaults={"account_type": None}, methods=["GET"])
@app.route("/login/<account_type>", methods=["GET", "POST"])
def login(account_type):
    if account_type is None:
        return render_template("index.html")
    if account_type not in ("admin", "user"):
        abort(404)

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        if account_type == "user":
            user = get_db().execute(
                "SELECT id, username, password_hash, full_name FROM citizen_accounts WHERE username=?",
                (username,),
            ).fetchone()
            role = "user"
            department = None
        else:
            user = get_db().execute(
                "SELECT * FROM users WHERE username=? AND role IN ('admin','officer')",
                (username,),
            ).fetchone()
            role = user["role"] if user else None
            department = user["department"] if user else None

        if user and check_password_hash(user["password_hash"], password):
            session.clear()
            session.update(uid=user["id"], username=user["username"], full_name=user["full_name"],
                           role=role, department=department)
            nxt = request.args.get("next", "")
            if not nxt.startswith("/") or nxt.startswith("//"):
                nxt = url_for("report") if role == "user" else url_for("dashboard")
            return redirect(nxt)
        flash("Wrong username or password.", "error")
        return render_template("login.html", account_type=account_type), 401
    return render_template("login.html", account_type=account_type)


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("index"))


@app.route("/dashboard")
@login_required()
def dashboard():
    db = get_db()
    clause, params = scope()
    where, args = [clause], list(params)

    status = request.args.get("status", "")
    category = request.args.get("category", "")
    q = request.args.get("q", "").strip()
    if status in STATUS_LABEL:
        where.append("c.status = ?")
        args.append(status)
    if category in CATEGORIES:
        where.append("c.category = ?")
        args.append(category)
    if q:
        where.append("(c.ticket LIKE ? OR c.address LIKE ? OR c.description LIKE ? OR c.city LIKE ?)")
        args += [f"%{q}%"] * 4

    rows = db.execute(
        "SELECT c.*, u.full_name AS officer_name FROM complaints c "
        "LEFT JOIN users u ON u.id = c.assigned_to "
        f"WHERE {' AND '.join(where)} "
        "ORDER BY (c.status IN ('resolved','rejected')), "
        "CASE c.priority WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END, c.id DESC LIMIT 300",
        args,
    ).fetchall()

    counts = {k: 0 for k, _ in STATUSES}
    for r in db.execute(f"SELECT c.status, COUNT(*) n FROM complaints c WHERE {clause} GROUP BY c.status", params):
        counts[r["status"]] = r["n"]
    counts["total"] = sum(counts[k] for k, _ in STATUSES)
    counts["open"] = counts["total"] - counts["resolved"] - counts["rejected"]

    return render_template("dashboard.html", rows=rows, counts=counts,
                           f_status=status, f_category=category, q=q)


@app.route("/complaint/<int:cid>")
@login_required()
def complaint_detail(cid):
    c = get_allowed_complaint(cid)
    db = get_db()
    updates = db.execute("SELECT * FROM updates WHERE complaint_id=? ORDER BY id DESC", (cid,)).fetchall()
    officers = []
    if session["role"] == "admin":
        officers = db.execute(
            "SELECT id, full_name, department FROM users WHERE role='officer' ORDER BY department, full_name"
        ).fetchall()
    return render_template("complaint_detail.html", c=c, updates=updates, officers=officers)


@app.route("/complaint/<int:cid>/update", methods=["POST"])
@login_required()
def update_complaint(cid):
    c = get_allowed_complaint(cid)
    status = request.form.get("status", "")
    remark = request.form.get("remark", "").strip()
    if status not in STATUS_LABEL:
        abort(400, "Unknown status.")
    if len(remark) < 5:
        flash("Please write a short remark (min 5 characters) explaining the update.", "error")
        return redirect(url_for("complaint_detail", cid=cid))

    action_photo = None
    f = request.files.get("photo")
    if f and f.filename:
        try:
            action_photo = save_photo(f)
        except ValueError as exc:
            flash(str(exc), "error")
            return redirect(url_for("complaint_detail", cid=cid))

    db = get_db()
    ts = now()
    db.execute(
        "UPDATE complaints SET status=?, updated_at=?, assigned_to=COALESCE(assigned_to, ?) WHERE id=?",
        (status, ts, session["uid"] if session["role"] == "officer" else None, cid),
    )
    db.execute(
        "INSERT INTO updates (complaint_id, status, remark, action_photo, by_name, created_at) "
        "VALUES (?,?,?,?,?,?)",
        (cid, status, remark[:1000], action_photo, session["full_name"], ts),
    )
    db.commit()
    flash(f"Status updated to '{STATUS_LABEL[status]}'.", "ok")
    return redirect(url_for("complaint_detail", cid=cid))


@app.route("/complaint/<int:cid>/assign", methods=["POST"])
@login_required("admin")
def assign_complaint(cid):
    c = get_allowed_complaint(cid)
    dept = request.form.get("department", "")
    officer_id = request.form.get("officer_id", "")
    if dept not in DEPARTMENTS:
        abort(400, "Unknown department.")

    db = get_db()
    officer = None
    if officer_id:
        officer = db.execute(
            "SELECT * FROM users WHERE id=? AND role='officer' AND department=?", (officer_id, dept)
        ).fetchone()
        if not officer:
            flash("That officer does not belong to the chosen department.", "error")
            return redirect(url_for("complaint_detail", cid=cid))

    ts = now()
    new_status = "under_review" if c["status"] == "submitted" else c["status"]
    db.execute(
        "UPDATE complaints SET department=?, assigned_to=?, status=?, updated_at=? WHERE id=?",
        (dept, officer["id"] if officer else None, new_status, ts, cid),
    )
    who = f" to {officer['full_name']}" if officer else ""
    db.execute(
        "INSERT INTO updates (complaint_id, status, remark, by_name, created_at) VALUES (?,?,?,?,?)",
        (cid, new_status, f"Assigned to {DEPARTMENTS[dept]}{who}.", session["full_name"], ts),
    )
    db.commit()
    flash("Assignment saved.", "ok")
    return redirect(url_for("complaint_detail", cid=cid))


@app.route("/export.csv")
@login_required()
def export_csv():
    clause, params = scope()
    rows = get_db().execute(
        "SELECT c.ticket, c.created_at, c.category, c.status, c.priority, c.department, c.city, "
        "c.address, c.lat, c.lng, c.description, c.reporter_name, c.reporter_phone, "
        "u.full_name AS officer FROM complaints c LEFT JOIN users u ON u.id=c.assigned_to "
        f"WHERE {clause} ORDER BY c.id DESC", params,
    ).fetchall()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Ticket", "Created", "Category", "Status", "Priority", "Department", "City",
                "Address", "Lat", "Lng", "Description", "Reporter", "Phone", "Officer"])
    for r in rows:
        w.writerow([r["ticket"], r["created_at"], cat_label(r["category"]), status_label(r["status"]),
                    r["priority"], dept_label(r["department"]), r["city"], r["address"], r["lat"], r["lng"],
                    r["description"], r["reporter_name"], r["reporter_phone"], r["officer"] or ""])
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=complaints.csv"})


@app.errorhandler(400)
@app.errorhandler(403)
@app.errorhandler(404)
@app.errorhandler(413)
def http_error(err):
    code = getattr(err, "code", 500)
    msg = {413: "That file is too large (max 12 MB)."}.get(code, getattr(err, "description", ""))
    return render_template("error.html", code=code, msg=msg), code


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "5000")),
            debug=os.environ.get("FLASK_DEBUG") == "1")
