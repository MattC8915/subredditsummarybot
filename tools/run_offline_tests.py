"""Run unit tests without network, Reddit, email or native PostgreSQL access."""
import os
from pathlib import Path
import socket
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'include'), str(ROOT / 'flask-api'), str(ROOT)]
os.chdir(ROOT / 'include')
os.environ['SUMMARYBOT_BASE_PATH'] = str(ROOT)
os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
# Database integrations require a separate deliberately configured invocation.
for name in list(os.environ):
    if name.endswith('_TEST_DSN') or name.startswith('SUMMARYBOT_TEST_'):
        del os.environ[name]


def denyNetwork(*args, **kwargs):
    raise AssertionError('External I/O is disabled by the offline unit-test runner')


import psycopg2
psycopg2.connect = denyNetwork
socket.socket.connect = denyNetwork
socket.socket.connect_ex = denyNetwork
suite = unittest.defaultTestLoader.discover('tests', pattern='test_*.py', top_level_dir='.')
result = unittest.TextTestRunner(verbosity=1).run(suite)
sys.exit(not result.wasSuccessful())
