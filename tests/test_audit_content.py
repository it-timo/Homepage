import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def copy_audit_fixture(target: Path) -> Path:
    """Create a lightweight isolated copy sharing unchanged HTML assets via symlinks."""
    for entry in ROOT.iterdir():
        if entry.name in {"data", "scripts", ".git"}:
            continue
        (target / entry.name).symlink_to(entry)
    shutil.copytree(ROOT / "data", target / "data")
    scripts_dir = target / "scripts"
    scripts_dir.mkdir()
    shutil.copy2(ROOT / "scripts" / "audit-content.mjs", scripts_dir / "audit-content.mjs")
    return target / "data"


def run_audit(workspace: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["node", "scripts/audit-content.mjs"],
        cwd=workspace,
        capture_output=True,
        text=True,
    )


class AuditContentSyncTests(unittest.TestCase):
    def test_consistent_catalog_passes(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            workspace = Path(tmpdir)
            copy_audit_fixture(workspace)
            result = run_audit(workspace)
            self.assertEqual(result.returncode, 0, msg=result.stderr + result.stdout)

    def test_empty_projects_with_stale_entities_and_search_fails(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            workspace = Path(tmpdir)
            data_dir = copy_audit_fixture(workspace)
            (data_dir / "projects.json").write_text("[]\n", encoding="utf-8")

            result = run_audit(workspace)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("stale repository not present in projects.json", result.stderr)

    def test_changed_project_title_and_summary_without_rebuild_fails(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            workspace = Path(tmpdir)
            data_dir = copy_audit_fixture(workspace)
            projects = json.loads((data_dir / "projects.json").read_text(encoding="utf-8"))
            projects[0]["title"] = "Renamed Repo"
            projects[0]["summary"] = "Updated repository summary"
            (data_dir / "projects.json").write_text(json.dumps(projects, indent=2) + "\n", encoding="utf-8")

            result = run_audit(workspace)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("stale title", result.stderr)
            self.assertIn("stale summary", result.stderr)

    def test_stale_search_index_repository_metadata_fails(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            workspace = Path(tmpdir)
            data_dir = copy_audit_fixture(workspace)
            projects = json.loads((data_dir / "projects.json").read_text(encoding="utf-8"))
            entities_doc = json.loads((data_dir / "entities.json").read_text(encoding="utf-8"))
            repo_id = projects[0]["id"]
            new_summary = "Synchronized in entities only"
            projects[0]["summary"] = new_summary
            for entity in entities_doc["entities"]:
                if entity["id"] == repo_id:
                    entity["summary"] = new_summary
            (data_dir / "projects.json").write_text(json.dumps(projects, indent=2) + "\n", encoding="utf-8")
            (data_dir / "entities.json").write_text(json.dumps(entities_doc, indent=2) + "\n", encoding="utf-8")

            result = run_audit(workspace)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(f"search/{repo_id}: stale summary", result.stderr)

    def test_destination_deduplicated_repository_passes(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            workspace = Path(tmpdir)
            data_dir = copy_audit_fixture(workspace)
            projects = json.loads((data_dir / "projects.json").read_text(encoding="utf-8"))
            entities_doc = json.loads((data_dir / "entities.json").read_text(encoding="utf-8"))

            # Pick an existing earlier entity path so the repo shares its destination
            # and build_search.py deduplicates the repo out of search_index.json.
            earlier = next(e for e in entities_doc["entities"] if e.get("path") and e["type"] != "milestone" and e["type"] < "repository")
            dup_repo = {
                "id": "repo:it-timo:dedup-demo",
                "type": "repository",
                "name": "dedup-demo",
                "title": "dedup-demo",
                "path": earlier["path"],
                "description": "Shares path with an earlier entity",
                "summary": "Shares path with an earlier entity",
                "language": "Python",
                "languages": ["Python"],
                "topics": [],
                "themes": [],
                "updated_at": "2020-01-01T00:00:00Z",
                "created_at": "2020-01-01T00:00:00Z",
                "pushed_at": "2020-01-01T00:00:00Z",
                "url": "https://github.com/it-timo/dedup-demo",
                "readme_excerpt": "",
                "metrics": {"stars": 0, "forks": 0, "open_issues": 0, "size_kb": 1},
                "featured": False,
                "fork": False,
                "archived": False,
                "relationships": [],
                "incoming_relationships": [],
            }
            projects.append(dup_repo)
            entities_doc["entities"].append(dup_repo)
            (data_dir / "projects.json").write_text(json.dumps(projects, indent=2) + "\n", encoding="utf-8")
            (data_dir / "entities.json").write_text(json.dumps(entities_doc, indent=2) + "\n", encoding="utf-8")

            result = run_audit(workspace)
            self.assertEqual(result.returncode, 0, msg=result.stderr + result.stdout)


if __name__ == "__main__":
    unittest.main()
