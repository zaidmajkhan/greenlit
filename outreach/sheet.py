"""Reads your Google Sheet tracker. It never changes the sheet.

Names, companies and notes are only shown on the dashboard, never put into an email.
The one rule the sheet can enforce is to stop writing to someone.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from outreach.store import Store

SCOPE = "https://www.googleapis.com/auth/spreadsheets.readonly"
CONFIG = "sheet.json"  # {"id": "<spreadsheet id>", "tab": "<tab name>"}
APPLICATIONS = "All Applications"  # or set "applications" in sheet.json


def fetch(home: Path, creds: Any) -> dict[str, dict[str, str]]:
    """The people in the sheet named in sheet.json, keyed by email."""
    return parse(_rows(home, creds, "tab", ""))


def fetch_applications(home: Path, creds: Any) -> list[dict[str, str]]:
    """The applications you track in the sheet."""
    return parse_applications(_rows(home, creds, "applications", APPLICATIONS))


def _rows(home: Path, creds: Any, setting: str, default: str) -> list[list[str]]:
    from googleapiclient.discovery import build

    config = json.loads((home / CONFIG).read_text(encoding="utf-8-sig"))
    tab = (config.get(setting) or default).replace("'", "''")
    service = build("sheets", "v4", credentials=creds, cache_discovery=False)
    data = (
        service.spreadsheets().values().get(spreadsheetId=config["id"], range=f"'{tab}'!A:Z")
    ).execute()
    return data.get("values", [])


def parse_applications(rows: list[list[str]]) -> list[dict[str, str]]:
    """Rows of the applications tab, with columns found by their header."""
    headers = [str(h).strip().lower() for h in rows[0]] if rows else []
    missing = {"status", "company", "role"} - set(headers)
    if missing:
        raise ValueError(f"The applications tab has no column {', '.join(sorted(missing))}")
    out = []
    for cells in rows[1:]:
        row = dict(zip(headers, (str(c).strip() for c in cells), strict=False))
        if row.get("company"):
            kept = {k: row.get(k, "") for k in ("status", "company", "role")}
            out.append({**kept, "ref": row.get("req or job id", ""), "link": row.get("link", "")})
    return out


def parse(rows: list[list[str]]) -> dict[str, dict[str, str]]:
    """Turn sheet rows into people. Columns are found by their header, not position."""
    headers = [str(h).strip().lower() for h in rows[0]] if rows else []
    missing = {"email", "replied_or_bounced", "next_action"} - set(headers)
    if missing:
        raise ValueError(f"The sheet tab has no column named {', '.join(sorted(missing))}")
    people: dict[str, dict[str, str]] = {}
    for cells in rows[1:]:
        row = dict(zip(headers, (str(c).strip() for c in cells), strict=False))
        email = row.get("email", "").lower()
        if "@" not in email:
            continue
        # If someone is listed twice, a reason to stop on either row counts.
        earlier = people.get(email, {}).get("stop", "")
        people[email] = {
            "name": row.get("name", ""),
            "company": _company(row.get("company_or_domain", "")),
            "notes": row.get("notes_for_claude", ""),
            "next": row.get("next_action", ""),
            "stop": earlier or _stop(row),
        }
    return people


def stop_contacts(store: Store, people: dict[str, dict[str, str]]) -> list[str]:
    """Stop follow-ups to anyone the sheet marks as replied, bounced or not to be contacted."""
    stopped = []
    for email, person in people.items():
        contact = store.contacts.get(email)
        if contact and person["stop"] and contact.status in ("new", "sent"):
            contact.status = person["stop"]
            stopped.append(email)
    if stopped:
        store.save()
    return stopped


def _stop(row: dict[str, str]) -> str:
    """The status that ends contact with this person, or an empty string."""
    result = row.get("replied_or_bounced", "").lower()
    for status in ("replied", "bounced"):
        if result.startswith(status):
            return status
    return "closed" if row.get("next_action", "").lower().startswith("do not contact") else ""


def _company(value: str) -> str:
    """A company name, or nothing when the cell holds a web domain or leftover subject text."""
    is_domain = re.fullmatch(r"[\w-]+(\.[\w-]+)+", value)
    return "" if is_domain or value.lower().startswith("your ") else value
