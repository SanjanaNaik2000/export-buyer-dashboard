import io, os, re, tempfile
from unittest.mock import MagicMock, patch
tmp = tempfile.mkdtemp(); os.environ["DB_PATH"] = tmp + "/t.db"; os.environ["SEND_LIVE"] = "false"
import app as web, services as s
web.UPLOAD = tmp + "/p.pdf"
c = web.app.test_client()
tok = lambda: (c.get("/"), c.session_transaction().__enter__()["token"])[1]
t = tok()

r = c.post("/upload", data={"token": t, "file": (open("sample_buyers.csv", "rb"), "s.csv")}, follow_redirects=True)
assert b"Added 3" in r.data
r = c.post("/upload", data={"token": t, "file": (open("sample_buyers.csv", "rb"), "s.csv")}, follow_redirects=True)
assert b"duplicates 3" in r.data
assert c.post("/upload", data={"token": "bad"}).status_code == 400
with patch.object(s, "validate_email", return_value="valid"):
    assert s.add_buyer({"company": "=Evil", "email": "a@shop.org", "city": "X"}) == "added"
assert b"'=Evil" in c.get("/export.csv").data
assert s.validate_email("bad..x@a.com") == "invalid" and s.validate_email("") == "missing"
assert s.parse_contacts('<a href="mailto:Info@shop.org">x</a><a href="tel:+1-713-555-0100">')== ("info@shop.org", "+1-713-555-0100")
assert not s.is_public_url("http://127.0.0.1/") and not s.is_public_url("file:///etc/passwd")
assert s.classify_rules("Lotus Yoga", "") == "Wellness/Yoga" and s.classify_rules("Space Traders", "") == "Other"
geo = MagicMock(**{"json.return_value": [{"boundingbox": ["1", "2", "3", "4"]}]})
osm = MagicMock(**{"json.return_value": {"elements": [{"tags": {"name": "Test Gifts", "phone": "+1 713 555 0199"}}]}})
with patch.object(s.requests, "get", return_value=geo), patch.object(s.requests, "post", return_value=osm):
    assert s.discover("Houston", "Texas", "United States")[0]["company"] == "Test Gifts"

with s.db() as con:
    ids = [r[0] for r in con.execute("SELECT id FROM buyers")]
for action in ("classify", "compose"):
    c.post("/bulk", data={"token": t, "action": action, "ids": ids})
assert c.get("/compose").status_code == 200
r = c.post("/compose", data={"token": t, "subject": "Hi", "body": "Hello {name}", "pdf": (io.BytesIO(b"%PDF-1.4 x"), "a.pdf")}, follow_redirects=True)
assert b"previewed: 1" in r.data

os.environ.update(SEND_LIVE="true", SMTP_USER="me@mine.org", SMTP_APP_PASSWORD="x", COMPANY_NAME="Co", COMPANY_ADDRESS="Addr", SEND_DELAY="0")
with patch.object(s.smtplib, "SMTP_SSL") as smtp:
    assert s.send_campaign(ids, "Hi", "Hello {name}", web.UPLOAD)["sent"] == 1
    assert s.send_campaign(ids, "Hi", "Hello", web.UPLOAD)["sent"] == 0
    msg = smtp.return_value.__enter__.return_value.send_message.call_args[0][0]
    assert msg["To"] == "a@shop.org" and list(msg.iter_attachments())
for path in ("/", "/discover", "/history"):
    assert c.get(path).status_code == 200
print("ALL TESTS PASSED")
