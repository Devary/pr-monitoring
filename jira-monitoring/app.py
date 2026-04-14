#!/usr/bin/env python3
import base64
import html
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).parent
OUTPUT_DIR = BASE_DIR / "output"
JSON_PATH = OUTPUT_DIR / "tickets.json"
TXT_PATH = OUTPUT_DIR / "tickets.txt"
HTML_PATH = OUTPUT_DIR / "report.html"
USER_AGENT = "jira-monitoring-mvp/0.1"


def load_dotenv(path):
    env_path = Path(path)
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def env(name, default=None, required=False):
    value = os.getenv(name, default)
    if required and not value:
        print(f"Missing required environment variable: {name}", file=sys.stderr)
        sys.exit(1)
    return value


def jira_request(path, email, api_token, params=None):
    base_url = env("JIRA_BASE_URL", required=True)
    url = base_url.rstrip("/") + path
    if params:
        url += "?" + urllib.parse.urlencode(params)

    auth = base64.b64encode(f"{email}:{api_token}".encode("utf-8")).decode("ascii")
    request = urllib.request.Request(url)
    request.add_header("Accept", "application/json")
    request.add_header("Authorization", f"Basic {auth}")
    request.add_header("User-Agent", USER_AGENT)

    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))


def build_jql(user_query):
    status_name = env("JIRA_CODE_REVIEW_STATUS", "Code Review")
    project_clause = env("JIRA_PROJECT_CLAUSE", "").strip()
    base = f'assignee = "{user_query}" AND status = "{status_name}"'
    if project_clause:
        base = f"({project_clause}) AND {base}"
    return base + " ORDER BY updated DESC"


def fetch_tickets_for_user(user_query, email, api_token, max_results=200):
    all_issues = []
    start_at = 0
    page_size = min(100, max_results)
    jql = build_jql(user_query)

    while len(all_issues) < max_results:
        payload = jira_request(
            "/rest/api/3/search/jql",
            email,
            api_token,
            params={
                "jql": jql,
                "startAt": start_at,
                "maxResults": min(page_size, max_results - len(all_issues)),
                "fields": "summary,status,assignee,priority,project,updated",
            },
        )
        issues = payload.get("issues", [])
        if not issues:
            break
        all_issues.extend(issues)
        start_at += len(issues)
        if len(issues) < page_size:
            break

    return all_issues[:max_results]


def normalize_issue(issue):
    fields = issue.get("fields", {})
    assignee = fields.get("assignee") or {}
    status = fields.get("status") or {}
    priority = fields.get("priority") or {}
    project = fields.get("project") or {}
    return {
        "key": issue.get("key", ""),
        "summary": fields.get("summary", ""),
        "status": status.get("name", ""),
        "assignee": assignee.get("displayName") or assignee.get("emailAddress") or "",
        "priority": priority.get("name", ""),
        "project": project.get("key", ""),
        "updated": fields.get("updated", ""),
    }


def write_outputs(base_url, user_query, issues):
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    normalized = [normalize_issue(issue) for issue in issues]

    JSON_PATH.write_text(json.dumps(normalized, indent=2), encoding="utf-8")

    TXT_PATH.write_text(
        "\n".join(f"{item['key']} - {item['summary']}" for item in normalized) + ("\n" if normalized else ""),
        encoding="utf-8",
    )

    generated_at = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
    rows = []
    for item in normalized:
        issue_url = base_url.rstrip("/") + "/browse/" + urllib.parse.quote(item["key"])
        rows.append(
            f"<tr>"
            f"<td><a href=\"{html.escape(issue_url)}\">{html.escape(item['key'])}</a></td>"
            f"<td>{html.escape(item['summary'])}</td>"
            f"<td>{html.escape(item['status'])}</td>"
            f"<td>{html.escape(item['assignee'])}</td>"
            f"<td>{html.escape(item['priority'])}</td>"
            f"<td>{html.escape(item['project'])}</td>"
            f"<td>{html.escape(item['updated'])}</td>"
            f"</tr>"
        )

    html_doc = f"""<!doctype html>
<html lang=\"en\">
<head>
  <meta charset=\"utf-8\">
  <meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">
  <title>Jira Code Review Tickets</title>
  <style>
    body {{ font-family: Arial, sans-serif; margin: 24px; background: #0f172a; color: #e2e8f0; }}
    h1, p {{ margin: 0 0 12px; }}
    .meta {{ color: #94a3b8; margin-bottom: 20px; }}
    table {{ width: 100%; border-collapse: collapse; background: #111827; }}
    th, td {{ padding: 12px; border-bottom: 1px solid #1f2937; vertical-align: top; text-align: left; }}
    th {{ background: #1e293b; position: sticky; top: 0; }}
    a {{ color: #93c5fd; }}
  </style>
</head>
<body>
  <h1>Jira Code Review Tickets</h1>
  <p class=\"meta\">User: {html.escape(user_query)} · Generated: {html.escape(generated_at)} · Count: {len(normalized)} · TXT: {html.escape(TXT_PATH.name)}</p>
  <table>
    <thead>
      <tr>
        <th>Key</th>
        <th>Summary</th>
        <th>Status</th>
        <th>Assignee</th>
        <th>Priority</th>
        <th>Project</th>
        <th>Updated</th>
      </tr>
    </thead>
    <tbody>
      {''.join(rows) if rows else '<tr><td colspan="7">No matching tickets found.</td></tr>'}
    </tbody>
  </table>
</body>
</html>
"""
    HTML_PATH.write_text(html_doc, encoding="utf-8")


def main():
    load_dotenv(BASE_DIR / ".env")
    base_url = env("JIRA_BASE_URL", required=True)
    email = env("JIRA_EMAIL", required=True)
    api_token = env("JIRA_API_TOKEN", required=True)
    user_query = env("JIRA_USER_QUERY", required=True)
    max_results = int(env("JIRA_MAX_RESULTS", "200"))

    try:
        issues = fetch_tickets_for_user(user_query, email, api_token, max_results=max_results)
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        print(f"Jira API error: {exc.code} {exc.reason}\n{body}", file=sys.stderr)
        sys.exit(2)
    except urllib.error.URLError as exc:
        print(f"Network error: {exc}", file=sys.stderr)
        sys.exit(3)

    write_outputs(base_url, user_query, issues)
    print(f"Wrote {len(issues)} tickets to {JSON_PATH}")
    print(f"Text report: {TXT_PATH}")
    print(f"HTML report: {HTML_PATH}")


if __name__ == "__main__":
    main()
