import email.message
import io
import json
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse
from pathlib import Path
from unittest import mock

from tools import update_github


def make_repo(index: int) -> dict:
    # Descending ISO timestamps so sorting is deterministic.
    return {
        "id": index,
        "name": f"repo-{index:03d}",
        "full_name": f"it-timo/repo-{index:03d}",
        "owner": {"login": "it-timo"},
        "html_url": f"https://github.com/it-timo/repo-{index:03d}",
        "description": f"Repo {index}",
        "language": "Python",
        "topics": [],
        "updated_at": f"2026-01-01T00:{index // 60:02d}:{index % 60:02d}Z",
        "created_at": "2025-01-01T00:00:00Z",
        "pushed_at": f"2026-01-01T00:{index // 60:02d}:{index % 60:02d}Z",
        "stargazers_count": 0,
        "forks_count": 0,
        "open_issues_count": 0,
        "size": 10,
        "fork": False,
        "archived": False,
    }


def page_number(url: str) -> str:
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get("page", ["1"])[0]


class FakeResponse(io.BytesIO):
    def __init__(self, payload, headers: dict[str, str] | None = None):
        super().__init__(json.dumps(payload).encode("utf-8"))
        msg = email.message.Message()
        for key, value in (headers or {}).items():
            msg[key] = value
        self.headers = msg

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False


class UpdateGitHubPaginationTests(unittest.TestCase):
    def _run_main_with_output(self, tmpdir: str, fake_urlopen, initial_output: str | None = None) -> tuple[int, Path]:
        root = Path(tmpdir)
        data_dir = root / "data"
        data_dir.mkdir()
        output = data_dir / "projects.json"
        featured = data_dir / "project_featured.json"
        overrides = data_dir / "project_overrides.json"
        featured.write_text('{"repositories": []}\n', encoding="utf-8")
        overrides.write_text('{"repositories": {}}\n', encoding="utf-8")
        if initial_output is not None:
            output.write_text(initial_output, encoding="utf-8")

        with (
            mock.patch.object(update_github, "ROOT", root),
            mock.patch.object(update_github, "OUTPUT", output),
            mock.patch.object(update_github, "FEATURED", featured),
            mock.patch.object(update_github, "OVERRIDES", overrides),
            mock.patch.object(update_github.urllib.request, "urlopen", side_effect=fake_urlopen),
            mock.patch.object(sys, "argv", ["update_github.py", "--username", "it-timo"]),
        ):
            rc = update_github.main()
        return rc, output

    def test_fetches_all_pages_via_link_header(self):
        page1 = [make_repo(i) for i in range(1, 101)]
        page2 = [make_repo(101)]
        seen_urls: list[str] = []

        def fake_urlopen(request, timeout=30):
            url = request.full_url
            seen_urls.append(url)
            if url.endswith("/languages"):
                return FakeResponse({"Python": 100})
            if url.endswith("/readme"):
                raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
            if page_number(url) == "1":
                next_url = "https://api.github.com/users/it-timo/repos?per_page=100&type=owner&sort=updated&page=2"
                return FakeResponse(page1, {"Link": f'<{next_url}>; rel="next"'})
            if page_number(url) == "2":
                prev_url = "https://api.github.com/users/it-timo/repos?per_page=100&type=owner&sort=updated&page=1"
                return FakeResponse(page2, {"Link": f'<{prev_url}>; rel="prev"'})
            raise AssertionError(f"unexpected URL: {url}")

        with tempfile.TemporaryDirectory() as tmpdir:
            rc, output = self._run_main_with_output(tmpdir, fake_urlopen)
            self.assertEqual(rc, 0)
            projects = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(len(projects), 101)
            self.assertEqual(projects[0]["name"], "repo-101")
            self.assertEqual(projects[-1]["name"], "repo-001")
            self.assertFalse(output.with_suffix(".json.tmp").exists())

    def test_fetches_all_pages_without_link_header(self):
        page1 = [make_repo(i) for i in range(1, 101)]
        page2 = [make_repo(101)]

        def fake_urlopen(request, timeout=30):
            url = request.full_url
            if url.endswith("/languages"):
                return FakeResponse({})
            if url.endswith("/readme"):
                raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
            if page_number(url) == "1":
                return FakeResponse(page1)
            if page_number(url) == "2":
                return FakeResponse(page2)
            raise AssertionError(f"unexpected URL: {url}")

        with tempfile.TemporaryDirectory() as tmpdir:
            rc, output = self._run_main_with_output(tmpdir, fake_urlopen)
            self.assertEqual(rc, 0)
            projects = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(len(projects), 101)

    def test_page_two_failure_leaves_existing_catalog_unchanged(self):
        page1 = [make_repo(i) for i in range(1, 101)]
        existing = '[{"id": "repo:it-timo:existing"}]\n'

        def fake_urlopen(request, timeout=30):
            url = request.full_url
            if page_number(url) == "1":
                next_url = "https://api.github.com/users/it-timo/repos?per_page=100&type=owner&sort=updated&page=2"
                return FakeResponse(page1, {"Link": f'<{next_url}>; rel="next"'})
            if page_number(url) == "2":
                raise urllib.error.HTTPError(url, 500, "Internal Server Error", {}, None)
            raise AssertionError(f"should not fetch repo details before all pages succeed: {url}")

        with tempfile.TemporaryDirectory() as tmpdir:
            stderr = io.StringIO()
            with mock.patch.object(sys, "stderr", stderr):
                rc, output = self._run_main_with_output(tmpdir, fake_urlopen, initial_output=existing)
            self.assertEqual(rc, 1)
            self.assertIn("500", stderr.getvalue())
            self.assertEqual(output.read_text(encoding="utf-8"), existing)
            self.assertFalse(output.with_suffix(".json.tmp").exists())

    def test_rejects_cross_origin_next_link(self):
        page1 = [make_repo(1)]
        existing = '[{"id": "repo:it-timo:existing"}]\n'

        def fake_urlopen(request, timeout=30):
            url = request.full_url
            return FakeResponse(page1, {"Link": '<https://evil.example/repos?page=2>; rel="next"'})

        with tempfile.TemporaryDirectory() as tmpdir:
            rc, output = self._run_main_with_output(tmpdir, fake_urlopen, initial_output=existing)
            self.assertEqual(rc, 1)
            self.assertEqual(output.read_text(encoding="utf-8"), existing)

    def test_deduplicates_repositories_across_pages(self):
        page1 = [make_repo(1), make_repo(2)]
        page2 = [make_repo(2), make_repo(3)]

        def fake_urlopen(request, timeout=30):
            url = request.full_url
            if page_number(url) == "1":
                next_url = "https://api.github.com/users/it-timo/repos?per_page=100&type=owner&sort=updated&page=2"
                return FakeResponse(page1, {"Link": f'<{next_url}>; rel="next"'})
            if page_number(url) == "2":
                return FakeResponse(page2, {"Link": '<https://api.github.com/users/it-timo/repos?page=1>; rel="prev"'})
            raise AssertionError(f"unexpected URL: {url}")

        with mock.patch.object(update_github.urllib.request, "urlopen", side_effect=fake_urlopen):
            repos = update_github.fetch_all_repos("it-timo", None)
        self.assertEqual([r["id"] for r in repos], [1, 2, 3])

    def test_stops_when_link_header_has_no_next_even_for_full_page(self):
        page1 = [make_repo(i) for i in range(1, 101)]
        seen_urls: list[str] = []

        def fake_urlopen(request, timeout=30):
            seen_urls.append(request.full_url)
            return FakeResponse(page1, {"Link": '<https://api.github.com/users/it-timo/repos?page=1>; rel="last"'})

        with mock.patch.object(update_github.urllib.request, "urlopen", side_effect=fake_urlopen):
            repos = update_github.fetch_all_repos("it-timo", None)
        self.assertEqual(len(repos), 100)
        self.assertEqual(len(seen_urls), 1)


if __name__ == "__main__":
    unittest.main()
