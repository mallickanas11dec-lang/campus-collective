"""
Swiggy Campus Collective: working prototype website.

Run:
    pip install -r requirements.txt
    python app.py
Then open http://127.0.0.1:5000

Pages
    /                 Landing page: the idea, how it works, key numbers
    /order            Student flow: campus menu, 10 PM cutoff, cart, place order
    /pickup/<code>    QR pickup pass for one order
    /my-orders        Look up your orders by phone number
    /ops              Campus team console: batches by restaurant, hostel sorting, QR check-in
    /economics        Unit economics and break-even calculator
"""

import io
import math
import os
import random
import sqlite3
import string
from datetime import datetime, timedelta, timezone

import qrcode
import qrcode.image.svg
from flask import Flask, abort, flash, g, jsonify, redirect, render_template, request, url_for
from jinja2 import DictLoader

# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

CAMPUS = "XIMB, Bhubaneswar"
CUTOFF_HOUR = 22                     # 10 PM order cutoff
PICKUP_WINDOW = "8:00 – 9:30 AM"
CAMPUS_FEE = 5                       # flat student fee per order (₹)
REGULAR_EXTRA = 25                   # fees + packaging + taxes on regular delivery (₹85 for a ₹60 roll)
COMMISSION = 0.18                    # restaurant commission
VARIABLE_COST = 15                   # delivery 8 + handling 3 + packaging 3 + payment 1
HOSTELS = ["Hostel A", "Hostel B", "Hostel C", "Hostel D", "Hostel E"]
IST = timezone(timedelta(hours=5, minutes=30))

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "collective.db")

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "change-me-before-deploying")

# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS restaurants (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    cuisine TEXT NOT NULL,
    ready_by TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS items (
    id INTEGER PRIMARY KEY,
    restaurant_id INTEGER NOT NULL REFERENCES restaurants(id),
    name TEXT NOT NULL,
    price INTEGER NOT NULL,
    veg INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY,
    code TEXT UNIQUE NOT NULL,
    student_name TEXT NOT NULL,
    phone TEXT NOT NULL,
    hostel TEXT NOT NULL,
    pickup_date TEXT NOT NULL,
    food_total INTEGER NOT NULL,
    fee INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'confirmed',
    created_at TEXT NOT NULL,
    collected_at TEXT
);
CREATE TABLE IF NOT EXISTS order_lines (
    id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    item_id INTEGER NOT NULL REFERENCES items(id),
    qty INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS batches (
    pickup_date TEXT NOT NULL,
    restaurant_id INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'sent',
    PRIMARY KEY (pickup_date, restaurant_id)
);
"""

SEED_MENU = [
    ("Roll Junction", "Rolls and wraps", "7:15 AM", [
        ("Veg kathi roll", 60, 1), ("Paneer tikka roll", 75, 1), ("Egg roll", 55, 0), ("Chicken kathi roll", 85, 0)]),
    ("Toast & Co.", "Sandwiches", "7:15 AM", [
        ("Veg grilled sandwich", 50, 1), ("Cheese corn sandwich", 65, 1), ("Bombay masala toast", 55, 1)]),
    ("Dosa Corner", "South Indian", "7:10 AM", [
        ("Masala dosa", 55, 1), ("Idli vada (2+1)", 45, 1), ("Onion uttapam", 60, 1)]),
    ("Poha Point", "Quick breakfast", "7:20 AM", [
        ("Poha + chai", 45, 1), ("Upma", 40, 1), ("Aloo paratha + curd", 65, 1)]),
]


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
    if db.execute("SELECT COUNT(*) FROM restaurants").fetchone()[0] == 0:
        for name, cuisine, ready_by, items in SEED_MENU:
            cur = db.execute("INSERT INTO restaurants (name, cuisine, ready_by) VALUES (?, ?, ?)",
                             (name, cuisine, ready_by))
            for item, price, veg in items:
                db.execute("INSERT INTO items (restaurant_id, name, price, veg) VALUES (?, ?, ?, ?)",
                           (cur.lastrowid, item, price, veg))
    db.commit()
    db.close()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def now_ist():
    return datetime.now(IST)


def ordering_window():
    """Before 10 PM, orders are for tomorrow. After it, they roll to the day after."""
    now = now_ist()
    cutoff = now.replace(hour=CUTOFF_HOUR, minute=0, second=0, microsecond=0)
    if now >= cutoff:
        cutoff += timedelta(days=1)
    pickup = (cutoff + timedelta(days=1)).date()
    return cutoff, pickup


def new_code():
    db = get_db()
    while True:
        code = "CC-" + "".join(random.choices(string.digits, k=4))
        if not db.execute("SELECT 1 FROM orders WHERE code = ?", (code,)).fetchone():
            return code


def qr_svg(text):
    img = qrcode.make(text, image_factory=qrcode.image.svg.SvgPathImage, box_size=12, border=2)
    buf = io.BytesIO()
    img.save(buf)
    return buf.getvalue().decode("utf-8")


def rupees(n):
    """Indian digit grouping: 437500 -> 4,37,500."""
    n = int(round(n))
    sign = "-" if n < 0 else ""
    s = str(abs(n))
    if len(s) <= 3:
        return f"{sign}₹{s}"
    head, tail = s[:-3], s[-3:]
    parts = []
    while len(head) > 2:
        parts.insert(0, head[-2:])
        head = head[:-2]
    if head:
        parts.insert(0, head)
    return f"{sign}₹{','.join(parts)},{tail}"


app.jinja_env.filters["rupees"] = rupees


def order_lines(order_id):
    return get_db().execute(
        """SELECT i.name, i.price, l.qty, r.name AS restaurant
           FROM order_lines l JOIN items i ON i.id = l.item_id
           JOIN restaurants r ON r.id = i.restaurant_id
           WHERE l.order_id = ? ORDER BY r.name""", (order_id,)).fetchall()


# ---------------------------------------------------------------------------
# Routes: student side
# ---------------------------------------------------------------------------

@app.route("/")
def home():
    db = get_db()
    stats = db.execute("SELECT COUNT(*) AS n, COALESCE(SUM(food_total), 0) AS gov FROM orders").fetchone()
    return render_template("home.html", stats=stats)


@app.route("/order", methods=["GET", "POST"])
def order():
    db = get_db()
    cutoff, pickup = ordering_window()

    if request.method == "POST":
        name = request.form.get("name", "").strip()
        phone = "".join(ch for ch in request.form.get("phone", "") if ch.isdigit())
        hostel = request.form.get("hostel", "")
        qtys = {}
        for key, val in request.form.items():
            if key.startswith("qty_") and val.isdigit() and 0 < int(val) <= 10:
                qtys[int(key[4:])] = int(val)

        errors = []
        if not name:
            errors.append("Add your name.")
        if len(phone) != 10:
            errors.append("Enter a 10-digit phone number.")
        if hostel not in HOSTELS:
            errors.append("Pick your hostel.")
        if not qtys:
            errors.append("Add at least one item.")
        if errors:
            for e in errors:
                flash(e, "error")
            return redirect(url_for("order"))

        placeholders = ",".join("?" * len(qtys))
        items = db.execute(f"SELECT id, price FROM items WHERE id IN ({placeholders})", list(qtys)).fetchall()
        food_total = sum(row["price"] * qtys[row["id"]] for row in items)
        code = new_code()
        cur = db.execute(
            """INSERT INTO orders (code, student_name, phone, hostel, pickup_date, food_total, fee, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (code, name, phone, hostel, pickup.isoformat(), food_total, CAMPUS_FEE, now_ist().isoformat()))
        for row in items:
            db.execute("INSERT INTO order_lines (order_id, item_id, qty) VALUES (?, ?, ?)",
                       (cur.lastrowid, row["id"], qtys[row["id"]]))
        db.commit()
        return redirect(url_for("pickup", code=code, new=1))

    restaurants = db.execute("SELECT * FROM restaurants ORDER BY id").fetchall()
    menu = {r["id"]: db.execute("SELECT * FROM items WHERE restaurant_id = ? ORDER BY price", (r["id"],)).fetchall()
            for r in restaurants}
    return render_template("order.html", restaurants=restaurants, menu=menu, hostels=HOSTELS,
                           cutoff_iso=cutoff.isoformat(), pickup=pickup)


@app.route("/pickup/<code>")
def pickup(code):
    o = get_db().execute("SELECT * FROM orders WHERE code = ?", (code,)).fetchone()
    if not o:
        abort(404)
    lines = order_lines(o["id"])
    regular = o["food_total"] + REGULAR_EXTRA * len({l["restaurant"] for l in lines})
    return render_template("pickup.html", o=o, lines=lines, qr=qr_svg(o["code"]),
                           regular=regular, paid=o["food_total"] + o["fee"],
                           is_new=request.args.get("new") == "1")


@app.route("/my-orders")
def my_orders():
    phone = "".join(ch for ch in request.args.get("phone", "") if ch.isdigit())
    orders = []
    if phone:
        orders = get_db().execute("SELECT * FROM orders WHERE phone = ? ORDER BY created_at DESC",
                                  (phone,)).fetchall()
    return render_template("my_orders.html", orders=orders, phone=phone)


# ---------------------------------------------------------------------------
# Routes: campus team side
# ---------------------------------------------------------------------------

@app.route("/ops")
def ops():
    db = get_db()
    dates = [r["pickup_date"] for r in
             db.execute("SELECT DISTINCT pickup_date FROM orders ORDER BY pickup_date DESC").fetchall()]
    day = request.args.get("date") or (dates[0] if dates else ordering_window()[1].isoformat())

    batches = db.execute(
        """SELECT r.id, r.name, r.ready_by, i.name AS item, SUM(l.qty) AS qty
           FROM orders o JOIN order_lines l ON l.order_id = o.id
           JOIN items i ON i.id = l.item_id JOIN restaurants r ON r.id = i.restaurant_id
           WHERE o.pickup_date = ? GROUP BY r.id, i.id ORDER BY r.id, qty DESC""", (day,)).fetchall()
    by_rest = {}
    for b in batches:
        entry = by_rest.setdefault(b["id"], {"name": b["name"], "ready_by": b["ready_by"], "items": [], "total": 0})
        entry["items"].append((b["item"], b["qty"]))
        entry["total"] += b["qty"]
    status = {r["restaurant_id"]: r["status"] for r in
              db.execute("SELECT * FROM batches WHERE pickup_date = ?", (day,)).fetchall()}

    orders = db.execute("SELECT * FROM orders WHERE pickup_date = ? ORDER BY hostel, code", (day,)).fetchall()
    by_hostel = {}
    for o in orders:
        by_hostel.setdefault(o["hostel"], []).append(o)

    n = len(orders)
    collected = sum(1 for o in orders if o["status"] == "collected")
    gov = sum(o["food_total"] for o in orders)
    revenue = gov * COMMISSION + n * CAMPUS_FEE
    contribution = revenue - n * VARIABLE_COST
    return render_template("ops.html", day=day, dates=dates, by_rest=by_rest, status=status,
                           by_hostel=by_hostel, n=n, collected=collected, gov=gov,
                           revenue=revenue, contribution=contribution)


@app.route("/ops/batch", methods=["POST"])
def ops_batch():
    day, rid, new_status = request.form["date"], int(request.form["restaurant_id"]), request.form["status"]
    if new_status not in ("sent", "ready", "picked"):
        abort(400)
    db = get_db()
    db.execute("""INSERT INTO batches (pickup_date, restaurant_id, status) VALUES (?, ?, ?)
                  ON CONFLICT(pickup_date, restaurant_id) DO UPDATE SET status = excluded.status""",
               (day, rid, new_status))
    db.commit()
    return redirect(url_for("ops", date=day))


@app.route("/ops/scan", methods=["POST"])
def ops_scan():
    code = request.form.get("code", "").strip().upper()
    db = get_db()
    o = db.execute("SELECT * FROM orders WHERE code = ?", (code,)).fetchone()
    if not o:
        flash(f"No order found for {code or 'that code'}.", "error")
        return redirect(url_for("ops"))
    if o["status"] == "collected":
        flash(f"{code} was already collected.", "error")
    else:
        db.execute("UPDATE orders SET status = 'collected', collected_at = ? WHERE id = ?",
                   (now_ist().isoformat(), o["id"]))
        db.commit()
        flash(f"{code} handed to {o['student_name']} ({o['hostel']}).", "ok")
    return redirect(url_for("ops", date=o["pickup_date"]))


@app.route("/ops/demo-data", methods=["POST"])
def ops_demo_data():
    """Fill tomorrow with a realistic morning of orders so the console has something to show."""
    db = get_db()
    _, pickup = ordering_window()
    items = db.execute("SELECT id, price FROM items").fetchall()
    first = ["Aarav", "Diya", "Kabir", "Ananya", "Rohan", "Isha", "Vivaan", "Meera", "Arjun", "Sara",
             "Ishaan", "Tara", "Neel", "Riya", "Dev", "Kavya"]
    for _ in range(int(request.form.get("count", 40))):
        picks = random.sample(items, k=random.choice([1, 1, 1, 2]))
        total = sum(p["price"] for p in picks)
        code = new_code()
        cur = db.execute(
            """INSERT INTO orders (code, student_name, phone, hostel, pickup_date, food_total, fee, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (code, random.choice(first), "9" + "".join(random.choices(string.digits, k=9)),
             random.choice(HOSTELS), pickup.isoformat(), total, CAMPUS_FEE, now_ist().isoformat()))
        for p in picks:
            db.execute("INSERT INTO order_lines (order_id, item_id, qty) VALUES (?, ?, 1)", (cur.lastrowid, p["id"]))
    db.commit()
    flash("Added a morning of sample orders.", "ok")
    return redirect(url_for("ops", date=pickup.isoformat()))


# ---------------------------------------------------------------------------
# Routes: economics
# ---------------------------------------------------------------------------

def economics(daily_orders, aov, commission_pct, fee, variable, fixed, days=26):
    revenue = aov * commission_pct / 100 + fee
    contribution = revenue - variable
    monthly = daily_orders * days
    profit = monthly * contribution - fixed
    breakeven_daily = fixed / contribution / days if contribution > 0 else None
    return {
        "revenue": round(revenue, 2),
        "contribution": round(contribution, 2),
        "margin_pct": round(contribution / revenue * 100, 1) if revenue else 0,
        "monthly_orders": monthly,
        "monthly_profit": round(profit),
        "breakeven_daily": math.ceil(breakeven_daily) if breakeven_daily else None,
    }


@app.route("/economics")
def economics_page():
    return render_template("economics.html")


@app.route("/api/economics")
def economics_api():
    f = request.args
    try:
        result = economics(
            daily_orders=float(f.get("daily", 50)), aov=float(f.get("aov", 100)),
            commission_pct=float(f.get("commission", 18)), fee=float(f.get("fee", 5)),
            variable=float(f.get("variable", 15)), fixed=float(f.get("fixed", 35000)))
    except ValueError:
        abort(400)
    return jsonify(result)


# ---------------------------------------------------------------------------
# Templates (kept in this file so the whole site is one script)
# ---------------------------------------------------------------------------

BASE = """<!doctype html>
<html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{% block title %}Swiggy Campus Collective{% endblock %}</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@400;500;700;800&display=swap" rel="stylesheet">
<style>
:root{--orange:#ff5200;--orange-ink:#c23e00;--o400:#f58b55;--o300:#f8ae88;--o200:#fad2bb;--o100:#fdf5ee;
--salt:#ffede3;--ink:#1b1b1b;--muted:#5c5c5c;--line:#ead7cc;--white:#fff}
*{box-sizing:border-box}
body{margin:0;font-family:'Plus Jakarta Sans',system-ui,sans-serif;background:var(--salt);color:var(--ink);line-height:1.45}
a{color:var(--orange-ink)}
.wrap{max-width:1120px;margin:0 auto;padding:0 20px}
nav{background:var(--white);border-bottom:1px solid var(--line);position:sticky;top:0;z-index:5}
nav .wrap{display:flex;align-items:center;gap:22px;height:64px}
.brand{font-weight:800;font-size:20px;color:var(--ink);text-decoration:none}
.brand span{color:var(--orange)}
nav .links{display:flex;gap:18px;margin-left:auto;flex-wrap:wrap}
nav .links a{color:var(--ink);text-decoration:none;font-weight:600;font-size:15px}
nav .links a.on{color:var(--orange-ink)}
h1{font-size:clamp(34px,5vw,58px);line-height:1.08;margin:0 0 14px;letter-spacing:-.5px}
h2{font-size:30px;line-height:1.15;margin:0 0 12px}
h3{font-size:20px;margin:0 0 6px}
.muted{color:var(--muted)}
.card{background:var(--white);border-radius:24px;padding:24px}
.grid{display:grid;gap:16px}
.g2{grid-template-columns:repeat(auto-fit,minmax(280px,1fr))}
.g3{grid-template-columns:repeat(auto-fit,minmax(240px,1fr))}
.g4{grid-template-columns:repeat(auto-fit,minmax(200px,1fr))}
.big{font-size:42px;font-weight:800;color:var(--orange-ink);line-height:1}
.btn{display:inline-block;background:var(--orange);color:#fff;border:0;border-radius:999px;padding:13px 24px;
font:700 16px 'Plus Jakarta Sans',sans-serif;text-decoration:none;cursor:pointer;white-space:nowrap}
.btn.ghost{background:var(--white);color:var(--orange-ink);border:2px solid var(--orange)}
.btn.small{padding:8px 14px;font-size:14px}
.pill{display:inline-block;border-radius:999px;padding:3px 12px;font-size:13px;font-weight:700;background:var(--o200)}
.pill.ok{background:#d7f2e6;color:#0b6b4a}.pill.hot{background:var(--orange);color:#fff}
section{padding:40px 0}
.hero{background:var(--orange);color:#fff;padding:64px 0}
.hero .muted{color:#fff;opacity:.9}
input,select{font:inherit;padding:11px 13px;border:2px solid var(--line);border-radius:12px;background:#fff;width:100%}
label{font-weight:700;font-size:14px;display:block;margin-bottom:6px}
table{width:100%;border-collapse:collapse}
th{background:var(--o200);text-align:left;padding:9px 12px;font-size:14px}
td{padding:9px 12px;border-top:1px solid var(--line);font-size:15px}
td.r,th.r{text-align:right}
.flash{border-radius:12px;padding:12px 16px;margin:16px 0;font-weight:600}
.flash.error{background:#ffe0d6;color:#8a2500}.flash.ok{background:#d7f2e6;color:#0b6b4a}
footer{padding:30px 0 50px;font-size:14px}
.bar{height:14px;border-radius:7px;background:var(--orange)}
.qty{display:flex;align-items:center;gap:8px}
.qty button{width:34px;height:34px;border-radius:50%;border:2px solid var(--orange);background:#fff;color:var(--orange-ink);
font-size:18px;font-weight:800;cursor:pointer}
.qty input{width:52px;text-align:center;padding:6px}
.item{display:flex;justify-content:space-between;align-items:center;padding:12px 0;border-top:1px solid var(--line)}
.veg{display:inline-block;width:12px;height:12px;border:2px solid #0b8a5a;border-radius:2px;margin-right:6px;position:relative;top:1px}
.veg.non{border-color:#b8320b}
.sticky{position:sticky;top:84px}
@media(max-width:820px){.sticky{position:static}}
</style>
</head><body>
<nav><div class="wrap">
<a class="brand" href="{{ url_for('home') }}">Swiggy <span>Campus Collective</span></a>
<div class="links">
<a href="{{ url_for('order') }}" class="{{ 'on' if request.endpoint=='order' }}">Order</a>
<a href="{{ url_for('my_orders') }}" class="{{ 'on' if request.endpoint=='my_orders' }}">My orders</a>
<a href="{{ url_for('ops') }}" class="{{ 'on' if request.endpoint=='ops' }}">Ops console</a>
<a href="{{ url_for('economics_page') }}" class="{{ 'on' if request.endpoint=='economics_page' }}">Economics</a>
</div></div></nav>
<div class="wrap">
{% with msgs = get_flashed_messages(with_categories=true) %}{% for cat, m in msgs %}
<div class="flash {{ cat }}">{{ m }}</div>{% endfor %}{% endwith %}
</div>
{% block body %}{% endblock %}
<footer><div class="wrap muted">Swiggy Campus Collective · prototype for the """ + CAMPUS + """ pilot.
Not affiliated with or endorsed by Swiggy.</div></footer>
</body></html>"""

HOME = """{% extends 'base.html' %}{% block body %}
<div class="hero"><div class="wrap">
<p style="font-weight:700;margin:0 0 10px">What should Swiggy build next for India’s college students?</p>
<h1>Order together tonight.<br>Breakfast for ₹65 tomorrow.</h1>
<p class="muted" style="font-size:19px;max-width:720px">Students pre-order by 10 PM. Swiggy batches orders by restaurant,
brings them to campus in one run, and students collect with a QR code. Same roll, ₹20 cheaper.</p>
<p style="margin-top:24px"><a class="btn ghost" href="{{ url_for('order') }}">Order for tomorrow</a>
&nbsp;<a class="btn ghost" href="{{ url_for('ops') }}">See the ops console</a></p>
</div></div>

<section><div class="wrap">
<h2>The same ₹60 roll</h2>
<div class="card">
<p class="muted" style="margin:0 0 6px">Regular delivery today</p>
<div style="display:flex;align-items:center;gap:12px"><div style="flex:0 0 70%;display:flex">
<div class="bar" style="width:70.6%;border-radius:7px 0 0 7px;height:34px"></div>
<div class="bar" style="width:21.2%;background:var(--o300);border-radius:0;height:34px"></div>
<div class="bar" style="width:8.2%;background:var(--o200);border-radius:0 7px 7px 0;height:34px"></div></div>
<b style="font-size:26px">₹85</b></div>
<p class="muted" style="margin:16px 0 6px">Campus Collective</p>
<div style="display:flex;align-items:center;gap:12px"><div style="flex:0 0 70%;display:flex">
<div class="bar" style="width:70.6%;border-radius:7px 0 0 7px;height:34px"></div>
<div class="bar" style="width:5.9%;background:var(--o300);border-radius:0 7px 7px 0;height:34px"></div></div>
<b style="font-size:26px;color:var(--orange-ink)">₹65</b></div>
<p class="muted" style="font-size:14px;margin:14px 0 0">Orange: food. Light: platform, delivery, packaging and taxes today, or a flat ₹5 campus fee with Collective.</p>
</div>
</div></section>

<section style="padding-top:0"><div class="wrap">
<h2>How it works</h2>
<div class="grid g4">
<div class="card"><span class="pill hot">1</span><h3 style="margin-top:10px">Order by 10 PM</h3><p class="muted">Pick from partner restaurants near campus.</p></div>
<div class="card"><span class="pill hot">2</span><h3 style="margin-top:10px">Batched overnight</h3><p class="muted">Orders grouped by restaurant with exact quantities.</p></div>
<div class="card"><span class="pill hot">3</span><h3 style="margin-top:10px">One campus run</h3><p class="muted">One rider loop replaces dozens of single trips.</p></div>
<div class="card"><span class="pill hot">4</span><h3 style="margin-top:10px">Scan and collect</h3><p class="muted">Show your QR at the campus counter, """ + PICKUP_WINDOW + """.</p></div>
</div></div></section>

<section style="padding-top:0"><div class="wrap">
<h2>Why it adds up</h2>
<div class="grid g4">
<div class="card"><div class="big">–24%</div><p>price for the student on a typical order</p></div>
<div class="card"><div class="big">₹8</div><p>contribution to Swiggy per order, from order one</p></div>
<div class="card"><div class="big">72.5%</div><p>of surveyed students want it at ₹65–70</p></div>
<div class="card"><div class="big">{{ stats.n }}</div><p>orders placed on this prototype so far</p></div>
</div>
<p class="muted" style="font-size:14px">Survey figures: campus survey dataset, n = 120. Economics: team model, see the
<a href="{{ url_for('economics_page') }}">economics page</a>.</p>
</div></section>
{% endblock %}"""

ORDER = """{% extends 'base.html' %}{% block title %}Order · Campus Collective{% endblock %}{% block body %}
<section><div class="wrap">
<div style="display:flex;justify-content:space-between;align-items:flex-end;flex-wrap:wrap;gap:12px">
<div><h1 style="font-size:40px">Breakfast for {{ pickup.strftime('%a, %d %b') }}</h1>
<p class="muted" style="margin:0">Pickup at the campus counter, """ + PICKUP_WINDOW + """ · """ + CAMPUS + """</p></div>
<div class="card" style="padding:14px 20px"><span class="muted">Order closes in</span>
<b id="countdown" style="font-size:24px;color:var(--orange-ink);margin-left:8px">--:--:--</b></div>
</div>

<form method="post" id="orderForm">
<div class="grid" style="grid-template-columns:minmax(0,2fr) minmax(280px,1fr);margin-top:22px;align-items:start">
<div class="grid">
{% for r in restaurants %}
<div class="card">
<div style="display:flex;justify-content:space-between;align-items:baseline">
<h3>{{ r.name }}</h3><span class="pill">Ready by {{ r.ready_by }}</span></div>
<p class="muted" style="margin:0 0 6px">{{ r.cuisine }}</p>
{% for it in menu[r.id] %}
<div class="item">
<div><span class="veg {{ '' if it.veg else 'non' }}" title="{{ 'Veg' if it.veg else 'Non-veg' }}"></span>{{ it.name }}
<div class="muted" style="font-size:14px">₹{{ it.price }} <s style="margin-left:6px">₹{{ it.price + """ + str(REGULAR_EXTRA) + """ }}</s> via regular delivery</div></div>
<div class="qty">
<button type="button" onclick="step({{ it.id }},-1)" aria-label="Remove one {{ it.name }}">−</button>
<input name="qty_{{ it.id }}" id="q{{ it.id }}" value="0" inputmode="numeric" data-price="{{ it.price }}"
 data-name="{{ it.name }}" data-rest="{{ r.id }}" aria-label="Quantity of {{ it.name }}" oninput="recalc()">
<button type="button" onclick="step({{ it.id }},1)" aria-label="Add one {{ it.name }}">+</button>
</div></div>
{% endfor %}
</div>
{% endfor %}
</div>

<div class="card sticky">
<h3>Your order</h3>
<div id="lines" class="muted" style="min-height:40px">Nothing added yet.</div>
<table style="margin:12px 0">
<tr><td>Food</td><td class="r" id="food">₹0</td></tr>
<tr><td>Campus fee</td><td class="r">₹""" + str(CAMPUS_FEE) + """</td></tr>
<tr><td><b>Total</b></td><td class="r"><b id="total">₹0</b></td></tr>
</table>
<p id="save" style="color:var(--orange-ink);font-weight:800;margin:0 0 14px"></p>
<label for="name">Name</label><input id="name" name="name" required>
<label for="phone" style="margin-top:12px">Phone</label><input id="phone" name="phone" inputmode="numeric" maxlength="10" required>
<label for="hostel" style="margin-top:12px">Hostel</label>
<select id="hostel" name="hostel" required><option value="">Choose…</option>
{% for h in hostels %}<option>{{ h }}</option>{% endfor %}</select>
<button class="btn" style="width:100%;margin-top:18px" type="submit">Place order</button>
<p class="muted" style="font-size:13px;margin-bottom:0">Pay on pickup in this prototype. Payment would run on Swiggy’s existing checkout.</p>
</div>
</div>
</form>
</div></section>

<script>
const FEE = """ + str(CAMPUS_FEE) + """, EXTRA = """ + str(REGULAR_EXTRA) + """;
const cutoff = new Date("{{ cutoff_iso }}");
function tick(){
  let s = Math.max(0, Math.floor((cutoff - new Date())/1000));
  const h = String(Math.floor(s/3600)).padStart(2,'0'); s%=3600;
  const m = String(Math.floor(s/60)).padStart(2,'0'); const sec = String(s%60).padStart(2,'0');
  document.getElementById('countdown').textContent = h+':'+m+':'+sec;
}
tick(); setInterval(tick, 1000);
function step(id, d){ const el = document.getElementById('q'+id);
  el.value = Math.min(10, Math.max(0, (parseInt(el.value)||0) + d)); recalc(); }
function recalc(){
  let food = 0, html = '', rests = new Set();
  document.querySelectorAll('input[name^="qty_"]').forEach(el => {
    const q = parseInt(el.value)||0;
    if(q>0){ food += q*el.dataset.price; rests.add(el.dataset.rest);
      html += '<div>'+q+' × '+el.dataset.name+'</div>'; }
  });
  document.getElementById('lines').innerHTML = html || 'Nothing added yet.';
  document.getElementById('food').textContent = '₹'+food;
  document.getElementById('total').textContent = '₹'+(food ? food+FEE : 0);
  const regular = food + EXTRA*rests.size;
  document.getElementById('save').textContent = food ? 'You save ₹'+(regular-food-FEE)+' vs regular delivery' : '';
}
</script>
{% endblock %}"""

PICKUP = """{% extends 'base.html' %}{% block title %}{{ o.code }} · Campus Collective{% endblock %}{% block body %}
<section><div class="wrap">
{% if is_new %}<div class="flash ok">Order placed. Save this page or find it later under My orders.</div>{% endif %}
<div class="grid g2" style="align-items:start">
<div class="card" style="text-align:center">
<span class="pill {{ 'ok' if o.status=='collected' else 'hot' }}">{{ 'Collected' if o.status=='collected' else 'Confirmed' }}</span>
<h1 style="font-size:44px;margin-top:12px">{{ o.code }}</h1>
<div style="max-width:260px;margin:0 auto" aria-label="QR code for order {{ o.code }}">{{ qr|safe }}</div>
<p><b>{{ o.pickup_date }}</b> · """ + PICKUP_WINDOW + """<br>Campus counter · {{ o.hostel }} shelf</p>
</div>
<div class="card">
<h3>{{ o.student_name }}</h3>
<table>
{% for l in lines %}<tr><td>{{ l.qty }} × {{ l.name }}<div class="muted" style="font-size:13px">{{ l.restaurant }}</div></td>
<td class="r">₹{{ l.qty * l.price }}</td></tr>{% endfor %}
<tr><td>Campus fee</td><td class="r">₹{{ o.fee }}</td></tr>
<tr><td><b>Total</b></td><td class="r"><b>₹{{ paid }}</b></td></tr>
</table>
<p style="color:var(--orange-ink);font-weight:800">You saved ₹{{ regular - paid }} vs about ₹{{ regular }} by regular delivery.</p>
<p class="muted" style="font-size:14px">Show the QR at the counter. Staff scan it and your order is marked collected.</p>
<a class="btn ghost" href="{{ url_for('order') }}">Order more</a>
</div></div>
</div></section>
{% endblock %}"""

MY_ORDERS = """{% extends 'base.html' %}{% block title %}My orders · Campus Collective{% endblock %}{% block body %}
<section><div class="wrap">
<h1 style="font-size:40px">My orders</h1>
<form class="card" style="display:flex;gap:12px;align-items:end;max-width:520px">
<div style="flex:1"><label for="ph">Phone number</label><input id="ph" name="phone" value="{{ phone }}" inputmode="numeric"></div>
<button class="btn" type="submit">Find</button></form>
{% if phone %}<div class="card" style="margin-top:16px">
{% if orders %}<table><tr><th>Code</th><th>Pickup</th><th>Hostel</th><th class="r">Total</th><th>Status</th></tr>
{% for o in orders %}<tr><td><a href="{{ url_for('pickup', code=o.code) }}">{{ o.code }}</a></td><td>{{ o.pickup_date }}</td>
<td>{{ o.hostel }}</td><td class="r">₹{{ o.food_total + o.fee }}</td><td>{{ o.status|capitalize }}</td></tr>{% endfor %}
</table>{% else %}<p class="muted">No orders for that number yet.</p>{% endif %}</div>{% endif %}
</div></section>
{% endblock %}"""

OPS = """{% extends 'base.html' %}{% block title %}Ops console · Campus Collective{% endblock %}{% block body %}
<section><div class="wrap">
<div style="display:flex;justify-content:space-between;align-items:flex-end;flex-wrap:wrap;gap:12px">
<div><h1 style="font-size:40px">Ops console</h1>
<p class="muted" style="margin:0">Focused work centre · """ + CAMPUS + """</p></div>
<form method="get" style="display:flex;gap:8px;align-items:center">
<label for="d" style="margin:0">Pickup day</label>
<select id="d" name="date" onchange="this.form.submit()" style="width:auto">
{% for d in dates %}<option {{ 'selected' if d==day }}>{{ d }}</option>{% endfor %}
{% if day not in dates %}<option selected>{{ day }}</option>{% endif %}
</select></form>
</div>

<div class="grid g4" style="margin-top:20px">
<div class="card"><div class="big">{{ n }}</div><p>orders</p></div>
<div class="card"><div class="big">{{ collected }}/{{ n }}</div><p>collected</p></div>
<div class="card"><div class="big">{{ gov|rupees }}</div><p>food value (GOV)</p></div>
<div class="card"><div class="big">{{ contribution|rupees }}</div><p>contribution after variable cost</p></div>
</div>

<div class="grid g2" style="margin-top:16px;align-items:start">
<div class="card">
<h3>Zone 6 · Scan to hand over</h3>
<form method="post" action="{{ url_for('ops_scan') }}" style="display:flex;gap:10px">
<input name="code" placeholder="CC-1234" aria-label="Order code" autofocus>
<button class="btn" type="submit">Hand over</button></form>
<p class="muted" style="font-size:14px">A phone camera fills this field from the student’s QR.</p>
</div>
<div class="card">
<h3>Need sample orders?</h3>
<form method="post" action="{{ url_for('ops_demo_data') }}" style="display:flex;gap:10px;align-items:center">
<select name="count" style="width:auto" aria-label="How many orders"><option>20</option><option selected>40</option><option>80</option></select>
<button class="btn ghost" type="submit">Add a morning of orders</button></form>
</div></div>

<h2 style="margin-top:30px">Restaurant batches</h2>
{% if by_rest %}<div class="grid g2">
{% for rid, b in by_rest.items() %}{% set st = status.get(rid, 'sent') %}
<div class="card">
<div style="display:flex;justify-content:space-between;align-items:baseline">
<h3>{{ b.name }}</h3><span class="pill {{ 'ok' if st=='picked' else '' }}">{{ {'sent':'Sent to kitchen','ready':'Ready','picked':'Picked up'}[st] }}</span></div>
<p class="muted" style="margin:0 0 8px">{{ b.total }} items · ready by {{ b.ready_by }}</p>
<table>{% for name, q in b['items'] %}<tr><td>{{ name }}</td><td class="r"><b>{{ q }}</b></td></tr>{% endfor %}</table>
<form method="post" action="{{ url_for('ops_batch') }}" style="margin-top:12px;display:flex;gap:8px">
<input type="hidden" name="date" value="{{ day }}"><input type="hidden" name="restaurant_id" value="{{ rid }}">
<button class="btn small ghost" name="status" value="ready">Mark ready</button>
<button class="btn small" name="status" value="picked">Mark picked up</button></form>
</div>{% endfor %}</div>
{% else %}<div class="card muted">No orders for {{ day }} yet. Place one on the Order page or add sample orders above.</div>{% endif %}

<h2 style="margin-top:30px">Zone 3 · Hostel sorting</h2>
{% if by_hostel %}<div class="grid g3">
{% for h, orders in by_hostel.items() %}
<div class="card"><h3>{{ h }} <span class="muted" style="font-size:15px">· {{ orders|length }}</span></h3>
<table>{% for o in orders %}<tr><td><a href="{{ url_for('pickup', code=o.code) }}">{{ o.code }}</a></td><td>{{ o.student_name }}</td>
<td class="r">{% if o.status=='collected' %}<span class="pill ok">Collected</span>{% else %}<span class="pill">Waiting</span>{% endif %}</td></tr>{% endfor %}</table>
</div>{% endfor %}</div>{% endif %}
</div></section>
{% endblock %}"""

ECON = """{% extends 'base.html' %}{% block title %}Economics · Campus Collective{% endblock %}{% block body %}
<section><div class="wrap">
<h1 style="font-size:40px">Unit economics</h1>
<p class="muted">Change any input. Every order earns a positive contribution; early losses come only from fixed cost not yet covered.</p>
<div class="grid" style="grid-template-columns:minmax(260px,1fr) minmax(0,1.6fr);align-items:start">
<form class="card grid" id="ef" style="gap:12px">
<div><label for="daily">Orders a day</label><input id="daily" name="daily" type="number" value="50" min="0"></div>
<div><label for="aov">Average basket (₹)</label><input id="aov" name="aov" type="number" value="100" min="0"></div>
<div><label for="commission">Restaurant commission (%)</label><input id="commission" name="commission" type="number" value="18" min="0" max="50"></div>
<div><label for="fee">Campus fee (₹)</label><input id="fee" name="fee" type="number" value="5" min="0"></div>
<div><label for="variable">Variable cost per order (₹)</label><input id="variable" name="variable" type="number" value="15" min="0"></div>
<div><label for="fixed">Monthly fixed cost (₹)</label><input id="fixed" name="fixed" type="number" value="35000" min="0"></div>
<div style="display:flex;gap:8px;flex-wrap:wrap">
<button type="button" class="btn small ghost" onclick="preset(38,100)">Pessimistic</button>
<button type="button" class="btn small ghost" onclick="preset(75,100)">Base</button>
<button type="button" class="btn small ghost" onclick="preset(139,100)">Optimistic</button>
<button type="button" class="btn small" onclick="preset(205,151,55000)">Mature campus, all meals</button></div>
</form>
<div class="grid">
<div class="grid" style="grid-template-columns:repeat(3,minmax(0,1fr))">
<div class="card"><div class="big" id="o_contrib">–</div><p>contribution per order</p></div>
<div class="card"><div class="big" id="o_be">–</div><p>orders a day to break even</p></div>
<div class="card"><div class="big" id="o_profit">–</div><p>monthly operating profit</p></div>
</div>
<div class="card"><h3>Orders a day vs break-even</h3>
<div style="position:relative;height:40px;background:var(--o100);border-radius:10px;margin-top:10px">
<div id="o_bar" class="bar" style="height:40px;border-radius:10px;width:0"></div>
<div id="o_mark" style="position:absolute;top:-6px;width:3px;height:52px;background:var(--ink)"></div></div>
<p class="muted" style="font-size:14px">Bar: your orders a day. Black line: break-even.</p></div>
<div class="card"><h3>Per-order view</h3><table>
<tr><td>Revenue (commission + fee)</td><td class="r" id="o_rev">–</td></tr>
<tr><td>Variable cost</td><td class="r" id="o_var">–</td></tr>
<tr><td><b>Contribution margin</b></td><td class="r"><b id="o_margin">–</b></td></tr>
<tr><td>Orders a month (26 days)</td><td class="r" id="o_month">–</td></tr></table></div>
</div></div>
<p class="muted" style="font-size:14px">Team model. Costs are planning estimates to be confirmed with restaurant quotes and pilot data.</p>
</div></section>
<script>
const f = document.getElementById('ef');
const inr = n => (n<0?'–':'')+'₹'+Math.abs(Math.round(n)).toLocaleString('en-IN');
function preset(d,a,fx){ f.daily.value=d; f.aov.value=a; f.fixed.value=fx||35000; run(); }
async function run(){
  const q = new URLSearchParams(new FormData(f)).toString();
  const r = await fetch('{{ url_for("economics_api") }}?'+q); if(!r.ok) return;
  const x = await r.json(), daily = +f.daily.value;
  document.getElementById('o_contrib').textContent = '₹'+x.contribution.toFixed(1);
  document.getElementById('o_be').textContent = x.breakeven_daily ?? 'Never';
  document.getElementById('o_profit').textContent = inr(x.monthly_profit);
  document.getElementById('o_rev').textContent = '₹'+x.revenue.toFixed(1);
  document.getElementById('o_var').textContent = '–₹'+(+f.variable.value).toFixed(1);
  document.getElementById('o_margin').textContent = '₹'+x.contribution.toFixed(1)+' ('+x.margin_pct+'%)';
  document.getElementById('o_month').textContent = x.monthly_orders.toLocaleString('en-IN');
  const scale = Math.max(daily, x.breakeven_daily || 0) * 1.15 || 1;
  document.getElementById('o_bar').style.width = (daily/scale*100)+'%';
  document.getElementById('o_bar').style.background = x.monthly_profit >= 0 ? '#ff5200' : '#f8ae88';
  document.getElementById('o_mark').style.left = ((x.breakeven_daily||0)/scale*100)+'%';
}
f.addEventListener('input', run); run();
</script>
{% endblock %}"""

app.jinja_loader = DictLoader({
    "base.html": BASE, "home.html": HOME, "order.html": ORDER, "pickup.html": PICKUP,
    "my_orders.html": MY_ORDERS, "ops.html": OPS, "economics.html": ECON,
})

init_db()

if __name__ == "__main__":
    app.run(debug=True, host="127.0.0.1", port=int(os.environ.get("PORT", 5000)))
