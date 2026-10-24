"""Task catalog shared by the desktop and the standalone Termux worker."""
from collections import Counter, defaultdict
import csv
import gzip
import hashlib
import io
import json
import os
from pathlib import PurePosixPath
import platform
import re
import shutil
import subprocess
import tarfile
import time
import zipfile

MAX_BYTES = 24 * 1024 * 1024
MAX_FILES = 1000

# Operations, dependency and explanations come from one catalog on both ends.
CATALOG = {
    'organize': {'label': '文档分类与正文', 'operations': [], 'help': '按类型归档、提取正文，无需模型。'},
    'ffmpeg': {'label': '音视频转换', 'operations': ['audio', 'thumbnail', 'compress'], 'requires': 'ffmpeg', 'help': '单文件提取 MP3、首帧、压缩视频。'},
    'agent': {'label': '文档 Agent', 'operations': [], 'requires': 'agent', 'optional_input': True, 'help': '使用手机上的模型配置理解文档并生成结果。'},
    'checksum': {'label': '文件校验', 'operations': ['sha256', 'sha512'], 'help': '生成逐文件校验清单和内容重复组。'},
    'dedupe': {'label': '文件去重', 'operations': ['copy_unique'], 'help': '按 SHA-256 保留唯一副本；不删除源文件。'},
    'table': {'label': '表格数据转换', 'operations': ['csv_to_json', 'json_to_csv', 'jsonl_to_json', 'merge_csv'], 'help': 'CSV/TSV/JSON/JSONL 转换、同列 CSV 合并。可选 encoding、delimiter。'},
    'text': {'label': '批量文本处理', 'operations': ['normalize', 'merge', 'split', 'stats', 'search'], 'help': '统一编码换行、合并、按行拆分、字数统计、关键词检索。参数 encoding、lines_per_file、query。'},
    'logs': {'label': '日志统计', 'operations': ['summary'], 'help': '统计日志级别、日期、重复错误；可选 encoding。'},
    'archive': {'label': '压缩与解压', 'operations': ['zip', 'tar_gz', 'extract'], 'help': '创建 ZIP/tar.gz，安全解压单个 ZIP/tar/tar.gz。'},
    'image': {'label': '批量图片处理', 'operations': ['resize', 'jpeg', 'png', 'webp'], 'requires': 'ffmpeg', 'help': '批量缩放、转 JPG/PNG/WebP。参数 width（默认 1280）。'},
    'media_info': {'label': '媒体信息', 'operations': ['probe'], 'requires': 'ffprobe', 'help': '批量读取时长、分辨率、编码和音轨信息。'},
    'subtitle': {'label': '字幕处理', 'operations': ['srt_to_vtt', 'vtt_to_srt', 'text', 'shift'], 'help': 'SRT/VTT 转换、提取正文、时间轴平移。参数 offset_seconds、encoding。'},
    'system_info': {'label': '设备报告', 'operations': ['report'], 'optional_input': True, 'help': '生成设备架构、Python、CPU、磁盘和工具可用性报告。'},
}


def validate_task(kind, payload):
    if kind not in CATALOG:
        raise ValueError('Unsupported task kind: ' + str(kind))
    if not isinstance(payload, dict):
        raise ValueError('payload must be an object')
    spec = CATALOG[kind]
    operation = payload.get('operation') or next(iter(spec['operations']), '')
    if spec['operations'] and operation not in spec['operations']:
        raise ValueError(f'Unsupported {kind} operation: {operation}')
    options = payload.get('options', {})
    if not isinstance(options, dict):
        raise ValueError('options must be a JSON object')
    if options.get('encoding', 'utf-8-sig') not in ('utf-8', 'utf-8-sig', 'gb18030', 'utf-16', 'latin-1'):
        raise ValueError('Unsupported encoding')
    if 'delimiter' in options and options['delimiter'] not in (',', '\t', ';', '|'):
        raise ValueError('delimiter must be comma, tab, semicolon or pipe')
    for key, lower, upper in [('width', 16, 4096), ('lines_per_file', 1, 100000)]:
        if key in options and (type(options[key]) is not int or not lower <= options[key] <= upper):
            raise ValueError(f'{key} must be an integer in {lower}..{upper}')
    offset = options.get('offset_seconds', 0)
    if type(offset) not in (int, float) or not -86400 <= offset <= 86400:
        raise ValueError('offset_seconds must be in -86400..86400')
    if kind == 'text' and operation == 'search' and (not isinstance(options.get('query'), str) or not 1 <= len(options['query']) <= 200):
        raise ValueError('search requires options.query (1..200 characters)')
    return operation, options


def available_tasks(info):
    return [kind for kind, spec in CATALOG.items() if not spec.get('requires') or info.get(spec['requires'])]


def supports_per_file(kind, operation):
    return kind in ('ffmpeg', 'image', 'media_info', 'subtitle') or (kind == 'text' and operation != 'merge')


def files_under(root):
    return sorted(p for p in root.rglob('*') if p.is_file())


def check_output(root):
    files = files_under(root)
    if len(files) > MAX_FILES or sum(p.stat().st_size for p in files) > MAX_BYTES:
        raise ValueError('Output exceeds 1000 files / 24 MiB')


def write_text(path, text):
    if len(text.encode('utf-8')) > MAX_BYTES:
        raise ValueError('Text output exceeds 24 MiB')
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('w', encoding='utf-8', newline='\n') as destination:
        destination.write(text)


def write_json(path, data):
    write_text(path, json.dumps(data, ensure_ascii=False, indent=2))


def read_text(path, options):
    return path.read_text(encoding=options.get('encoding', 'utf-8-sig'))


def checksum(inputs, outputs, operation, options, stop):
    rows, groups = [], defaultdict(list)
    for path in files_under(inputs):
        if stop.is_set():
            raise RuntimeError('Worker stopping')
        digest = hashlib.new(operation)
        with path.open('rb') as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b''):
                digest.update(chunk)
        rel = path.relative_to(inputs).as_posix()
        value = digest.hexdigest()
        rows.append({'path': rel, 'bytes': path.stat().st_size, operation: value})
        groups[value].append(rel)
    write_json(outputs / 'checksums.json', rows)
    write_json(outputs / 'duplicates.json', [paths for paths in groups.values() if len(paths) > 1])
    write_text(outputs / (operation + 'sums.txt'), ''.join(f'{r[operation]}  {r["path"]}\n' for r in rows))
    return f'Hashed {len(rows)} files ({operation})'


def dedupe(inputs, outputs, operation, options, stop):
    groups, rows = {}, []
    for path in files_under(inputs):
        if stop.is_set():
            raise RuntimeError('Worker stopping')
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        rel = path.relative_to(inputs)
        keep = groups.setdefault(digest, rel.as_posix())
        if keep == rel.as_posix():
            target = outputs / 'unique' / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)
        rows.append({'path': rel.as_posix(), 'kept': keep, 'duplicate': keep != rel.as_posix(), 'sha256': digest})
    write_json(outputs / 'dedupe-report.json', rows)
    return f'{len(rows)} inputs, {len(groups)} unique files; originals untouched'


def csv_rows(path, options):
    with path.open(encoding=options.get('encoding', 'utf-8-sig'), newline='') as source:
        reader = csv.DictReader(source, delimiter=options.get('delimiter', '\t' if path.suffix.lower() == '.tsv' else ','))
        fields = reader.fieldnames
        if not fields or len(set(fields)) != len(fields) or any(not field for field in fields):
            raise ValueError('CSV needs unique nonempty column headers: ' + path.name)
        rows = []
        for row in reader:
            if len(rows) >= 100000:
                raise ValueError('Table limit: 100000 rows')
            if None in row or any(value is None for value in row.values()):
                raise ValueError('CSV row has a different column count: ' + path.name)
            rows.append(row)
        return fields, rows


def table(inputs, outputs, operation, options, stop):
    paths = files_under(inputs)
    if operation == 'merge_csv':
        fields, combined = None, []
        for path in paths:
            current, rows = csv_rows(path, options)
            if fields is not None and set(fields) != set(current):
                raise ValueError('CSV columns must match when merging')
            fields = fields or current
            combined.extend(rows)
            if len(combined) > 100000:
                raise ValueError('Merged table limit: 100000 rows')
        write_csv(outputs / 'merged.csv', fields or [], combined)
    else:
        for path in paths:
            if stop.is_set():
                raise RuntimeError('Worker stopping')
            # Retain original extension before appending new one, avoiding name collisions.
            target = outputs / path.relative_to(inputs)
            if operation == 'csv_to_json':
                _, rows = csv_rows(path, options)
                write_json(target.with_name(target.name + '.json'), rows)
            elif operation == 'jsonl_to_json':
                rows = [json.loads(line) for line in read_text(path, options).splitlines() if line.strip()]
                if len(rows) > 100000:
                    raise ValueError('Table limit: 100000 rows')
                write_json(target.with_name(target.name + '.json'), rows)
            else:
                rows = json.loads(read_text(path, options))
                if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                    raise ValueError('JSON must be an array of objects')
                if len(rows) > 100000:
                    raise ValueError('Table limit: 100000 rows')
                fields = list(dict.fromkeys(key for row in rows for key in row))
                normalized = [{key: json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else value
                               for key, value in row.items()} for row in rows]
                write_csv(target.with_name(target.name + '.csv'), fields, normalized)
            check_output(outputs)
    return f'Table {operation}: {len(paths)} files'


def write_csv(path, fields, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('w', encoding='utf-8-sig', newline='') as destination:
        writer = csv.DictWriter(destination, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def text_task(inputs, outputs, operation, options, stop):
    stats, merged, matches = [], [], []
    for path in files_under(inputs):
        if stop.is_set():
            raise RuntimeError('Worker stopping')
        content = read_text(path, options)
        rel = path.relative_to(inputs)
        if operation == 'normalize':
            write_text(outputs / rel, content.replace('\r\n', '\n').replace('\r', '\n'))
        elif operation == 'merge':
            merged.append(f'\n--- {rel.as_posix()} ---\n{content}\n')
        elif operation == 'split':
            lines = content.splitlines(keepends=True)
            size = options.get('lines_per_file', 1000)
            for start in range(0, len(lines), size):
                if len(files_under(outputs)) >= MAX_FILES:
                    raise ValueError('Split would exceed 1000 output files')
                write_text(outputs / rel / f'part-{start // size + 1:04}.txt', ''.join(lines[start:start + size]))
        elif operation == 'stats':
            stats.append({'path': rel.as_posix(), 'lines': len(content.splitlines()), 'characters': len(content),
                          'words': len(content.split()), 'cjk_characters': len(re.findall('[\u4e00-\u9fff]', content))})
        elif operation == 'search':
            query = options['query'].casefold()
            for number, line in enumerate(content.splitlines(), 1):
                if query in line.casefold():
                    if len(matches) >= 10000:
                        raise ValueError('More than 10000 matches; narrow the search')
                    matches.append({'path': rel.as_posix(), 'line': number, 'text': line[:2000]})
        check_output(outputs)
    if operation == 'merge':
        write_text(outputs / 'merged.txt', ''.join(merged))
    if operation == 'stats':
        write_json(outputs / 'text-stats.json', stats)
    if operation == 'search':
        write_json(outputs / 'matches.json', matches)
    return f'Text {operation} completed'


def logs(inputs, outputs, operation, options, stop):
    levels, dates, errors = Counter(), Counter(), Counter()
    total = 0
    for path in files_under(inputs):
        with path.open(encoding=options.get('encoding', 'utf-8-sig')) as source:
            for line in source:
                if stop.is_set():
                    raise RuntimeError('Worker stopping')
                total += 1
                level = re.search(r'\b(DEBUG|INFO|WARN(?:ING)?|ERROR|FATAL|CRITICAL)\b', line, re.I)
                if level:
                    value = level.group(1).upper().replace('WARNING', 'WARN')
                    levels[value] += 1
                    if value in ('ERROR', 'FATAL', 'CRITICAL'):
                        # Group repeated errors independently of their leading timestamps.
                        errors[line[level.end():].strip()[:500]] += 1
                        if len(errors) > 10000:
                            raise ValueError('More than 10000 unique errors; split logs')
                else:
                    levels['UNKNOWN'] += 1
                date = re.search(r'\b\d{4}-\d{2}-\d{2}\b', line)
                if date:
                    dates[date.group()] += 1
    report = {'lines': total, 'levels': dict(levels), 'dates': dict(sorted(dates.items())),
              'top_errors': [{'message': error, 'count': count} for error, count in errors.most_common(50)]}
    write_json(outputs / 'log-summary.json', report)
    write_text(outputs / 'log-summary.md', '# 日志统计\n\n' + f'总行数：{total}\n\n' +
               '\n'.join(f'- {level}: {count}' for level, count in sorted(levels.items())) + '\n\n## 常见错误\n\n' +
               '\n'.join(f'- {item["count"]} 次：{item["message"]}' for item in report['top_errors']))
    return f'Analyzed {total} log lines'


def safe_destination(root, name):
    parts = PurePosixPath(name)
    target = root.joinpath(*parts.parts).resolve()
    if parts.is_absolute() or '..' in parts.parts or '\\' in name or ':' in name or not target.is_relative_to(root.resolve()):
        raise ValueError('Unsafe archive path: ' + name)
    return target


def archive_task(inputs, outputs, operation, options, stop):
    paths = files_under(inputs)
    if operation == 'zip':
        with zipfile.ZipFile(outputs / 'bundle.zip', 'w', zipfile.ZIP_DEFLATED) as archive:
            for path in paths:
                archive.write(path, path.relative_to(inputs).as_posix())
    elif operation == 'tar_gz':
        with tarfile.open(outputs / 'bundle.tar.gz', 'w:gz') as archive:
            for path in paths:
                archive.add(path, arcname=path.relative_to(inputs).as_posix(), recursive=False)
    else:
        if len(paths) != 1:
            raise ValueError('extract requires exactly one ZIP/tar/tar.gz file')
        root = outputs / 'extracted'
        root.mkdir()
        source = paths[0]
        if zipfile.is_zipfile(source):
            with zipfile.ZipFile(source) as archive:
                members = archive.infolist()
                if len(members) > MAX_FILES or sum(m.file_size for m in members) > MAX_BYTES:
                    raise ValueError('Expanded archive exceeds limits')
                for member in members:
                    target = safe_destination(root, member.filename)
                    if (member.external_attr >> 16) & 0o170000 == 0o120000:
                        raise ValueError('Archive links are forbidden')
                    if member.is_dir():
                        target.mkdir(parents=True, exist_ok=True)
                    else:
                        target.parent.mkdir(parents=True, exist_ok=True)
                        with archive.open(member) as src, target.open('wb') as dst:
                            shutil.copyfileobj(src, dst)
        else:
            # Bound even the decompressed TAR headers, before tarfile parses them.
            limit = MAX_BYTES + MAX_FILES * 2048 + 10240
            opener = gzip.open if source.name.lower().endswith(('.gz', '.tgz')) else open
            with opener(source, 'rb') as stream:
                raw = stream.read(limit + 1)
            if len(raw) > limit:
                raise ValueError('Expanded TAR exceeds limits')
            with tarfile.open(fileobj=io.BytesIO(raw), mode='r:') as archive:
                members = archive.getmembers()
                if len(members) > MAX_FILES or sum(m.size for m in members) > MAX_BYTES:
                    raise ValueError('Expanded archive exceeds limits')
                for member in members:
                    target = safe_destination(root, member.name)
                    if not member.isdir() and not member.isfile():
                        raise ValueError('Archive links and special files are forbidden')
                    if member.isdir():
                        target.mkdir(parents=True, exist_ok=True)
                    else:
                        target.parent.mkdir(parents=True, exist_ok=True)
                        with archive.extractfile(member) as src, target.open('wb') as dst:
                            shutil.copyfileobj(src, dst)
    return f'Archive {operation} completed'


def run_process(command, log_path, stop, timeout=60):
    with log_path.open('wb') as log:
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log, stderr=log)
        started = time.monotonic()
        try:
            while process.poll() is None:
                if stop.wait(0.1):
                    raise RuntimeError('Worker stopping')
                if time.monotonic() - started > timeout:
                    raise RuntimeError('Media processing timed out')
                if log_path.stat().st_size > 2 * 1024 * 1024:
                    raise ValueError('Tool output too large')
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
    if process.returncode:
        raise RuntimeError(log_path.read_bytes()[-2000:].decode('utf-8', 'replace'))


def image(inputs, outputs, operation, options, stop):
    binary = shutil.which('ffmpeg')
    if not binary:
        raise ValueError('ffmpeg is required')
    paths = files_under(inputs)
    if len(paths) > 100:
        raise ValueError('Image batch limit: 100 files')
    for path in paths:
        if path.suffix.lower() not in ('.jpg', '.jpeg', '.png', '.webp', '.bmp', '.gif'):
            raise ValueError('Unsupported image extension: ' + path.name)
        suffix = '.jpg' if operation in ('resize', 'jpeg') else '.' + operation
        target = outputs / path.relative_to(inputs)
        target = target.with_name(target.name + suffix)
        target.parent.mkdir(parents=True, exist_ok=True)
        args = [binary, '-nostdin', '-y', '-hide_banner', '-loglevel', 'error', '-max_alloc', '67108864',
                '-i', str(path), '-frames:v', '1', '-threads', '1']
        if operation == 'resize':
            args += ['-vf', f'scale=min({options.get("width", 1280)}\\,iw):-2']
        args += ['-fs', str(MAX_BYTES - 1024), str(target)]
        log = outputs / '_tool.log'
        run_process(args, log, stop)
        log.unlink()
        check_output(outputs)
    return f'Processed {len(paths)} images ({operation}); animated input uses first frame'


def media_info(inputs, outputs, operation, options, stop):
    binary = shutil.which('ffprobe')
    if not binary:
        raise ValueError('ffprobe is required (pkg install ffmpeg)')
    paths = files_under(inputs)
    if len(paths) > 100:
        raise ValueError('Media info batch limit: 100 files')
    reports = []
    for path in paths:
        log = outputs / '_probe.json'
        run_process([binary, '-v', 'error', '-show_format', '-show_streams', '-of', 'json', str(path)], log, stop)
        report = json.loads(log.read_text(encoding='utf-8'))
        log.unlink()
        report.get('format', {}).pop('filename', None)
        reports.append({'path': path.relative_to(inputs).as_posix(), **report})
    write_json(outputs / 'media-info.json', reports)
    return f'Probed {len(paths)} media files'


TIMESTAMP = re.compile(r'(?:(\d{2,}):)?(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(?:(\d{2,}):)?(\d{2}):(\d{2})[,.](\d{3})(.*)')


def subtitle(inputs, outputs, operation, options, stop):
    count = 0
    for path in files_under(inputs):
        if stop.is_set():
            raise RuntimeError('Worker stopping')
        if path.suffix.lower() not in ('.srt', '.vtt'):
            raise ValueError('Subtitle task supports SRT and VTT')
        raw = read_text(path, options).replace('\r\n', '\n').replace('\r', '\n')
        blocks = re.split(r'\n\s*\n', raw.strip())
        cues = []
        for block in blocks:
            lines = block.splitlines()
            for index, line in enumerate(lines):
                match = TIMESTAMP.fullmatch(line.strip())
                if match:
                    values = [int(v or 0) for v in match.groups()[:8]]
                    if any(values[i] > 59 for i in (1, 2, 5, 6)):
                        raise ValueError('Invalid subtitle minute/second value')
                    start = ((values[0] * 60 + values[1]) * 60 + values[2]) * 1000 + values[3]
                    end = ((values[4] * 60 + values[5]) * 60 + values[6]) * 1000 + values[7]
                    if end < start:
                        raise ValueError('Subtitle end precedes start')
                    cues.append((start, end, '\n'.join(lines[index + 1:]), match.group(9)))
                    break
                if '-->' in line:
                    raise ValueError('Unsupported timestamp; expected HH:MM:SS.mmm')
        if not cues:
            raise ValueError('No subtitle cues found: ' + path.name)
        vtt = operation == 'srt_to_vtt' or (operation == 'shift' and path.suffix.lower() == '.vtt')
        suffix = '.txt' if operation == 'text' else '.vtt' if vtt else '.srt'
        target = outputs / path.relative_to(inputs)
        target = target.with_name(target.name + suffix)
        if operation == 'text':
            result = '\n'.join(text for _, _, text, _ in cues) + '\n'
        else:
            offset = round(options.get('offset_seconds', 0) * 1000) if operation == 'shift' else 0
            rendered = []
            for number, (start, end, text, settings) in enumerate(cues, 1):
                start, end = max(0, start + offset), max(0, end + offset)
                def stamp(ms):
                    hours, rem = divmod(ms, 3600000)
                    minutes, rem = divmod(rem, 60000)
                    seconds, millis = divmod(rem, 1000)
                    return f'{hours:02}:{minutes:02}:{seconds:02}{"." if vtt else ","}{millis:03}'
                rendered.append(('' if vtt else str(number) + '\n') + f'{stamp(start)} --> {stamp(end)}' +
                                (settings if vtt else '') + '\n' + text)
            result = ('WEBVTT\n\n' if vtt else '') + '\n\n'.join(rendered) + '\n'
        write_text(target, result)
        count += len(cues)
    return f'Processed {count} subtitle cues'


def system_info(inputs, outputs, operation, options, stop):
    disk = shutil.disk_usage(outputs)
    report = {'platform': platform.system(), 'release': platform.release(), 'machine': platform.machine(),
              'python': platform.python_version(), 'cpu_count': os.cpu_count(),
              'disk_total_mb': disk.total // 1048576, 'disk_free_mb': disk.free // 1048576,
              'tools': {tool: bool(shutil.which(tool)) for tool in ('python', 'ffmpeg', 'ffprobe', 'git', 'node')}}
    write_json(outputs / 'device-report.json', report)
    return 'Device report generated'


HANDLERS = {'checksum': checksum, 'dedupe': dedupe, 'table': table, 'text': text_task, 'logs': logs,
            'archive': archive_task, 'image': image, 'media_info': media_info, 'subtitle': subtitle, 'system_info': system_info}


def execute_extra(kind, inputs, outputs, payload, stop):
    operation, options = validate_task(kind, payload)
    if not files_under(inputs) and not CATALOG[kind].get('optional_input'):
        raise ValueError('This task requires input files')
    summary = HANDLERS[kind](inputs, outputs, operation, options, stop)
    check_output(outputs)
    return summary
