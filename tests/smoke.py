"""End to end test, run inside the workers container.

docker compose exec -T workers /usr/bin/python3 -W ignore - [--tor] < tests/smoke.py
"""
import base64
import gzip
import hashlib
import http.cookiejar
import http.server
import json
import os
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from uuid import uuid4

sys.path.append(os.environ['AIL_BIN'])
from lib import Tracker, ail_orgs, ail_users
from lib.objects.Items import Item

# --local: the web server is in the same pod
URL = 'http://127.0.0.1:7000' if '--local' in sys.argv else 'http://web:7000'
SOURCE = 'smoketest'
EXPECTED = {f'infoleak:automatic-detection="{tag}"' for tag in ('credential', 'cve', 'mail')}
# Official addresses of the Tor project
TOR_CHECK = 'https://check.torproject.org/api/ip'
ONION = 'http://2gzyxa5ihm7nsggfxnu52rck2vv4rvmdlkiu3zzui5du4xyclen53wid.onion/index.html'


def retry(function, timeout, delay=3):
    deadline = time.monotonic() + timeout
    while True:
        try:
            return function()
        except Exception as e:
            if time.monotonic() > deadline:
                sys.exit(f'{function.__name__}: {type(e).__name__}: {e}')
            time.sleep(delay)


def web_is_up():
    urllib.request.urlopen(f'{URL}/login', timeout=5)


def test_login():
    with open('/data/DEFAULT_PASSWORD') as f:
        account = dict(line.strip().split('=', 1) for line in f)
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    form = {'username': account['email'], 'password': account['password'], 'next_page': ''}
    with opener.open(f'{URL}/login', data=urllib.parse.urlencode(form).encode(), timeout=20) as response:
        assert not response.url.endswith('/login'), 'login refused'
    print('login: ok,', urllib.parse.urlsplit(response.url).path)


def test_leak():
    text = 'example leak\n' + '\n'.join(f'user{i}@example.com:Passw0rd{i}!' for i in range(40)) + '\nCVE-2021-44228\n'
    feed = {'source': SOURCE, 'source-uuid': '7a3e0a52-0d6c-4c0e-9a39-1f5c6b7d8e90', 'default-encoding': 'UTF-8',
            'meta': {}, 'data-sha256': hashlib.sha256(text.encode()).hexdigest(),
            'data': base64.b64encode(gzip.compress(text.encode())).decode()}
    request = urllib.request.Request(f'{URL}/api/v1/import/json/item', data=json.dumps(feed).encode(),
                                     headers={'Authorization': ail_users.get_default_admin_token(),
                                              'Content-Type': 'application/json'})
    with urllib.request.urlopen(request, timeout=20) as response:
        assert json.load(response)['status'] == 'success'

    def tagged():
        items = [os.path.join(root, name) for root, _, names in os.walk(f'/data/PASTES/{SOURCE}') for name in names]
        assert items, 'no item'
        tags = set(Item(items[0].removeprefix('/data/PASTES/')).get_tags(r_list=True))
        assert EXPECTED <= tags, f'tags: {tags}'

    retry(tagged, 180)
    print('leak: ok, tagged')


def call(path, headers, opener=None):
    """Status, final path and body of a request."""
    request = urllib.request.Request(f'{URL}{path}', headers=headers)
    try:
        with (opener or urllib.request.build_opener()).open(request, timeout=20) as response:
            return response.status, urllib.parse.urlsplit(response.url).path, response.read()
    except urllib.error.HTTPError as e:
        return e.code, path, e.read()


def test_tracker_api():
    org = ail_users.get_user_org('admin@admin.test')
    other = ail_orgs.create_org('admin@admin.test', 'other', '').get_uuid()
    matched = {}
    for name, owner, level in (('global', other, 1), ('same org', org, 2), ('other org', other, 2)):
        uuid = str(uuid4())
        Tracker.create_tracker('word', name, owner, 'admin@admin.test', level, tracker_uuid=uuid)
        Tracker.Tracker(uuid).add('item', '', f'{SOURCE}/{name}.gz')
        matched[uuid] = name
    ail_users.create_user('reader', admin_id='admin@admin.test', org_uuid=org, role='read_only', chg_passwd=False)
    key = {'X-AIL-AUTH': ail_users.AILUser.get('reader').get_api_key()}
    path = '/api/v1/trackers/matches'

    status, _, body = call(path, key)
    seen = {matched[m['tracker']['uuid']] for m in json.loads(body)['matches'] if m['tracker']['uuid'] in matched}
    assert status == 200 and seen == {'global', 'same org'}, f'{status} {seen}'
    assert json.loads(call(f'{path}?limit=1&offset=1', key)[2])['total'] >= 2
    assert json.loads(call(f'{path}?status=done', key)[2])['matches'] == []
    for query in ('date_from=2026-1-1', 'date_from=20260231', 'date_from=20200101', 'limit=5000', 'offset=-1',
                  'status=x', 'date_from=20300101&date_to=20290101'):
        assert call(f'{path}?{query}', key)[0] == 400, query
    # The key of this user opens nothing else.
    assert call('/api/v1/ping', key)[0] == 403
    assert call(f'/api/v1/object?gid=item::{SOURCE}/global.gz', key)[0] == 403
    assert call(path, {})[0] == 401
    print('tracker API: ok')


def test_jwt():
    import jwt
    from cryptography.hazmat.primitives.asymmetric import ec

    private, stranger = (ec.generate_private_key(ec.SECP256R1()) for _ in range(2))
    public = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(private.public_key()))
    # Like Teleport, the same key with and without a name.
    keys = json.dumps({'keys': [{**public, 'alg': 'ES256', 'use': 'sig', 'kid': kid} for kid in ('one', '')]}).encode()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(keys)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(('', 8099), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def token(key=private, kid='one', algorithm='ES256', **claims):
        claims = {'iss': 'https://proxy.example.com', 'aud': 'http://web:7000', 'exp': time.time() + 60,
                  'username': 'Alice@example.com', 'roles': ['analysts'], **claims}
        return {'Teleport-Jwt-Assertion': jwt.encode(claims, key, algorithm, headers={'kid': kid} if kid else None)}

    def login(headers, opener=None):
        status, path, _ = call('/', headers, opener)
        return status == 200 and not path.endswith('/login')

    def role(user='alice@example.com'):
        return ail_users.get_user_role(user)

    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    assert login(token(), opener) and role() == 'user'
    assert login(token(kid=None)), 'key without a name'
    # The role follows the proxy, up and down, even when a session is open.
    assert login(token(roles=['analysts', 'ail-admins']), opener) and role() == 'admin'
    assert login(token(), opener) and role() == 'user'
    assert call('/', token(roles=['others']), opener)[0] == 403, 'session kept without a role'
    # The session goes to the user of the token.
    assert login(token(username='bob'), opener) and ail_users.is_user_logged('bob')

    refused = {
        'other key': token(key=stranger), 'other key, no name': token(key=stranger, kid=None),
        'unknown key name': token(kid='two'), 'issuer': token(iss='https://example.org'),
        'audience': token(aud='http://other'), 'expired': token(exp=time.time() - 120),
        'no role': token(roles=[]), 'local account': token(username='admin@admin.test', roles=['ail-admins']),
        'username': token(username='a:b'), 'not a token': {'Teleport-Jwt-Assertion': 'x'},
        'unsigned': token(key=None, algorithm='none'),
        'public key as a secret': token(key='x' * 64, algorithm='HS256'),
    }
    for name, headers in refused.items():
        assert call('/', headers)[0] == 403, f'accepted: {name}'
    ail_users.AILUser.get('bob').disable_user()
    assert call('/', token(username='bob'))[0] == 403 and ail_users.AILUser.get('bob').is_disabled(), 'disabled user'
    # No token: the login page. And a token does not open the API.
    assert not login({})
    assert call('/api/v1/ping', token(roles=['ail-admins']))[0] == 401
    server.shutdown()
    print('JWT login: ok')


def test_images():
    import cv2
    import numpy
    from lib.objects import Ocrs
    from modules.CodeReader import CodeReader

    with tempfile.TemporaryDirectory() as directory:
        path = os.path.join(directory, 'text.png')
        image = numpy.full((200, 900, 3), 255, numpy.uint8)
        cv2.putText(image, 'password Example1234', (30, 120), cv2.FONT_HERSHEY_SIMPLEX, 2, (0, 0, 0), 3)
        cv2.imwrite(path, image)
        texts = ' '.join(text for _, text in Ocrs.extract_text(path, {'en', 'fr'}))
        assert 'Example1234' in texts, f'OCR: {texts}'
        # Every model must be in the image: there is no download at run time.
        for language in ('ru', 'bg', 'ar', 'ko', 'hi', 'th'):
            assert Ocrs.extract_text(path, {language}), f'OCR: nothing with {language}'

        path = os.path.join(directory, 'code.png')
        code = cv2.QRCodeEncoder.create().encode('https://www.example.com/qr')
        code = cv2.copyMakeBorder(code, 4, 4, 4, 4, cv2.BORDER_CONSTANT, value=255)
        cv2.imwrite(path, cv2.resize(code, None, fx=8, fy=8, interpolation=cv2.INTER_NEAREST))
        _, codes = CodeReader().extract_codes(path)
        assert 'https://www.example.com/qr' in codes, f'QR: {codes}'
    print('images: ok, text and QR code')


def test_html_parser():
    from bs4 import BeautifulSoup
    # AIL asks for this parser to compare the structure of the pages.
    assert BeautifulSoup('<p>text', 'lxml').p.text == 'text'
    print('HTML parser: ok')


def test_lacus():
    from lib import crawlers

    def lacus_is_up():
        assert crawlers.ping_lacus(), 'no answer'

    retry(lacus_is_up, 60)
    print('lacus: ok,', crawlers.get_lacus_url())


def capture(url, expected, user_agent):
    from lib import crawlers
    lacus = crawlers.get_lacus()

    # Tor needs time to start, and an onion service may be slow.
    def captured():
        uuid = lacus.enqueue(url=url, user_agent=user_agent)
        while int(lacus.get_capture_status(uuid)) != 1:
            time.sleep(2)
        result = lacus.get_capture(uuid)
        assert expected in (result.get('html') or ''), result.get('error') or 'unexpected page'
        assert result.get('png'), 'no screenshot'

    retry(captured, 600, 10)
    print('capture: ok,', urllib.parse.urlsplit(url).hostname)


def test_hardening():
    assert os.getuid() == 65532
    try:
        open('/opt/ail/test', 'w')
    except OSError:
        pass
    else:
        sys.exit('the root filesystem is writable')
    print('hardening: ok')


retry(web_is_up, 180)
test_hardening()
test_login()
test_leak()
test_tracker_api()
test_jwt()
test_images()
test_html_parser()
test_lacus()
if '--tor' in sys.argv:
    from lib.crawlers import get_default_user_agent
    # Lacus picks the browser from the user agent: Firefox for the one of AIL, then one that is not in the image.
    capture(TOR_CHECK, '"IsTor":true', get_default_user_agent())
    capture(ONION, 'Tor Project', 'unknown')
print('smoke test passed')
