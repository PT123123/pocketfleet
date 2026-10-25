import base64
import csv
import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
import wave
import zipfile
from unittest.mock import patch

from pc.client import Client, pack_input, submit_task
from pc.server import Store, make_server
from worker.tasks import CATALOG, validate_task
from worker.worker import Worker


class TaskTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / 'server')
        self.server = make_server('127.0.0.1', 0, self.store)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f'http://127.0.0.1:{self.server.server_port}'
        self.client = Client(self.url, self.store.token)
        self.worker = Worker({'id': 'new-phone', 'name': 'test', 'server': self.url, 'token': self.store.token}, self.root / 'phone')
        self.sequence = 0

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.store.db.close()
        self.tmp.cleanup()

    def run_task(self, kind, files=None, operation=None, options=None, expected='done'):
        self.sequence += 1
        source = self.root / f'input-{self.sequence}'
        source.mkdir()
        for name, content in (files or {}).items():
            path = source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content.encode('utf-8') if isinstance(content, str) else content)
        job = self.client.request('/api/jobs', {'kind': kind, 'payload': {
            'operation': operation, 'options': options or {}, 'archive': pack_input(source)}})
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            self.worker.tick()
            if self.worker.thread:
                self.worker.thread.join(timeout=0.1)
            result = self.client.request('/api/jobs/' + job['id'])
            if result['state'] in ('done', 'failed'):
                self.assertEqual(result['state'], expected, result.get('result'))
                if expected == 'failed':
                    return result['result']
                with zipfile.ZipFile(io.BytesIO(base64.b64decode(result['result']['archive']))) as archive:
                    return {name: archive.read(name) for name in archive.namelist()}
        self.fail('Task did not complete')

    def test_checksum_both_hashes_and_duplicate_groups(self):
        for operation in ('sha256', 'sha512'):
            with self.subTest(operation=operation):
                result = self.run_task('checksum', {'a.txt': '你好', 'sub/b.txt': '你好', 'c': 'different'}, operation)
                rows = json.loads(result['checksums.json'])
                self.assertEqual(rows[0][operation], hashlib.new(operation, '你好'.encode()).hexdigest())
                self.assertEqual(json.loads(result['duplicates.json']), [['a.txt', 'sub/b.txt']])
                self.assertIn('a.txt'.encode(), result[operation + 'sums.txt'])

    def test_checksum_verify_reports_changes_and_missing_paths(self):
        generated = self.run_task('checksum', {'ok.txt': 'same', 'changed.txt': 'old', 'missing.txt': 'gone'}, 'sha512')
        result = self.run_task('checksum', {'checksums.json': generated['checksums.json'],
                                            'ok.txt': 'same', 'changed.txt': 'new', 'extra.txt': 'new'}, 'verify')
        report = json.loads(result['verification.json'])
        self.assertEqual(report['ok'], 1)
        self.assertEqual(report['changed'], ['changed.txt'])
        self.assertEqual(report['missing'], ['missing.txt'])
        self.assertEqual(report['unlisted'], ['extra.txt'])

    def test_xlsx_workbook_conversion_multiple_sheets_shared_strings_and_blanks(self):
        source = io.BytesIO()
        with zipfile.ZipFile(source, 'w') as book:
            book.writestr('xl/workbook.xml', '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="一览" sheetId="1" r:id="rId1"/><sheet name="Second" sheetId="2" r:id="rId2"/></sheets></workbook>')
            book.writestr('xl/_rels/workbook.xml.rels', '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Target="worksheets/sheet1.xml"/><Relationship Id="rId2" Target="worksheets/sheet2.xml"/></Relationships>')
            book.writestr('xl/sharedStrings.xml', '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><si><t>姓名</t></si><si><t>城市</t></si><si><t>林</t></si><si><t>杭州</t></si></sst>')
            book.writestr('xl/worksheets/sheet1.xml', '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c r="A1" t="s"><v>0</v></c><c r="C1" t="s"><v>1</v></c></row><row r="2"><c r="A2" t="s"><v>2</v></c><c r="C2" t="s"><v>3</v></c></row></sheetData></worksheet>')
            book.writestr('xl/worksheets/sheet2.xml', '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>value</t></is></c></row><row r="2"><c r="A2"><v>12</v></c></row></sheetData></worksheet>')
        result = self.run_task('table', {'report.xlsx': source.getvalue()}, 'xlsx_to_json')
        self.assertEqual(json.loads(result['report_一览.json']), [{'姓名': '林', 'column_2': '', '城市': '杭州'}])
        self.assertEqual(json.loads(result['report_Second.json']), [{'value': '12'}])

    def test_ocr_image_and_pdf_with_mocked_termux_tools(self):
        from worker.tasks import ocr_task
        source = self.root / 'ocr'
        source.mkdir()
        image_path, pdf_path = source / 'page.jpg', source / 'scan.pdf'
        image_path.write_bytes(b'not used by mocked binaries')
        pdf_path.write_bytes(b'not used by mocked binaries')
        output = self.root / 'ocr-output'
        output.mkdir()
        def fake_run(command, **kwargs):
            if command[0] == 'pdftoppm':
                Path(command[-1] + '-01.png').write_bytes(b'page')
                return subprocess.CompletedProcess(command, 0, b'', b'')
            return subprocess.CompletedProcess(command, 0, '中文识别'.encode(), b'')
        with patch('worker.tasks.shutil.which', side_effect=lambda name: name), \
             patch('worker.tasks.subprocess.run', side_effect=fake_run):
            ocr_task(source, output, 'recognize', {'language': 'chi_sim'}, threading.Event())
        self.assertIn('中文识别', (output / 'page.txt').read_text(encoding='utf-8'))
        self.assertIn('中文识别', (output / 'scan.txt').read_text(encoding='utf-8'))

    def test_video_subtitle_ocr_samples_frames_and_writes_srt(self):
        from worker.tasks import video_subtitle_ocr
        source = self.root / 'video'
        source.mkdir()
        (source / 'clip.mp4').write_bytes(b'video')
        output = self.root / 'video-output'
        output.mkdir()
        def fake_run(command, **kwargs):
            if command[0] == 'ffmpeg':
                Path(command[-1].replace('%04d', '0001')).write_bytes(b'frame')
            return subprocess.CompletedProcess(command, 0, b'hello subtitle\n', b'')
        with patch('worker.tasks.shutil.which', side_effect=lambda name: name), \
             patch('worker.tasks.subprocess.run', side_effect=fake_run):
            video_subtitle_ocr(source, output, {'sample_seconds': 5, 'language': 'eng'}, threading.Event())
        content = (output / 'video-ocr.srt').read_text(encoding='utf-8')
        self.assertIn('00:00:00,000 --> 00:00:05,000', content)
        self.assertIn('hello subtitle', content)

    def test_dedupe_keeps_unique_content_and_preserves_input(self):
        result = self.run_task('dedupe', {'a.txt': 'same', 'b.txt': 'same', 'sub/c.txt': 'other'})
        self.assertEqual(result['unique/a.txt'], b'same')
        self.assertEqual(result['unique/sub/c.txt'], b'other')
        self.assertNotIn('unique/b.txt', result)
        report = json.loads(result['dedupe-report.json'])
        self.assertTrue(next(r for r in report if r['path'] == 'b.txt')['duplicate'])
        self.assertEqual((self.root / 'input-1' / 'b.txt').read_text(), 'same')

    def test_table_all_operations_and_chinese_encoding(self):
        result = self.run_task('table', {'a.csv': '姓名,数量\n小王,2\n', 'sub/b.tsv': '姓名\t数量\n小李\t3\n'}, 'csv_to_json')
        self.assertEqual(json.loads(result['a.csv.json']), [{'姓名': '小王', '数量': '2'}])
        self.assertEqual(json.loads(result['sub/b.tsv.json'])[0]['姓名'], '小李')
        result = self.run_task('table', {'a.json': '[{"name":"中文","nested":{"ok":true}},{"extra":2}]'}, 'json_to_csv')
        rows = list(csv.DictReader(io.StringIO(result['a.json.csv'].decode('utf-8-sig'))))
        self.assertEqual(rows[0]['name'], '中文')
        self.assertEqual(json.loads(rows[0]['nested']), {'ok': True})
        result = self.run_task('table', {'a.jsonl': '{"id":1}\n\n{"id":2}\n'}, 'jsonl_to_json')
        self.assertEqual(json.loads(result['a.jsonl.json']), [{'id': 1}, {'id': 2}])
        result = self.run_task('table', {'a.csv': 'name,n\na,1\n', 'b.csv': 'n,name\n2,b\n'}, 'merge_csv')
        rows = list(csv.DictReader(io.StringIO(result['merged.csv'].decode('utf-8-sig'))))
        self.assertEqual(rows, [{'name': 'a', 'n': '1'}, {'name': 'b', 'n': '2'}])
        result = self.run_task('table', {'old.csv': '姓名;数量\n小王;2\n'.encode('gb18030')}, 'csv_to_json',
                               {'encoding': 'gb18030', 'delimiter': ';'})
        self.assertEqual(json.loads(result['old.csv.json'])[0]['姓名'], '小王')
        failed = self.run_task('table', {'bad.csv': 'a,a\n1,2\n'}, 'csv_to_json', expected='failed')
        self.assertIn('headers', failed['error'])

    def test_text_all_operations(self):
        result = self.run_task('text', {'a.txt': '中文\r\nHello\rWorld'.encode('gb18030')}, 'normalize', {'encoding': 'gb18030'})
        self.assertEqual(result['a.txt'].decode(), '中文\nHello\nWorld')
        result = self.run_task('text', {'a.txt': 'first', 'sub/b.txt': '第二'}, 'merge')
        self.assertIn('sub/b.txt', result['merged.txt'].decode())
        self.assertIn('第二', result['merged.txt'].decode())
        result = self.run_task('text', {'a.txt': '1\n2\n3\n'}, 'split', {'lines_per_file': 2})
        self.assertEqual(result['a.txt/part-0001.txt'], b'1\n2\n')
        self.assertEqual(result['a.txt/part-0002.txt'], b'3\n')
        result = self.run_task('text', {'a.txt': '中文 test\nsecond line'}, 'stats')
        stats = json.loads(result['text-stats.json'])[0]
        self.assertEqual((stats['lines'], stats['cjk_characters'], stats['words']), (2, 2, 4))
        result = self.run_task('text', {'a.txt': 'skip\nTODO 中文\ntodo next'}, 'search', {'query': 'todo'})
        self.assertEqual([r['line'] for r in json.loads(result['matches.json'])], [2, 3])

    def test_logs_levels_dates_and_repeated_errors(self):
        result = self.run_task('logs', {'run.log': '2026-10-24 INFO started\n2026-10-24 ERROR timeout\n'
                                '2026-10-25 ERROR timeout\nWARNING slow\nother\n'})
        report = json.loads(result['log-summary.json'])
        self.assertEqual(report['lines'], 5)
        self.assertEqual(report['levels'], {'INFO': 1, 'ERROR': 2, 'WARN': 1, 'UNKNOWN': 1})
        self.assertEqual(report['dates']['2026-10-24'], 2)
        self.assertEqual(report['top_errors'][0], {'message': 'timeout', 'count': 2})

    def test_archive_formats_round_trip(self):
        for operation, filename in [('zip', 'bundle.zip'), ('tar_gz', 'bundle.tar.gz')]:
            with self.subTest(operation=operation):
                result = self.run_task('archive', {'a.txt': '中文', 'sub/b.bin': b'\x00\x01'}, operation)
                extracted = self.run_task('archive', {filename: result[filename]}, 'extract')
                self.assertEqual(extracted, {'extracted/a.txt': '中文'.encode(), 'extracted/sub/b.bin': b'\x00\x01'})

    def test_nested_archives_reject_traversal_links_and_bombs(self):
        for name, link in [('../escape', False), ('link', True)]:
            buffer = io.BytesIO()
            with tarfile.open(fileobj=buffer, mode='w:gz') as archive:
                info = tarfile.TarInfo(name)
                if link:
                    info.type, info.linkname = tarfile.SYMTYPE, '/etc/passwd'
                    archive.addfile(info)
                else:
                    info.size = 1
                    archive.addfile(info, io.BytesIO(b'x'))
            failed = self.run_task('archive', {'bad.tar.gz': buffer.getvalue()}, 'extract', expected='failed')
            self.assertTrue('Unsafe' in failed['error'] or 'forbidden' in failed['error'])
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
            archive.writestr('huge.txt', b'x' * (25 * 1024 * 1024))
        failed = self.run_task('archive', {'bomb.zip': buffer.getvalue()}, 'extract', expected='failed')
        self.assertIn('limits', failed['error'])

    def test_subtitles_conversions_shift_and_plain_text(self):
        srt = '1\n00:00:01,500 --> 00:00:03,000\n你好\n\n2\n00:00:04,000 --> 00:00:05,000\nsecond\n'
        result = self.run_task('subtitle', {'a.srt': srt}, 'srt_to_vtt')
        self.assertTrue(result['a.srt.vtt'].startswith(b'WEBVTT'))
        self.assertIn(b'00:00:01.500 --> 00:00:03.000', result['a.srt.vtt'])
        result = self.run_task('subtitle', {'a.vtt': 'WEBVTT\n\n00:01.500 --> 00:03.000 align:start\nhello\n'}, 'vtt_to_srt')
        self.assertIn(b'1\n00:00:01,500 --> 00:00:03,000\nhello', result['a.vtt.srt'])
        self.assertNotIn(b'align', result['a.vtt.srt'])
        result = self.run_task('subtitle', {'a.srt': srt}, 'shift', {'offset_seconds': -2})
        self.assertIn(b'00:00:00,000 --> 00:00:01,000', result['a.srt.srt'])
        result = self.run_task('subtitle', {'a.srt': srt}, 'text')
        self.assertEqual(result['a.srt.txt'].decode(), '你好\nsecond\n')

    def test_device_report_no_input_or_credentials(self):
        result = self.run_task('system_info')
        report = json.loads(result['device-report.json'])
        self.assertEqual(report['python'], '.'.join(map(str, sys.version_info[:3])))
        self.assertGreater(report['disk_free_mb'], 0)
        self.assertNotIn(self.store.token.encode(), result['device-report.json'])

    @unittest.skipUnless(shutil.which('ffmpeg'), 'ffmpeg required')
    def test_real_images_all_operations(self):
        # Plain PPM generated without an image library, then converted to PNG by ffmpeg.
        ppm = self.root / 'input.ppm'
        ppm.write_bytes(b'P6\n32 24\n255\n' + bytes([255, 100, 0]) * 32 * 24)
        png = self.root / 'input.png'
        subprocess.run([shutil.which('ffmpeg'), '-y', '-v', 'error', '-i', str(ppm), str(png)], check=True, timeout=10)
        for operation, suffix in [('resize', 'jpg'), ('jpeg', 'jpg'), ('png', 'png'), ('webp', 'webp')]:
            with self.subTest(operation=operation):
                result = self.run_task('image', {'sub/pic.png': png.read_bytes()}, operation, {'width': 16})
                output = self.root / ('result.' + suffix)
                output.write_bytes(result['sub/pic.png.' + suffix])
                subprocess.run([shutil.which('ffmpeg'), '-v', 'error', '-i', str(output), '-f', 'null', '-'], check=True, timeout=10)
                if operation == 'resize' and shutil.which('ffprobe'):
                    probe = subprocess.check_output([shutil.which('ffprobe'), '-v', 'error', '-show_entries',
                                                     'stream=width,height', '-of', 'json', str(output)], timeout=10)
                    self.assertEqual(json.loads(probe)['streams'][0], {'width': 16, 'height': 12})

    @unittest.skipUnless(shutil.which('ffprobe'), 'ffprobe required')
    def test_real_media_info(self):
        buffer = io.BytesIO()
        with wave.open(buffer, 'wb') as stream:
            stream.setparams((1, 2, 8000, 0, 'NONE', 'not compressed'))
            stream.writeframes(b'\x00\x00' * 800)
        result = self.run_task('media_info', {'a.wav': buffer.getvalue()})
        report = json.loads(result['media-info.json'])[0]
        self.assertEqual(report['path'], 'a.wav')
        self.assertEqual(report['streams'][0]['sample_rate'], '8000')
        self.assertNotIn('filename', report['format'])

    def test_catalog_validation_and_old_worker_compatibility(self):
        self.assertEqual(len(self.client.request('/api/catalog')), 14)
        job = self.store.submit({'kind': 'checksum'})
        self.assertIsNone(self.store.poll({'id': 'old-worker'})['job'])
        self.assertEqual(self.store.poll({'id': 'new-worker', 'info': {'tasks': ['checksum']}})['job']['id'], job['id'])
        for kind, payload in [('image', {'options': {'width': 0}}), ('text', {'operation': 'search'}),
                              ('text', {'options': {'encoding': 'unknown'}}), ('subtitle', {'options': {'offset_seconds': float('inf')}}),
                              ('archive', {'operation': 'shell'}), ('table', {'options': []}),
                              ('ffmpeg', {'operation': 'split', 'options': {'segment_seconds': 0}}),
                              ('ffmpeg', {'operation': 'compress', 'options': {'preset': 'insane'}}),
                              ('ocr', {'operation': 'recognize', 'options': {'language': ';rm -rf'}})]:
            with self.subTest(kind=kind, payload=payload), self.assertRaises(ValueError):
                validate_task(kind, payload)
        result = subprocess.run([sys.executable, '-m', 'pc.client', 'catalog'], capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        # Chinese terminal encoding is environment-dependent; verify the ASCII task names.
        self.assertIn(b'checksum', result.stdout)

    def test_per_file_distribution_across_two_phones_and_manifest(self):
        source = self.root / 'batch'
        (source / 'sub').mkdir(parents=True)
        (source / 'a.txt').write_text('first\nsecond', encoding='utf-8')
        (source / 'sub' / 'b.txt').write_text('other', encoding='utf-8')
        # Batch manifests are local output; keep this test entirely in its temp directory.
        import os
        original = os.getcwd()
        os.chdir(self.root)
        try:
            submitted = submit_task(self.client, 'text', source, operation='stats', per_file=True)
        finally:
            os.chdir(original)
        self.assertEqual([job['input'] for job in submitted['jobs']], ['a.txt', 'sub/b.txt'])
        self.assertEqual(json.loads(Path(submitted['manifest']).read_text(encoding='utf-8')), submitted)
        second = Worker({'id': 'second-phone', 'server': self.url, 'token': self.store.token}, self.root / 'phone2')
        self.worker.tick()
        second.tick()
        owners = {self.store.jobs(job['id'])[0]['device'] for job in submitted['jobs']}
        self.assertEqual(owners, {'new-phone', 'second-phone'})
        for worker in (self.worker, second):
            worker.thread.join(timeout=5)
            worker.tick()
        self.assertTrue(all(self.store.jobs(job['id'])[0]['state'] == 'done' for job in submitted['jobs']))
        with self.assertRaises(ValueError):
            submit_task(self.client, 'dedupe', source, per_file=True)

    def test_cli_options_file_submission(self):
        source = self.root / 'note.txt'
        source.write_text('find hello', encoding='utf-8')
        options = self.root / 'options.json'
        options.write_text('{"query":"hello"}', encoding='utf-8')
        response = subprocess.run([sys.executable, '-m', 'pc.client', '--url', self.url,
                    '--token-file', str(self.root / 'server' / 'token.txt'), 'submit', 'text',
                    '--operation', 'search', '--input', str(source), '--options-file', str(options)],
                    capture_output=True, text=True, timeout=10)
        self.assertEqual(response.returncode, 0, response.stderr)
        job = json.loads(response.stdout)
        self.assertEqual(self.store.jobs(job['id'])[0]['kind'], 'text')


if __name__ == '__main__':
    unittest.main()
