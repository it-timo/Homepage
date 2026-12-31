#!/usr/bin/env python3
"""Update data/projects.json from the public GitHub API for it-timo."""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "data" / "projects.json"
FEATURED = ROOT / "data" / "project_featured.json"
OVERRIDES = ROOT / "data" / "project_overrides.json"
DEFAULT_USERNAME = "it-timo"
API = "https://api.github.com"
PER_PAGE = 100
MAX_PAGES = 100
LINK_ENTRY_RE = re.compile(r"<([^>]+)>((?:\s*;\s*[^,;]+)*)")


def parse_next_link(link_header: str | None) -> str | None:
    """Return the rel="next" target from an RFC 8288 Link header, if present."""
    if not link_header:
        return None
    for match in LINK_ENTRY_RE.finditer(link_header):
        url, params = match.group(1).strip(), match.group(2)
        for param in params.split(";"):
            key, sep, value = param.partition("=")
            if not sep or key.strip().casefold() != "rel":
                continue
            tokens = value.strip().strip('"').casefold().split()
            if "next" in tokens:
                return url
    return None


def is_same_origin(base_url: str, candidate_url: str) -> bool:
    base = urllib.parse.urlsplit(base_url)
    candidate = urllib.parse.urlsplit(candidate_url)
    return bool(candidate.scheme and candidate.netloc) and (
        candidate.scheme.casefold(),
        candidate.netloc.casefold(),
    ) == (base.scheme.casefold(), base.netloc.casefold())


def with_page(url: str, page: int) -> str:
    parts = urllib.parse.urlsplit(url)
    query = [(k, v) for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True) if k != "page"]
    query.append(("page", str(page)))
    return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(query)))


def request_json_with_headers(url: str, token: str | None, accept: str = "application/vnd.github+json"):
    headers = {"Accept": accept, "User-Agent": "dev-timo-catalog-builder", "X-GitHub-Api-Version": "2022-11-28"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response), response.headers


def request_json(url: str, token: str | None, accept: str = "application/vnd.github+json"):
    data, _headers = request_json_with_headers(url, token, accept=accept)
    return data


def fetch_all_repos(username: str, token: str | None) -> list[dict]:
    """Fetch every repository page into memory before callers mutate output."""
    encoded_user = urllib.parse.quote(username, safe="")
    url = f"{API}/users/{encoded_user}/repos?per_page={PER_PAGE}&type=owner&sort=updated&page=1"
    repos: list[dict] = []
    seen_keys: set[object] = set()
    seen_urls: set[str] = set()
    page = 1
    while True:
        if page > MAX_PAGES:
            raise ValueError(f"GitHub pagination exceeded {MAX_PAGES} pages")
        if url in seen_urls:
            raise ValueError(f"GitHub pagination loop detected at {url}")
        seen_urls.add(url)
        page_items, headers = request_json_with_headers(url, token)
        if not isinstance(page_items, list) or not all(isinstance(item, dict) for item in page_items):
            raise ValueError(f"Expected a JSON list of repositories from {url}")
        for item in page_items:
            dedupe_key = item.get("id") if item.get("id") is not None else item.get("full_name")
            if dedupe_key is not None:
                if dedupe_key in seen_keys:
                    continue
                seen_keys.add(dedupe_key)
            repos.append(item)
        link_header = headers.get("Link") if headers is not None else None
        next_url = parse_next_link(link_header)
        if next_url:
            if not is_same_origin(API, next_url):
                raise ValueError(f"Refusing to follow cross-origin pagination link: {next_url}")
            url = next_url
        elif not link_header and len(page_items) >= PER_PAGE:
            url = with_page(url, page + 1)
        else:
            break
        page += 1
    return repos


def normalize_readme(markdown: str, limit: int = 420) -> str:
    text = re.sub(r"```.*?```", " ", markdown, flags=re.DOTALL)
    text = re.sub(r"!\[[^]]*\]\([^)]*\)", " ", text)
    text = re.sub(r"\[([^]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"^[#>*+\-]+\s*", "", text, flags=re.MULTILINE)
    text = re.sub(r"[`_*~]", "", text)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "…"


def fetch_optional(url: str, token: str | None, fallback):
    try:
        return request_json(url, token)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return fallback
        raise


def build_repository(repo: dict, token: str | None, featured: set[str], overrides: dict) -> dict:
    full_name = repo["full_name"]
    languages_data = fetch_optional(f"{API}/repos/{full_name}/languages", token, {})
    readme_data = fetch_optional(f"{API}/repos/{full_name}/readme", token, None)
    readme_excerpt = ""
    if readme_data and readme_data.get("content"):
        markdown = base64.b64decode(readme_data["content"]).decode("utf-8", errors="replace")
        readme_excerpt = normalize_readme(markdown)
    languages = list(languages_data.keys())
    repository = {
        "id": f"repo:{repo['owner']['login']}:{repo['name']}",
        "type": "repository",
        "name": repo["name"],
        "title": repo["name"],
        "path": repo["html_url"],
        "description": repo.get("description") or "",
        "summary": repo.get("description") or readme_excerpt,
        "language": repo.get("language") or "",
        "languages": languages,
        "topics": repo.get("topics") or [],
        "themes": repo.get("topics") or [],
        "updated_at": repo["updated_at"],
        "created_at": repo["created_at"],
        "pushed_at": repo.get("pushed_at"),
        "url": repo["html_url"],
        "readme_excerpt": readme_excerpt,
        "metrics": {"stars": repo["stargazers_count"], "forks": repo["forks_count"], "open_issues": repo["open_issues_count"], "size_kb": repo["size"]},
        "featured": repo["name"] in featured,
        "fork": repo["fork"],
        "archived": repo["archived"],
        "relationships": [],
    }
    manual = overrides.get(repo["name"], {})
    for key, value in manual.items():
        repository[key] = value
    repository["featured"] = repository["featured"] or manual.get("featured", False)
    return repository


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--username", default=DEFAULT_USERNAME)
    args = parser.parse_args()
    token = os.environ.get("GITHUB_TOKEN")
    featured_data = json.loads(FEATURED.read_text(encoding="utf-8"))
    featured = set(featured_data.get("repositories", []))
    overrides = json.loads(OVERRIDES.read_text(encoding="utf-8")).get("repositories", {})
    try:
        repos = fetch_all_repos(args.username, token)
        selected = [repo for repo in repos if not repo["fork"] and not repo["archived"]]
        projects = [build_repository(repo, token, featured, overrides) for repo in selected]
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, ValueError, json.JSONDecodeError) as error:
        print(f"GitHub update failed: {error}", file=sys.stderr)
        return 1
    projects.sort(key=lambda item: item["updated_at"], reverse=True)
    temporary = OUTPUT.with_suffix(".json.tmp")
    try:
        temporary.write_text(json.dumps(projects, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        temporary.replace(OUTPUT)
    except OSError as error:
        temporary.unlink(missing_ok=True)
        print(f"GitHub update failed writing {OUTPUT.relative_to(ROOT)}: {error}", file=sys.stderr)
        return 1
    print(f"Updated {OUTPUT.relative_to(ROOT)} with {len(projects)} repositories for {args.username}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
