"""Buyer discovery, extraction, validation, classification and email modules."""
import ipaddress, os, re, smtplib, socket, sqlite3, time
from email.message import EmailMessage
from html import unescape
from urllib.parse import urljoin, urlparse

import dns.exception, dns.resolver
import requests

DB_PATH = os.getenv("DB_PATH", "buyers.db")
UA = {"User-Agent": f"ExportBuyerDashboard/1.0 (contact: {os.getenv('SMTP_USER') or 'student-project'})"}
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
PHONE_RE = re.compile(r'href=["\']tel:([^"\']+)', re.I)
SHARED_HOSTS = ("facebook.com", "instagram.com", "linkedin.com", "yelp.com", "etsy.com")
FIELDS = ["company", "contact_name", "email", "phone", "website", "city", "state", "country", "source"]


# ---------- storage and duplicate prevention ----------
def db():
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.row_factory = sqlite3.Row
    return con


def init_db():
    with db() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS buyers(
          id INTEGER PRIMARY KEY, company TEXT NOT NULL, contact_name TEXT, email TEXT, phone TEXT,
          website TEXT, city TEXT, state TEXT, country TEXT, source TEXT,
          email_status TEXT DEFAULT 'missing', category TEXT DEFAULT 'Unclassified',
          suppressed INTEGER DEFAULT 0, created TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS email_log(
          id INTEGER PRIMARY KEY, buyer_id INTEGER, email TEXT, subject TEXT, status TEXT,
          detail TEXT, sent_at TEXT DEFAULT CURRENT_TIMESTAMP);
        """)


def domain_key(url):
    if not url:
        return ""
    host = urlparse(url if "//" in url else "//" + url).netloc.lower().removeprefix("www.")
    return "" if any(host == h or host.endswith("." + h) for h in SHARED_HOSTS) else host


def digits(phone):
    d = re.sub(r"\D", "", phone or "")
    return d[-10:] if len(d) >= 7 else ""


def is_duplicate(con, b):
    name_city = (b["company"].lower(), b["city"].lower())
    for r in con.execute("SELECT company,email,phone,website,city FROM buyers"):
        if ((b["email"] and b["email"] == (r["email"] or "")) or
                (domain_key(b["website"]) and domain_key(b["website"]) == domain_key(r["website"])) or
                (digits(b["phone"]) and digits(b["phone"]) == digits(r["phone"])) or
                name_city == ((r["company"] or "").lower(), (r["city"] or "").lower())):
            return True
    return False


def add_buyer(raw):
    """Returns 'added', 'duplicate' or 'skipped'."""
    b = {f: str(raw.get(f) or "").strip() for f in FIELDS}
    b["email"] = b["email"].lower()
    if not b["company"]:
        return "skipped"
    with db() as con:
        if is_duplicate(con, b):
            return "duplicate"
        con.execute(f"INSERT INTO buyers({','.join(FIELDS)},email_status) VALUES({','.join('?' * (len(FIELDS) + 1))})",
                    [b[f] for f in FIELDS] + [validate_email(b["email"])])
    return "added"


# ---------- email validation ----------
def validate_email(email):
    """invalid = bad format or domain takes no mail. unverified = DNS could not be checked."""
    if not email:
        return "missing"
    if not EMAIL_RE.fullmatch(email) or ".." in email:
        return "invalid"
    domain = email.split("@")[1]
    if domain.endswith((".example", ".test", ".invalid")) or domain in ("example.com", "mailinator.com", "yopmail.com"):
        return "invalid"
    try:
        answers = dns.resolver.resolve(domain, "MX", lifetime=4)
        return "invalid" if all(str(a.exchange) == "." for a in answers) else "valid"
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
        return "invalid"
    except dns.exception.DNSException:
        return "unverified"


# ---------- buyer discovery (OpenStreetMap) ----------
def discover(city, state, country, limit=40):
    """Find relevant shops and studios in one city. Free, no API key."""
    r = requests.get("https://nominatim.openstreetmap.org/search", headers=UA, timeout=20,
                     params={"q": ", ".join(x for x in (city, state, country) if x), "format": "json", "limit": 1})
    r.raise_for_status()
    if not r.json():
        return []
    s, n, w, e = r.json()[0]["boundingbox"]
    box = f"({s},{w},{n},{e})"
    query = f"""[out:json][timeout:40];(
      nwr["shop"~"^(interior_decoration|houseware|gift|furniture|lighting|esoteric|musical_instrument)$"]{box};
      nwr["sport"="yoga"]{box};
    );out center tags {int(limit)};"""
    r = requests.post("https://overpass-api.de/api/interpreter", data={"data": query}, headers=UA, timeout=60)
    r.raise_for_status()
    out = []
    for el in r.json().get("elements", []):
        t = el.get("tags", {})
        if t.get("name"):
            out.append({"company": t["name"], "email": t.get("email") or t.get("contact:email", ""),
                        "phone": t.get("phone") or t.get("contact:phone", ""),
                        "website": t.get("website") or t.get("contact:website", ""),
                        "city": city, "state": state, "country": country, "source": "OpenStreetMap"})
    return out


# ---------- data extraction from company websites ----------
def is_public_url(url):
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        return False
    try:
        return all(ipaddress.ip_address(i[4][0]).is_global for i in socket.getaddrinfo(p.hostname, None))
    except (OSError, ValueError):
        return False


def fetch(url):
    for _ in range(4):  # follow redirects by hand so every hop is checked
        if not is_public_url(url):
            return ""
        r = requests.get(url, headers=UA, timeout=10, allow_redirects=False, stream=True)
        if r.is_redirect:
            url = urljoin(url, r.headers["location"])
            continue
        if not r.ok or "text/html" not in r.headers.get("content-type", ""):
            return ""
        return r.raw.read(1_000_000, decode_content=True).decode("utf-8", "ignore")
    return ""


def parse_contacts(html):
    text = unescape(html)
    emails = [e.lower() for e in EMAIL_RE.findall(text)
              if not e.lower().endswith((".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"))
              and not any(x in e.lower() for x in ("sentry", "wixpress", "example.", "yourdomain", "noreply", "no-reply"))]
    phones = [p.strip() for p in PHONE_RE.findall(text)]
    return (emails[0] if emails else ""), (phones[0] if phones else "")


def extract_from_website(website):
    base = website if "//" in website else "https://" + website
    email = phone = ""
    for path in ("", "/contact", "/contact-us", "/pages/contact"):
        try:
            e, p = parse_contacts(fetch(urljoin(base, path) if path else base))
        except requests.RequestException:
            continue
        email, phone = email or e, phone or p
        if email and phone:
            break
        time.sleep(1)
    return email, phone


# ---------- classification (Gemini, with keyword fallback) ----------
CATEGORIES = ["Importer/Wholesaler", "Retailer/Showroom", "Wellness/Yoga", "Individual", "Other"]
RULES = [("Importer/Wholesaler", ("import", "wholesale", "distribut", "trading")),
         ("Wellness/Yoga", ("yoga", "wellness", "sound", "healing", "meditation", r"spa\b")),
         ("Retailer/Showroom", ("decor", "showroom", "gift", "home", "furni", "light", "store", "shop", "gallery", "boutique"))]


def classify_rules(company, website):
    text = f"{company} {website}".lower()
    for category, words in RULES:
        if any(re.search(r"\b" + w, text) for w in words):
            return category
    return "Other"


def classify(company, website):
    """Returns (category, method). Only business name and website are sent to Gemini."""
    key = os.getenv("GEMINI_API_KEY")
    if key:
        model = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
        prompt = ("Classify this possible buyer of singing bowls. Reply with exactly one of: "
                  f"{', '.join(CATEGORIES)}.\nName: {company}\nWebsite: {website}")
        try:
            r = requests.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                              headers={"x-goog-api-key": key}, timeout=20,
                              json={"contents": [{"parts": [{"text": prompt}]}]})
            r.raise_for_status()
            answer = r.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
            if answer in CATEGORIES:
                return answer, "Gemini"
        except (requests.RequestException, KeyError, IndexError, ValueError):
            pass
    return classify_rules(company, website), "rules"


# ---------- email sender ----------
def is_live():
    return os.getenv("SEND_LIVE", "false").lower() == "true"


def missing_settings():
    return [k for k in ("SMTP_USER", "SMTP_APP_PASSWORD", "COMPANY_NAME", "COMPANY_ADDRESS") if not os.getenv(k)]


def build_message(buyer, subject, body, pdf_path):
    name = buyer["contact_name"] or f"{buyer['company']} team"
    text = body.replace("{name}", name).replace("{company}", buyer["company"])
    sender = os.getenv("SMTP_USER", "you@yourcompany.com")
    text += (f"\n\n--\n{os.getenv('COMPANY_NAME', '[company name]')}\n{os.getenv('COMPANY_ADDRESS', '[postal address]')}\n"
             "This is a business enquiry. Reply \"unsubscribe\" and we will not email you again.")
    msg = EmailMessage()
    msg["From"], msg["To"] = sender, buyer["email"]
    msg["Subject"] = " ".join(subject.split())
    msg["List-Unsubscribe"] = f"<mailto:{sender}?subject=unsubscribe>"
    msg.set_content(text)
    if pdf_path and os.path.exists(pdf_path):
        with open(pdf_path, "rb") as f:
            msg.add_attachment(f.read(), maintype="application", subtype="pdf", filename="product-presentation.pdf")
    return msg


def sent_today(con):
    return con.execute("SELECT COUNT(*) FROM email_log WHERE status IN ('sent','sending') "
                       "AND date(sent_at)=date('now')").fetchone()[0]


def send_campaign(ids, subject, body, pdf_path):
    """Dry run unless SEND_LIVE=true. Returns a dict of counts."""
    live, cap, delay = is_live(), int(os.getenv("DAILY_LIMIT", "20")), float(os.getenv("SEND_DELAY", "5"))
    result = {"sent": 0, "previewed": 0, "skipped": 0, "failed": 0}
    for buyer_id in ids:
        with db() as con:
            b = con.execute("SELECT * FROM buyers WHERE id=?", (buyer_id,)).fetchone()
            done = b and con.execute("SELECT 1 FROM email_log WHERE email=? AND status IN ('sent','sending')",
                                     (b["email"],)).fetchone()
            if not b or done or b["suppressed"] or b["email_status"] != "valid" or (live and sent_today(con) >= cap):
                result["skipped"] += 1
                continue
            log_id = con.execute("INSERT INTO email_log(buyer_id,email,subject,status) VALUES(?,?,?,?)",
                                 (b["id"], b["email"], subject, "sending" if live else "preview")).lastrowid
        msg = build_message(b, subject, body, pdf_path)
        if not live:
            result["previewed"] += 1
            continue
        status, detail = "sent", ""
        try:
            with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as smtp:
                smtp.login(os.environ["SMTP_USER"], os.environ["SMTP_APP_PASSWORD"])
                smtp.send_message(msg)
        except (smtplib.SMTPException, OSError) as exc:
            status, detail = "failed", str(exc)[:200]
        with db() as con:
            con.execute("UPDATE email_log SET status=?, detail=? WHERE id=?", (status, detail, log_id))
        result["sent" if status == "sent" else "failed"] += 1
        time.sleep(delay)
    return result
