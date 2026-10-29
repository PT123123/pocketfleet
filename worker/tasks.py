"""Task catalog shared by the desktop and the standalone Termux worker."""
from collections import Counter, defaultdict
import csv
import gzip
import hashlib
import io
import json
import os
import posixpath
from pathlib import Path, PurePosixPath
import platform
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
import zipfile
import xml.etree.ElementTree as ET

MAX_BYTES = 24 * 1024 * 1024
MAX_FILES = 1000
DEFAULT_COMPILE_TIMEOUT = 1800
MAX_COMPILE_TIMEOUT = 1800

# Operations, dependency and explanations come from one catalog on both ends.
CATALOG = {
    'organize': {'label': '文档分类与正文', 'operations': [], 'help': '按类型归档、提取正文，无需模型。'},
    'ffmpeg': {'label': '音视频转换', 'operations': ['audio', 'thumbnail', 'compress', 'split', 'normalize'], 'requires': 'ffmpeg', 'help': '提取音频、首帧、压缩、按时长切片、响度标准化。'},
    'agent': {'label': '文档 Agent', 'operations': [], 'requires': 'agent', 'optional_input': True, 'help': '使用手机上的模型配置理解文档并生成结果。'},
    'checksum': {'label': '文件校验', 'operations': ['sha256', 'sha512', 'verify'], 'help': '生成逐文件校验清单和内容重复组，或用已有清单核对文件。'},
    'dedupe': {'label': '文件去重', 'operations': ['copy_unique'], 'help': '按 SHA-256 保留唯一副本；不删除源文件。'},
    'table': {'label': '表格数据转换', 'operations': ['csv_to_json', 'json_to_csv', 'jsonl_to_json', 'merge_csv', 'xlsx_to_csv', 'xlsx_to_json'], 'help': 'CSV/TSV/JSON/JSONL/XLSX 转换、同列 CSV 合并。'},
    'text': {'label': '批量文本处理', 'operations': ['normalize', 'merge', 'split', 'stats', 'search'], 'help': '统一编码换行、合并、按行拆分、字数统计、关键词检索。参数 encoding、lines_per_file、query。'},
    'logs': {'label': '日志统计', 'operations': ['summary'], 'help': '统计日志级别、日期、重复错误；可选 encoding。'},
    'archive': {'label': '压缩与解压', 'operations': ['zip', 'tar_gz', 'extract'], 'help': '创建 ZIP/tar.gz，安全解压单个 ZIP/tar/tar.gz。'},
    'image': {'label': '批量图片处理', 'operations': ['resize', 'jpeg', 'png', 'webp'], 'requires': 'ffmpeg', 'help': '批量缩放、转 JPG/PNG/WebP。参数 width（默认 1280）。'},
    'media_info': {'label': '媒体信息', 'operations': ['probe'], 'requires': 'ffprobe', 'help': '批量读取时长、分辨率、编码和音轨信息。'},
    'subtitle': {'label': '字幕处理', 'operations': ['srt_to_vtt', 'vtt_to_srt', 'text', 'shift', 'ocr_video'], 'operation_requires': {'ocr_video': ['ffmpeg', 'tesseract']}, 'help': 'SRT/VTT 转换、提取正文、时间轴平移、视频画面字幕 OCR。'},
    'ocr': {'label': '扫描件 OCR', 'operations': ['recognize'], 'requires_all': ['tesseract', 'pdftoppm'], 'help': '识别图片与扫描 PDF，输出可搜索文本；需安装 Tesseract、Poppler 和语言包。'},
    'compile': {'label': '安卓原生编译', 'operations': ['c', 'cpp', 'rust', 'cmake', 'cargo'],
                'operation_requires': {'c': ['clang'], 'cpp': ['clang++'], 'rust': ['rustc'],
                                      'cmake': ['cmake', 'ninja', 'clang', 'clang++'],
                                      'cargo': ['cargo', 'rustc']},
                'available_requires_any_sets': [['clang'], ['clang++'], ['rustc'],
                                                ['cmake', 'ninja', 'clang', 'clang++'], ['cargo', 'rustc']],
                'help': '在 Termux 上编译 ARM64 本机程序：支持 C/C++ 源码、CMake 工程、单文件 Rust 和 Cargo 工程；项目编译可选 debug/release 与 60–1800 秒超时；只提交可信项目。'},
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
    if kind == 'compile' and 'timeout_seconds' in options and (
            type(options['timeout_seconds']) is not int or
            not 60 <= options['timeout_seconds'] <= MAX_COMPILE_TIMEOUT):
        raise ValueError(f'timeout_seconds must be an integer in 60..{MAX_COMPILE_TIMEOUT}')
    if kind == 'compile' and options.get('profile', 'debug') not in ('debug', 'release'):
        raise ValueError('profile must be debug or release')
    if options.get('encoding', 'utf-8-sig') not in ('utf-8', 'utf-8-sig', 'gb18030', 'utf-16', 'latin-1'):
        raise ValueError('Unsupported encoding')
    if 'delimiter' in options and options['delimiter'] not in (',', '\t', ';', '|'):
        raise ValueError('delimiter must be comma, tab, semicolon or pipe')
    for key, lower, upper in [('width', 16, 4096), ('lines_per_file', 1, 100000)]:
        if key in options and (type(options[key]) is not int or not lower <= options[key] <= upper):
            raise ValueError(f'{key} must be an integer in {lower}..{upper}')
    for key, lower, upper in [('segment_seconds', 1, 3600), ('sample_seconds', 1, 30)]:
        if key in options and (type(options[key]) is not int or not lower <= options[key] <= upper):
            raise ValueError(f'{key} must be an integer in {lower}..{upper}')
    if 'preset' in options and options['preset'] not in ('fast', 'balanced', 'small'):
        raise ValueError('preset must be fast, balanced or small')
    if 'hardware' in options and options['hardware'] not in ('auto', 'cpu', 'android'):
        raise ValueError('hardware must be auto, cpu or android')
    if 'language' in options and (not isinstance(options['language'], str) or
                                  not re.fullmatch(r'[a-z_]{2,16}(?:\+[a-z_]{2,16}){0,3}', options['language'])):
        raise ValueError('language must be a Tesseract language code')
    offset = options.get('offset_seconds', 0)
    if type(offset) not in (int, float) or not -86400 <= offset <= 86400:
        raise ValueError('offset_seconds must be in -86400..86400')
    if kind == 'text' and operation == 'search' and (not isinstance(options.get('query'), str) or not 1 <= len(options['query']) <= 200):
        raise ValueError('search requires options.query (1..200 characters)')
    return operation, options


def available_tasks(info):
    result = []
    for kind, spec in CATALOG.items():
        if spec.get('requires') and not info.get(spec['requires']):
            continue
        if not all(info.get(requirement) for requirement in spec.get('requires_all', [])):
            continue
        any_requirement_sets = spec.get('available_requires_any_sets', [])
        if any_requirement_sets and not any(
                all(info.get(requirement) for requirement in requirements)
                for requirements in any_requirement_sets):
            continue
        result.append(kind)
    return result


def requirements_for(kind, operation, options=None):
    if kind == 'ffmpeg' and operation == 'compress' and (options or {}).get('hardware') == 'android':
        return ['ffmpeg', 'mediacodec']
    return CATALOG[kind].get('operation_requires', {}).get(operation,
           ([CATALOG[kind]['requires']] if CATALOG[kind].get('requires') else []) + CATALOG[kind].get('requires_all', []))


def supports_per_file(kind, operation):
    return kind in ('ffmpeg', 'image', 'media_info', 'subtitle', 'ocr') or (kind == 'text' and operation != 'merge')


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
    if operation == 'verify':
        manifest_path = inputs / 'checksums.json'
        if not manifest_path.is_file():
            raise ValueError('verify requires checksums.json in the input folder')
        try:
            manifest = json.loads(manifest_path.read_text(encoding='utf-8-sig'))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise ValueError('Invalid checksums.json: ' + str(exc)) from exc
        if not isinstance(manifest, list):
            raise ValueError('checksums.json must contain an array')
        rows, expected = [], set()
        for item in manifest:
            if not isinstance(item, dict) or not isinstance(item.get('path'), str):
                raise ValueError('Invalid checksum entry')
            rel = item['path']
            parts = PurePosixPath(rel)
            algorithm = next((name for name in ('sha256', 'sha512') if isinstance(item.get(name), str)), None)
            if (not rel or parts.is_absolute() or '..' in parts.parts or '\\' in rel or ':' in rel
                    or parts.as_posix() != rel or not algorithm
                    or not re.fullmatch(r'[0-9a-f]{' + ('64' if algorithm == 'sha256' else '128') + r'}', item[algorithm])):
                raise ValueError('Invalid checksum entry: ' + rel[:200])
            if rel in expected:
                raise ValueError('Duplicate path in checksum manifest: ' + rel)
            expected.add(rel)
            path = inputs.joinpath(*parts.parts)
            if not path.is_file() or not path.resolve().is_relative_to(inputs.resolve()):
                rows.append({'path': rel, 'status': 'missing'})
                continue
            digest = hashlib.new(algorithm)
            with path.open('rb') as source:
                for chunk in iter(lambda: source.read(1024 * 1024), b''):
                    if stop.is_set():
                        raise RuntimeError('Worker stopping')
                    digest.update(chunk)
            rows.append({'path': rel, 'status': 'ok' if digest.hexdigest() == item[algorithm] else 'changed'})
        actual = {p.relative_to(inputs).as_posix() for p in files_under(inputs) if p != manifest_path}
        unlisted = sorted(actual - expected)
        report = {'manifest': 'checksums.json', 'checked': len(rows),
                  'ok': sum(row['status'] == 'ok' for row in rows),
                  'missing': [row['path'] for row in rows if row['status'] == 'missing'],
                  'changed': [row['path'] for row in rows if row['status'] == 'changed'],
                  'unlisted': unlisted}
        write_json(outputs / 'verification.json', report)
        return f"Verified {len(rows)} files: {report['ok']} ok, {len(report['missing'])} missing, {len(report['changed'])} changed, {len(unlisted)} unlisted"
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


def xlsx_sheets(path):
    """Read common XLSX cell values using only the Python standard library."""
    ns = {'m': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main',
          'r': 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'}
    with zipfile.ZipFile(path) as book:
        names = set(book.namelist())
        if sum(info.file_size for info in book.infolist()) > MAX_BYTES or len(book.infolist()) > 1000:
            raise ValueError('XLSX expanded content exceeds 1000 files / 24 MiB')
        workbook = ET.fromstring(book.read('xl/workbook.xml'))
        relroot = ET.fromstring(book.read('xl/_rels/workbook.xml.rels'))
        rels = {item.attrib['Id']: item.attrib['Target'] for item in relroot}
        shared = []
        if 'xl/sharedStrings.xml' in names:
            shared_root = ET.fromstring(book.read('xl/sharedStrings.xml'))
            shared = [''.join(node.itertext()) for node in shared_root.findall('m:si', ns)]
        for sheet in workbook.findall('m:sheets/m:sheet', ns):
            rel = sheet.attrib.get('{' + ns['r'] + '}id')
            target = rels.get(rel, '')
            member = target.lstrip('/') if target.startswith('/') else posixpath.normpath(posixpath.join('xl', target))
            if member not in names or not member.startswith('xl/worksheets/'):
                raise ValueError('Invalid XLSX worksheet relationship')
            xml = ET.fromstring(book.read(member))
            rows = []
            for row in xml.findall('.//m:sheetData/m:row', ns):
                if len(rows) >= 100001:
                    raise ValueError('XLSX table limit: 100000 rows plus header')
                values = {}
                for cell in row.findall('m:c', ns):
                    match = re.match(r'([A-Z]+)', cell.attrib.get('r', ''))
                    if not match:
                        continue
                    column = 0
                    for char in match.group(1):
                        column = column * 26 + ord(char) - 64
                    if column > 16384:
                        raise ValueError('XLSX column limit exceeded')
                    value = cell.find('m:v', ns)
                    inline = cell.find('m:is', ns)
                    raw = ''.join(inline.itertext()) if inline is not None else value.text if value is not None else ''
                    if cell.attrib.get('t') == 's' and raw:
                        raw = shared[int(raw)]
                    elif cell.attrib.get('t') == 'b':
                        raw = 'TRUE' if raw == '1' else 'FALSE'
                    values[column - 1] = raw
                rows.append([values.get(i, '') for i in range(max(values, default=-1) + 1)])
            yield sheet.attrib.get('name', 'Sheet'), rows


def unique_headers(values):
    headers, seen = [], set()
    for index, value in enumerate(values):
        base = str(value).strip() or f'column_{index + 1}'
        name, suffix = base, 2
        while name in seen:
            name, suffix = f'{base}_{suffix}', suffix + 1
        seen.add(name)
        headers.append(name)
    return headers


def table(inputs, outputs, operation, options, stop):
    paths = files_under(inputs)
    if operation in ('xlsx_to_csv', 'xlsx_to_json'):
        for path in paths:
            if stop.is_set():
                raise RuntimeError('Worker stopping')
            if path.suffix.lower() != '.xlsx':
                raise ValueError('XLSX conversion accepts .xlsx files only: ' + path.name)
            for sheet_name, rows in xlsx_sheets(path):
                if not rows:
                    continue
                width = max(map(len, rows), default=0)
                headers = unique_headers(rows[0] + [''] * (width - len(rows[0])))
                data = [dict(zip(headers, row + [''] * (width - len(row)))) for row in rows[1:]]
                safe_sheet = re.sub(r'[^\w.-]+', '_', sheet_name, flags=re.UNICODE).strip('._')[:80] or 'Sheet'
                target = outputs / path.relative_to(inputs).parent / f'{path.stem}_{safe_sheet}'
                if operation == 'xlsx_to_csv':
                    write_csv(target.with_suffix('.csv'), headers, data)
                else:
                    write_json(target.with_suffix('.json'), data)
                check_output(outputs)
        return f'Table {operation}: {len(paths)} workbooks'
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


def ocr_task(inputs, outputs, operation, options, stop):
    tesseract, pdftoppm = shutil.which('tesseract'), shutil.which('pdftoppm')
    if not tesseract or not pdftoppm:
        raise ValueError('OCR requires tesseract and pdftoppm (Termux packages: tesseract poppler)')
    language = options.get('language', 'eng+chi_sim')
    paths = files_under(inputs)
    if len(paths) > 100:
        raise ValueError('OCR batch limit: 100 files')
    for path in paths:
        if stop.is_set():
            raise RuntimeError('Worker stopping')
        extension = path.suffix.lower()
        target = outputs / path.relative_to(inputs).with_suffix('.txt')
        target.parent.mkdir(parents=True, exist_ok=True)
        images = []
        with tempfile.TemporaryDirectory(prefix='pocketfleet-ocr-') as temp:
            if extension == '.pdf':
                prefix = str(Path(temp) / 'page')
                result = subprocess.run([pdftoppm, '-f', '1', '-l', '30', '-scale-to', '2200', '-png', str(path), prefix],
                                        capture_output=True, timeout=120)
                if result.returncode:
                    raise ValueError('PDF rasterization failed: ' + result.stderr[-1000:].decode('utf-8', 'replace'))
                images = sorted(Path(temp).glob('page-*.png'))
                if not images:
                    raise ValueError('PDF contains no renderable pages: ' + path.name)
            elif extension in ('.jpg', '.jpeg', '.png', '.webp', '.bmp', '.tif', '.tiff'):
                images = [path]
            else:
                raise ValueError('OCR accepts PDF and common raster image files: ' + path.name)
            if len(images) > 30:
                raise ValueError('OCR limit: 30 pages per PDF')
            pages = []
            for image in images:
                if stop.is_set():
                    raise RuntimeError('Worker stopping')
                result = subprocess.run([tesseract, str(image), 'stdout', '-l', language, '--psm', '3'],
                                        capture_output=True, timeout=60)
                if result.returncode:
                    raise ValueError('Tesseract failed; check installed language data: ' +
                                     result.stderr[-1000:].decode('utf-8', 'replace'))
                pages.append(result.stdout.decode('utf-8', 'replace').strip())
            write_text(target, '\n\n'.join(pages) + '\n')
        check_output(outputs)
    return f'OCR recognized {len(paths)} files'


def video_subtitle_ocr(inputs, outputs, options, stop):
    ffmpeg, tesseract = shutil.which('ffmpeg'), shutil.which('tesseract')
    if not ffmpeg or not tesseract:
        raise ValueError('Video subtitle OCR requires ffmpeg and tesseract')
    paths = files_under(inputs)
    if len(paths) != 1:
        raise ValueError('Video subtitle OCR requires exactly one video')
    interval = options.get('sample_seconds', 2)
    language = options.get('language', 'eng+chi_sim')
    with tempfile.TemporaryDirectory(prefix='pocketfleet-subtitle-ocr-') as temp:
        pattern = str(Path(temp) / 'frame-%04d.jpg')
        result = subprocess.run([ffmpeg, '-nostdin', '-y', '-v', 'error', '-i', str(paths[0]), '-vf',
                                 f'fps=1/{interval},scale=1280:-2', '-frames:v', '120', pattern],
                                capture_output=True, timeout=600)
        if result.returncode:
            raise ValueError('Frame extraction failed: ' + result.stderr[-1000:].decode('utf-8', 'replace'))
        frames = sorted(Path(temp).glob('frame-*.jpg'))
        if not frames:
            raise ValueError('No video frames were extracted')
        cues = []
        for index, frame in enumerate(frames):
            if stop.is_set():
                raise RuntimeError('Worker stopping')
            result = subprocess.run([tesseract, str(frame), 'stdout', '-l', language, '--psm', '6'],
                                    capture_output=True, timeout=30)
            if result.returncode:
                raise ValueError('Tesseract failed; check installed language data')
            text = ' '.join(result.stdout.decode('utf-8', 'replace').split())
            if text and (not cues or text.casefold() != cues[-1][2].casefold()):
                start = index * interval * 1000
                end = (index + 1) * interval * 1000
                cues.append((start, end, text))
        def stamp(ms):
            hours, rem = divmod(ms, 3600000)
            minutes, rem = divmod(rem, 60000)
            seconds, millis = divmod(rem, 1000)
            return f'{hours:02}:{minutes:02}:{seconds:02},{millis:03}'
        rendered = [f'{i}\n{stamp(start)} --> {stamp(end)}\n{text}'
                    for i, (start, end, text) in enumerate(cues, 1)]
        write_text(outputs / 'video-ocr.srt', '\n\n'.join(rendered) + ('\n' if rendered else ''))
    return f'OCR sampled {len(frames)} frames and produced {len(cues)} subtitle cues'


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
                    raise RuntimeError('Tool execution timed out')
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


def compile_native(inputs, outputs, operation, options, stop):
    timeout = (options or {}).get('timeout_seconds', DEFAULT_COMPILE_TIMEOUT)
    profile = (options or {}).get('profile', 'debug')
    if operation in ('cmake', 'cargo'):
        return compile_project(inputs, outputs, operation, stop, timeout, profile)
    sources_by_language = {
        'c': {'.c'},
        'cpp': {'.cc', '.cpp', '.cxx', '.c++'},
        'rust': {'.rs'},
    }
    header_extensions = {'.h', '.hh', '.hpp', '.hxx', '.inc'}
    source_extensions = sources_by_language[operation]
    paths = files_under(inputs)
    sources = [path for path in paths if path.suffix.lower() in source_extensions]
    unsupported = [path for path in paths
                   if path.suffix.lower() not in source_extensions and
                   not (operation != 'rust' and path.suffix.lower() in header_extensions)]
    if unsupported:
        raise ValueError('Unsupported input for ' + operation + ' compile: ' + unsupported[0].name)
    if not sources:
        raise ValueError('No .' + operation + ' source files were provided')
    if operation == 'rust' and len(sources) != 1:
        raise ValueError('Termux Rust compile accepts one .rs file; Cargo projects are not supported yet')
    if len(sources) > 32:
        raise ValueError('Compile source limit: 32 files')

    compiler_name = {'c': 'clang', 'cpp': 'clang++', 'rust': 'rustc'}[operation]
    compiler = shutil.which(compiler_name)
    if not compiler:
        raise ValueError(compiler_name + ' is missing on this Termux node; install it with pkg install ' +
                         ('rust' if operation == 'rust' else 'clang'))
    artifact = outputs / 'program'
    if operation == 'c':
        command = [compiler, '-O0', '-I', str(inputs), '-o', str(artifact)]
    elif operation == 'cpp':
        command = [compiler, '-std=c++17', '-O0', '-I', str(inputs), '-o', str(artifact)]
    else:
        command = [compiler, '--edition=2021', '-C', 'opt-level=0', '-o', str(artifact)]
    command.extend(str(path) for path in sources)
    run_process(command, outputs / 'build.log', stop, timeout=timeout)
    artifact.chmod(0o700)
    return f'Compiled {len(sources)} {operation} source file(s) for {platform.machine()} Termux; artifact: program'


def compile_project(inputs, outputs, operation, stop, timeout, profile='debug'):
    started = time.monotonic()
    build_root = outputs / '.build'
    artifacts = outputs / 'artifacts'
    artifacts.mkdir()
    if operation == 'cmake':
        if not (inputs / 'CMakeLists.txt').is_file():
            raise ValueError('CMake compile requires a root CMakeLists.txt')
        cmake, ninja = shutil.which('cmake'), shutil.which('ninja')
        if not cmake or not ninja:
            raise ValueError('CMake Android compile requires cmake and ninja; install them with pkg install cmake ninja')
        clang, clangxx = shutil.which('clang'), shutil.which('clang++')
        if not clang or not clangxx:
            raise ValueError('CMake Android compile requires clang; install it with pkg install clang')
        configure = [cmake, '-S', str(inputs), '-B', str(build_root), '-G', 'Ninja',
                     '-DCMAKE_BUILD_TYPE=' + profile.capitalize(), '-DCMAKE_RUNTIME_OUTPUT_DIRECTORY=' + str(artifacts),
                     '-DCMAKE_LIBRARY_OUTPUT_DIRECTORY=' + str(artifacts),
                     '-DCMAKE_ARCHIVE_OUTPUT_DIRECTORY=' + str(artifacts)]
        try:
            run_process(configure, outputs / 'configure.log', stop, timeout=timeout)
            remaining = timeout - int(time.monotonic() - started)
            if remaining <= 0:
                raise RuntimeError('Tool execution timed out')
            run_process([cmake, '--build', str(build_root), '--parallel', '2'],
                        outputs / 'build.log', stop, timeout=remaining)
        finally:
            shutil.rmtree(build_root, ignore_errors=True)
        built = [path.name for path in artifacts.iterdir() if path.is_file()]
    else:
        manifest = inputs / 'Cargo.toml'
        if not manifest.is_file():
            raise ValueError('Cargo compile requires a root Cargo.toml')
        cargo = shutil.which('cargo')
        if not cargo:
            raise ValueError('cargo is missing on this Termux node; install it with pkg install rust')
        try:
            build_args = [cargo, 'build', '--manifest-path', str(manifest), '--target-dir', str(build_root)]
            if profile == 'release':
                build_args.append('--release')
            run_process(build_args,
                        outputs / 'build.log', stop, timeout=timeout)
            target = build_root / profile
            metadata_log = outputs / 'metadata.log'
            run_process([cargo, 'metadata', '--format-version', '1', '--no-deps',
                         '--manifest-path', str(manifest)], metadata_log, stop, timeout=60)
            metadata = json.loads(metadata_log.read_text(encoding='utf-8'))
            root_package = next((package for package in metadata.get('packages', [])
                                 if Path(package.get('manifest_path', '')).resolve() == manifest.resolve()), None)
            if root_package is None:
                raise ValueError('Cargo metadata did not identify the root package')
            for cargo_target in root_package.get('targets', []):
                kinds = set(cargo_target.get('kind', []))
                name = cargo_target.get('name', '')
                candidates = []
                if 'bin' in kinds:
                    candidates.extend((target / name, target / (name + '.exe')))
                if kinds & {'lib', 'rlib', 'dylib', 'cdylib', 'staticlib'}:
                    candidates.extend(target / ('lib' + name + suffix)
                                      for suffix in ('.rlib', '.so', '.a', '.dylib', '.dll'))
                for path in candidates:
                    if path.is_file():
                        shutil.copy2(path, artifacts / path.name)
                        break
        finally:
            shutil.rmtree(build_root, ignore_errors=True)
        built = [path.name for path in artifacts.iterdir() if path.is_file()]
    if not built:
        raise ValueError('Build completed but produced no downloadable executable or library')
    return f'Built {operation} project for {platform.machine()} Termux; artifacts: {", ".join(sorted(built)[:20])}'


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
              'tools': {tool: bool(shutil.which(tool)) for tool in
                        ('python', 'clang', 'clang++', 'rustc', 'cargo', 'cmake', 'make', 'ffmpeg',
                         'ffprobe', 'pdftotext', 'pdftoppm', 'tesseract', 'git', 'node')}}
    write_json(outputs / 'device-report.json', report)
    return 'Device report generated'


HANDLERS = {'checksum': checksum, 'dedupe': dedupe, 'table': table, 'text': text_task, 'logs': logs,
            'archive': archive_task, 'image': image, 'media_info': media_info, 'subtitle': subtitle,
            'compile': compile_native, 'system_info': system_info}


def execute_extra(kind, inputs, outputs, payload, stop):
    operation, options = validate_task(kind, payload)
    if not files_under(inputs) and not CATALOG[kind].get('optional_input'):
        raise ValueError('This task requires input files')
    if kind == 'ocr':
        summary = ocr_task(inputs, outputs, operation, options, stop)
    elif kind == 'subtitle' and operation == 'ocr_video':
        summary = video_subtitle_ocr(inputs, outputs, options, stop)
    else:
        summary = HANDLERS[kind](inputs, outputs, operation, options, stop)
    check_output(outputs)
    return summary
