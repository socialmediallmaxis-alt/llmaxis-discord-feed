"""Email the daily digest to everyone subscribed through the Google Form.

Works with any email tool that offers SMTP (Gmail / Google Workspace, Zoho,
Brevo, Mailchimp Transactional, SendGrid, Mailgun, Amazon SES, ...).
"""
from __future__ import annotations

import csv
import html
import io
import os
import re
import smtplib
import ssl
import time
from email.message import EmailMessage
from email.utils import make_msgid
from pathlib import Path

from common import DRY_RUN, ROOT, log, session

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def load_subscribers() -> list[str]:
    """Read the Form's response sheet (published as CSV). Latest answer per email wins."""
    url = os.getenv("SUBSCRIBERS_CSV_URL")
    status: dict[str, bool] = {}
    if url:
        r = session.get(url, timeout=30)
        r.raise_for_status()
        rows = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))
        if rows:
            head = [h.strip().lower() for h in rows[0]]
            ecol = next((i for i, h in enumerate(head) if "email" in h), None)
            acol = next((i for i, h in enumerate(head) if i != ecol and
                         any(w in h for w in ("subscribe", "action", "preference", "daily email"))), None)
            if ecol is None:
                log("[email] no column with 'email' in its header found in the sheet")
            else:
                for row in rows[1:]:
                    if len(row) <= ecol:
                        continue
                    email = row[ecol].strip().lower()
                    if not EMAIL_RE.match(email):
                        continue
                    choice = row[acol].strip().lower() if acol is not None and len(row) > acol else ""
                    status[email] = not re.search(r"\b(unsub\w*|stop|no)\b", choice)
    for email in (os.getenv("EXTRA_SUBSCRIBERS") or "").split(","):
        if EMAIL_RE.match(email.strip()):
            status.setdefault(email.strip().lower(), True)
    return sorted(e for e, on in status.items() if on)


# ── rendering ────────────────────────────────────────────────
def esc(s) -> str:
    return html.escape(str(s or ""))


def render(cfg, sections, final, jobs, total_jobs, date_label) -> tuple[str, str]:
    d = cfg.get("digest", {})
    brand, form = d.get("brand", "LLM Axis"), d.get("subscribe_form_url", "")
    h = [f"""<div style="max-width:640px;margin:0 auto;font-family:-apple-system,Segoe UI,Roboto,Arial,sans-serif;color:#111827;line-height:1.5">
<div style="padding:20px 0;border-bottom:2px solid #111827">
<div style="font-size:13px;color:#6b7280;letter-spacing:.04em;text-transform:uppercase">{esc(brand)} · Daily briefing</div>
<div style="font-size:24px;font-weight:700">{esc(date_label)}</div></div>"""]
    t = [f"{brand} · Daily briefing · {date_label}", ""]

    for name, sec in sections.items():
        items = final.get(name, [])
        h.append(f'<h2 style="font-size:18px;margin:28px 0 8px">{esc(sec["title"])}</h2>')
        t += [sec["title"].upper(), ""]
        if not items:
            h.append('<p style="color:#6b7280">No major stories in the last 24 hours.</p>')
        for it in items:
            why = f'<div style="color:#374151;font-size:14px">{esc(it["why"])}</div>' if it.get("why") else ""
            h.append(f"""<div style="margin:0 0 14px"><a href="{esc(it['link'])}" style="color:#1d4ed8;font-weight:600;text-decoration:none">{esc(it['title'])}</a>
{why}<div style="color:#9ca3af;font-size:12px">{esc(it['source'])}</div></div>""")
            t += [f"- {it['title']} ({it['source']})", f"  {it['link']}"] + ([f"  {it['why']}"] if it.get("why") else [])
        t.append("")

    if jobs:
        more = f" · {total_jobs} posted in Discord in the last 24 hours" if total_jobs > len(jobs) else ""
        h.append(f'<h2 style="font-size:18px;margin:28px 0 8px">💼 New AI jobs in the US</h2>'
                 f'<p style="color:#6b7280;font-size:13px;margin:0 0 10px">Newest first{esc(more)}. Visa info is read from each posting automatically, so confirm it with the recruiter.</p>')
        t += ["NEW AI JOBS IN THE US", ""]
        for j in jobs:
            meta = " · ".join(x for x in (j.get("location"), j.get("salary")) if x)
            visa_html = f'<div style="color:#374151;font-size:12px">Visa: {esc(j["visa"])}</div>' if j.get("visa") else ""
            h.append(f"""<div style="margin:0 0 12px"><a href="{esc(j['url'])}" style="color:#047857;font-weight:600;text-decoration:none">{esc(j['title'])}</a>
<div style="font-size:14px">{esc(j['company'])}</div><div style="color:#6b7280;font-size:12px">{esc(meta)}</div>{visa_html}</div>""")
            t += [f"- {j['title']}, {j['company']} ({meta})", f"  {j['url']}"] + ([f"  Visa: {j['visa']}"] if j.get("visa") else [])
        t.append("")

    foot = ""
    if form and "REPLACE_ME" not in form:
        foot = f'You get this because you subscribed. <a href="{esc(form)}" style="color:#6b7280">Unsubscribe or change your email</a>.'
        t.append(f"Unsubscribe or change your email: {form}")
    h.append(f'<div style="margin-top:32px;padding-top:14px;border-top:1px solid #e5e7eb;color:#6b7280;font-size:12px">'
             f'{esc(brand)} · <a href="https://llmaxis.in" style="color:#6b7280">llmaxis.in</a><br>{foot}</div></div>')
    return "\n".join(h), "\n".join(t)


# ── sending ──────────────────────────────────────────────────
def send_digest(cfg, sections, final, jobs, total_jobs, date_label):
    html_body, text_body = render(cfg, sections, final, jobs, total_jobs, date_label)
    subject = cfg.get("digest", {}).get("email_subject", "Daily briefing ({date})").format(date=date_label)

    if DRY_RUN:
        out = ROOT / "out"
        out.mkdir(exist_ok=True)
        (out / "email_preview.html").write_text(html_body, encoding="utf-8")
        log(f"[dry-run] email preview written to out/email_preview.html (subject: {subject})")
        return

    try:
        subs = load_subscribers()
    except Exception as e:
        log(f"[email] could not read subscribers: {type(e).__name__}: {e}")
        return
    host = os.getenv("SMTP_HOST")
    if not subs or not host:
        log(f"[email] skipped ({len(subs)} subscribers, SMTP_HOST {'set' if host else 'not set'})")
        return

    port = int(os.getenv("SMTP_PORT", "587"))
    sender = os.getenv("EMAIL_FROM") or os.getenv("SMTP_USER")
    form = cfg.get("digest", {}).get("subscribe_form_url", "")
    ctx = ssl.create_default_context()
    smtp = smtplib.SMTP_SSL(host, port, context=ctx, timeout=30) if port == 465 else smtplib.SMTP(host, port, timeout=30)
    sent = 0
    with smtp:
        if port != 465:
            smtp.starttls(context=ctx)
        if os.getenv("SMTP_USER"):
            smtp.login(os.getenv("SMTP_USER"), os.getenv("SMTP_PASS", ""))
        for to in subs:  # one email per person, so nobody sees the other addresses
            msg = EmailMessage()
            msg["Subject"], msg["From"], msg["To"] = subject, sender, to
            msg["Message-ID"] = make_msgid(domain=sender.split("@")[-1].strip("> "))
            if os.getenv("EMAIL_REPLY_TO"):
                msg["Reply-To"] = os.getenv("EMAIL_REPLY_TO")
            if form and "REPLACE_ME" not in form:
                msg["List-Unsubscribe"] = f"<{form}>"
            msg.set_content(text_body)
            msg.add_alternative(html_body, subtype="html")
            try:
                smtp.send_message(msg)
                sent += 1
            except smtplib.SMTPException as e:
                log(f"[email] failed for one recipient: {e}")
            time.sleep(float(os.getenv("EMAIL_DELAY_SECONDS", "0.5")))
    log(f"[email] sent to {sent}/{len(subs)} subscribers")
