"""The only module that talks to Gmail."""

from __future__ import annotations

import base64
import html
import json
import mimetypes
import re
from email.message import EmailMessage
from email.utils import getaddresses, parseaddr
from pathlib import Path
from typing import Any

from outreach import sheet

# One scope covers reading replies, sending and labelling.
SCOPES = ["https://www.googleapis.com/auth/gmail.modify"]


def scopes_for(home: Path) -> list[str]:
    """Gmail, plus read-only Sheets once a sheet is set up."""
    return SCOPES + ([sheet.SCOPE] if (home / sheet.CONFIG).exists() else [])


def covers(token: Path, scopes: list[str]) -> bool:
    """Whether a saved sign-in already allows everything we need."""
    if not token.exists():
        return False
    return set(scopes) <= set(json.loads(token.read_text(encoding="utf-8")).get("scopes") or [])


class Gmail:
    """Thin wrapper over the Gmail API."""

    def __init__(self, home: Path) -> None:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
        from googleapiclient.discovery import build

        token, secret = home / "token.json", home / "credentials.json"
        scopes, creds = scopes_for(home), None
        if covers(token, scopes):
            creds = Credentials.from_authorized_user_file(token, scopes)
        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                creds.refresh(Request())
            else:
                creds = InstalledAppFlow.from_client_secrets_file(secret, scopes).run_local_server(
                    port=0
                )
            token.write_text(creds.to_json(), encoding="utf-8")
        self.creds = creds
        self.service = build("gmail", "v1", credentials=creds, cache_discovery=False)
        self.api = self.service.users()
        self.address = self.api.getProfile(userId="me").execute()["emailAddress"].lower()

    def send(
        self,
        to: str,
        subject: str,
        body: str,
        *,
        attachment: str = "",
        thread_id: str = "",
        in_reply_to: str = "",
    ) -> tuple[str, str, str]:
        """Send and return (gmail id, thread id, RFC Message-ID)."""
        message = EmailMessage()
        message["To"], message["Subject"] = to, subject
        if in_reply_to:
            message["In-Reply-To"] = message["References"] = in_reply_to
        message.set_content(body)
        # Gmail hard-wraps plain text; the HTML part lets lines fit the reader's screen.
        message.add_alternative(to_html(body), subtype="html")
        if attachment:
            path = Path(attachment).expanduser()
            kind = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            major, minor = kind.split("/", 1)
            message.add_attachment(
                path.read_bytes(), maintype=major, subtype=minor, filename=path.name
            )
        payload: dict[str, Any] = {"raw": base64.urlsafe_b64encode(message.as_bytes()).decode()}
        if thread_id:
            payload["threadId"] = thread_id
        sent = self.api.messages().send(userId="me", body=payload).execute()
        # The email is out. A failed lookup must not look like a failed send.
        try:
            meta = (
                self.api.messages()
                .get(userId="me", id=sent["id"], format="metadata", metadataHeaders=["Message-ID"])
                .execute()
            )
            rfc_id = _headers(meta).get("message-id", "")
        except Exception:  # noqa: BLE001
            rfc_id = ""
        return sent["id"], sent["threadId"], rfc_id

    def thread(self, thread_id: str) -> list[dict[str, str]]:
        """Headers of each message in a thread, oldest first."""
        data = self.api.threads().get(userId="me", id=thread_id, format="metadata").execute()
        return _sent_headers(data)

    def bounces_for(self, email: str, since: str = "") -> bool:
        """True if a delivery failure since that date (YYYY-MM-DD) mentions this address."""
        query = f'from:(mailer-daemon OR postmaster) "{email}"'
        if since:
            query += f" after:{since.replace('-', '/')}"
        return bool(self.api.messages().list(userId="me", q=query).execute().get("messages"))

    def incoming_threads(self, since: str = "") -> set[str]:
        """Ids of threads holding mail that someone else sent since that date."""
        query = "-from:me" + (f" after:{since.replace('-', '/')}" if since else "")
        page, found = None, set()
        while True:
            data = (
                self.api.messages()
                .list(userId="me", q=query, pageToken=page, maxResults=500, includeSpamTrash=True)
                .execute()
            )
            found.update(m["threadId"] for m in data.get("messages", []))
            page = data.get("nextPageToken")
            if not page:
                return found

    def bounce_mentions(self, groups: list[list[str]], since: str = "") -> list[bool]:
        """For each group of addresses, whether any delivery failure mentions one."""

        def find(emails: list[str]) -> Any:
            quoted = " ".join(f'"{e}"' for e in emails)
            query = f"from:(mailer-daemon OR postmaster) {{{quoted}}}"
            if since:
                query += f" after:{since.replace('-', '/')}"
            return lambda: self.api.messages().list(userId="me", q=query)

        got = self._grouped({str(n): find(group) for n, group in enumerate(groups)})
        return [bool(got[str(n)].get("messages")) for n in range(len(groups))]

    def history(self, email: str, limit: int = 30) -> list[dict[str, Any]]:
        """Every email to or from an address, oldest first, without quoted replies."""
        query = f"from:{email} OR to:{email} OR cc:{email}"
        found = self.api.messages().list(userId="me", q=query, maxResults=limit).execute()
        out = []
        for data in self._full_messages([m["id"] for m in found.get("messages", [])]):
            headers = _headers(data)
            out.append(
                {
                    "time": int(data.get("internalDate", 0)),
                    "mine": address_of(headers.get("from", "")) == self.address,
                    "from": headers.get("from", ""),
                    "subject": headers.get("subject", ""),
                    "body": unquoted(_text_of(data.get("payload", {})) or data.get("snippet", "")),
                }
            )
        return sorted(out, key=lambda m: m["time"])

    def find(self, query: str, limit: int = 3000) -> list[str]:
        """Ids of the messages matching a search, newest first."""
        page, ids = None, []
        while len(ids) < limit:
            data = (
                self.api.messages()
                .list(userId="me", q=query, pageToken=page, maxResults=500)
                .execute()
            )
            ids += [m["id"] for m in data.get("messages", [])]
            page = data.get("nextPageToken")
            if not page:
                break
        return ids[:limit]

    def read(self, ids: list[str]) -> list[dict[str, Any]]:
        """Sender, subject, date and text of several messages."""
        out = []
        for data in self._full_messages(ids):
            headers = _headers(data)
            out.append(
                {
                    "id": data["id"],
                    "thread": data["threadId"],
                    "time": int(data.get("internalDate", 0)),
                    "from": headers.get("from", ""),
                    "subject": headers.get("subject", ""),
                    "body": _text_of(data.get("payload", {})) or data.get("snippet", ""),
                }
            )
        return out

    def _grouped(self, requests: dict[str, Any], skip_missing: bool = False) -> dict[str, Any]:
        """Send many read requests together instead of one round trip each."""
        got: dict[str, Any] = {}

        def keep(key: str, response: Any, error: Exception | None) -> None:
            if error is None:
                got[key] = response

        keys = list(requests)
        for i in range(0, len(keys), 20):  # small groups stay under Gmail's rate limit
            batch = self.service.new_batch_http_request(callback=keep)
            for key in keys[i : i + 20]:
                batch.add(requests[key](), request_id=key)
            batch.execute()
        # Anything Gmail turned away in a group is asked for again on its own.
        for key in keys:
            if key not in got:
                try:
                    got[key] = requests[key]().execute()
                except Exception as exc:
                    gone = getattr(getattr(exc, "resp", None), "status", None) == 404
                    if not (skip_missing and gone):
                        raise
        return got

    def _full_messages(self, ids: list[str]) -> list[dict[str, Any]]:
        """The complete messages for these ids, in the same order."""

        def get(message_id: str) -> Any:
            return lambda: self.api.messages().get(userId="me", id=message_id, format="full")

        got = self._grouped({i: get(i) for i in ids})
        return [got[i] for i in ids]

    def read_threads(self, thread_ids: list[str]) -> dict[str, list[dict[str, str]]]:
        """Headers of several threads at once, keyed by thread id."""

        def get(thread_id: str) -> Any:
            return lambda: self.api.threads().get(userId="me", id=thread_id, format="metadata")

        got = self._grouped({i: get(i) for i in thread_ids}, skip_missing=True)
        return {i: _sent_headers(data) for i, data in got.items()}

    def find_label(self, name: str) -> str:
        """Label id for a name, or an empty string."""
        for label in self.api.labels().list(userId="me").execute()["labels"]:
            if label["name"].lower() == name.lower():
                return label["id"]
        return ""

    def label_id(self, name: str) -> str:
        """Find a label by name, creating it if needed."""
        return (
            self.find_label(name)
            or self.api.labels().create(userId="me", body={"name": name}).execute()["id"]
        )

    def add_label(self, message_id: str, name: str) -> None:
        """Apply a label to a message."""
        self.api.messages().modify(
            userId="me", id=message_id, body={"addLabelIds": [self.label_id(name)]}
        ).execute()

    def threads_with_label(self, name: str) -> list[str]:
        """Every thread id carrying a label."""
        label, page, ids = self.find_label(name), None, []
        if not label:
            raise ValueError(f"No Gmail label named {name!r}")
        while True:
            data = (
                self.api.threads()
                .list(userId="me", labelIds=[label], pageToken=page, maxResults=100)
                .execute()
            )
            ids += [t["id"] for t in data.get("threads", [])]
            page = data.get("nextPageToken")
            if not page:
                return ids


def _sent_headers(thread: dict[str, Any]) -> list[dict[str, str]]:
    """Headers of the messages in a thread, leaving out unsent drafts."""
    return [_headers(m) for m in thread.get("messages", []) if "DRAFT" not in m.get("labelIds", [])]


def _headers(message: dict[str, Any]) -> dict[str, str]:
    return {h["name"].lower(): h["value"] for h in message.get("payload", {}).get("headers", [])}


def _text_of(part: dict[str, Any]) -> str:
    """The first plain-text body in a message, falling back to stripped HTML."""
    for wanted in ("text/plain", "text/html"):
        stack = [part]
        while stack:
            node = stack.pop(0)
            data = node.get("body", {}).get("data", "")
            if node.get("mimeType") == wanted and data:
                raw = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
                text = raw.decode("utf-8", errors="replace")
                if wanted == "text/html":
                    text = re.sub(r"(?is)<(style|script).*?</\1>", "", text)
                    text = re.sub(r"(?i)<br[^>]*>|</(p|div|tr)>", "\n", text)
                    text = html.unescape(re.sub(r"<[^>]+>", "", text))
                return text
            stack += node.get("parts", [])
    return ""


def unquoted(text: str) -> str:
    """Drop the quoted earlier messages under a reply."""
    text = text.replace("\r\n", "\n")
    cut = re.search(r"(?m)^(>|On .{0,200}(\n.{0,100})?wrote:|-+ ?Original Message|From: )", text)
    if cut and cut.start():
        text = text[: cut.start()]
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def address_of(value: str) -> str:
    """The bare address in a From header."""
    return parseaddr(value)[1].lower()


def recipients_of(value: str) -> list[str]:
    """The bare addresses in a To header."""
    return [addr.lower() for _, addr in getaddresses([value]) if addr]


def to_html(body: str) -> str:
    """Plain text as simple HTML: blank lines separate paragraphs."""
    blocks = [html.escape(block).replace("\n", "<br>") for block in body.strip().split("\n\n")]
    return '<div dir="ltr">' + "<br><br>".join(blocks) + "</div>"
