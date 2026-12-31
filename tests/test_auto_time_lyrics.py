import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tools import auto_time_lyrics

ROOT = Path(__file__).resolve().parents[1]


class PromoteDraftTests(unittest.TestCase):
    def _setup_workspace(self, tmpdir: str, draft_bytes: bytes) -> tuple[Path, Path, Path]:
        root = Path(tmpdir)
        music = root / "assets" / "music"
        drafts = root / "lyrics-draft"
        album_dir = music / "demo-album"
        draft_dir = drafts / "demo-album"
        album_dir.mkdir(parents=True)
        draft_dir.mkdir(parents=True)
        (album_dir / "tracks.json").write_text('[{"file": "01_Demo"}]\n', encoding="utf-8")
        draft_path = draft_dir / "01_Demo.lrc"
        draft_path.write_bytes(draft_bytes)
        dest_path = album_dir / "01_Demo.lrc"
        return root, draft_path, dest_path

    def test_failed_promote_under_fsize_leaves_no_dest_or_temp_and_retry_succeeds(self):
        # 8192-byte UTF-8 draft exceeding RLIMIT_FSIZE=4096.
        line = "[00:01.00]" + ("a" * 53) + "\n"
        draft_text = line * 128
        self.assertEqual(len(draft_text.encode("utf-8")), 8192)

        with tempfile.TemporaryDirectory() as tmpdir:
            root, _draft_path, dest_path = self._setup_workspace(tmpdir, draft_text.encode("utf-8"))

            child_code = f"""
import resource, signal, sys
from pathlib import Path
sys.path.insert(0, {str(ROOT / "tools")!r})
import auto_time_lyrics
root = Path({str(root)!r})
auto_time_lyrics.ROOT = root
auto_time_lyrics.MUSIC = root / "assets" / "music"
auto_time_lyrics.LYRICS_DRAFT = root / "lyrics-draft"
signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
resource.setrlimit(resource.RLIMIT_FSIZE, (4096, 4096))
raise SystemExit(auto_time_lyrics.promote("demo-album", "01_Demo"))
"""
            failed = subprocess.run(
                [sys.executable, "-c", child_code],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(failed.returncode, 0, msg=f"expected failure, stdout={failed.stdout}")
            self.assertFalse(dest_path.exists(), "partial destination file must not remain after failed promote")
            self.assertFalse(os.path.lexists(dest_path))
            leftovers = list(dest_path.parent.glob(".promote-*"))
            self.assertEqual(leftovers, [], f"leftover temp files found: {leftovers}")

            # Normal unrestricted retry succeeds cleanly.
            with (
                mock.patch.object(auto_time_lyrics, "ROOT", root),
                mock.patch.object(auto_time_lyrics, "MUSIC", root / "assets" / "music"),
                mock.patch.object(auto_time_lyrics, "LYRICS_DRAFT", root / "lyrics-draft"),
            ):
                rc = auto_time_lyrics.promote("demo-album", "01_Demo")
            self.assertEqual(rc, 0)
            self.assertTrue(dest_path.is_file())
            self.assertEqual(dest_path.read_text(encoding="utf-8"), draft_text)
            self.assertEqual(stat.S_IMODE(dest_path.stat().st_mode), 0o644)
            self.assertEqual(list(dest_path.parent.glob(".promote-*")), [])

    def test_existing_final_file_is_preserved_untouched(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root, _draft_path, dest_path = self._setup_workspace(tmpdir, b"[00:01.00]new draft\n")
            original = "[00:01.00]reviewed final\n"
            dest_path.write_text(original, encoding="utf-8")

            with (
                mock.patch.object(auto_time_lyrics, "ROOT", root),
                mock.patch.object(auto_time_lyrics, "MUSIC", root / "assets" / "music"),
                mock.patch.object(auto_time_lyrics, "LYRICS_DRAFT", root / "lyrics-draft"),
            ):
                rc = auto_time_lyrics.promote("demo-album", "01_Demo")

            self.assertEqual(rc, 1)
            self.assertEqual(dest_path.read_text(encoding="utf-8"), original)
            self.assertEqual(list(dest_path.parent.glob(".promote-*")), [])

    def test_dangling_symlink_destination_is_refused(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root, _draft_path, dest_path = self._setup_workspace(tmpdir, b"[00:01.00]new draft\n")
            missing_target = root / "nonexistent.lrc"
            dest_path.symlink_to(missing_target)

            with (
                mock.patch.object(auto_time_lyrics, "ROOT", root),
                mock.patch.object(auto_time_lyrics, "MUSIC", root / "assets" / "music"),
                mock.patch.object(auto_time_lyrics, "LYRICS_DRAFT", root / "lyrics-draft"),
            ):
                rc = auto_time_lyrics.promote("demo-album", "01_Demo")

            self.assertEqual(rc, 1)
            self.assertTrue(dest_path.is_symlink())
            self.assertFalse(missing_target.exists())
            self.assertEqual(list(dest_path.parent.glob(".promote-*")), [])


if __name__ == "__main__":
    unittest.main()
