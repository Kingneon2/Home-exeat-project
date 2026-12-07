"""
Trinity University - Home / Day Exeat backend
Flask + SQLite. Run:  python app.py   then open http://localhost:5000
"""
import os
import re
import smtplib
import sqlite3
import hmac
import threading
from datetime import date, datetime, timedelta
from email.message import EmailMessage

from flask import Flask, jsonify, request, send_from_directory, g, session, redirect, abort

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PUBLIC_DIR = os.path.join(BASE_DIR, "public")
DB_PATH = os.environ.get("DB_PATH", os.path.join(BASE_DIR, "exeat.db"))


def load_env_file():
    """Tiny .env loader so you don't need extra packages."""
    path = os.path.join(BASE_DIR, ".env")
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


load_env_file()

ADMIN_TOKEN = os.environ.get("ADMIN_TOKEN", "")
SMTP_HOST = os.environ.get("SMTP_HOST", "")
SMTP_PORT = int(os.environ.get("SMTP_PORT", "587"))
SMTP_USER = os.environ.get("SMTP_USER", "")
SMTP_PASS = os.environ.get("SMTP_PASS", "")
WARDEN_EMAIL = os.environ.get("WARDEN_EMAIL", "danielhall@trinityuniversity.edu.ng")

# Login accounts (change here, or override in .env)
ADMIN_USER = os.environ.get("ADMIN_USER", "admin")
ADMIN_PASS = os.environ.get("ADMIN_PASS", "admin")
STUDENT_NAME = os.environ.get("STUDENT_NAME", "Mmakam David")
STUDENT_PASS = os.environ.get("STUDENT_PASS", "2501110046")
STUDENT_MATRIC = os.environ.get("STUDENT_MATRIC", "2501110046")

EXEAT_TYPES = {"Home Exeat", "Day Exeat"}
PURPOSES = {"Family Function", "Examination", "Health Grounds", "Visa Interview", "Other"}
STATUSES = {"Pending", "Approved", "Rejected"}

app = Flask(__name__, static_folder=None)
app.secret_key = os.environ.get("SECRET_KEY") or os.urandom(32)
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax")


# ---------------------------------------------------------------- database
def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    with sqlite3.connect(DB_PATH) as db:
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS applications (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                full_name    TEXT NOT NULL,
                course       TEXT NOT NULL,
                matric       TEXT NOT NULL,
                student_email TEXT,
                phone        TEXT NOT NULL,
                room         TEXT NOT NULL,
                exeat_type   TEXT NOT NULL,
                purpose      TEXT NOT NULL,
                explanation  TEXT,
                exit_date    TEXT NOT NULL,
                return_date  TEXT NOT NULL,
                status       TEXT NOT NULL DEFAULT 'Pending',
                warden_note  TEXT,
                created_at   TEXT NOT NULL,
                updated_at   TEXT NOT NULL
            )
            """
        )
        db.execute("CREATE INDEX IF NOT EXISTS idx_matric ON applications(matric)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_status ON applications(status)")


# ------------------------------------------------------------------- email
def _send(msg):
    if not SMTP_HOST:
        print("\n--- EMAIL (SMTP not configured, printing instead) ---")
        print(f"To: {msg['To']}\nSubject: {msg['Subject']}\n\n{msg.get_content()}")
        print("-----------------------------------------------------\n")
        return
    try:
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=15) as s:
            s.starttls()
            if SMTP_USER:
                s.login(SMTP_USER, SMTP_PASS)
            s.send_message(msg)
    except Exception as exc:  # never let email problems break the request
        print(f"[email error] {exc}")


def send_email_async(to, subject, body):
    if not to:
        return
    msg = EmailMessage()
    msg["From"] = SMTP_USER or "exeat@trinityuniversity.edu.ng"
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    threading.Thread(target=_send, args=(msg,), daemon=True).start()


def application_summary(a):
    return (
        f"Reference: EX-{a['id']:05d}\n"
        f"Full Name: {a['full_name']}\n"
        f"Course of Study: {a['course']}\n"
        f"Matriculation Number: {a['matric']}\n"
        f"Parent/Guardian Phone: {a['phone']}\n"
        f"Room Number: {a['room']}\n\n"
        f"Type: {a['exeat_type']}\n"
        f"Purpose: {a['purpose']}\n"
        f"Additional Explanation: {a['explanation'] or '-'}\n"
        f"Expected Exit Date: {a['exit_date']}\n"
        f"Expected Return Date: {a['return_date']}\n"
        f"Status: {a['status']}\n"
    )


# -------------------------------------------------------------- validation
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PHONE_RE = re.compile(r"^\+?[0-9\s\-]{7,20}$")


def validate(data):
    errors = {}

    def text(key, label, max_len=120, required=True):
        val = str(data.get(key, "") or "").strip()
        if required and not val:
            errors[key] = f"{label} is required."
        elif len(val) > max_len:
            errors[key] = f"{label} is too long (max {max_len} characters)."
        return val

    clean = {
        "full_name": text("name", "Full name"),
        "course": text("course", "Course of study"),
        "matric": text("matric", "Matriculation number", 30).upper(),
        "room": text("room", "Room number", 20),
        "explanation": text("explanation", "Explanation", 1000, required=False),
        "student_email": text("email", "Email", 120, required=False),
    }

    phone = text("phone", "Phone number", 20)
    if phone and not PHONE_RE.match(phone):
        errors["phone"] = "Enter a valid phone number."
    clean["phone"] = phone

    if clean["student_email"] and not EMAIL_RE.match(clean["student_email"]):
        errors["email"] = "Enter a valid email address."

    etype = str(data.get("type", "")).strip()
    if etype not in EXEAT_TYPES:
        errors["type"] = "Select a valid exeat type."
    clean["exeat_type"] = etype

    purpose = str(data.get("purpose", "")).strip()
    if purpose not in PURPOSES:
        errors["purpose"] = "Select a valid purpose."
    clean["purpose"] = purpose
    if purpose == "Other" and not clean["explanation"]:
        errors["explanation"] = "Please explain when the purpose is 'Other'."

    exit_d = ret_d = None
    try:
        exit_d = date.fromisoformat(str(data.get("exitDate", "")))
    except ValueError:
        errors["exitDate"] = "Enter a valid exit date."
    try:
        ret_d = date.fromisoformat(str(data.get("returnDate", "")))
    except ValueError:
        errors["returnDate"] = "Enter a valid return date."

    if exit_d and "exitDate" not in errors:
        # "at least 48 hours before departure" -> exit date must be 2+ days away
        if exit_d < date.today() + timedelta(days=2):
            errors["exitDate"] = "Applications must be made at least 48 hours before departure."
    if exit_d and ret_d and ret_d < exit_d:
        errors["returnDate"] = "Returning date cannot be earlier than exit date."
    if etype == "Day Exeat" and exit_d and ret_d and ret_d != exit_d:
        errors["returnDate"] = "A Day Exeat must return on the same day."

    clean["exit_date"] = exit_d.isoformat() if exit_d else ""
    clean["return_date"] = ret_d.isoformat() if ret_d else ""
    return clean, errors


# -------------------------------------------------------------------- auth
def _same(a, b):
    return hmac.compare_digest(str(a).encode("utf-8"), str(b).encode("utf-8"))


def _norm(name):
    return " ".join(str(name).split()).lower()


def require_admin():
    """Allow a logged-in admin session (or the old X-Admin-Token header)."""
    if session.get("role") == "admin":
        return None
    token = request.headers.get("X-Admin-Token", "")
    if ADMIN_TOKEN and hmac.compare_digest(token, ADMIN_TOKEN):
        return None
    return jsonify(error="Unauthorized"), 401


def require_student():
    if session.get("role") != "student":
        return jsonify(error="Please log in as a student."), 401
    return None


@app.post("/api/login")
def login():
    data = request.get_json(silent=True) or {}
    role = data.get("role")
    username = str(data.get("username", ""))
    password = str(data.get("password", ""))

    if role == "admin":
        if _same(username.strip().lower(), ADMIN_USER.lower()) and _same(password, ADMIN_PASS):
            session.clear()
            session["role"] = "admin"
            session["name"] = "Hall Warden"
            return jsonify(role="admin", redirect="/admin")
    elif role == "student":
        if _same(_norm(username), _norm(STUDENT_NAME)) and _same(password, STUDENT_PASS):
            session.clear()
            session["role"] = "student"
            session["name"] = STUDENT_NAME
            session["matric"] = STUDENT_MATRIC.upper()
            return jsonify(role="student", redirect="/student")
    else:
        return jsonify(error="Choose Student or Admin login."), 400

    return jsonify(error="Incorrect username or password."), 401


@app.post("/api/logout")
def logout():
    session.clear()
    return jsonify(ok=True)


@app.get("/api/me")
def me():
    if "role" not in session:
        return jsonify(error="Not logged in"), 401
    return jsonify(role=session["role"], name=session.get("name"), matric=session.get("matric"))


# ------------------------------------------------------------------ routes
@app.post("/api/exeat")
def submit_exeat():
    denied = require_student()
    if denied:
        return denied
    data = request.get_json(silent=True) or {}
    # identity always comes from the login, never from the form
    data["name"] = session["name"]
    data["matric"] = session["matric"]
    clean, errors = validate(data)
    if errors:
        return jsonify(error="Validation failed", fields=errors), 400

    db = get_db()

    # block a second open application that overlaps these dates
    overlap = db.execute(
        """SELECT id FROM applications
           WHERE matric = ? AND status != 'Rejected'
             AND exit_date <= ? AND return_date >= ?""",
        (clean["matric"], clean["return_date"], clean["exit_date"]),
    ).fetchone()
    if overlap:
        return jsonify(
            error=f"You already have an application (EX-{overlap['id']:05d}) covering these dates."
        ), 409

    now = datetime.now().isoformat(timespec="seconds")
    cur = db.execute(
        """INSERT INTO applications
           (full_name, course, matric, student_email, phone, room, exeat_type,
            purpose, explanation, exit_date, return_date, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            clean["full_name"], clean["course"], clean["matric"], clean["student_email"],
            clean["phone"], clean["room"], clean["exeat_type"], clean["purpose"],
            clean["explanation"], clean["exit_date"], clean["return_date"], now, now,
        ),
    )
    db.commit()
    row = db.execute("SELECT * FROM applications WHERE id = ?", (cur.lastrowid,)).fetchone()
    ref = f"EX-{row['id']:05d}"

    send_email_async(
        WARDEN_EMAIL,
        f"{row['exeat_type']} Application - {row['full_name']} ({ref})",
        "NEW HOME / DAY EXEAT APPLICATION\n\n" + application_summary(row),
    )
    send_email_async(
        row["student_email"],
        f"Exeat application received ({ref})",
        f"Dear {row['full_name']},\n\nYour application has been received and is awaiting "
        f"approval from the Hall Warden.\n\n{application_summary(row)}\n"
        "Final approval must be obtained from the Hall Warden.\n",
    )
    return jsonify(message="Application submitted.", reference=ref, id=row["id"]), 201


@app.get("/api/exeat/status")
def check_status():
    """The logged-in student's own applications (non-sensitive fields only)."""
    denied = require_student()
    if denied:
        return denied
    matric = session["matric"]
    rows = get_db().execute(
        """SELECT id, exeat_type, purpose, exit_date, return_date, status, warden_note, created_at
           FROM applications WHERE matric = ? ORDER BY id DESC""",
        (matric,),
    ).fetchall()
    return jsonify([{**dict(r), "reference": f"EX-{r['id']:05d}"} for r in rows])


@app.get("/api/admin/exeat")
def admin_list():
    denied = require_admin()
    if denied:
        return denied
    status = request.args.get("status")
    q = "SELECT * FROM applications"
    params = []
    if status:
        if status not in STATUSES:
            return jsonify(error="Invalid status"), 400
        q += " WHERE status = ?"
        params.append(status)
    q += " ORDER BY id DESC"
    rows = get_db().execute(q, params).fetchall()
    return jsonify([{**dict(r), "reference": f"EX-{r['id']:05d}"} for r in rows])


@app.get("/api/admin/exeat/<int:app_id>")
def admin_get(app_id):
    denied = require_admin()
    if denied:
        return denied
    row = get_db().execute("SELECT * FROM applications WHERE id = ?", (app_id,)).fetchone()
    if not row:
        return jsonify(error="Not found"), 404
    return jsonify(dict(row))


@app.patch("/api/admin/exeat/<int:app_id>")
def admin_update(app_id):
    denied = require_admin()
    if denied:
        return denied
    data = request.get_json(silent=True) or {}
    status = data.get("status")
    if status not in STATUSES:
        return jsonify(error="status must be Pending, Approved or Rejected"), 400
    note = str(data.get("note", "") or "").strip()[:500]

    db = get_db()
    row = db.execute("SELECT * FROM applications WHERE id = ?", (app_id,)).fetchone()
    if not row:
        return jsonify(error="Not found"), 404
    db.execute(
        "UPDATE applications SET status = ?, warden_note = ?, updated_at = ? WHERE id = ?",
        (status, note, datetime.now().isoformat(timespec="seconds"), app_id),
    )
    db.commit()
    row = db.execute("SELECT * FROM applications WHERE id = ?", (app_id,)).fetchone()

    if status != "Pending":
        send_email_async(
            row["student_email"],
            f"Exeat application {status.lower()} (EX-{row['id']:05d})",
            f"Dear {row['full_name']},\n\nYour exeat application has been {status.upper()} "
            f"by the Hall Warden.\n"
            + (f"Note from warden: {note}\n" if note else "")
            + f"\n{application_summary(row)}",
        )
    return jsonify(dict(row))


# ----------------------------------------------------------- static frontend
@app.get("/")
def home():
    role = session.get("role")
    if role == "admin":
        return redirect("/admin")
    if role == "student":
        return redirect("/student")
    return send_from_directory(PUBLIC_DIR, "login.html")


@app.get("/student")
def student_page():
    if session.get("role") != "student":
        return redirect("/")
    return send_from_directory(PUBLIC_DIR, "HomeExeat.html")


@app.get("/admin")
def admin_page():
    if session.get("role") != "admin":
        return redirect("/")
    return send_from_directory(PUBLIC_DIR, "admin.html")


@app.get("/<path:filename>")
def public_files(filename):
    # only css/images are public; html pages are reachable only via the guarded routes above
    if not filename.lower().endswith((".css", ".jpg", ".jpeg", ".png", ".gif", ".svg", ".webp", ".ico")):
        abort(404)
    return send_from_directory(PUBLIC_DIR, filename)


init_db()

if __name__ == "__main__":
    if not ADMIN_TOKEN:
        print("WARNING: ADMIN_TOKEN is not set - warden routes are disabled.")
    app.run(debug=True, port=5000)
