import base64
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from pc.client import Client, pack_input, save_result
from pc.server import Store, make_server
from worker.worker import Worker, agent_tool, execute, unpack


class FleetTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / 'server')
        self.server = make_server('127.0.0.1', 0, self.store)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f'http://127.0.0.1:{self.server.server_port}'
        self.client = Client(self.url, self.store.token)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.store.db.close()
        self.tmp.cleanup()

    def worker(self, identity='phone-1', **extra):
        return Worker({'id': identity, 'name': identity, 'server': self.url, 'token': self.store.token, **extra}, self.root / identity)

    def wait_result(self, worker, job):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            worker.tick()
            result = self.client.request('/api/jobs/' + job['id'])
            if result['state'] in ('done', 'failed'):
                return result
            time.sleep(0.02)
        self.fail('Worker did not complete within test deadline')

    def test_auth_and_unknown_routes(self):
        with self.assertRaises(RuntimeError) as error:
            Client(self.url, 'wrong').request('/api/jobs')
        self.assertIn('Invalid token', str(error.exception))
        with self.assertRaises(RuntimeError):
            self.client.request('/api/jobs/missing')
        with self.assertRaises(RuntimeError):
            self.client.request('/api/jobs', {'kind': 'shell'})

    def test_cli_can_inspect_a_queued_job(self):
        job = self.store.submit({'kind': 'organize'})
        result = subprocess.run([sys.executable, '-m', 'pc.client', '--url', self.url,
                                 '--token-file', str(self.root / 'server' / 'token.txt'),
                                 'result', job['id']], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['state'], 'queued')

    def test_document_round_trip_and_durable_queue(self):
        source = self.root / 'input'
        (source / 'sub').mkdir(parents=True)
        (source / 'note.md').write_text('# 周会\n整理部署清单。', encoding='utf-8')
        (source / 'sub' / 'note.md').write_text('同名文件不可覆盖。', encoding='utf-8')
        (source / 'data.json').write_text('{"ok":true}', encoding='utf-8')
        job = self.client.request('/api/jobs', {'kind': 'organize', 'target': 'phone-1',
                                               'payload': {'archive': pack_input(source)}})
        other = self.worker('phone-2')
        other.tick()
        self.assertIsNone(other.busy)
        result = self.wait_result(self.worker(), job)
        self.assertEqual(result['state'], 'done', result)
        output = self.root / 'result.zip'
        save_result(result, output)
        with zipfile.ZipFile(output) as archive:
            self.assertIn('organized/documents/note.md', archive.namelist())
            self.assertIn('organized/documents/sub/note.md', archive.namelist())
            self.assertIn('周会', archive.read('documents.md').decode('utf-8'))
        with self.assertRaises(ValueError):
            save_result(result, output)
        listed = self.client.request('/api/jobs')
        self.assertNotIn('archive', listed[0]['result'])
        reopened = Store(self.root / 'server')
        self.assertEqual(reopened.jobs(job['id'])[0]['state'], 'done')
        self.assertEqual(reopened.token, self.store.token)
        reopened.db.close()

    def test_claim_is_exclusive_and_capabilities_checked(self):
        job = self.store.submit({'kind': 'organize'})
        with ThreadPoolExecutor(max_workers=8) as pool:
            claimed = list(pool.map(lambda n: self.store.poll({'id': 'device-' + str(n)})['job'], range(8)))
        self.assertEqual(sum(item is not None for item in claimed), 1)
        claimed_id = next(d['id'] for d in self.store.devices() if self.store.jobs(job['id'])[0]['device'] == d['id'])
        self.store.submit({'kind': 'organize'})
        self.assertIsNone(self.store.poll({'id': claimed_id})['job'])
        media = self.store.submit({'kind': 'ffmpeg', 'target': 'media'})
        # Another organize task is available first; claim it, complete it, then test media filtering.
        claimed = self.store.poll({'id': 'media'})['job']
        self.store.complete({'id': 'media', 'job': claimed['id'], 'ok': True})
        self.assertIsNone(self.store.poll({'id': 'media', 'info': {'ffmpeg': False}})['job'])
        self.assertEqual(self.store.poll({'id': 'media', 'info': {'ffmpeg': True}})['job']['id'], media['id'])

    def test_lease_loss_is_failed_not_requeued(self):
        job = self.store.submit({'kind': 'organize'})
        self.store.poll({'id': 'one'})
        with self.store.lock:
            self.store.db.execute('UPDATE jobs SET updated=? WHERE id=?', (time.time() - 200, job['id']))
            self.store.db.commit()
        self.assertIsNone(self.store.poll({'id': 'two'})['job'])
        self.assertEqual(self.store.jobs(job['id'])[0]['state'], 'failed')

    def test_completion_retry_and_restart_recovery(self):
        job = self.store.submit({'kind': 'organize'})
        self.store.poll({'id': 'phone-1'})
        home = self.root / 'phone-1'
        home.mkdir()
        (home / 'active-job.json').write_text(json.dumps({'id': job['id']}), encoding='utf-8')
        worker = self.worker()
        worker.tick()
        result = self.store.jobs(job['id'])[0]
        self.assertEqual(result['state'], 'failed')
        self.assertIn('restarted', result['result']['error'])
        duplicate = self.store.complete({'id': 'phone-1', 'job': job['id'], 'ok': True})
        self.assertFalse(duplicate['accepted'])
        self.assertEqual(self.store.jobs(job['id'])[0]['state'], 'failed')

    def test_archive_and_agent_path_boundaries(self):
        for unsafe in ['../escape', '/absolute', 'C:/escape', 'sub\\..\\..\\escape']:
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, 'w') as archive:
                info = zipfile.ZipInfo('placeholder')
                info.filename = unsafe
                archive.writestr(info, 'bad')
            with self.assertRaises(ValueError, msg=unsafe):
                unpack(base64.b64encode(buffer.getvalue()).decode(), self.root / 'unpacked')
        workspace = self.root / 'task'
        (workspace / 'output').mkdir(parents=True)
        for unsafe in ['../secret', '/secret', 'input/overwrite.md', 'output/../../escape']:
            with self.assertRaises(ValueError, msg=unsafe):
                agent_tool(workspace, 'write_text', {'path': unsafe, 'text': 'bad'})
        with self.assertRaises(ValueError):
            execute({'id': '../../escape', 'kind': 'organize'}, self.root, {})

    def test_agent_tool_loop_against_mock_model(self):
        seen = []
        class Model(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass
            def do_POST(self):
                seen.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
                turn = len(seen)
                calls = {
                    1: ('list_files', {}),
                    2: ('read_document', {'path': 'input/note.md'}),
                    3: ('write_text', {'path': 'output/summary.md', 'text': '摘要：完成手机部署。'})}
                if turn in calls:
                    name, args = calls[turn]
                    message = {'role': 'assistant', 'content': None, 'tool_calls': [
                        {'id': str(turn), 'type': 'function', 'function': {'name': name, 'arguments': json.dumps(args)}}]}
                else:
                    message = {'role': 'assistant', 'content': '已生成摘要。'}
                body = json.dumps({'choices': [{'message': message}]}).encode()
                self.send_response(200)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
        model = ThreadingHTTPServer(('127.0.0.1', 0), Model)
        thread = threading.Thread(target=model.serve_forever, daemon=True)
        thread.start()
        try:
            source = self.root / 'note.md'
            source.write_text('完成手机部署。', encoding='utf-8')
            job = self.client.request('/api/jobs', {'kind': 'agent', 'payload': {'archive': pack_input(source), 'prompt': '整理文档'}})
            worker = self.worker(llm={'url': f'http://127.0.0.1:{model.server_port}/v1', 'key': 'mock-key', 'model': 'mock'})
            result = self.wait_result(worker, job)
            self.assertEqual(result['state'], 'done', result)
            with zipfile.ZipFile(io.BytesIO(base64.b64decode(result['result']['archive']))) as archive:
                self.assertIn('完成手机部署', archive.read('summary.md').decode())
                self.assertIn('agent-answer.md', archive.namelist())
            self.assertEqual(len(seen), 4)
            self.assertTrue(any(m.get('role') == 'tool' for m in seen[-1]['messages']))
        finally:
            model.shutdown()
            model.server_close()
            thread.join()

    @unittest.skipUnless(shutil.which('ffmpeg'), 'ffmpeg not installed on test host')
    def test_real_ffmpeg_all_operations_round_trip(self):
        source = self.root / 'video.mp4'
        subprocess.run([shutil.which('ffmpeg'), '-hide_banner', '-loglevel', 'error', '-f', 'lavfi',
                        '-i', 'testsrc=size=64x48:rate=10', '-f', 'lavfi', '-i', 'sine=frequency=440',
                        '-t', '0.3', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac', str(source)],
                       check=True, timeout=15)
        worker = self.worker()
        for operation, filename in [('audio', 'audio.mp3'), ('thumbnail', 'thumbnail.jpg'), ('compress', 'compressed.mp4')]:
            with self.subTest(operation=operation):
                job = self.client.request('/api/jobs', {'kind': 'ffmpeg', 'payload': {
                    'archive': pack_input(source), 'operation': operation}})
                result = self.wait_result(worker, job)
                self.assertEqual(result['state'], 'done', result)
                with zipfile.ZipFile(io.BytesIO(base64.b64decode(result['result']['archive']))) as archive:
                    content = archive.read(filename)
                    self.assertGreater(len(content), 100)
                    output = self.root / filename
                    output.write_bytes(content)
                    subprocess.run([shutil.which('ffmpeg'), '-hide_banner', '-loglevel', 'error',
                                    '-i', str(output), '-f', 'null', '-'], check=True, timeout=15)


if __name__ == '__main__':
    unittest.main()
