"""Real application import regression; no database or outbound calls allowed."""
import os
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]


class StartupSmokeTest(unittest.TestCase):
    def test_complete_flask_application_import(self):
        env = os.environ.copy()
        env['PYTHONPATH'] = os.pathsep.join([str(ROOT / 'include'), str(ROOT / 'flask-api')])
        env['PGOPTIONS'] = '-c default_transaction_read_only=on'
        code = '''
import socket
import traceback

def deny_network(*args, **kwargs):
    raise RuntimeError('Import attempted a network connection')
socket.socket.connect = deny_network
socket.socket.connect_ex = deny_network
try:
    from flask_app import app
    from flask import Flask
    assert isinstance(app, Flask)
    assert any(r.rule == '/userConfig' and 'GET' in r.methods for r in app.url_map.iter_rules())
except Exception as exc:
    for frame in traceback.extract_tb(exc.__traceback__):
        print(f'{frame.filename}:{frame.lineno} in {frame.name}')
    print(type(exc).__name__ + ': ' + str(exc) if isinstance(exc, (ImportError, ModuleNotFoundError)) else type(exc).__name__)
    raise SystemExit(1)
print('Full flask_app:app import and GET /userConfig registration OK')
'''
        result = subprocess.run([sys.executable, '-c', code], cwd=ROOT / 'flask-api',
                                env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout)


if __name__ == '__main__':
    unittest.main()
