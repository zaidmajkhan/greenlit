"""Finding new internships. Every company and job here is made up."""

from __future__ import annotations

import unittest
from datetime import date, datetime
from unittest.mock import patch

from outreach import openings
from outreach.applications import same_company

TODAY = date(2026, 12, 30)


def job(n: int, title: str = "Supply Chain Intern", place: str = "Dallas, TX", **extra: object):
    posted = datetime(2026, 12, 28, 12).timestamp()
    return {
        "id": f"j{n}",
        "company_name": f"Company {n}",
        "title": title,
        "active": True,
        "is_visible": True,
        "terms": ["Summer 2027"],
        "degrees": ["Bachelor's"],
        "date_posted": posted,
        "url": f"https://jobs.example/{n}",
        "locations": [place],
    } | extra


def shown(jobs: list[dict], rows: list[dict] | None = None, hidden: set[str] = frozenset()):
    return openings.pick(openings.shorten(jobs, TODAY), rows or [], [], hidden)


def row(company: str, role: str, status: str = "Applied", **extra: str) -> dict[str, str]:
    return {"company": company, "role": role, "status": status, "ref": "", "link": ""} | extra


class Filters(unittest.TestCase):
    def test_only_open_undergraduate_us_summer_internships(self) -> None:
        old = datetime(2026, 11, 1).timestamp()
        jobs = [
            job(1),
            job(2, active=False),
            job(3, terms=["Fall 2027"]),
            job(4, place="Toronto, ON, Canada"),
            job(5, date_posted=old),
            job(6, degrees=["PhD"]),
            job(7, title="Supply Chain Manager"),
            job(8, title="Electrical Engineer Intern"),
            job(9, url="javascript:alert(1)"),
        ]
        self.assertEqual([j["id"] for j in shown(jobs)], ["j1"])

    def test_dallas_then_texas_then_your_major(self) -> None:
        jobs = [
            job(1, "Software Engineer Intern", "New York, NY"),
            job(2, "Industrial Engineering Intern", "Boston, MA"),
            job(3, "Software Engineer Intern", "Austin, TX"),
            job(4, "Data Analyst Intern", "Plano, TX"),
            job(5, "Operations Intern", "Frisco, TX"),
        ]
        self.assertEqual([j["id"] for j in shown(jobs)], ["j5", "j4", "j3", "j2", "j1"])

    def test_places(self) -> None:
        for place, area in (
            ("Fort Worth, TX", 0),
            ("Arlington, VA", 2),
            ("Houston, TX", 1),
            ("Remote in USA", 2),
            ("London, UK", None),
            ("Remote in Canada", None),
        ):
            self.assertEqual(openings.area_of([place]), area, place)


class AlreadyHandled(unittest.TestCase):
    def test_jobs_in_the_sheet_or_hidden_are_left_out(self) -> None:
        jobs = [job(n) for n in range(1, 6)]
        jobs[2]["url"] = "https://jobs.example/apply/7654321"
        rows = [
            row("Company 1", "Supply Chain Intern, Summer 2027", "Skipped"),
            row("Company 2", "Other", link="https://jobs.example/2?src=x"),
            row("Company 3", "Other", ref="R7654321"),
        ]
        found = shown(jobs, rows, {"j4"})
        self.assertEqual([j["id"] for j in found], ["j5"])

    def test_another_role_at_a_company_that_said_no_still_shows(self) -> None:
        found = shown([job(1)], [row("Company 1", "AI Compiler Intern", "Rejected")])
        self.assertEqual([(j["id"], j["mine"]) for j in found], [("j1", True)])

    def test_company_names(self) -> None:
        self.assertTrue(same_company("JPMorganChase", "JPMorgan Chase"))
        self.assertTrue(same_company("Lucid", "Lucid Motors"))
        self.assertFalse(same_company("Meta", "Metabase"))


class Update(unittest.TestCase):
    def test_unchanged_list_keeps_saved_jobs(self) -> None:
        data = {"etag": "a", "day": TODAY.isoformat(), "jobs": [1], "hidden": ["x"]}
        with patch.object(openings, "download", return_value=(None, "a")) as asked:
            openings.update(data, TODAY)
        asked.assert_called_once_with("a")
        self.assertEqual((data["jobs"], data["hidden"]), ([1], ["x"]))

    def test_a_new_day_reads_the_list_again(self) -> None:
        data = {"etag": "a", "day": "2026-12-29", "jobs": [], "hidden": []}
        with patch.object(openings, "download", return_value=([job(1)], "b")) as asked:
            openings.update(data, TODAY)
        asked.assert_called_once_with("")
        self.assertEqual((len(data["jobs"]), data["etag"]), (1, "b"))


if __name__ == "__main__":
    unittest.main()
