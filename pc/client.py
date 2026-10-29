import argparse
import base64
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
import time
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


def write_manifest(path, data):
    path = Path(path)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(temporary, path)


def unpack_result(archive_data, destination):
    destination = Path(destination).resolve()
    destination.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(archive_data, validate=True))) as archive:
        entries = archive.infolist()
        if len(entries) > 1000 or sum(entry.file_size for entry in entries) > MAX_INPUT:
            raise ValueError('Workflow stage output exceeds 1000 files / 24 MiB')
        for entry in entries:
            relative = Path(*Path(entry.filename).parts)
            target = (destination / relative).resolve()
            if (Path(entry.filename).is_absolute() or '..' in relative.parts or ':' in entry.filename or
                    '\\' in entry.filename or not target.is_relative_to(destination) or
                    (entry.external_attr >> 16) & 0o170000 == 0o120000):
                raise ValueError('Unsafe workflow result path')
            if entry.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(archive.read(entry))


def run_workflow(client, source, steps, target='', workflow_root='data/workflows', on_progress=None,
                 dependency_mode=False, timeout_seconds=7200):
    """Run ordered steps locally, while each step remains a normal queued job."""
    if not isinstance(steps, list) or not 1 <= len(steps) <= 20:
        raise ValueError('A workflow must contain 1..20 steps')
    for step in steps:
        validate_task(step.get('kind'), {'operation': step.get('operation'), 'options': step.get('options', {}),
                                        'prompt': step.get('prompt', '')})
    if not source and any(not CATALOG[step['kind']].get('optional_input') for step in steps):
        raise ValueError('Workflow needs an input file or folder')
    workflow_id = uuid.uuid4().hex
    directory = Path(workflow_root) / workflow_id
    directory.mkdir(parents=True, exist_ok=False)
    manifest_path = directory / 'workflow.json'
    manifest = {'id': workflow_id, 'state': 'running', 'input': str(Path(source).resolve()) if source else None,
                'steps': [{'index': index, 'kind': step['kind'], 'operation': step.get('operation'),
                           'state': 'pending'} for index, step in enumerate(steps, 1)]}
    write_manifest(manifest_path, manifest)
    previous_job = None
    started = time.monotonic()
    try:
        with tempfile.TemporaryDirectory(prefix='pocketfleet-workflow-') as temp:
            current_input = source
            for index, step in enumerate(steps, 1):
                payload = {'operation': step.get('operation'), 'options': step.get('options', {}),
                           'prompt': step.get('prompt', '')}
                payload['archive'] = pack_input(current_input)
                step_source = (str(Path(source).resolve()) if index == 0 and source else
                               ('no input (optional task)' if index == 0 else
                                f'workflow {workflow_id} step {index} input (previous step output)'))
                request = {'kind': step['kind'], 'target': target, 'payload': payload,
                           'source_path': step_source}
                if dependency_mode and previous_job:
                    request['depends_on'] = [previous_job]
                job = client.request('/api/jobs', request)
                row = manifest['steps'][index - 1]
                row.update({'state': job['state'], 'job_id': job['id'],
                            'depends_on': request.get('depends_on', [])})
                previous_job = job['id']
                write_manifest(manifest_path, manifest)
                if on_progress:
                    on_progress(index, len(steps), row['state'])
                while True:
                    if time.monotonic() - started > timeout_seconds:
                        raise TimeoutError(f'Workflow timed out waiting for step {index}')
                    current = client.request('/api/jobs/' + job['id'])
                    row['state'] = current['state']
                    write_manifest(manifest_path, manifest)
                    if current['state'] in ('done', 'failed'):
                        break
                    time.sleep(2)
                if current['state'] != 'done':
                    row['error'] = (current.get('result') or {}).get('error', 'Step failed')
                    raise RuntimeError(f'Workflow step {index} failed: {row["error"]}')
                archive = (current.get('result') or {}).get('archive')
                if not archive:
                    raise RuntimeError(f'Workflow step {index} returned no result archive')
                archive_path = directory / f'step-{index:02d}-result.zip'
                archive_path.write_bytes(base64.b64decode(archive, validate=True))
                row['result_archive'] = str(archive_path.resolve())
                write_manifest(manifest_path, manifest)
                next_input = Path(temp) / f'step-{index:02d}'
                unpack_result(archive, next_input)
                current_input = next_input
            manifest['state'] = 'done'
    except Exception as exc:
        manifest['state'] = 'failed'
        manifest['error'] = str(exc)
        raise
    finally:
        manifest['updated'] = time.time()
        manifest['manifest'] = str(manifest_path.resolve())
        write_manifest(manifest_path, manifest)
    return manifest


def save_batch_results(client, manifest_path, destination):
    manifest = json.loads(Path(manifest_path).read_text(encoding='utf-8-sig'))
    jobs = manifest.get('jobs', [])
    if not jobs:
        raise ValueError('Batch manifest contains no jobs')
    output = Path(destination)
    if output.exists():
        raise ValueError('Output already exists; choose a new filename')
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as result_zip:
        mapping, used, total = [], set(), 0
        for index, item in enumerate(jobs, 1):
            job = client.request('/api/jobs/' + item['id'])
            if job['state'] != 'done':
                raise ValueError(f'Batch job {item["id"][:8]} is {job["state"]}; finish all jobs before collecting')
            data = (job.get('result') or {}).get('archive')
            if not data:
                raise ValueError('Batch job has no result archive: ' + item['id'])
            source_name = str(item.get('input', f'item-{index:03}'))
            relative_source = Path(source_name.replace('\\', '/'))
            if relative_source.is_absolute() or '..' in relative_source.parts or ':' in source_name:
                raise ValueError('Unsafe input name in batch manifest')
            prefix = relative_source.with_suffix('').as_posix()
            with zipfile.ZipFile(io.BytesIO(base64.b64decode(data, validate=True))) as part:
                for entry in part.infolist():
                    name = Path(entry.filename)
                    if (name.is_absolute() or '..' in name.parts or ':' in entry.filename or
                            '\\' in entry.filename or (entry.external_attr >> 16) & 0o170000 == 0o120000):
                        raise ValueError('Unsafe path in batch result')
                    final = f'results/{prefix}/{name.as_posix()}'
                    if final in used:
                        final = f'results/{prefix}-{item["id"][:8]}/{name.as_posix()}'
                    used.add(final)
                    if len(used) > 1000:
                        raise ValueError('Combined batch results exceed 1000 files')
                    if not entry.is_dir():
                        content = part.read(entry)
                        total += len(content)
                        if total > MAX_INPUT:
                            raise ValueError('Combined batch results exceed 24 MiB uncompressed')
                        result_zip.writestr(final, content)
            mapping.append({'input': source_name, 'job_id': item['id'], 'state': job['state']})
        result_zip.writestr('batch-manifest.json', json.dumps(mapping, ensure_ascii=False, indent=2))
    if len(buffer.getvalue()) > MAX_INPUT:
        raise ValueError('Combined batch results exceed 24 MiB')
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(buffer.getvalue())
    return str(output.resolve())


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
    source_path = str(Path(source).resolve()) if source else None
    if not per_file:
        payload['archive'] = pack_input(source)
        return client.request('/api/jobs', {'kind': kind, 'target': target, 'payload': payload,
                                            'source_path': source_path})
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
            file_path = str((root / name).resolve()) if root.is_dir() else str(root)
            job = client.request('/api/jobs', {'kind': kind, 'target': target, 'source_path': file_path,
                                 'payload': {**payload, 'archive': archive, 'source_name': name}})
            result['jobs'].append({'input': name, **job})
            manifest.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    except Exception as exc:
        raise RuntimeError(f'Batch interrupted after {len(result["jobs"])} confirmed submissions. '
                           f'Inspect {manifest.resolve()} and server queue before retrying. {exc}') from exc
    return result


def wait_for_job(client, job_id, timeout_seconds=3600, poll_interval=2):
    """Wait for a queued/running job and return its final API record."""
    deadline = time.monotonic() + timeout_seconds
    while True:
        job = client.request('/api/jobs/' + job_id)
        if job.get('state') in ('done', 'failed'):
            return job
        if time.monotonic() >= deadline:
            raise TimeoutError(f'Timed out waiting for PocketFleet job {job_id}')
        time.sleep(max(0.1, poll_interval))


def project_output_base(source, operation):
    """Choose an ignored, project-local build location for a returned artifact."""
    root = Path(source).resolve()
    if root.is_file():
        root = root.parent
    # Honor the requested build system first. Some workspaces contain both
    # Cargo.toml and CMakeLists.txt, and the chosen operation is authoritative.
    if operation == 'cargo' or (operation not in ('cmake', 'c', 'cpp', 'rust') and
                                (root / 'Cargo.toml').is_file()):
        return root / 'target' / 'pocketfleet'
    if operation in ('cmake', 'c', 'cpp', 'rust') or (root / 'CMakeLists.txt').is_file():
        return root / 'build' / 'pocketfleet'
    return root / '.pocketfleet' / 'results'


def retrieve_result(client, job_id, output_dir):
    """Safely unpack a completed result into a new directory and record its location."""
    job = client.request('/api/jobs/' + job_id)
    if job.get('state') != 'done':
        raise ValueError('PocketFleet job is not complete')
    archive = (job.get('result') or {}).get('archive')
    if not archive:
        raise ValueError('PocketFleet job has no downloadable result archive')
    destination = Path(output_dir).resolve()
    destination.mkdir(parents=True, exist_ok=False)
    unpack_result(archive, destination)
    files = sorted(str(path.relative_to(destination)) for path in destination.rglob('*') if path.is_file())
    client.request('/api/jobs/' + job_id + '/output', {'output_path': str(destination)})
    return {'id': job_id, 'output_path': str(destination), 'files': files,
            'summary': (job.get('result') or {}).get('summary')}


def compile_project(client, source, operation='cargo', target='', options=None, output_dir=None,
                    wait_timeout_seconds=3600, poll_interval=2):
    """Submit a project build, wait for it, and return files under the project build tree."""
    if operation not in ('c', 'cpp', 'rust', 'cmake', 'cargo'):
        raise ValueError('Unsupported project compile operation: ' + str(operation))
    options = dict(options or {})
    job = submit_task(client, 'compile', source, target, operation, options)
    final = wait_for_job(client, job['id'], wait_timeout_seconds, poll_interval)
    if final.get('state') != 'done':
        return {'id': job['id'], 'state': final.get('state'), 'source_path': str(Path(source).resolve()),
                'result': final.get('result'), 'output_path': None}
    base = Path(output_dir).resolve() if output_dir else project_output_base(source, operation)
    result = retrieve_result(client, job['id'], base / job['id'])
    result.update({'state': 'done', 'source_path': str(Path(source).resolve()),
                   'elapsed_seconds': final.get('elapsed_seconds'), 'target': target,
                   'operation': operation, 'options': options})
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
    compile_command = sub.add_parser('compile', help='Build a project on an Android worker and place its results in the project tree')
    compile_command.add_argument('--input', required=True, help='Project folder or source file')
    compile_command.add_argument('--operation', choices=['c', 'cpp', 'rust', 'cmake', 'cargo'], default='cargo')
    compile_command.add_argument('--target', default='', help='Optional Android worker device ID')
    compile_command.add_argument('--profile', choices=['debug', 'release'], default='release')
    compile_command.add_argument('--timeout', type=int, default=1800, help='Worker compile timeout in seconds')
    compile_command.add_argument('--wait-timeout', type=int, default=3600, help='Maximum time to wait for queue and result')
    compile_command.add_argument('--output-dir', help='Base output folder; defaults inside the project')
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
    elif args.command == 'compile':
        data = compile_project(client, args.input, args.operation, args.target,
                               {'profile': args.profile, 'timeout_seconds': args.timeout},
                               args.output_dir, args.wait_timeout)
    else:
        data = client.request('/api/jobs/' + args.id)
        if args.output:
            output_path = save_result(data, args.output)
            client.request('/api/jobs/' + args.id + '/output', {'output_path': output_path})
            print(output_path)
            return
        if (data.get('result') or {}).get('archive'):
            data['result']['archive'] = '(use --output result.zip to download)'
    print(json.dumps(data, indent=2, ensure_ascii=False))


if __name__ == '__main__':
    main()
