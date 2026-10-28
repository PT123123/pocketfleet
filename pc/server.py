"""Durable, authenticated pull queue for trusted personal Android workers."""
import argparse
import hmac
import json
import secrets
import sqlite3
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from worker.tasks import CATALOG, requirements_for, validate_task

MAX_BODY = 48 * 1024 * 1024
LEASE_SECONDS = 120


class Store:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(self.directory / 'fleet.sqlite3', check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript('''
        CREATE TABLE IF NOT EXISTS devices(id TEXT PRIMARY KEY, name TEXT, seen REAL, info TEXT);
        CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, target TEXT, kind TEXT,
          payload TEXT, state TEXT, device TEXT, created REAL, updated REAL, result TEXT);
        ''')
        columns = {row['name'] for row in self.db.execute('PRAGMA table_info(jobs)')}
        if 'depends_on' not in columns:
            self.db.execute('ALTER TABLE jobs ADD COLUMN depends_on TEXT')
        self.db.commit()
        token_path = self.directory / 'token.txt'
        if not token_path.exists():
            token_path.write_text(secrets.token_urlsafe(32), encoding='utf-8')
        self.token = token_path.read_text(encoding='utf-8').strip()

    def expire(self):
        # Never silently rerun a job which might have already produced side effects.
        self.db.execute("UPDATE jobs SET state='failed', result=?, updated=? WHERE state='running' AND updated<?",
                        (json.dumps({'error': 'Worker heartbeat lost; outcome unknown. Submit a new job manually.'}),
                         time.time(), time.time() - LEASE_SECONDS))

    def devices(self):
        with self.lock:
            return [dict(r) | {'info': json.loads(r['info']), 'online': time.time() - r['seen'] < 40}
                    for r in self.db.execute('SELECT * FROM devices ORDER BY seen DESC')]

    def jobs(self, job_id=None):
        with self.lock:
            self.expire()
            self.db.commit()
            rows = self.db.execute('SELECT * FROM jobs WHERE id=?' if job_id else
                                   'SELECT * FROM jobs ORDER BY created DESC LIMIT 100',
                                   (job_id,) if job_id else ()).fetchall()
            items = [{k: (json.loads(r[k]) if r[k] and k in ('result', 'depends_on') else r[k])
                      for k in r.keys() if k != 'payload'} for r in rows]
            if not job_id:
                for item in items:
                    if isinstance(item['result'], dict):
                        item['result'].pop('archive', None)
            return items

    def submit(self, data):
        kind = data.get('kind')
        payload = data.get('payload', {})
        validate_task(kind, payload)
        dependencies = data.get('depends_on', [])
        if not isinstance(dependencies, list) or len(dependencies) > 32 or any(not isinstance(dep, str) for dep in dependencies):
            raise ValueError('depends_on must be a list of at most 32 job IDs')
        if len(set(dependencies)) != len(dependencies):
            raise ValueError('depends_on contains duplicate IDs')
        job_id, now = uuid.uuid4().hex, time.time()
        with self.lock:
            for dependency in dependencies:
                if not self.db.execute('SELECT 1 FROM jobs WHERE id=?', (dependency,)).fetchone():
                    raise ValueError('Unknown dependency job: ' + dependency)
            self.db.execute('INSERT INTO jobs(id,target,kind,payload,state,device,created,updated,result,depends_on) VALUES(?,?,?,?,?,?,?,?,?,?)',
                            (job_id, data.get('target') or '', kind, json.dumps(payload),
                             'queued', None, now, now, None, json.dumps(dependencies)))
            self.db.commit()
        return {'id': job_id, 'state': 'queued'}

    def poll(self, data):
        device = data.get('id', '')
        if not isinstance(device, str) or not 1 <= len(device) <= 128:
            raise ValueError('Invalid device id')
        with self.lock:
            self.expire()
            self.db.execute('INSERT OR REPLACE INTO devices VALUES(?,?,?,?)',
                            (device, str(data.get('name', device))[:128], time.time(),
                             json.dumps(data.get('info', {}))))
            busy = data.get('busy')
            if busy:
                self.db.execute("UPDATE jobs SET updated=? WHERE id=? AND device=? AND state='running'",
                                (time.time(), busy, device))
                self.db.commit()
                return {'job': None}
            # A device may not claim two concurrent jobs.
            active = self.db.execute("SELECT id FROM jobs WHERE device=? AND state='running'", (device,)).fetchone()
            candidates = [] if active else self.db.execute("SELECT * FROM jobs WHERE state='queued' AND (target='' OR target=?) ORDER BY created", (device,)).fetchall()
            info = data.get('info') or {}
            eligible = []
            for candidate in candidates:
                dependencies = json.loads(candidate['depends_on'] or '[]')
                if not dependencies:
                    eligible.append(candidate)
                    continue
                states = [self.db.execute('SELECT state FROM jobs WHERE id=?', (dep,)).fetchone() for dep in dependencies]
                if any(state is None or state['state'] == 'failed' for state in states):
                    self.db.execute("UPDATE jobs SET state='failed',result=?,updated=? WHERE id=?",
                                    (json.dumps({'error': 'A dependency job failed'}), time.time(), candidate['id']))
                elif all(state['state'] == 'done' for state in states):
                    eligible.append(candidate)
            candidates = eligible
            supported = info.get('tasks', ['organize', 'ffmpeg', 'agent'])
            def node_supports(candidate):
                payload = json.loads(candidate['payload'])
                operation = payload.get('operation') or next(iter(CATALOG[candidate['kind']]['operations']), '')
                return candidate['kind'] in supported and all(info.get(requirement) for requirement in
                    requirements_for(candidate['kind'], operation, payload.get('options')))
            row = next((candidate for candidate in candidates if node_supports(candidate)), None)
            if row:
                self.db.execute("UPDATE jobs SET state='running', device=?, updated=? WHERE id=?",
                                (device, time.time(), row['id']))
            self.db.commit()
            return {'job': None if row is None else {'id': row['id'], 'kind': row['kind'], 'payload': json.loads(row['payload'])}}

    def complete(self, data):
        with self.lock:
            row = self.db.execute('SELECT * FROM jobs WHERE id=?', (data.get('job'),)).fetchone()
            if row is None or row['device'] != data.get('id'):
                raise ValueError('Unknown job or wrong device')
            if row['state'] != 'running':
                return {'accepted': False, 'state': row['state']}
            state = 'done' if data.get('ok') else 'failed'
            self.db.execute('UPDATE jobs SET state=?, updated=?, result=? WHERE id=?',
                            (state, time.time(), json.dumps(data.get('result', {})), row['id']))
            self.db.commit()
            return {'accepted': True, 'state': state}


def make_server(host, port, store, require_token=True):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            # Do not log tokens, payloads, or model responses.
            pass

        def respond(self, status, data):
            body = json.dumps(data, ensure_ascii=False).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(body)

        def handle_request(self):
            self.connection.settimeout(30)
            if require_token and not hmac.compare_digest(self.headers.get('Authorization', ''), 'Bearer ' + store.token):
                self.respond(401, {'error': 'Invalid token'})
                return
            try:
                path = urlsplit(self.path).path
                if self.command == 'GET':
                    if path == '/api/catalog':
                        result = CATALOG
                    elif path == '/api/devices':
                        result = store.devices()
                    elif path == '/api/jobs':
                        result = store.jobs()
                    elif path.startswith('/api/jobs/'):
                        rows = store.jobs(path.rsplit('/', 1)[1])
                        if not rows:
                            self.respond(404, {'error': 'Job not found'})
                            return
                        result = rows[0]
                    else:
                        self.respond(404, {'error': 'Unknown endpoint'})
                        return
                else:
                    size = int(self.headers.get('Content-Length', '0'))
                    if not 0 < size <= MAX_BODY:
                        self.respond(413, {'error': 'Body limit: 48 MiB'})
                        return
                    data = json.loads(self.rfile.read(size))
                    if not isinstance(data, dict):
                        raise ValueError('Expected JSON object')
                    actions = {'/api/jobs': store.submit, '/api/poll': store.poll, '/api/complete': store.complete}
                    if path not in actions:
                        self.respond(404, {'error': 'Unknown endpoint'})
                        return
                    result = actions[path](data)
                self.respond(200, result)
            except (ValueError, TypeError, KeyError) as exc:
                self.respond(400, {'error': str(exc)})
            except Exception:
                self.respond(500, {'error': 'Internal server error'})

        do_GET = handle_request
        do_POST = handle_request

    return ThreadingHTTPServer((host, port), Handler)


def main():
    parser = argparse.ArgumentParser(description='PocketFleet Windows coordinator')
    parser.add_argument('--host', default='127.0.0.1', help='Use 0.0.0.0 for LAN access')
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--data', default='data')
    parser.add_argument('--no-token', action='store_true', help='Disable API authentication (trusted LAN only)')
    args = parser.parse_args()
    store = Store(args.data)
    server = make_server(args.host, args.port, store, require_token=not args.no_token)
    print(f'Listening on {args.host}:{server.server_port}\nPairing token: {store.token}\nData: {store.directory.resolve()}', flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == '__main__':
    main()
