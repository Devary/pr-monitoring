#!/usr/bin/env python3
import csv
import html
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

OUTPUT_DIR = Path(__file__).parent / "output"
CSV_PATH = OUTPUT_DIR / "pr_report.csv"
HTML_PATH = OUTPUT_DIR / "report.html"
USER_AGENT = "pr-monitoring-mvp/0.1"


def parse_json_env(name, default=None):
    raw = os.getenv(name, "").strip()
    if not raw:
        return default if default is not None else {}
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        print(f"Invalid JSON in environment variable {name}: {exc}", file=sys.stderr)
        sys.exit(1)
    if not isinstance(value, dict):
        print(f"Environment variable {name} must be a JSON object", file=sys.stderr)
        sys.exit(1)
    return value


def load_alias_config():
    return {
        "people": parse_json_env("PR_PEOPLE", {}),
        "repos": parse_json_env("PR_REPO_LINKS", {}),
        "prs": parse_json_env("PR_LINK_LABELS", {}),
    }


def person_meta(login, aliases):
    item = aliases.get("people", {}).get(login, {})
    if isinstance(item, str):
        return {"name": item, "url": ""}
    if isinstance(item, dict):
        return {
            "name": item.get("name") or login,
            "url": item.get("url") or "",
        }
    return {"name": login, "url": ""}


def repo_link(repo, aliases):
    value = aliases.get("repos", {}).get(repo, "")
    return value if isinstance(value, str) else ""


def pr_label(repo, number, aliases):
    key = f"{repo}#{number}"
    value = aliases.get("prs", {}).get(key, "")
    return value if isinstance(value, str) else ""


def load_dotenv(path):
    env_path = Path(path)
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


def env(name, default=None, required=False):
    value = os.getenv(name, default)
    if required and not value:
        print(f"Missing required environment variable: {name}", file=sys.stderr)
        sys.exit(1)
    return value


def parse_repos(raw):
    repos = []
    for item in raw.split(","):
        cleaned = item.strip()
        if cleaned:
            repos.append(cleaned)
    if not repos:
        print("GITHUB_REPOS is empty", file=sys.stderr)
        sys.exit(1)
    return repos


def github_request(path, token, params=None):
    base_url = env("GITHUB_API_URL", "https://api.github.com")
    url = base_url.rstrip("/") + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    request = urllib.request.Request(url)
    request.add_header("Accept", "application/vnd.github+json")
    request.add_header("Authorization", f"Bearer {token}")
    request.add_header("User-Agent", USER_AGENT)
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))


def days_since(iso_value):
    if not iso_value:
        return None
    dt = datetime.fromisoformat(iso_value.replace("Z", "+00:00"))
    now = datetime.now(timezone.utc)
    return round((now - dt).total_seconds() / 86400, 1)


def normalize_text(text):
    return re.sub(r"\s+", " ", text or "").strip()


def detect_red_flags(pr, details, reviews):
    flags = []
    title = normalize_text(pr.get("title"))
    body = normalize_text(pr.get("body"))
    text_blob = f"{title}\n{body}"

    additions = details.get("additions", 0)
    deletions = details.get("deletions", 0)
    changed_files = details.get("changed_files", 0)
    review_decision = details.get("mergeable_state", "") or "unknown"
    age_days = days_since(pr.get("created_at")) or 0
    updated_days = days_since(pr.get("updated_at")) or 0

    if details.get("draft") and age_days >= float(env("PR_DRAFT_AGE_DAYS", "3")):
        flags.append(f"old draft ({age_days}d)")
    if updated_days >= float(env("PR_STALE_DAYS", "5")):
        flags.append(f"stale ({updated_days}d since update)")
    if additions + deletions >= int(env("PR_LARGE_DIFF_LINES", "800")):
        flags.append(f"large diff ({additions + deletions} lines)")
    if changed_files >= int(env("PR_LARGE_FILE_COUNT", "25")):
        flags.append(f"many files changed ({changed_files})")
    if len(body) < int(env("PR_MIN_BODY_CHARS", "80")):
        flags.append("thin description")
    if review_decision in {"dirty", "unknown", "unstable"}:
        flags.append(f"merge state: {review_decision}")
    if re.search(r"\b(WIP|DO NOT MERGE)\b", text_blob, re.IGNORECASE):
        flags.append("wip marker")
    if re.search(r"\b(TODO|FIXME|HACK|TEMPORARY)\b", text_blob, re.IGNORECASE):
        flags.append("todo/fixme/hack text")

    review_states = [review.get("state", "").upper() for review in reviews]
    counts = Counter(review_states)
    if counts.get("CHANGES_REQUESTED", 0) > 0:
        flags.append("changes requested")
    if counts.get("APPROVED", 0) == 0 and not details.get("draft"):
        flags.append("no approval yet")

    return flags


def summarize_pr(repo, pr, details, reviews, aliases):
    flags = detect_red_flags(pr, details, reviews)
    author_login = (pr.get("user") or {}).get("login", "")
    author = person_meta(author_login, aliases)
    number = pr.get("number")
    return {
        "repo": repo,
        "repo_url": repo_link(repo, aliases),
        "number": number,
        "pr_label": pr_label(repo, number, aliases),
        "title": normalize_text(pr.get("title")),
        "author": author_login,
        "author_name": author["name"],
        "author_url": author["url"],
        "state": "draft" if details.get("draft") else pr.get("state", "open"),
        "created_days_ago": days_since(pr.get("created_at")),
        "updated_days_ago": days_since(pr.get("updated_at")),
        "additions": details.get("additions", 0),
        "deletions": details.get("deletions", 0),
        "changed_files": details.get("changed_files", 0),
        "comments": details.get("comments", 0) + details.get("review_comments", 0),
        "commits": details.get("commits", 0),
        "mergeable_state": details.get("mergeable_state", ""),
        "review_count": len(reviews),
        "red_flags": " | ".join(flags) if flags else "",
        "html_url": pr.get("html_url", ""),
    }


def fetch_repo_pull_requests(owner, repo, token, aliases):
    prs = github_request(
        f"/repos/{owner}/{repo}/pulls",
        token,
        params={"state": "open", "per_page": 100, "sort": "updated", "direction": "desc"},
    )
    rows = []
    for pr in prs:
        number = pr.get("number")
        details = github_request(f"/repos/{owner}/{repo}/pulls/{number}", token)
        reviews = github_request(f"/repos/{owner}/{repo}/pulls/{number}/reviews", token, params={"per_page": 100})
        rows.append(summarize_pr(repo, pr, details, reviews, aliases))
    return rows


def write_csv(rows):
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "repo", "repo_url", "number", "pr_label", "title", "author", "author_name", "author_url", "state",
        "created_days_ago", "updated_days_ago", "additions", "deletions", "changed_files", "comments", "commits",
        "mergeable_state", "review_count", "red_flags", "html_url"
    ]
    with CSV_PATH.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def render_html(rows):
    generated_at = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
    cards = []
    for row in rows:
        severity = "danger" if row["red_flags"] else "ok"
        flags_html = "".join(
            f'<span class="flag">{html.escape(flag.strip())}</span>'
            for flag in row["red_flags"].split("|") if flag.strip()
        ) or '<span class="flag okflag">clean</span>'
        repo_html = html.escape(row['repo'])
        if row.get('repo_url'):
            repo_html = f'<a href="{html.escape(row["repo_url"])}">{repo_html}</a>'
        author_html = html.escape(row['author_name'] or row['author'])
        if row.get('author_url'):
            author_html = f'<a href="{html.escape(row["author_url"])}">{author_html}</a>'
        pr_text = row['pr_label'] or f"#{row['number']}"
        cards.append(f"""
        <tr class=\"{severity}\">
          <td>{repo_html}</td>
          <td><a href=\"{html.escape(row['html_url'])}\">{html.escape(pr_text)}</a></td>
          <td>{html.escape(row['title'])}</td>
          <td>{author_html}</td>
          <td>{html.escape(str(row['state']))}</td>
          <td>{html.escape(str(row['updated_days_ago']))}</td>
          <td>{html.escape(str(row['changed_files']))}</td>
          <td>{flags_html}</td>
        </tr>
        """)

    html_doc = f"""<!doctype html>
<html lang=\"en\">
<head>
  <meta charset=\"utf-8\">
  <meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">
  <title>PR Monitoring Report</title>
  <style>
    body {{ font-family: Arial, sans-serif; margin: 24px; background: #0f172a; color: #e2e8f0; }}
    h1, p {{ margin: 0 0 12px; }}
    .meta {{ color: #94a3b8; margin-bottom: 20px; }}
    table {{ width: 100%; border-collapse: collapse; background: #111827; }}
    th, td {{ padding: 12px; border-bottom: 1px solid #1f2937; vertical-align: top; text-align: left; }}
    th {{ background: #1e293b; position: sticky; top: 0; }}
    tr.danger {{ background: rgba(127, 29, 29, 0.35); }}
    tr.ok {{ background: rgba(20, 83, 45, 0.2); }}
    a {{ color: #93c5fd; }}
    .flag {{ display: inline-block; padding: 2px 8px; border-radius: 999px; margin: 2px 6px 2px 0; background: #7f1d1d; color: #fee2e2; font-size: 12px; }}
    .okflag {{ background: #14532d; color: #dcfce7; }}
  </style>
</head>
<body>
  <h1>PR Monitoring Report</h1>
  <p class=\"meta\">Generated: {html.escape(generated_at)} · Rows: {len(rows)} · CSV: {html.escape(str(CSV_PATH.name))}</p>
  <table>
    <thead>
      <tr>
        <th>Repo</th>
        <th>PR</th>
        <th>Title</th>
        <th>Author</th>
        <th>State</th>
        <th>Updated (days)</th>
        <th>Files</th>
        <th>Red flags</th>
      </tr>
    </thead>
    <tbody>
      {''.join(cards) if cards else '<tr><td colspan="8">No open pull requests found.</td></tr>'}
    </tbody>
  </table>
</body>
</html>
"""
    HTML_PATH.write_text(html_doc, encoding="utf-8")


def main():
    load_dotenv(Path(__file__).parent / ".env")
    owner = env("GITHUB_OWNER", required=True)
    repos = parse_repos(env("GITHUB_REPOS", required=True))
    token = env("GITHUB_TOKEN", required=True)
    aliases = load_alias_config()

    all_rows = []
    try:
        for repo in repos:
            all_rows.extend(fetch_repo_pull_requests(owner, repo, token, aliases))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        print(f"GitHub API error: {exc.code} {exc.reason}\n{body}", file=sys.stderr)
        sys.exit(2)
    except urllib.error.URLError as exc:
        print(f"Network error: {exc}", file=sys.stderr)
        sys.exit(3)

    all_rows.sort(key=lambda row: (0 if row['red_flags'] else 1, row['repo'], row['updated_days_ago'] or 0))
    write_csv(all_rows)
    render_html(all_rows)
    print(f"Wrote {len(all_rows)} rows to {CSV_PATH}")
    print(f"HTML report: {HTML_PATH}")


if __name__ == "__main__":
    main()
