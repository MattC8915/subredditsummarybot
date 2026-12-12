"""Start real Gunicorn and verify read-only GET /userConfig?id=1.

Run using the installed local Python environment. Response/config values are
never printed. Uses normal application configuration; refuses non-loopback DBs.
"""
import contextlib
import ipaddress
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from urllib.error import URLError
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
os.environ['PGOPTIONS'] = '-c default_transaction_read_only=on -c statement_timeout=15000'
os.environ['PGCONNECT_TIMEOUT'] = '5'
sys.path[:0] = [str(ROOT / 'include'), str(ROOT / 'flask-api')]


def main():
    with tempfile.TemporaryFile(mode='w+') as private_log:
        with contextlib.redirect_stdout(private_log), contextlib.redirect_stderr(private_log):
            from flask_app import app
            from util import Const
            from db.db_execute import getDbConnection
            assert Const.summarybot_host in ('localhost', '127.0.0.1', '::1'), 'Nonlocal DB refused'
            conn = getDbConnection()
            with conn.cursor() as cursor:
                cursor.execute('SHOW default_transaction_read_only')
                assert cursor.fetchone()[0] == 'on'
                cursor.execute('SHOW transaction_read_only')
                assert cursor.fetchone()[0] == 'on'
                cursor.execute('SELECT inet_server_addr()::text')
                server_address = cursor.fetchone()[0]
                assert server_address is None or ipaddress.ip_interface(server_address).ip.is_loopback, 'Nonlocal DB server refused'
            conn.close()
        print('Full flask_app:app import OK; PostgreSQL loopback; read-only settings ON')
        env = os.environ.copy()
        env['PYTHONPATH'] = os.pathsep.join([str(ROOT / 'include'), str(ROOT / 'flask-api')])
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            listener.listen(128)
            port = listener.getsockname()[1]
            proc = subprocess.Popen(
                [sys.executable, '-m', 'gunicorn', '--workers', '1', '--bind',
                 f'fd://{listener.fileno()}', '--timeout', '30', 'flask_app:app'],
                cwd=ROOT / 'flask-api', env=env, pass_fds=(listener.fileno(),),
                stdout=private_log, stderr=private_log)
            try:
                deadline = time.monotonic() + 40
                while True:
                    assert proc.poll() is None, 'Gunicorn exited before readiness'
                    try:
                        with urlopen(f'http://127.0.0.1:{port}/userConfig?id=1', timeout=20) as response:
                            assert response.status == 200
                            data = json.load(response)
                        break
                    except (URLError, TimeoutError):
                        if time.monotonic() >= deadline:
                            raise RuntimeError('HTTP readiness deadline exceeded') from None
                        time.sleep(0.2)
                assert isinstance(data, list), 'Expected JSON array'
                assert all(isinstance(item, dict) and 'id' in item
                           and isinstance(item.get(Const.JSON_MATCHERS), list)
                           and isinstance(item.get(Const.JSON_CATEGORIES), list) for item in data), 'Invalid config structure'
                print(f'Gunicorn HTTP 200 GET /userConfig?id=1 on loopback port {port}')
                print('PASS: JSON array response (body withheld)')
                print('Config object schema verified' if data else 'Local user 1 has no configs; populated-config serialization not exercised')
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
                print('Gunicorn stopped; no server left running')


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print('Local verification FAILED: ' + type(exc).__name__ + (': ' + str(exc) if isinstance(exc, AssertionError) else ''), file=sys.stderr)
        sys.exit(1)
