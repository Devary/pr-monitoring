#!/usr/bin/env python3
import base64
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
REPOS_TXT_PATH = OUTPUT_DIR / "repo_names.txt"
JIRA_JSON_PATH = OUTPUT_DIR / "jira_tickets.json"
JIRA_TXT_PATH = OUTPUT_DIR / "jira_tickets.txt"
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
        "github_to_jira_users": parse_json_env("GITHUB_TO_JIRA_USERS", {}),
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


def parse_multi_value(raw):
    items = []
    for item in (raw or "").split(","):
        cleaned = item.strip()
        if cleaned:
            items.append(cleaned)
    return items


def github_request(path, token, params=None):
    base_url = env("GITHUB_API_URL", "https://api.github.com")
    url = base_url.rstrip("/") + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    request = urllib.request.Request(url)
    request.add_header("Accept", "application/vnd.github+json")
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    request.add_header("User-Agent", USER_AGENT)
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))


def jira_request(path, email, api_token, params=None):
    base_url = env("JIRA_BASE_URL", "")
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


def summarize_pr(repo, pr, details, reviews, aliases, latest_comment_stats, review_comments):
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
        "resolved_comments_latest": latest_comment_stats.get("resolved", 0),
        "remaining_comments_latest": latest_comment_stats.get("remaining", 0),
        "commits": details.get("commits", 0),
        "mergeable_state": details.get("mergeable_state", ""),
        "review_count": len(reviews),
        "red_flags": " | ".join(flags) if flags else "",
        "html_url": pr.get("html_url", ""),
        "jira_keys": [],
        "jira_statuses": [],
        "jira_summaries": [],
        "review_comments_data": review_comments,
    }


def fetch_latest_commit_comment_stats(owner, repo, number, details, token):
    latest_sha = details.get("head", {}).get("sha", "")
    if not latest_sha:
        return {"resolved": 0, "remaining": 0}

    review_comments = github_request(
        f"/repos/{owner}/{repo}/pulls/{number}/comments",
        token,
        params={"per_page": 100},
    )

    threads = {}
    for comment in review_comments:
        if comment.get("pull_request_review_id") is None:
            continue
        if comment.get("original_commit_id") != latest_sha and comment.get("commit_id") != latest_sha:
            continue

        thread_key = comment.get("in_reply_to_id") or comment.get("id")
        bucket = threads.setdefault(thread_key, {"resolved": False, "remaining": False})

        body = normalize_text(comment.get("body", ""))
        state = str(comment.get("state", "")).lower()
        position = comment.get("position")

        if state == "resolved" or re.search(r"\bresolved\b", body, re.IGNORECASE):
            bucket["resolved"] = True
        elif position is None or state in {"outdated", "dismissed"}:
            bucket["resolved"] = True
        else:
            bucket["remaining"] = True

    resolved = sum(1 for item in threads.values() if item["resolved"] and not item["remaining"])
    remaining = sum(1 for item in threads.values() if item["remaining"])
    return {"resolved": resolved, "remaining": remaining}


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
        review_comments_raw = github_request(f"/repos/{owner}/{repo}/pulls/{number}/comments", token, params={"per_page": 100})
        review_comments = []
        for comment in review_comments_raw:
            review_comments.append({
                "id": comment.get("id"),
                "user": (comment.get("user") or {}).get("login", ""),
                "body": comment.get("body", ""),
                "path": comment.get("path", ""),
                "line": comment.get("line") or comment.get("original_line") or comment.get("position"),
                "commit_id": comment.get("commit_id", ""),
                "created_at": comment.get("created_at", ""),
                "updated_at": comment.get("updated_at", ""),
                "html_url": comment.get("html_url", ""),
                "state": str(comment.get("state", "")),
            })
        latest_comment_stats = fetch_latest_commit_comment_stats(owner, repo, number, details, token)
        rows.append(summarize_pr(repo, pr, details, reviews, aliases, latest_comment_stats, review_comments))
    return rows


def fetch_user_repositories(user, token, max_repos=5000):
    cleaned = []
    per_page = 100
    max_pages = max(1, min(50, (max_repos + per_page - 1) // per_page))

    for page in range(1, max_pages + 1):
        repos = github_request(
            f"/users/{user}/repos",
            token,
            params={"per_page": per_page, "page": page, "sort": "full_name", "direction": "asc"},
        )
        if not repos:
            break

        for repo in repos:
            cleaned.append({
                "name": repo.get("name", ""),
                "full_name": repo.get("full_name", ""),
                "html_url": repo.get("html_url", ""),
                "private": bool(repo.get("private", False)),
                "fork": bool(repo.get("fork", False)),
            })
            if len(cleaned) >= max_repos:
                break

        if len(repos) < per_page or len(cleaned) >= max_repos:
            break

    cleaned.sort(key=lambda item: item["full_name"].lower())
    return cleaned[:max_repos]


def build_jql(user_query):
    status_name = env("JIRA_CODE_REVIEW_STATUS", "Code Review")
    project_clause = env("JIRA_PROJECT_CLAUSE", "").strip()
    base = f'assignee = "{user_query}" AND status = "{status_name}"'
    if project_clause:
        base = f"({project_clause}) AND {base}"
    return base + " ORDER BY updated DESC"


def fetch_jira_tickets_for_user(user_query, email, api_token, max_results=200):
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

    normalized = []
    for issue in all_issues[:max_results]:
        fields = issue.get("fields", {})
        assignee = fields.get("assignee") or {}
        status = fields.get("status") or {}
        priority = fields.get("priority") or {}
        project = fields.get("project") or {}
        normalized.append({
            "user_query": user_query,
            "key": issue.get("key", ""),
            "summary": fields.get("summary", ""),
            "status": status.get("name", ""),
            "assignee": assignee.get("displayName") or assignee.get("emailAddress") or "",
            "priority": priority.get("name", ""),
            "project": project.get("key", ""),
            "updated": fields.get("updated", ""),
        })
    return normalized


def write_csv(rows):
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "repo", "repo_url", "number", "pr_label", "title", "author", "author_name", "author_url", "state",
        "created_days_ago", "updated_days_ago", "additions", "deletions", "changed_files", "comments",
        "resolved_comments_latest", "remaining_comments_latest", "commits",
        "mergeable_state", "review_count", "red_flags", "html_url"
    ]
    with CSV_PATH.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def write_repo_names_text(repos):
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    REPOS_TXT_PATH.write_text(
        "\n".join(repo["full_name"] or repo["name"] for repo in repos) + ("\n" if repos else ""),
        encoding="utf-8",
    )


def write_jira_outputs(jira_tickets):
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    JIRA_JSON_PATH.write_text(json.dumps(jira_tickets, indent=2), encoding="utf-8")
    JIRA_TXT_PATH.write_text(
        "\n".join(f"{item['key']} - {item['summary']}" for item in jira_tickets) + ("\n" if jira_tickets else ""),
        encoding="utf-8",
    )


def attach_jira_to_pr_rows(pr_rows, jira_tickets, aliases):
    jira_by_user = {}
    for ticket in jira_tickets:
        for raw_key in [ticket.get("user_query", ""), ticket.get("assignee", "")]:
            key = normalize_text(raw_key).casefold()
            if key:
                jira_by_user.setdefault(key, []).append(ticket)

    explicit_map = aliases.get("github_to_jira_users", {})

    for row in pr_rows:
        mapped_jira_user = explicit_map.get(row.get("author", ""), "")
        author_keys = {
            normalize_text(row.get("author", "")).casefold(),
            normalize_text(row.get("author_name", "")).casefold(),
            normalize_text(mapped_jira_user).casefold(),
        }
        author_keys = {item for item in author_keys if item}

        matches = []
        for author_key in author_keys:
            if author_key in jira_by_user:
                matches.extend(jira_by_user[author_key])

        deduped = []
        seen = set()
        for item in matches:
            ticket_key = item.get("key", "")
            if ticket_key and ticket_key not in seen:
                seen.add(ticket_key)
                deduped.append(item)

        row["jira_keys"] = [item.get("key", "") for item in deduped]
        row["jira_statuses"] = [item.get("status", "") for item in deduped]
        row["jira_summaries"] = [item.get("summary", "") for item in deduped]

    return pr_rows


def render_html(pr_rows, repo_user, repo_rows, jira_tickets):
    generated_at = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")

    pr_cards = []
    for row in pr_rows:
        severity = "danger" if row["red_flags"] else "ok"
        flags_html = "".join(
            f'<span class="flag">{html.escape(flag.strip())}</span>'
            for flag in row["red_flags"].split("|") if flag.strip()
        ) or '<span class="flag okflag">clean</span>'
        repo_html = html.escape(row["repo"])
        if row.get("repo_url"):
            repo_html = f'<a href="{html.escape(row["repo_url"])}">{repo_html}</a>'
        author_html = html.escape(row["author_name"] or row["author"])
        if row.get("author_url"):
            author_html = f'<a href="{html.escape(row["author_url"])}">{author_html}</a>'
        pr_text = row["pr_label"] or f"#{row['number']}"
        jira_keys_html = "<br>".join(html.escape(item) for item in row.get("jira_keys", [])) or '<span class="muted">—</span>'
        jira_statuses_html = "<br>".join(html.escape(item) for item in row.get("jira_statuses", [])) or '<span class="muted">—</span>'
        jira_summaries_html = "<br>".join(html.escape(item) for item in row.get("jira_summaries", [])) or '<span class="muted">—</span>'
        comments_payload = html.escape(json.dumps(row.get("review_comments_data", [])))
        pr_cards.append(f"""
        <tr class=\"{severity}\">
          <td>{repo_html}</td>
          <td><a href=\"{html.escape(row['html_url'])}\">{html.escape(pr_text)}</a></td>
          <td>{html.escape(row['title'])}</td>
          <td>{author_html}</td>
          <td>{jira_keys_html}</td>
          <td>{jira_statuses_html}</td>
          <td>{jira_summaries_html}</td>
          <td>{html.escape(str(row['state']))}</td>
          <td><button class=\"comment-link\" data-pr-title=\"{html.escape(row['title'])}\" data-comments=\"{comments_payload}\">{html.escape(str(row['comments']))}</button></td>
          <td>{html.escape(str(row['resolved_comments_latest']))}</td>
          <td>{html.escape(str(row['remaining_comments_latest']))}</td>
          <td>{html.escape(str(row['updated_days_ago']))}</td>
          <td>{html.escape(str(row['changed_files']))}</td>
          <td>{flags_html}</td>
        </tr>
        """)

    repo_cards = []
    for repo in repo_rows:
        badges = []
        if repo["private"]:
            badges.append('<span class="badge private">private</span>')
        if repo["fork"]:
            badges.append('<span class="badge fork">fork</span>')
        repo_cards.append(
            f'<tr>'
            f'<td><a href="{html.escape(repo["html_url"])}">{html.escape(repo["full_name"] or repo["name"])}</a></td>'
            f'<td>{"".join(badges) or "<span class=\"muted\">—</span>"}</td>'
            f'</tr>'
        )

    jira_cards = []
    jira_base_url = env("JIRA_BASE_URL", "")
    for item in jira_tickets:
        issue_url = jira_base_url.rstrip("/") + "/browse/" + urllib.parse.quote(item["key"]) if jira_base_url else ""
        key_html = html.escape(item["key"])
        if issue_url:
            key_html = f'<a href="{html.escape(issue_url)}">{key_html}</a>'
        jira_cards.append(
            f'<tr>'
            f'<td>{html.escape(item["user_query"])}</td>'
            f'<td>{key_html}</td>'
            f'<td>{html.escape(item["summary"])}</td>'
            f'<td>{html.escape(item["status"])}</td>'
            f'<td>{html.escape(item["assignee"])}</td>'
            f'<td>{html.escape(item["priority"])}</td>'
            f'<td>{html.escape(item["project"])}</td>'
            f'<td>{html.escape(item["updated"])}</td>'
            f'</tr>'
        )

    html_doc = f"""<!doctype html>
<html lang=\"en\">
<head>
  <meta charset=\"utf-8\">
  <meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">
  <title>Engineering Monitoring Dashboard</title>
  <style>
    body {{ font-family: Arial, sans-serif; margin: 24px; background: #0f172a; color: #e2e8f0; }}
    h1, h2, p {{ margin: 0 0 12px; }}
    h2 {{ margin-top: 32px; }}
    .meta {{ color: #94a3b8; margin-bottom: 20px; }}
    table {{ width: 100%; border-collapse: collapse; background: #111827; margin-bottom: 24px; }}
    th, td {{ padding: 12px; border-bottom: 1px solid #1f2937; vertical-align: top; text-align: left; }}
    th {{ background: #1e293b; position: sticky; top: 0; }}
    tr.danger {{ background: rgba(127, 29, 29, 0.35); }}
    tr.ok {{ background: rgba(20, 83, 45, 0.2); }}
    a {{ color: #93c5fd; }}
    .flag {{ display: inline-block; padding: 2px 8px; border-radius: 999px; margin: 2px 6px 2px 0; background: #7f1d1d; color: #fee2e2; font-size: 12px; }}
    .okflag {{ background: #14532d; color: #dcfce7; }}
    .badge {{ display: inline-block; padding: 2px 8px; border-radius: 999px; margin-right: 6px; font-size: 12px; }}
    .private {{ background: #7c2d12; color: #ffedd5; }}
    .fork {{ background: #1d4ed8; color: #dbeafe; }}
    .muted {{ color: #94a3b8; }}
    .section-meta {{ color: #94a3b8; margin-bottom: 10px; }}
    .comment-link {{ background: none; border: none; color: #93c5fd; cursor: pointer; padding: 0; font: inherit; text-decoration: underline; }}
    .modal-backdrop {{ display: none; position: fixed; inset: 0; background: rgba(2, 6, 23, 0.78); z-index: 1000; align-items: center; justify-content: center; }}
    .modal-backdrop.open {{ display: flex; }}
    .modal {{ width: min(900px, 92vw); max-height: 84vh; overflow: auto; background: #111827; border: 1px solid #334155; border-radius: 12px; padding: 20px; box-shadow: 0 25px 80px rgba(0,0,0,.45); }}
    .modal-header {{ display: flex; justify-content: space-between; align-items: center; gap: 16px; margin-bottom: 16px; }}
    .modal-title {{ font-size: 20px; font-weight: 700; margin: 0; }}
    .modal-close {{ background: #1e293b; color: #e2e8f0; border: 1px solid #475569; border-radius: 8px; padding: 6px 10px; cursor: pointer; }}
    .comment-card {{ border: 1px solid #1f2937; border-radius: 10px; padding: 14px; margin-bottom: 12px; background: #0b1220; }}
    .comment-meta {{ color: #94a3b8; font-size: 13px; margin-bottom: 8px; }}
    .comment-body {{ white-space: pre-wrap; line-height: 1.45; }}
  </style>
</head>
<body>
  <h1>Engineering Monitoring Dashboard</h1>
  <p class=\"meta\">Generated: {html.escape(generated_at)}</p>

  <h2>GitHub Pull Requests</h2>
  <p class=\"section-meta\">Rows: {len(pr_rows)} · CSV: {html.escape(CSV_PATH.name)}</p>
  <table>
    <thead>
      <tr>
        <th>Repo</th>
        <th>PR</th>
        <th>Title</th>
        <th>Author</th>
        <th>Jira Keys</th>
        <th>Jira Status</th>
        <th>Jira Summary</th>
        <th>State</th>
        <th>Comments</th>
        <th>Resolved (latest)</th>
        <th>Remaining (latest)</th>
        <th>Updated (days)</th>
        <th>Files</th>
        <th>Red flags</th>
      </tr>
    </thead>
    <tbody>
      {''.join(pr_cards) if pr_cards else '<tr><td colspan="14">No open pull requests found.</td></tr>'}
    </tbody>
  </table>

  <h2>GitHub Repositories</h2>
  <p class=\"section-meta\">User: {html.escape(repo_user or '—')} · Count: {len(repo_rows)} · TXT: {html.escape(REPOS_TXT_PATH.name)}</p>
  <table>
    <thead>
      <tr>
        <th>Repository</th>
        <th>Flags</th>
      </tr>
    </thead>
    <tbody>
      {''.join(repo_cards) if repo_cards else '<tr><td colspan="2">No repositories found.</td></tr>'}
    </tbody>
  </table>

  <h2>Jira Code Review Tickets</h2>
  <p class=\"section-meta\">Rows: {len(jira_tickets)} · JSON: {html.escape(JIRA_JSON_PATH.name)} · TXT: {html.escape(JIRA_TXT_PATH.name)}</p>
  <table>
    <thead>
      <tr>
        <th>User</th>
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
      {''.join(jira_cards) if jira_cards else '<tr><td colspan="8">No matching Jira tickets found.</td></tr>'}
    </tbody>
  </table>
  <div id="comment-modal-backdrop" class="modal-backdrop" aria-hidden="true">
    <div class="modal" role="dialog" aria-modal="true" aria-labelledby="comment-modal-title">
      <div class="modal-header">
        <h3 id="comment-modal-title" class="modal-title">PR Comments</h3>
        <button id="comment-modal-close" class="modal-close" type="button">Close</button>
      </div>
      <div id="comment-modal-content"></div>
    </div>
  </div>
  <script>
    const backdrop = document.getElementById('comment-modal-backdrop');
    const closeBtn = document.getElementById('comment-modal-close');
    const titleEl = document.getElementById('comment-modal-title');
    const contentEl = document.getElementById('comment-modal-content');

    function escapeHtml(value) {
      return String(value ?? '')
        .replaceAll('&', '&amp;')
        .replaceAll('<', '&lt;')
        .replaceAll('>', '&gt;')
        .replaceAll('"', '&quot;')
        .replaceAll("'", '&#39;');
    }

    function closeModal() {
      backdrop.classList.remove('open');
      backdrop.setAttribute('aria-hidden', 'true');
      contentEl.innerHTML = '';
    }

    function openCommentsModal(prTitle, comments) {
      titleEl.textContent = `PR Comments — ${prTitle}`;
      if (!comments.length) {
        contentEl.innerHTML = '<p class="muted">No review comments found for this PR.</p>';
      } else {
        contentEl.innerHTML = comments.map(comment => {
          const metaParts = [
            comment.user || 'unknown user',
            comment.path || 'no file',
            comment.line ? `line ${comment.line}` : null,
            comment.state || null,
            comment.created_at || null,
            comment.html_url ? `<a href="${escapeHtml(comment.html_url)}" target="_blank" rel="noreferrer">open</a>` : null
          ].filter(Boolean);
          return `
            <div class="comment-card">
              <div class="comment-meta">${metaParts.map(part => `<span>${part}</span>`).join(' · ')}</div>
              <div class="comment-body">${escapeHtml(comment.body || '')}</div>
            </div>
          `;
        }).join('');
      }
      backdrop.classList.add('open');
      backdrop.setAttribute('aria-hidden', 'false');
    }

    document.querySelectorAll('.comment-link').forEach(button => {
      button.addEventListener('click', () => {
        const prTitle = button.dataset.prTitle || 'PR';
        let comments = [];
        try {
          comments = JSON.parse(button.dataset.comments || '[]');
        } catch (_) {}
        openCommentsModal(prTitle, comments);
      });
    });

    closeBtn.addEventListener('click', closeModal);
    backdrop.addEventListener('click', (event) => {
      if (event.target === backdrop) closeModal();
    });
    document.addEventListener('keydown', (event) => {
      if (event.key === 'Escape') closeModal();
    });
  </script>
</body>
</html>
"""
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    HTML_PATH.write_text(html_doc, encoding="utf-8")


def main():
    load_dotenv(Path(__file__).parent / ".env")
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    pr_rows = []
    repo_rows = []
    jira_tickets = []

    github_token = env("GITHUB_TOKEN", "")
    github_owner = env("GITHUB_OWNER", "")
    github_repos_raw = env("GITHUB_REPOS", "")
    repo_list_user = env("GITHUB_REPO_LIST_USER", "")
    aliases = load_alias_config()

    jira_base_url = env("JIRA_BASE_URL", "")
    jira_email = env("JIRA_EMAIL", "")
    jira_api_token = env("JIRA_API_TOKEN", "")
    jira_users = parse_multi_value(env("JIRA_USER_QUERY", ""))
    jira_max_results = int(env("JIRA_MAX_RESULTS", "200"))

    try:
        if github_owner and github_repos_raw:
            if not github_token:
                print("Missing required environment variable: GITHUB_TOKEN", file=sys.stderr)
                sys.exit(1)
            for repo in parse_repos(github_repos_raw):
                pr_rows.extend(fetch_repo_pull_requests(github_owner, repo, github_token, aliases))

        if repo_list_user:
            repo_rows = fetch_user_repositories(repo_list_user, github_token, max_repos=5000)
            write_repo_names_text(repo_rows)

        if jira_base_url and jira_email and jira_api_token and jira_users:
            for jira_user in jira_users:
                jira_tickets.extend(fetch_jira_tickets_for_user(jira_user, jira_email, jira_api_token, max_results=jira_max_results))
            write_jira_outputs(jira_tickets)

    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        print(f"API error: {exc.code} {exc.reason}\n{body}", file=sys.stderr)
        sys.exit(2)
    except urllib.error.URLError as exc:
        print(f"Network error: {exc}", file=sys.stderr)
        sys.exit(3)

    pr_rows.sort(key=lambda row: (0 if row["red_flags"] else 1, row["repo"], row["updated_days_ago"] or 0))
    attach_jira_to_pr_rows(pr_rows, jira_tickets, aliases)
    if pr_rows:
        write_csv(pr_rows)
    render_html(pr_rows, repo_list_user, repo_rows, jira_tickets)

    if pr_rows:
        print(f"Wrote {len(pr_rows)} rows to {CSV_PATH}")
    if repo_rows:
        print(f"Wrote {len(repo_rows)} repository names to {REPOS_TXT_PATH}")
    if jira_tickets:
        print(f"Wrote {len(jira_tickets)} Jira tickets to {JIRA_JSON_PATH}")
        print(f"Text report: {JIRA_TXT_PATH}")
    print(f"Unified HTML report: {HTML_PATH}")


if __name__ == "__main__":
    main()
