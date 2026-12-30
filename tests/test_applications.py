"""Reading application emails. Every company, person and job here is made up."""

from __future__ import annotations

import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

from outreach import applications as apps
from outreach import sheet

TODAY = date(2026, 12, 30)
COMPANIES = ["Northline Logistics", "Workday", "Harbor"]


def email(n: int, day: str, subject: str, body: str, sender: str = "Harbor <no-reply@x.example>"):
    when = datetime.fromisoformat(f"{day}T10:00:00")
    ms = int(when.timestamp() * 1000)
    return {"id": f"m{n}", "thread": f"t{n}", "time": ms, "from": sender} | {
        "subject": subject,
        "body": body,
    }


def stages(messages: list[dict], rows: list[dict] | None = None, today: date = TODAY) -> list[dict]:
    events = {m["id"]: apps.read_email(m, COMPANIES) for m in messages}
    return apps.build(events, rows or [], today)


class FakeGmail:
    def __init__(self, messages: list[dict]) -> None:
        self.messages, self.asked, self.opened = messages, [], []

    def find(self, query: str) -> list[str]:
        self.asked.append(query)
        return [m["id"] for m in self.messages]

    def read(self, ids: list[str]) -> list[dict]:
        self.opened += ids
        return [m for m in self.messages if m["id"] in ids]


class ReadKind(unittest.TestCase):
    def check(self, kind: str, subject: str, body: str) -> None:
        self.assertEqual(apps.read_kind(subject, body), kind, subject)

    def test_each_stage(self) -> None:
        job = "the Data Analyst Intern role"
        for kind, subject, body in (
            ("applied", "Thank you for applying", f"We received your application for {job}."),
            ("rejected", "Your application", f"We have decided not to move forward for {job}."),
            ("rejected", "An update", f"For {job} we will move forward with other candidates."),
            (
                "assessment",
                "Next step",
                f"We invite you to complete an online assessment for {job}.",
            ),
            ("assessed", "Thanks", f"Thank you for completing your assessment for {job}."),
            ("interview", "Interview Confirmation", f"Your interview for {job} is scheduled."),
            ("offer", "Great news", f"We are pleased to offer you {job}."),
            ("closed", "Update", "The position of Data Analyst Intern has been canceled."),
            ("unfinished", "Your Application is Almost Finished", f"You started {job}."),
        ):
            self.check(kind, subject, body)

    def test_polite_or_conditional_wording_is_not_news(self) -> None:
        got = "We received your application for the Data Intern role. "
        for extra in (
            "Unfortunately, we are unable to provide feedback to everyone who applies.",
            "If you are not selected to move forward, we will keep your resume.",
            "If your skills match, we will contact you to schedule an interview.",
            "You may be asked to complete an assessment.",
        ):
            self.check("applied", "Thank you for applying", got + extra)

    def test_noise_is_ignored(self) -> None:
        self.check("ignore", "Security code for your application to Harbor", "Code 123")
        self.check("ignore", "Your loan application", "Rates are low today.")

    def test_the_text_and_codes_are_not_kept(self) -> None:
        message = email(1, "2026-12-01", "Security code for your application", "Code 98765432")
        self.assertNotIn("98765432", str(apps.read_email(message, [])))


class Timeline(unittest.TestCase):
    def test_emails_about_one_job_become_one_application(self) -> None:
        found = stages(
            [
                email(
                    1,
                    "2026-12-01",
                    "Thank you for applying",
                    "Received your application for the Data Intern role.",
                ),  # noqa: E501
                email(
                    2,
                    "2026-12-05",
                    "Next step",
                    "We invite you to complete an assessment for the Data Intern role.",
                ),  # noqa: E501
                email(
                    3,
                    "2026-12-06",
                    "Thank you for applying",
                    "Received your application for the Data Intern role.",
                ),  # noqa: E501
                email(
                    4,
                    "2026-12-07",
                    "Thank you for applying",
                    "Received your application for the Supply Chain Intern role.",
                ),  # noqa: E501
            ]
        )
        self.assertEqual([(a["role"], a["stage"]) for a in found][0], ("Data Intern", "assessment"))
        self.assertEqual(found[1]["stage"], "applied")
        self.assertEqual(len(found), 2)

    def test_a_rejection_without_a_role_is_not_pinned_on_the_wrong_job(self) -> None:
        got = "Received your application for the {} role."
        no = email(
            3,
            "2026-12-09",
            "Your Harbor application",
            "We will not be moving forward with your application.",
        )  # noqa: E501
        one = [email(1, "2026-12-01", "Thank you for applying", got.format("Data Intern"))]
        two = one + [email(2, "2026-12-02", "Thank you for applying", got.format("Welding Intern"))]
        self.assertEqual([a["stage"] for a in stages([*one, no])], ["rejected"])
        found = stages([*two, no])
        self.assertEqual([a["stage"] for a in found], ["applied", "applied", "rejected"])
        self.assertEqual(found[2]["role"], "")

    def test_interview_needs_you_until_it_has_passed(self) -> None:
        body = "Your interview for the Data Intern role is scheduled: Jan 4, 2027 1:30pm-2:00pm."
        message = [email(1, "2026-12-18", "Interview Confirmation", body)]
        before, after = stages(message)[0], stages(message, today=date(2027, 1, 5))[0]
        self.assertEqual((before["when"], before["clock"]), ("2027-01-04", "1:30pm"))
        self.assertTrue(before["todo"])
        self.assertEqual((after["stage"], after["todo"]), ("interviewed", False))

    def test_deadline(self) -> None:
        body = "Please complete the assessment for the Data Intern role within 7 days."
        self.assertEqual(
            stages([email(1, "2026-12-28", "Next step", body)])[0]["when"], "2027-01-04"
        )


class Sheet(unittest.TestCase):
    def test_mismatches_and_missing_rows(self) -> None:
        no = "We decided not to move forward for the {} role."
        found = stages(
            [
                email(1, "2026-12-01", "Update on your application", no.format("Data Intern")),
                email(2, "2026-12-02", "Update on your application", no.format("Welding Intern")),
            ],
            [{"status": "Applied", "company": "Harbor", "role": "Data Intern, 2027", "ref": ""}],
        )
        self.assertEqual(
            [(a["sheet"], a["differs"]) for a in found], [("Applied", True), (None, False)]
        )

    def test_columns_are_found_by_name(self) -> None:
        rows = [["Role", "Company", "Status"], ["Intern", "Harbor", "Applied"], ["", "", "Done"]]
        self.assertEqual([r["company"] for r in sheet.parse_applications(rows)], ["Harbor"])
        with self.assertRaisesRegex(ValueError, "status"):
            sheet.parse_applications([["Company", "Role"]])


class Collect(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "applications.json"
        body = "Received your application for the Data Intern role."
        self.gmail = FakeGmail(
            [
                email(1, "2026-12-01", "Thank you for applying", body),
                email(2, "2026-12-02", "Your application", "A note about your internship."),
            ]
        )

    def run_once(self, **extra: object) -> dict:
        data = apps.load(self.path)
        apps.collect(
            self.gmail, data, COMPANIES, extra.pop("skip", lambda m: False), TODAY, **extra
        )
        apps.save(self.path, data)
        return data

    def test_an_email_is_only_read_once(self) -> None:
        self.run_once()
        self.run_once()
        self.assertEqual(self.gmail.opened, ["m1", "m2"])
        self.assertIn("after:2026/12/29", self.gmail.asked[1])

    def test_claude_is_only_asked_about_unclear_emails(self) -> None:
        asked = []

        def ask(message: dict) -> dict:
            asked.append(message["id"])
            return {"kind": "rejected", "company": "Harbor", "role": ""}

        data = self.run_once(ask=ask)
        self.assertEqual(asked, ["m2"])
        self.assertEqual(data["events"]["m2"]["by"], "claude")

    def test_outreach_contacts_are_left_out(self) -> None:
        data = self.run_once(skip=lambda m: True)
        self.assertEqual({e["kind"] for e in data["events"].values()}, {"ignore"})

    def test_your_corrections_survive_new_rules(self) -> None:
        data = self.run_once()
        apps.correct(data, "m1", "rejected")
        with self.assertRaises(ValueError):
            apps.correct(data, "m1", "nonsense")
        data["rules"] = 0
        apps.save(self.path, data)
        kept = apps.load(self.path)["events"]
        self.assertEqual(list(kept), ["m1"])
        self.assertEqual(kept["m1"]["kind"], "rejected")


if __name__ == "__main__":
    unittest.main()
