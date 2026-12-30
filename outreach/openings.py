"""Finds newly posted internships that are not in your sheet yet. It never applies to anything.

Reads the public list kept by Simplify (github.com/SimplifyJobs). Nothing about you is sent.
"""

from __future__ import annotations

import gzip
import json
import re
import urllib.request
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from urllib.error import HTTPError

from outreach.applications import _alike, _words, same_company

LIST = (
    "https://raw.githubusercontent.com/SimplifyJobs/Summer2027-Internships"
    "/dev/.github/scripts/listings.json"
)
TERM = "Summer 2027"
DAYS = 14
# Sheet statuses that mean you care about a company, even if one role there did not work out.
TRACKED = ("applied", "rejected", "watch", "to apply")
FIELDS = {
    "Operations": r"supply chain|operations|logistics|procurement|sourcing|industrial|manufactur"
    r"|process|quality|continuous improvement|planning|warehouse|purchasing|lean",
    "Product and projects": r"product manage\w*|program manage\w*|project manage\w*|product owner"
    r"|consult\w*|business|strategy",
    "AI and data": r"\bai\b|\bml\b|machine learning|artificial|data|analy\w+|automation",
    "Software": r"software|developer|full.?stack|back.?end|front.?end|\bswe\b|\bit\b|cloud|devops",
}
_STATES = (
    "AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ"
    " NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC PR"
).split()
_US = re.compile(
    rf", ({'|'.join(_STATES)})$|^(NYC|SF|LA|South SF|Bay Area|Washington DC|DC)$"
    r"|\b(USA?|United States)\b"
    r"|^(Texas|California|Florida|Georgia|Illinois|Massachusetts|Michigan|New Jersey|New York"
    r"|North Carolina|Ohio|Pennsylvania|South Carolina|Tennessee|Virginia|Washington)$"
)
_DALLAS = re.compile(
    r"^(Dallas|Fort Worth|Ft\.? Worth|Plano|Irving|Frisco|Richardson|Arlington|Garland|McKinney"
    r"|Allen|Carrollton|Lewisville|Addison|Grapevine|Coppell|Southlake|Westlake|Grand Prairie"
    r"|Farmers Branch|Denton|Mesquite|Roanoke|Las Colinas|Euless|Bedford|The Colony|Rockwall"
    r"|Flower Mound|Sherman|Alliance|Lancaster|Mansfield|Wylie|Keller|Haslet)\b.*, TX$"
    r"|Dallas|\bDFW\b"
)
AREAS = ("Dallas area", "Rest of Texas", "Rest of the US")
# Clearly for someone else.
_NOT_YOU = re.compile(
    r"\b(ph\.?d|mba|master'?s?|graduate(?! school)|law|legal|nurs\w+|clinical|co-?op.{0,12}fall"
    r"|electrical|mechanical|civil|chemical|rf|asic|fpga|vlsi|analog|physical design"
    r"|accounting|tax|audit|actuar\w+)\b",
    re.I,
)


def download(etag: str = "") -> tuple[list[dict[str, Any]] | None, str]:
    """The whole list, or None when it has not changed since the version with this etag."""
    headers = {"User-Agent": "outreach-dashboard", "Accept-Encoding": "gzip"}
    if etag:
        headers["If-None-Match"] = etag
    try:
        with urllib.request.urlopen(
            urllib.request.Request(LIST, headers=headers), timeout=60
        ) as reply:
            data = reply.read()
            if reply.headers.get("Content-Encoding") == "gzip":
                data = gzip.decompress(data)
            return json.loads(data), reply.headers.get("ETag", "")
    except HTTPError as exc:
        if exc.code == 304:
            return None, etag
        raise


def field_of(title: str) -> str:
    """The kind of work a title describes, or an empty string if it is not your kind."""
    yours = re.search(r"industrial|supply chain", title, re.I)
    if _NOT_YOU.search(title) and not (yours and not re.search(r"ph\.?d|mba|master", title, re.I)):
        return ""
    return next((name for name, words in FIELDS.items() if re.search(words, title, re.I)), "")


def area_of(places: list[str]) -> int | None:
    """0 for the Dallas area, 1 for elsewhere in Texas, 2 for elsewhere in the US, else None."""
    home = [p for p in places if _US.search(p)]
    if not home:
        return None
    if any(_DALLAS.search(p) for p in home):
        return 0
    return 1 if any(p.endswith(", TX") or p == "Texas" for p in home) else 2


def shorten(listings: list[dict[str, Any]], today: date) -> list[dict[str, Any]]:
    """Recent US internships for this summer, for undergraduates, in the fields you apply to."""
    oldest, out = today - timedelta(days=DAYS), []
    for job in listings:
        posted = date.fromtimestamp(job.get("date_posted", 0))
        degrees = job.get("degrees") or ["Bachelor's"]
        url = str(job.get("url", ""))
        if (
            posted < oldest
            or not job.get("active")
            or not job.get("is_visible", True)
            or TERM not in (job.get("terms") or [])
            or "Bachelor's" not in degrees
            or not url.startswith("https://")
        ):
            continue
        title = str(job.get("title", "")).strip()
        places = [str(p).strip() for p in job.get("locations") or []]
        field, area = field_of(title), area_of(places)
        if field and area is not None and re.search(r"\bintern", title, re.I):
            out.append(
                {
                    "id": str(job["id"]),
                    "company": str(job.get("company_name", "")).strip(),
                    "role": title,
                    "field": field,
                    "places": [p for p in places if _US.search(p)],
                    "area": area,
                    "posted": posted.isoformat(),
                    "url": url,
                }
            )
    return out


def pick(
    jobs: list[dict[str, Any]],
    rows: list[dict[str, str]],
    applied: list[dict[str, Any]],
    hidden: set[str],
) -> list[dict[str, Any]]:
    """Jobs not dealt with yet: Dallas first, then your major, then companies you track."""
    by_company: dict[str, list[dict[str, str]]] = {}
    for row in [*rows, *({**a, "status": "Applied", "link": ""} for a in applied)]:
        by_company.setdefault(row["company"], []).append(row)
    names: dict[str, list[dict[str, str]]] = {}
    out, listed = [], set()
    for job in jobs:
        company = job["company"]
        if company not in names:
            near = [r for name, r in by_company.items() if same_company(name, company)]
            names[company] = [row for group in near for row in group]
        yours, words = names[company], _words(job["role"])
        same = (company, words)  # one role posted once per city is shown once
        if job["id"] in hidden or same in listed or any(_same(job, words, r) for r in yours):
            continue
        listed.add(same)
        mine = any(r["status"].lower() in TRACKED for r in yours)
        out.append({**job, "mine": mine})
    out.sort(key=lambda j: j["posted"], reverse=True)
    fields = list(FIELDS)

    def rank(job: dict[str, Any]) -> tuple[Any, ...]:
        major = job["field"] == fields[0]  # industrial engineering work
        return job["area"], not major, not job["mine"], fields.index(job["field"])

    return sorted(out, key=rank)


def _same(job: dict[str, Any], words: frozenset[str], row: dict[str, str]) -> bool:
    """Whether a row of the sheet is this job."""
    link, ref = row.get("link", ""), re.sub(r"\D", "", row.get("ref", ""))
    if link and link.split("?")[0].rstrip("/") == job["url"].split("?")[0].rstrip("/"):
        return True
    if len(ref) >= 5 and ref in job["url"]:
        return True
    return _alike(words, _words(row["role"])) >= 0.75


def load(path: Path) -> dict[str, Any]:
    """Jobs from the last check and the ones you hid."""
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {"etag": "", "day": "", "jobs": [], "hidden": []}


def update(data: dict[str, Any], today: date) -> None:
    """Bring the saved jobs up to date."""
    # A new day drops old jobs, so the list is read again even if nobody changed it.
    listings, etag = download(data["etag"] if data["day"] == today.isoformat() else "")
    if listings is not None:
        data["jobs"] = shorten(listings, today)
    data |= {"etag": etag, "day": today.isoformat()}
