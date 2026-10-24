"""Inspect Git-index blobs without printing potential secret values."""
import argparse
import re
import subprocess
import sys
from pathlib import PurePosixPath


PATTERNS = [
    ('personal Windows path', re.compile(r'[A-Za-z]:[\\/](?:Users|Documents and Settings)[\\/][^\\/\s<>]+', re.I)),
    ('personal Unix home', re.compile(r'/(?:home|Users)/[A-Za-z0-9_.-]+/')),
    ('access token', re.compile(r'\b(?:sk-(?:proj-)?[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b')),
    ('private key', re.compile(r'-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----')),
    ('literal credential', re.compile(r'''(?:api_key|access_token|client_secret|password)\s*[:=]\s*["']([^"'\r\n]{20,})["']''', re.I)),
]
EMAIL = re.compile(r'\b[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b')
BLOCKED_DIRS = {'data', 'dist', '.local', '.gradle', 'build', '__pycache__', '.venv', 'node_modules', 'secrets'}
BLOCKED_SUFFIXES = {'.apk', '.aab', '.apks', '.keystore', '.jks', '.p12', '.pfx', '.pem', '.key', '.db', '.log', '.pyc'}
BLOCKED_NAMES = {'local.properties', 'token.txt', 'config.json', '.env'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--deny-word', action='append', default=[])
    args = parser.parse_args()
    result = subprocess.run(['git', 'ls-files', '--stage', '-z'], capture_output=True, check=True)
    problems, count = [], 0
    words = [re.compile(r'\b' + re.escape(word) + r'\b', re.I) for word in args.deny_word if word]
    for entry in result.stdout.split(b'\0'):
        if not entry:
            continue
        meta, raw_path = entry.split(b'\t', 1)
        mode, oid, stage = meta.decode().split()
        path = raw_path.decode('utf-8')
        name = PurePosixPath(path)
        count += 1
        if stage != '0' or mode == '120000':
            problems.append((path, 0, 'unmerged entry or symlink'))
            continue
        if (set(name.parts) & BLOCKED_DIRS or name.suffix.lower() in BLOCKED_SUFFIXES or
                '.sqlite' in name.name or name.name in BLOCKED_NAMES or
                (name.name.startswith('.env.') and name.name != '.env.example') or
                '.local.' in name.name or name.name.startswith('credentials')):
            problems.append((path, 0, 'private/runtime file path'))
        data = subprocess.run(['git', 'cat-file', 'blob', oid], capture_output=True, check=True).stdout
        # Gradle's standard wrapper is the only intended binary in source control.
        if path == 'android/gradle/wrapper/gradle-wrapper.jar':
            continue
        if b'\0' in data:
            problems.append((path, 0, 'unexpected binary'))
            continue
        text = data.decode('utf-8-sig', errors='replace')
        for number, line in enumerate(text.splitlines(), 1):
            for label, pattern in PATTERNS:
                if pattern.search(line):
                    problems.append((path, number, label))
            if any(pattern.search(line) for pattern in words):
                problems.append((path, number, 'personal identifier'))
            if any(match.group(1).lower() not in {'users.noreply.github.com', 'example.com', 'example.org', 'example.invalid'}
                   for match in EMAIL.finditer(line)):
                problems.append((path, number, 'possible personal email'))
    for path, number, reason in problems:
        print(f'{path}:{number}: {reason}')
    print(f'Checked {count} indexed files; {len(problems)} finding(s).')
    return 1 if problems else 0


if __name__ == '__main__':
    sys.exit(main())
