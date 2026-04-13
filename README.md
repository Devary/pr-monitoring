# pr-monitoring

A concrete local MVP for monitoring GitHub pull requests without SDKs.

It uses:
- Python standard library only
- raw HTTP calls to the GitHub REST API
- regex/lightweight text checks for red-flag detection
- CSV output overwritten on every run
- a simple HTML report that visually highlights risky PRs

## Project structure

```text
pr-monitoring/
├── app.py               # fetches PR data, detects red flags, writes CSV + HTML
├── .env.example         # sample environment variables
├── requirements.txt     # empty on purpose; no third-party deps
├── .gitignore
└── output/              # generated at runtime
    ├── pr_report.csv
    └── report.html
```

## What it monitors

For each open PR in the configured repos, it fetches:
- PR summary list
- PR detail data
- PR reviews

Then it flags common risk signals such as:
- stale PRs
- old drafts
- very large diffs
- many changed files
- thin or missing descriptions
- merge state problems (`dirty`, `unknown`, `unstable`)
- `WIP`, `DO NOT MERGE`, `TODO`, `FIXME`, `HACK`, `TEMPORARY` markers in title/body
- no approvals yet
- changes requested

## Setup

### 1) Go into the project

```bash
cd pr-monitoring
```

### 2) Create your env file

```bash
cp .env.example .env
```

Edit `.env` and set at minimum:

```bash
GITHUB_TOKEN=ghp_your_token
GITHUB_OWNER=your-org-or-user
GITHUB_REPOS=repo-one,repo-two
```

You can also optionally add display mappings for people, repos, and PR labels:

```bash
PR_PEOPLE={"octocat":{"name":"Mona","url":"https://github.com/octocat"}}
PR_REPO_LINKS={"repo-one":"https://github.com/your-org-or-user/repo-one"}
PR_LINK_LABELS={"repo-one#123":"frontend auth fix"}
```

### 3) Run it

```bash
python3 app.py
```

That writes:
- `output/pr_report.csv`
- `output/report.html`

## Viewing the HTML report

Open the generated file directly in a browser, or serve it locally:

```bash
cd output
python3 -m http.server 8000
```

Then open <http://localhost:8000/report.html>.

## Environment variables

### Required
- `GITHUB_TOKEN`
- `GITHUB_OWNER`
- `GITHUB_REPOS` — comma-separated repo names under the same owner

### Optional tuning
- `GITHUB_API_URL` — defaults to `https://api.github.com`
- `PR_STALE_DAYS` — defaults to `5`
- `PR_DRAFT_AGE_DAYS` — defaults to `3`
- `PR_LARGE_DIFF_LINES` — defaults to `800`
- `PR_LARGE_FILE_COUNT` — defaults to `25`
- `PR_MIN_BODY_CHARS` — defaults to `80`

### Optional display configuration
- `PR_PEOPLE` — JSON object mapping GitHub login to a display name and optional profile link
- `PR_REPO_LINKS` — JSON object mapping repo name to repo URL for the HTML report
- `PR_LINK_LABELS` — JSON object mapping `repo#number` to a custom PR label in the report

## Detection strategy

This MVP is intentionally simple and transparent.

### Data collection
- Uses raw HTTPS requests via `urllib.request`
- Auth is handled via `Authorization: Bearer ...`
- No SDKs, no GraphQL client, no ORM, no job runner

### Risk scoring style
There is no hidden ML or complex scoring model.
A PR is treated as a likely problem case if one or more explicit red-flag rules match.

### Parsing style
- API responses are parsed with Python's standard `json` module
- content analysis is done with regexes and lightweight heuristics only

## Limitations

This is an MVP, so a few things are intentionally constrained:
- GitHub only
- assumes all repos belong to the same owner
- only checks open PRs
- review analysis is basic and does not deduplicate reviewer state transitions perfectly
- `mergeable_state` can be temporarily `unknown` on GitHub while background checks run
- no pagination beyond the first 100 open PRs per repo
- no persistence/history; each run overwrites the CSV and HTML outputs
- no live dashboard; report is static output regenerated on demand
- no SDKs by design

## Example run

```bash
python3 app.py
# Wrote 14 rows to /.../pr-monitoring/output/pr_report.csv
# HTML report: /.../pr-monitoring/output/report.html
```

## Notes

If you want the next step after this MVP, the obvious upgrades would be:
- multi-owner repo support
- per-reviewer final-state normalization
- optional Slack/email notifications
- historical snapshots and trend tracking
- GitLab support through similar raw HTTP calls
