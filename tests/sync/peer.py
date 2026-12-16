"""Steps of tests/sync.sh, run inside the containers."""
import base64
import gzip
import hashlib
import os
import subprocess
import sys
import time

sys.path.append(os.environ['AIL_BIN'])
from core import ail_2_ail
from importer import FeederImporter

SOURCE = 'synctest'
TAG = 'infoleak:automatic-detection="cve"'
DIRECTORY = f'/data/PASTES/{SOURCE}'
TEXT = 'synchronised item\nCVE-2021-44228\n'


def retry(function, timeout, delay=3):
    deadline = time.monotonic() + timeout
    while not function():
        if time.monotonic() > deadline:
            sys.exit(f'{function.__name__}: nothing after {timeout} s')
        time.sleep(delay)


def uuid():
    assert ail_2_ail.get_ail_uuid(), 'no UUID'
    print(ail_2_ail.get_ail_uuid())


def declare(remote, url, mode):
    # Both sides must enable the mode.
    ail_2_ail.create_ail_instance(remote, url, api_key=os.environ['SYNC_KEY'], pull=False, push=True)
    if mode == 'send':
        queue = ail_2_ail.create_sync_queue('cve', tags=[TAG])
        ail_2_ail.register_ail_to_sync_queue(remote, queue)


def ping(remote):
    def pong():
        return ail_2_ail.ping_remote_ail_server(remote)
    retry(pong, 60)
    print('ping: ok')


def send():
    feed = {'source': SOURCE, 'source-uuid': '7a3e0a52-0d6c-4c0e-9a39-1f5c6b7d8e90', 'default-encoding': 'UTF-8',
            'meta': {}, 'data-sha256': hashlib.sha256(TEXT.encode()).hexdigest(),
            'data': base64.b64encode(gzip.compress(TEXT.encode())).decode()}
    FeederImporter.add_json_feeder_to_queue(feed)
    print('send: ok')


def files():
    return [os.path.join(root, name) for root, _, names in os.walk(DIRECTORY) for name in names]


def receive():
    retry(files, 300)
    with gzip.open(files()[0], 'rt') as f:
        assert f.read() == TEXT
    print('receive: ok')


def reject(remote):
    """A certificate that is not trusted must be refused."""
    result = subprocess.run([sys.executable, os.path.join(os.environ['AIL_BIN'], 'core/ail_2_ail_client.py'),
                             '-u', remote, '-m', 'api', '-a', 'ping'],
                            env=os.environ | {'AIL_SYNC_CA_FILE': '/sync/server.crt'}, capture_output=True, text=True)
    assert 'pong' not in result.stdout and 'CERTIFICATE_VERIFY_FAILED' in result.stderr, result.stderr
    print('untrusted certificate: refused')


{f.__name__: f for f in (uuid, declare, ping, send, receive, reject)}[sys.argv[1]](*sys.argv[2:])
