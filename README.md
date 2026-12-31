# Singing Bowl Export Buyer Dashboard
Flask + SQLite. Finds potential buyers, cleans the data, classifies them and emails them.

## Run
    pip install -r requirements.txt
    cp .env.example .env      (Windows: copy .env.example .env)
    python app.py             then open http://127.0.0.1:5000

To try it at once: Find buyers > upload sample_buyers.csv (fictional records).

## Workflow
Find buyers > Get contacts from website > Validate > Classify > select > Compose email > History

## Video module to code
| Module in video | Where |
|---|---|
| Buyer discovery | services.discover (OpenStreetMap), research links, CSV upload, manual add |
| Data extraction | services.extract_from_website |
| Email validation | services.validate_email (format + MX record) |
| Gemini classification | services.classify (keyword rules if no key) |
| Gmail sender + PDF | services.send_campaign |
| Storage, history, duplicates | SQLite, email_log, services.is_duplicate |
| Web interface, reporting | app.py, templates/ |

## Limits
- "Valid" means the format is right and the domain accepts mail. It does not prove the mailbox exists.
- LinkedIn is a manual link: its terms forbid automated scraping and scraping extensions.
- Google Maps is a manual link: its terms restrict storing its data.
- Sending is a dry run until SEND_LIVE=true. Test with your own address first.
- US commercial email (CAN-SPAM) needs a real postal address and a working opt-out. When someone replies
  "unsubscribe", select them and press "Do not contact". Check the rules for other countries.
- Runs on your own computer only; it has no login, so do not host it publicly as it is.
