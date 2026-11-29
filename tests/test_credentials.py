"""認証情報ファイルの読み込み（権限・symlink・大きさ・未設定）。"""

import tempfile
import unittest
from pathlib import Path

from research_os.domain.models.errors import ResearchError
from research_os.infrastructures.config import credentials


class ReadSecretTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = self.root / "token"
        self.path.write_text(" synthetic-only \n")
        self.path.chmod(0o600)

    def read(self, path=None, **options):
        return credentials.read_secret(path or self.path, label="テスト用token", **options)

    def test_reads_owner_only_file_and_strips_whitespace(self):
        self.assertEqual(self.read(), "synthetic-only")

    def test_rejects_shared_permissions(self):
        self.path.chmod(0o640)
        with self.assertRaisesRegex(ResearchError, "0600"):
            self.read()

    def test_rejects_symlink(self):
        link = self.root / "link"
        link.symlink_to(self.path)
        with self.assertRaisesRegex(ResearchError, "symlink"):
            self.read(link)

    def test_rejects_directory(self):
        directory = self.root / "directory"
        directory.mkdir(mode=0o700)
        with self.assertRaises(ResearchError):
            self.read(directory)

    def test_rejects_oversized_and_non_ascii(self):
        with self.assertRaisesRegex(ResearchError, "大きすぎます"):
            self.read(limit=4)
        self.path.write_text("非ASCII")
        with self.assertRaisesRegex(ResearchError, "形式"):
            self.read()

    def test_missing_file_uses_given_message(self):
        with self.assertRaisesRegex(ResearchError, "configureを実行"):
            self.read(self.root / "missing", missing="未設定です。configureを実行してください")


if __name__ == "__main__":
    unittest.main()
