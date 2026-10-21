"""Release validation and installable ZIP contents, using an isolated addon."""
import contextlib
import hashlib
import importlib.util
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('prepare_release_test', ROOT/'.github/scripts/prepare_release.py')
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


class ReleaseTests(unittest.TestCase):
    @contextlib.contextmanager
    def addon(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root/'addon.xml').write_text('<addon id="script.example" version="1.10.3"/>')
            (root/'default.py').write_text('print("example")\n')
            with patch.object(release.build_package, 'ROOT', root):
                yield root

    def test_matching_version_is_accepted(self):
        with self.addon():
            self.assertEqual(release.validate_tag('v1.10.3'), ('script.example', '1.10.3'))

    def test_wrong_version_or_missing_prefix_cannot_build(self):
        with self.addon() as root:
            for tag in ('v1.10.2', '1.10.3', 'v1.10.3-beta', 'v1.10.3\n'):
                with self.subTest(tag=tag), self.assertRaisesRegex(ValueError, 'Tag must match'):
                    release.build(tag)
            self.assertFalse((root/'dist').exists())

    def test_package_excludes_workflows_tests_and_local_diagnostics(self):
        with self.addon() as root:
            for name in ('.github', '.git', 'tests', 'dev', '__pycache__'):
                directory = root/name
                directory.mkdir()
                (directory/'local-only').write_text('excluded')
            with contextlib.redirect_stdout(io.StringIO()):
                package, _ = release.build('v1.10.3')
            with zipfile.ZipFile(package) as archive:
                self.assertEqual(set(archive.namelist()), {'script.example/addon.xml', 'script.example/default.py'})
                self.assertIsNone(archive.testzip())

    def test_checksum_uses_package_basename_for_sha256sum(self):
        with self.addon(), contextlib.redirect_stdout(io.StringIO()):
            package, checksum = release.build('v1.10.3')
            self.assertEqual(checksum.name, package.name+'.sha256')
            digest, name = checksum.read_text(encoding='utf-8').strip().split('  ')
            self.assertEqual(name, package.name)
            self.assertEqual(digest, hashlib.sha256(package.read_bytes()).hexdigest())
