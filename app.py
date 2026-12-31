"""Singing Bowl Export Buyer Dashboard. Run: python app.py"""
import csv, io, os, secrets, threading
from urllib.parse import quote_plus

from flask import Flask, Response, abort, flash, redirect, render_template, request, session, url_for


def load_env(path=".env"):
    if os.path.exists(path):
        for line in open(path, encoding="utf-8"):
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.strip().split("=", 1)
                os.environ.setdefault(k, v.strip().strip('"'))


load_env()
import services as s

app = Flask(__name__)
app.secret_key = os.getenv("SECRET_KEY") or secrets.token_hex(16)
app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024
UPLOAD = "presentation.pdf"
send_lock = threading.Lock()
s.init_db()


@app.before_request
def csrf():
    session.setdefault("token", secrets.token_hex(16))
    if request.method == "POST" and request.form.get("token") != session["token"]:
        abort(400, "Form expired. Reload the page.")


def filtered():
    q, cat, status = (request.args.get(k, "") for k in ("q", "category", "status"))
    sql, args = "SELECT * FROM buyers WHERE 1=1", []
    if q:
        sql += " AND (company LIKE ? OR city LIKE ? OR state LIKE ? OR email LIKE ?)"
        args += [f"%{q}%"] * 4
    if cat:
        sql, args = sql + " AND category=?", args + [cat]
    if status:
        sql, args = sql + " AND email_status=?", args + [status]
    with s.db() as con:
        return con.execute(sql + " ORDER BY id DESC", args).fetchall()


@app.get("/")
def index():
    with s.db() as con:
        one = lambda sql: con.execute(sql).fetchone()[0]
        stats = {"Buyers": one("SELECT COUNT(*) FROM buyers"),
                 "Valid emails": one("SELECT COUNT(*) FROM buyers WHERE email_status='valid'"),
                 "With phone": one("SELECT COUNT(*) FROM buyers WHERE phone!=''"),
                 "Emails sent": one("SELECT COUNT(*) FROM email_log WHERE status='sent'")}
        cats = con.execute("SELECT category, COUNT(*) n FROM buyers GROUP BY category ORDER BY n DESC").fetchall()
    return render_template("index.html", buyers=filtered(), stats=stats, cats=cats, categories=s.CATEGORIES)


@app.route("/discover", methods=["GET", "POST"])
def discover():
    if request.method == "POST":
        city, state, country = (request.form.get(k, "").strip() for k in ("city", "state", "country"))
        try:
            found = s.discover(city, state, country)
            counts = [s.add_buyer(b) for b in found]
            flash(f"Found {len(found)}. Added {counts.count('added')}, duplicates {counts.count('duplicate')}.")
        except (s.requests.RequestException, ValueError, KeyError) as exc:
            flash(f"Search failed, try again in a minute: {exc}")
        return redirect(url_for("discover"))
    kw = request.args.get("kw", "home decor buyer")
    place = request.args.get("place", "Houston, Texas")
    g = lambda q: "https://www.google.com/search?q=" + quote_plus(q)
    links = [("Google", g(f"{kw} {place}")),
             ("Google Maps", "https://www.google.com/maps/search/" + quote_plus(f"{kw} {place}")),
             ("LinkedIn people", "https://www.linkedin.com/search/results/people/?keywords=" + quote_plus(kw)),
             ("ImportYeti", "https://www.importyeti.com/"),
             ("Trade show exhibitors", g(f"home decor trade show exhibitor directory {place}")),
             ("Yelp", "https://www.yelp.com/search?find_desc=" + quote_plus(kw) + "&find_loc=" + quote_plus(place))]
    return render_template("discover.html", links=links, kw=kw, place=place)


@app.post("/add")
def add():
    flash(f"Lead {s.add_buyer({**request.form, 'source': request.form.get('source') or 'Manual'})}.")
    return redirect(url_for("discover"))


@app.post("/upload")
def upload():
    f = request.files.get("file")
    try:
        rows = list(csv.DictReader(io.StringIO(f.read().decode("utf-8-sig"))))
    except (AttributeError, UnicodeDecodeError, csv.Error):
        flash("Upload a UTF-8 CSV file.")
        return redirect(url_for("discover"))
    counts = [s.add_buyer({**{(k or "").strip().lower(): v for k, v in r.items()}}) for r in rows]
    flash(f"Added {counts.count('added')}, duplicates {counts.count('duplicate')}, skipped {counts.count('skipped')}.")
    return redirect(url_for("index"))


@app.post("/bulk")
def bulk():
    ids, action = request.form.getlist("ids", type=int), request.form.get("action")
    if not ids:
        flash("Select at least one buyer.")
        return redirect(url_for("index"))
    if action == "compose":
        session["selected"] = ids[:100]
        return redirect(url_for("compose"))
    if action == "enrich":
        ids = ids[:10]
    for i in ids:
        with s.db() as con:
            b = con.execute("SELECT * FROM buyers WHERE id=?", (i,)).fetchone()
        if not b:
            continue
        changes = {}
        if action == "enrich" and b["website"]:
            email, phone = s.extract_from_website(b["website"])
            if email and not b["email"]:
                changes.update(email=email, email_status=s.validate_email(email))
            if phone and not b["phone"]:
                changes["phone"] = phone
        elif action == "validate":
            changes["email_status"] = s.validate_email(b["email"])
        elif action == "classify":
            changes["category"] = s.classify(b["company"], b["website"])[0]
        elif action == "suppress":
            changes["suppressed"] = 1
        if changes:
            with s.db() as con:
                if action == "suppress":
                    con.execute("UPDATE buyers SET suppressed=1 WHERE id=? OR (email!='' AND email=?)", (i, b["email"]))
                else:
                    con.execute(f"UPDATE buyers SET {','.join(k + '=?' for k in changes)} WHERE id=?",
                                [*changes.values(), i])
    flash(f"{action.title()} finished for {len(ids)} record(s)." + (" Website lookup handles 10 at a time." if action == "enrich" else ""))
    return redirect(url_for("index"))


@app.route("/compose", methods=["GET", "POST"])
def compose():
    ids = session.get("selected", [])
    if request.method == "POST":
        pdf = request.files.get("pdf")
        if pdf and pdf.filename:
            data = pdf.read()
            if not data.startswith(b"%PDF"):
                flash("The attachment must be a PDF.")
                return redirect(url_for("compose"))
            open(UPLOAD, "wb").write(data)
        if s.is_live() and (s.missing_settings() or not os.path.exists(UPLOAD)):
            flash("Live sending needs a PDF and these settings: " + (", ".join(s.missing_settings()) or "all set"))
            return redirect(url_for("compose"))
        if not send_lock.acquire(blocking=False):
            flash("A campaign is already running.")
            return redirect(url_for("compose"))
        try:
            r = s.send_campaign(ids, request.form["subject"], request.form["body"], UPLOAD)
        finally:
            send_lock.release()
        flash(", ".join(f"{k}: {v}" for k, v in r.items()))
        return redirect(url_for("history"))
    with s.db() as con:
        marks = ",".join("?" * len(ids)) or "NULL"
        buyers = con.execute(f"SELECT * FROM buyers WHERE id IN ({marks})", ids).fetchall()
    return render_template("compose.html", buyers=buyers, live=s.is_live(), has_pdf=os.path.exists(UPLOAD))


@app.get("/history")
def history():
    with s.db() as con:
        rows = con.execute("SELECT l.*, b.company FROM email_log l LEFT JOIN buyers b ON b.id=l.buyer_id "
                           "ORDER BY l.id DESC LIMIT 200").fetchall()
    return render_template("history.html", rows=rows)


@app.get("/export.csv")
def export():
    cols = s.FIELDS + ["email_status", "category", "suppressed"]
    safe = lambda v: "'" + v if isinstance(v, str) and v[:1] in "=+-@" and v else v  # spreadsheet formula guard
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(cols)
    w.writerows([[safe(r[c]) for c in cols] for r in filtered()])
    return Response(out.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=buyers.csv"})


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.getenv("PORT", "5000")))
