"""Create or update a single perfgate comment on a pull request."""
from __future__ import annotations

import json
import os
import urllib.request
from typing import Optional

from .report import MARKER


def _api(method: str, url: str, token: str, body: Optional[dict] = None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "perfgate",
        "Content-Type": "application/json",
    })
    with urllib.request.urlopen(req, timeout=30) as r:
        raw = r.read()
        return json.loads(raw) if raw else None


def pr_number_from_event() -> Optional[int]:
    path = os.environ.get("GITHUB_EVENT_PATH")
    if not path or not os.path.exists(path):
        return None
    with open(path) as f:
        event = json.load(f)
    pr = event.get("pull_request") or {}
    num = pr.get("number") or (event.get("issue") or {}).get("number")
    return int(num) if num else None


def upsert_comment(body: str, token: str, repo: str, pr: int,
                   api_url: str = "https://api.github.com") -> str:
    """Edit our previous comment if there is one, so re-runs don't spam the PR."""
    base = f"{api_url}/repos/{repo}/issues/{pr}/comments"
    page = 1
    existing = None
    while existing is None:
        comments = _api("GET", f"{base}?per_page=100&page={page}", token) or []
        for c in comments:
            if MARKER in (c.get("body") or ""):
                existing = c
                break
        if len(comments) < 100:
            break
        page += 1
    if existing:
        res = _api("PATCH", f"{api_url}/repos/{repo}/issues/comments/{existing['id']}",
                   token, {"body": body})
    else:
        res = _api("POST", base, token, {"body": body})
    return res.get("html_url", "")
