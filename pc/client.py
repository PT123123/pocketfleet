import argparse
import base64
import io
import json
from pathlib import Path
import urllib.request
import zipfile
import uuid

from worker.tasks import CATALOG, supports_per_file, validate_task

MAX_INPUT = 24 * 1024 * 1024


class Client:
    def __init__(self, url, token):
        self.url, self.token = url.rstrip('/'), token.strip()

    def request(self, path, data=None):
        req = urllib.request.Request(self.url + path,
                                     None if data is None else json.dumps(data).encode(),
                                     {'Authorization': 'Bearer ' + self.token, 'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(req, timeout=60) as response:
                return json.load(response)
        except urllib.error.HTTPError as exc:
            raise RuntimeError(exc.read().decode('utf-8', 'replace')) from exc


def pack_input(source):
    if not source:
        return None
    source = Path(source).resolve()
    if not source.exists():
        raise ValueError('Input does not exist')
    files = [source] if source.is_file() else sorted(p for p in source.rglob('*') if p.is_file())
    if any(p.is_symlink() or not p.resolve().is_relative_to(source if source.is_dir() else source.parent) for p in files):
        raise ValueError('Symlinks / files outside input directory are unsupported')
    if len(files) > 1000 or sum(p.stat().st_size for p in files) > MAX_INPUT:
        raise ValueError('Input limit: 1000 files, 24 MiB uncompressed')
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        for path in files:
            archive.write(path, path.name if source.is_file() else path.relative_to(source).as_posix())
    if buffer.tell() > MAX_INPUT:
        raise ValueError('Compressed input exceeds 24 MiB')
    return base64.b64encode(buffer.getvalue()).decode()


def save_result(job, destination):
    result = job.get('result') or {}
    if job.get('state') != 'done' or not result.get('archive'):
        raise ValueError('Job has no successful output archive yet')
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        raise ValueError('Output already exists; choose a new filename')
    destination.write_bytes(base64.b64decode(result['archive'], validate=True))
    return str(destination.resolve())


def submit_task(client, kind, source, target='', operation=None, options=None, prompt='', per_file=False):
    payload = {'operation': operation, 'options': options if options is not None else {}, 'prompt': prompt}
    operation, _ = validate_task(kind, payload)
    if not source and not CATALOG[kind].get('optional_input'):
        raise ValueError('This task requires input files')
    if not per_file:
        payload['archive'] = pack_input(source)
        return client.request('/api/jobs', {'kind': kind, 'target': target, 'payload': payload})
    if not supports_per_file(kind, operation) or not source:
        raise ValueError('Per-file distribution is unsupported for this task / operation')
    root = Path(source).resolve()
    paths = sorted(p for p in root.rglob('*') if p.is_file()) if root.is_dir() else [root]
    if not paths or len(paths) > 100 or sum(p.stat().st_size for p in paths) > MAX_INPUT:
        raise ValueError('Per-file batch limit: 1..100 files, 24 MiB in total')
    if any(p.is_symlink() or not p.resolve().is_relative_to(root if root.is_dir() else root.parent) for p in paths):
        raise ValueError('Input symlinks are unsupported')
    # Validate and package every input before making any submission.
    packed = [(p.relative_to(root).as_posix() if root.is_dir() else p.name, pack_input(p)) for p in paths]
    manifest = Path('data/submissions') / (uuid.uuid4().hex + '.json')
    manifest.parent.mkdir(parents=True, exist_ok=True)
    result = {'jobs': [], 'manifest': str(manifest.resolve())}
    manifest.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    try:
        for name, archive in packed:
            job = client.request('/api/jobs', {'kind': kind, 'target': target,
                                 'payload': {**payload, 'archive': archive, 'source_name': name}})
            result['jobs'].append({'input': name, **job})
            manifest.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    except Exception as exc:
        raise RuntimeError(f'Batch interrupted after {len(result["jobs"])} confirmed submissions. '
                           f'Inspect {manifest.resolve()} and server queue before retrying. {exc}') from exc
    return result


def main():
    parser = argparse.ArgumentParser(description='Submit tasks / collect results')
    parser.add_argument('--url', default='http://127.0.0.1:8765')
    parser.add_argument('--token-file', default='data/token.txt')
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('devices')
    sub.add_parser('jobs')
    sub.add_parser('catalog', help='List supported tasks and operations (no server required)')
    submit = sub.add_parser('submit')
    submit.add_argument('kind', choices=list(CATALOG))
    submit.add_argument('--input')
    submit.add_argument('--target', default='')
    submit.add_argument('--prompt', default='请整理输入文档，输出中文摘要和待办事项。')
    submit.add_argument('--operation', help='Operation from the task catalog; defaults to the first operation')
    option_group = submit.add_mutually_exclusive_group()
    option_group.add_argument('--options', default='{}', help='Task parameters as a JSON object')
    option_group.add_argument('--options-file', help='UTF-8 JSON options file; avoids Windows shell quoting issues')
    submit.add_argument('--per-file', action='store_true', help='Submit one task per input file for parallel phones')
    result = sub.add_parser('result')
    result.add_argument('id')
    result.add_argument('--output')
    args = parser.parse_args()
    if args.command == 'catalog':
        print(json.dumps(CATALOG, ensure_ascii=False, indent=2))
        return
    client = Client(args.url, Path(args.token_file).read_text(encoding='utf-8'))
    if args.command in ('devices', 'jobs'):
        data = client.request('/api/' + args.command)
    elif args.command == 'submit':
        options = json.loads(Path(args.options_file).read_text(encoding='utf-8-sig') if args.options_file else args.options)
        data = submit_task(client, args.kind, args.input, args.target, args.operation, options, args.prompt, args.per_file)
    else:
        data = client.request('/api/jobs/' + args.id)
        if args.output:
            print(save_result(data, args.output))
            return
        if (data.get('result') or {}).get('archive'):
            data['result']['archive'] = '(use --output result.zip to download)'
    print(json.dumps(data, indent=2, ensure_ascii=False))


if __name__ == '__main__':
    main()
