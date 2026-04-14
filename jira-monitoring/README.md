# jira-monitoring

Simple Jira monitor for tickets assigned to a given user and currently in **Code Review**.

## Location

This app lives under:

```text
pr-monitoring/jira-monitoring/
```

## What it does

Fetches Jira issues matching:
- assigned to a target user
- status = `Code Review`

Then writes:
- `output/tickets.json`
- `output/tickets.txt`
- `output/report.html`

## Setup

Copy env template:

```bash
cd pr-monitoring/jira-monitoring
cp .env.example .env
```

Fill in:

```bash
JIRA_BASE_URL=https://yourcompany.atlassian.net
JIRA_EMAIL=you@example.com
JIRA_API_TOKEN=your_jira_api_token
JIRA_USER_QUERY=someone@example.com
```

Optional:

```bash
JIRA_CODE_REVIEW_STATUS=Code Review
JIRA_MAX_RESULTS=200
JIRA_PROJECT_CLAUSE=project in (ABC, XYZ)
```

## Run

```bash
python3 app.py
```

## Query behavior

Default JQL is effectively:

```jql
assignee = "<JIRA_USER_QUERY>" AND status = "Code Review" ORDER BY updated DESC
```

If `JIRA_PROJECT_CLAUSE` is set, it is prepended like:

```jql
(<project clause>) AND assignee = "<JIRA_USER_QUERY>" AND status = "Code Review" ORDER BY updated DESC
```

## Notes

- Uses Jira Cloud REST API with email + API token auth
- Uses `/rest/api/3/search/jql`
- Returns a simple list/table view for monitoring
- `JIRA_USER_QUERY` should match however your Jira instance resolves assignees in JQL
