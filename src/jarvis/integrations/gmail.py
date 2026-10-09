"""Gmail over IMAP (read/search) and SMTP (send), authenticated with a Google App Password.

Why not the Gmail API: its scopes are "restricted", so a personal unverified OAuth app gets
7-day tokens or needs a security assessment. IMAP + App Password is free, never expires and is
revocable at myaccount.google.com/apppasswords. Requires 2-Step Verification on the account.

Email content is untrusted data (phishing / prompt injection): callers wrap it before the model sees it.
"""

from __future__ import annotations

import email
import email.policy
import html
import imaplib
import logging
import re
import smtplib
import ssl
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from email.message import EmailMessage
from email.utils import getaddresses, make_msgid, parsedate_to_datetime
from html.parser import HTMLParser
from typing import Any

from jarvis.errors import ProviderError, ProviderNotConfigured

logger = logging.getLogger("jarvis.gmail")

IMAP_HOST = "imap.gmail.com"
SMTP_HOST = "smtp.gmail.com"
MAX_BODY_CHARS = 8000
EMAIL_RE = re.compile(r"^[^@\s<>,;]+@[^@\s<>,;]+\.[^@\s<>,;]+$")


@dataclass(frozen=True)
class EmailSummary:
    uid: str
    sender: str
    subject: str
    date: str
    unread: bool
    snippet: str = ""


@dataclass(frozen=True)
class EmailFull:
    uid: str
    sender: str
    to: str
    subject: str
    date: str
    body: str
    message_id: str
    references: str


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag in ("script", "style"):
            self._skip += 1
        elif tag in ("br", "p", "div", "tr", "li", "h1", "h2", "h3"):
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style") and self._skip:
            self._skip -= 1

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)


def html_to_text(markup: str) -> str:
    parser = _TextExtractor()
    parser.feed(markup)
    text = html.unescape("".join(parser.parts))
    return re.sub(r"\n\s*\n+", "\n\n", re.sub(r"[ \t]+", " ", text)).strip()


def message_text(msg: email.message.EmailMessage) -> str:
    part = msg.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""
    content = part.get_content()
    text = html_to_text(content) if part.get_content_type() == "text/html" else str(content)
    return text.strip()[:MAX_BODY_CHARS]


def _header(msg: email.message.EmailMessage, name: str) -> str:
    return str(msg.get(name, "") or "").strip()


def _date(msg: email.message.EmailMessage) -> str:
    try:
        return parsedate_to_datetime(_header(msg, "Date")).astimezone().strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError):
        return ""


def validate_recipients(value: str) -> list[str]:
    addresses = [addr for _, addr in getaddresses([value]) if addr]
    if not addresses or any(not EMAIL_RE.match(a) for a in addresses):
        raise ValueError(f"invalid recipient list: {value!r}")
    if len(addresses) > 10:
        raise ValueError("too many recipients (max 10)")
    return addresses


class GmailService:
    def __init__(self, address: str | None, app_password: str | None, *, timeout: float = 25.0,
                 imap_factory: Callable[[], Any] | None = None, smtp_factory: Callable[[], Any] | None = None) -> None:
        self.address = (address or "").strip()
        self._password = (app_password or "").replace(" ", "")
        self.timeout = timeout
        self._imap_factory = imap_factory or (lambda: imaplib.IMAP4_SSL(IMAP_HOST, 993, timeout=self.timeout,
                                                                        ssl_context=ssl.create_default_context()))
        self._smtp_factory = smtp_factory or (lambda: smtplib.SMTP_SSL(SMTP_HOST, 465, timeout=self.timeout,
                                                                       context=ssl.create_default_context()))
        self._all_mail: str | None = None

    @property
    def configured(self) -> bool:
        return bool(self.address and self._password)

    # --- IMAP ---------------------------------------------------------------------------------

    def _imap(self) -> Any:
        if not self.configured:
            raise ProviderNotConfigured("missing GMAIL_ADDRESS / GMAIL_APP_PASSWORD")
        try:
            conn = self._imap_factory()
            conn.login(self.address, self._password)
        except imaplib.IMAP4.error as exc:
            raise ProviderNotConfigured("Gmail rejected the login (check the App Password)") from exc
        except OSError as exc:
            raise ProviderError(f"gmail: {type(exc).__name__}") from exc
        return conn

    def _select_all_mail(self, conn: Any) -> None:
        """Select 'All Mail' (localized name, e.g. '[Gmail]/Todos') so search covers every label."""
        if self._all_mail is None:
            _typ, boxes = conn.list()
            self._all_mail = "INBOX"
            for raw in boxes or []:
                line = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
                if "\\All" in line:
                    match = re.search(r'"([^"]+)"\s*$', line) or re.search(r"(\S+)\s*$", line)
                    if match:
                        self._all_mail = match.group(1)
                    break
        conn.select(f'"{self._all_mail}"', readonly=True)

    def search(self, query: str = "", limit: int = 10, unread_only: bool = False) -> list[EmailSummary]:
        """Gmail search syntax (from:, subject:, newer_than:2d, is:unread…) via X-GM-RAW."""
        raw = " ".join(p for p in (query.strip(), "is:unread" if unread_only else "") if p) or "in:inbox"
        conn = self._imap()
        try:
            self._select_all_mail(conn)
            # Sent as a UTF-8 literal so accents ("reunión") work; quotes stripped to keep it one term list.
            conn.literal = raw.replace('"', "").encode("utf-8")
            _typ, data = conn.uid("SEARCH", "CHARSET", "UTF-8", "X-GM-RAW")
            uids = (data[0] or b"").split() if data else []
            results: list[EmailSummary] = []
            for uid in reversed(uids[-limit:]):
                _typ, parts = conn.uid("FETCH", uid, "(FLAGS BODY.PEEK[HEADER] BODY.PEEK[TEXT]<0.600>)")
                header, text, flags = b"", b"", ""
                for part in parts or []:
                    if isinstance(part, tuple):
                        spec = part[0].decode("ascii", "replace")
                        if "HEADER" in spec:
                            header = part[1]
                        elif "TEXT" in spec:
                            text = part[1]
                        flags += spec
                    elif isinstance(part, bytes):
                        flags += part.decode("ascii", "replace")
                msg = email.message_from_bytes(header, policy=email.policy.default)
                snippet = re.sub(r"\s+", " ", text.decode("utf-8", "replace"))[:200]
                results.append(EmailSummary(uid.decode(), _header(msg, "From"), _header(msg, "Subject"),
                                            _date(msg), "\\Seen" not in flags, snippet))
            return results
        finally:
            _close(conn)

    def read(self, uid: str) -> EmailFull:
        if not uid.isdigit():
            raise ValueError("invalid email id")
        conn = self._imap()
        try:
            self._select_all_mail(conn)
            _typ, parts = conn.uid("FETCH", uid, "(BODY.PEEK[])")
            raw = next((p[1] for p in parts or [] if isinstance(p, tuple)), None)
            if raw is None:
                raise ProviderError("email not found")
            msg = email.message_from_bytes(raw, policy=email.policy.default)
            assert isinstance(msg, email.message.EmailMessage)
            return EmailFull(uid, _header(msg, "From"), _header(msg, "To"), _header(msg, "Subject"), _date(msg),
                             message_text(msg), _header(msg, "Message-ID"), _header(msg, "References"))
        finally:
            _close(conn)

    def unread_count(self) -> int:
        conn = self._imap()
        try:
            conn.select("INBOX", readonly=True)
            _typ, data = conn.uid("SEARCH", "UNSEEN")
            return len((data[0] or b"").split()) if data else 0
        finally:
            _close(conn)

    # --- SMTP ---------------------------------------------------------------------------------

    def build_message(self, to: str, subject: str, body: str, cc: str = "",
                      reply_to: EmailFull | None = None) -> EmailMessage:
        msg = EmailMessage()
        msg["From"] = self.address
        msg["To"] = ", ".join(validate_recipients(to))
        if cc:
            msg["Cc"] = ", ".join(validate_recipients(cc))
        if reply_to is not None:
            subject = subject or reply_to.subject
            if not subject.lower().startswith("re:"):
                subject = f"Re: {subject}"
            if reply_to.message_id:
                msg["In-Reply-To"] = reply_to.message_id
                msg["References"] = f"{reply_to.references} {reply_to.message_id}".strip()
        msg["Subject"] = subject
        msg["Date"] = email.utils.format_datetime(datetime.now().astimezone())
        msg["Message-ID"] = make_msgid(domain=self.address.split("@")[-1] or None)
        msg.set_content(body)
        return msg

    def send(self, msg: EmailMessage) -> None:
        if not self.configured:
            raise ProviderNotConfigured("missing GMAIL_ADDRESS / GMAIL_APP_PASSWORD")
        try:
            with self._smtp_factory() as smtp:
                smtp.login(self.address, self._password)
                smtp.send_message(msg)
        except smtplib.SMTPAuthenticationError as exc:
            raise ProviderNotConfigured("Gmail rejected the login (check the App Password)") from exc
        except (smtplib.SMTPException, OSError) as exc:
            raise ProviderError(f"gmail send failed: {type(exc).__name__}") from exc


def _close(conn: Any) -> None:
    try:
        conn.logout()
    except Exception:
        logger.debug("imap logout failed", exc_info=True)
