# Greenlit

A job search dashboard that runs on your own computer. It tracks outreach replies and applications
from your Gmail, finds new internships, and drafts follow-ups. Nothing sends until you approve it.

It also works from the command line and as an MCP server, so an assistant such as Claude can draft
and send for you without being able to approve its own emails.

![Applications tab: each job sorted by stage, with the ones that need an answer on top](docs/applications.png)

| Outreach, with the full email thread | New internships from the last two weeks |
|---|---|
| ![Outreach tab with one contact's emails open](docs/outreach.png) | ![New jobs tab, Dallas first](docs/new-jobs.png) |

People, companies and jobs in these screens are made up.

## Tracks

| Track | For | How a draft is written | Gmail labels |
|---|---|---|---|
| `internship` | Recruiters and alumni, resume attached | Template plus one AI-written line from your notes | `Summer 2027 Outreach` |
| `startup` | Customer research with businesses | Fixed questions per segment, no AI | `Outreach` and `Outreach/<segment>` |

Record who you have already emailed before the first batch:

```bash
outreach import internship "Summer 2027 Outreach"
outreach import startup "Outreach/Example" --segment example
```

## Safety rules

- Nothing is sent until you approve the exact drafts in your terminal.
- Emails go out one at a time, 20 seconds apart. There is no daily limit, but Gmail can block accounts that send too much.
- One address is one contact. Nobody gets the same first email twice.
- Replies, bounces and opt-outs stop all further email. Automatic replies are ignored.
- One follow-up by default, sent in the original thread.

## Setup

```bash
pip install -e .
cp .env.example .env              # ANTHROPIC_API_KEY, only needed for AI-written lines
cp examples/tracks.json tracks.json
```

Create a Google Cloud "Desktop app" OAuth client with the Gmail API enabled and save it as
`credentials.json`. The first Gmail command opens a browser to authorize the `gmail.modify` scope.

## Use

```bash
outreach add-csv examples/contacts.csv
outreach preview internship            # drafts only, prints a batch id
outreach approve BATCH_ID           # read every draft, type yes
outreach send BATCH_ID
outreach sync                       # mark replies and bounces
outreach preview startup --follow-up
outreach status
```

## Dashboard

```
python -m outreach.dashboard --home <private folder>
```

A local page to check replies, review follow-up drafts and send the ones you tick. It only
listens on this computer. On Windows, add `--shortcut` once to get a Desktop icon.
Add `"start_date": "YYYY-MM-DD"` to a track to hold its follow-ups until that day.

### Google Sheet (optional)

Enable the Google Sheets API in the same Google Cloud project, then save `sheet.json` in the
private folder: `{"id": "SPREADSHEET_ID", "tab": "TAB_NAME"}`. The tab needs the columns `email`,
`replied_or_bounced` and `next_action`, and can have `name`, `company_or_domain` and
`notes_for_claude`. The next Refresh asks you to sign in again. The sheet is only ever read.
Anyone it marks as replied, bounced or "Do not contact" gets no follow-up.

### New jobs

Each refresh reads the public internship list kept by
[Simplify](https://github.com/SimplifyJobs/Summer2027-Internships) and shows US internships from
the last two weeks that are not in your sheet, Dallas first. Edit `FIELDS` and `_DALLAS` in
`outreach/openings.py` to change what fits. It only shows links: it never applies.

### Applications

The Applications tab reads emails about jobs you applied to and works out each stage: applied,
assessment, interview, offer or rejected. What needs you comes first. If `sheet.json` is set up,
it compares each one with the "All Applications" tab (or the tab named by `"applications"`),
which needs the columns `status`, `company` and `role`. The sheet is never changed.

Only the subject, company, role, stage and dates are saved, in `applications.json`. Plain rules
sort the emails for free. To have Claude sort the ones the rules cannot, set `ANTHROPIC_API_KEY`
and `SORT_WITH_CLAUDE=1` in `.env`. That sends those emails to the Claude API.

## MCP

```json
{
  "mcpServers": {
    "outreach": {
      "command": "outreach-mcp",
      "env": { "OUTREACH_HOME": "/absolute/path/to/your/private/folder" }
    }
  }
}
```

Tools: `outreach_status`, `add_contact`, `check_contacted`, `preview_batch`, `show_draft`,
`send_batch`, `sync_replies`, `mark_contact`. There is no approve tool on purpose.

The approval step guards against an assistant using these tools. An assistant that can also run
shell commands on your machine could run the approve command, so do not allow it to.

## Private files

`.env`, `credentials.json`, `token.json`, `tracks.json`, `state.json`, CSVs and PDFs are
git-ignored.

## License

[MIT](LICENSE)
