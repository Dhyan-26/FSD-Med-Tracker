from flask import Flask, render_template, request, redirect, jsonify, flash, session
from flask_login import LoginManager, login_user, login_required, logout_user, UserMixin
from flask_apscheduler import APScheduler
from werkzeug.security import generate_password_hash, check_password_hash
from twilio.rest import Client
import sqlite3, datetime, smtplib, os, requests

# --------------------------------------
# APP CONFIG
# --------------------------------------
app = Flask(__name__)
app.secret_key = "secret"

login = LoginManager()
login.init_app(app)

DATABASE = "database.db"

def db():
    return sqlite3.connect(DATABASE, check_same_thread=False)

# --------------------------------------
# DATABASE INITIALIZATION
# --------------------------------------
con = db()
cur = con.cursor()

cur.execute("""
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT UNIQUE,
    password TEXT
)
""")

cur.execute("""
CREATE TABLE IF NOT EXISTS medications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER,
    name TEXT,
    dose TEXT,
    freq TEXT,
    duration INTEGER,
    time TEXT,
    meal TEXT,
    quantity INTEGER,
    threshold INTEGER
)
""")

cur.execute("""
CREATE TABLE IF NOT EXISTS dose_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    med_id INTEGER,
    date TEXT,
    taken INTEGER
)
""")

cur.execute("""
CREATE TABLE IF NOT EXISTS vitals2 (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER,
    heart_rate INTEGER,
    bp TEXT,
    temp REAL,
    sugar INTEGER,
    created_at TEXT
)
""")

con.commit()

# --------------------------------------
# USER MODEL
# --------------------------------------
class User(UserMixin):
    def __init__(self, id, email, password):
        self.id = id
        self.email = email
        self.password = password

@login.user_loader
def load_user(uid):
    row = cur.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    return User(row[0], row[1], row[2]) if row else None

# --------------------------------------
# SCHEDULER (Reminders, Alerts)
# --------------------------------------
class Config:
    SCHEDULER_API_ENABLED = True

app.config.from_object(Config)

scheduler = APScheduler()
scheduler.init_app(app)
scheduler.start()

TWILIO_SID = "YOUR_TWILIO_SID"
TWILIO_TOKEN = "YOUR_TWILIO_AUTH"
TWILIO_FROM = "+12345678900"

@scheduler.task("interval", minutes=1)
def send_reminders():
    now = datetime.datetime.now().strftime("%H:%M")
    meds = cur.execute("SELECT id, name, dose, time FROM medications").fetchall()
    for m in meds:
        if m[3] == now:
            try:
                Client(TWILIO_SID, TWILIO_TOKEN).messages.create(
                    body=f"Reminder: Take {m[1]} ({m[2]})",
                    from_=TWILIO_FROM,
                    to="+911234567890"
                )
            except:
                pass

@scheduler.task("cron", hour=9)
def low_stock():
    meds = cur.execute("SELECT name, quantity, threshold FROM medications").fetchall()
    for m in meds:
        if m[1] <= m[2]:
            try:
                Client(TWILIO_SID, TWILIO_TOKEN).messages.create(
                    body=f"LOW STOCK ALERT: {m[0]} is running low!",
                    from_=TWILIO_FROM,
                    to="+911234567890"
                )
            except:
                pass

# --------------------------------------
# AUTH ROUTES
# --------------------------------------
@app.route("/")
def index():
    return redirect("/login")

@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        email = request.form["email"]
        password = request.form["password"]
        confirm = request.form["confirm"]

        if password != confirm:
            return "Passwords do not match!"

        existing = cur.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
        if existing:
            return "Email already registered!"

        hashed = generate_password_hash(password)
        cur.execute("INSERT INTO users(email, password) VALUES(?, ?)", (email, hashed))
        con.commit()

        return redirect("/login")

    return render_template("register.html")

@app.route("/login", methods=["GET", "POST"])
def login_route():
    if request.method == "POST":
        email = request.form["email"]
        password = request.form["password"]

        row = cur.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
        if row and check_password_hash(row[2], password):
            login_user(User(row[0], row[1], row[2]))
            return redirect("/dashboard")
        else:
            return "Invalid credentials!"

    return render_template("login.html")

@app.route("/logout")
def logout_route():
    logout_user()
    return redirect("/login")

# --------------------------------------
# DASHBOARD
# --------------------------------------
@app.route("/dashboard")
@login_required
def dashboard():
    uid = int(session["_user_id"])

    meds = cur.execute(
        "SELECT * FROM medications WHERE user_id=?",
        (uid,)
    ).fetchall()

    today = datetime.datetime.now().strftime("%Y-%m-%d")
    taken_today = cur.execute(
        "SELECT COUNT(*) FROM dose_logs WHERE date=? AND taken=1",
        (today,)
    ).fetchone()[0]

    low_count = cur.execute(
        "SELECT COUNT(*) FROM medications WHERE quantity <= threshold"
    ).fetchone()[0]

    vit = cur.execute("""
        SELECT heart_rate, bp, temp, sugar, created_at 
        FROM vitals2 WHERE user_id=?
        ORDER BY id DESC LIMIT 1
    """, (uid,)).fetchone()

    if vit:
        heart_rate, bp, temp, sugar, last_updated = vit
    else:
        heart_rate = bp = temp = sugar = "--"
        last_updated = "No Data"

    return render_template(
        "dashboard.html",
        meds=meds,
        taken_today=taken_today,
        low_count=low_count,
        heart_rate=heart_rate,
        bp=bp,
        temp=temp,
        sugar=sugar,
        last_updated=last_updated
    )

# --------------------------------------
# VITALS
# --------------------------------------
@app.route("/vitals", methods=["GET", "POST"])
@login_required
def vitals():
    uid = int(session["_user_id"])

    if request.method == "POST":
        heart = request.form["heart"]
        bp = request.form["bp"]
        temp = request.form["temp"]
        sugar = request.form["sugar"]
        timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")

        cur.execute("""
            INSERT INTO vitals2 (user_id, heart_rate, bp, temp, sugar, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (uid, heart, bp, temp, sugar, timestamp))
        con.commit()

        flash("Vitals updated!", "success")
        return redirect("/dashboard")

    history = cur.execute("""
        SELECT heart_rate, bp, temp, sugar, created_at 
        FROM vitals2 WHERE user_id=?
        ORDER BY id DESC
    """, (uid,)).fetchall()

    return render_template("vitals.html", history=history)

# --------------------------------------
# MEDICATION ROUTES
# --------------------------------------
@app.route("/add-med", methods=["GET", "POST"])
@login_required
def add_med():
    uid = int(session["_user_id"])

    if request.method == "POST":
        data = (
            uid,
            request.form["name"],
            request.form["dose"],
            request.form["freq"],
            request.form["duration"],
            request.form["time"],
            request.form["meal"],
            request.form["quantity"],
            request.form["threshold"]
        )

        cur.execute("""
            INSERT INTO medications(user_id, name, dose, freq, duration, time, meal, quantity, threshold)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, data)
        con.commit()

        return redirect("/dashboard")

    return render_template("add_med.html")

@app.route("/take/<int:id>")
@login_required
def take(id):
    today = datetime.datetime.now().strftime("%Y-%m-%d")
    cur.execute("INSERT INTO dose_logs(med_id, date, taken) VALUES (?, ?, 1)", (id, today))
    cur.execute("UPDATE medications SET quantity = quantity - 1 WHERE id=?", (id,))
    con.commit()
    return redirect("/dashboard")

@app.route("/delete/<int:mid>")
@login_required
def delete_med(mid):
    cur.execute("DELETE FROM medications WHERE id=?", (mid,))
    cur.execute("DELETE FROM dose_logs WHERE med_id=?", (mid,))
    con.commit()
    flash("Medication deleted!", "success")
    return redirect("/dashboard")

@app.route("/refill", methods=["POST"])
@login_required
def refill():
    mid = request.form["med_id"]
    qty = int(request.form["qty"])

    cur.execute("UPDATE medications SET quantity = quantity + ? WHERE id=?", (qty, mid))
    con.commit()

    flash("Medication refilled!", "success")
    return redirect("/dashboard")

# --------------------------------------
# SOS ALERT
# --------------------------------------
EMAIL_ID = "twostroks1985@gmail.com"
EMAIL_PWD = "umaa qrav vdzo llqn"

def send_email(to, subject, message):
    server = smtplib.SMTP("smtp.gmail.com", 587)
    server.starttls()
    server.login(EMAIL_ID, EMAIL_PWD)
    email_body = f"Subject: {subject}\n\n{message}"
    server.sendmail(EMAIL_ID, to, email_body)
    server.quit()

@app.route("/sos")
@login_required
def sos():
    try:
        send_email(
            to="dhyanmsetty26@gmail.com",
            subject="SOS ALERT!",
            message="The user triggered SOS! Immediate help needed!"
        )
        flash("SOS alert sent!", "success")
    except Exception as e:
        flash(f"SOS ERROR: {e}", "danger")
    return redirect("/dashboard")

# --------------------------------------
# API
# --------------------------------------
@app.route("/api/medications")
def api_meds():
    meds = cur.execute("SELECT * FROM medications").fetchall()
    return jsonify(meds)

# --------------------------------------
# RUN APP (DEPLOY MODE)
# --------------------------------------
if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
