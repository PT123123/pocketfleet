from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

CHECKER = Path(__file__).resolve().parents[1] / 'scripts' / 'check-privacy.py'


class PrivacyTests(unittest.TestCase):
    def test_scans_index_and_redacts_sensitive_values(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(['git', 'init', '-q', str(root)], check=True, capture_output=True)
            personal_path = 'C:' + '/Users/' + 'example-person/private.txt'
            secret = 'sk-' + 'x' * 32
            file = root / 'sample.txt'
            file.write_text(personal_path + '\n' + secret, encoding='utf-8')
            subprocess.run(['git', '-C', str(root), 'add', 'sample.txt'], check=True, capture_output=True)
            # Replacing the working copy must not hide sensitive staged contents.
            file.write_text('working copy is safe now', encoding='utf-8')
            result = subprocess.run([sys.executable, str(CHECKER)], cwd=root, capture_output=True, text=True, check=False)
            self.assertEqual(result.returncode, 1)
            self.assertIn('sample.txt:1:', result.stdout)
            self.assertIn('sample.txt:2:', result.stdout)
            self.assertNotIn(personal_path, result.stdout)
            self.assertNotIn(secret, result.stdout)
            subprocess.run(['git', '-C', str(root), 'add', 'sample.txt'], check=True, capture_output=True)
            result = subprocess.run([sys.executable, str(CHECKER)], cwd=root, capture_output=True, text=True, check=False)
            self.assertEqual(result.returncode, 0, result.stdout)


if __name__ == '__main__':
    unittest.main()
