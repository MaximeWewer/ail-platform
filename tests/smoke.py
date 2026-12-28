"""End to end test, run inside the workers container.

docker compose exec -T workers /usr/bin/python3 -W ignore - [--tor] < tests/smoke.py
"""
import asyncio
import base64
import datetime
import gzip
import hashlib
import http.cookiejar
import http.server
import json
import os
import re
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


def test_without_internet():
    from unittest import mock
    from lib import Tag
    with mock.patch('requests.sessions.Session.request', side_effect=AssertionError('AIL calls the Internet')):
        assert not Tag.is_tags_safe(['copine-scale:level-1'])
    with mock.patch('urllib.request.urlopen', side_effect=AssertionError('AIL calls the Internet')):
        from DomainClassifier import domainclassifier
        extract = object.__new__(domainclassifier.Extract)
        extract.listtld = []
        extract._Extract__updatelisttld()
        assert 'com' in extract.listtld
    print('tags and TLDs without Internet: ok')


def test_tracker_types(apply):
    """Every type of tracker, on the modules of AIL."""
    from lib import Tracker
    from lib.objects import Titles
    from trackers.Tracker_Regex import Tracker_Regex
    from trackers.Tracker_Term import Tracker_Term
    from trackers.Tracker_Typo_Squatting import Tracker_Typo_Squatting
    from trackers.Tracker_Yara import Tracker_Yara

    config = """
trackers:
  - {name: word, type: word, value: Smokeword}
  - {name: set, type: set, value: [smokeone, smoketwo, smokethree], min: 2}
  - {name: regex, type: regex, value: 'smoke-\\d+'}
  - {name: title, type: regex, value: 'smoke-\\d+', objects: [title]}
  - {name: typo, type: typosquatting, value: example.com}
  - {name: rule, type: yara, value: 'rule r { strings: $a = "%s" condition: $a }'}
  - {name: shipped, type: yara_default, value: api-keys/aws_api.yar, tags: [cloud]}
sources: {telegram: {frequency: 6h, channels: [example]}}
"""
    trackers, _ = apply(config % 'smokerule')
    assert set(trackers) == {'word', 'set', 'regex', 'title', 'typo', 'rule', 'shipped'}
    assert set(Tracker.Tracker(trackers['shipped']).get_tags()) == {'watch', 'cloud'}
    item = Item(f'submitted/2026/01/01/{uuid4()}.gz')
    item.create(b'smokeword smokeone smokethree smoke-42 smokerule')
    title = Titles.create_title('smoke-42 title')
    typo = sorted(Tracker.get_tracked_typosquatting_domains('example.com'))[0]
    for module, obj, message in ((Tracker_Term, item, None), (Tracker_Regex, item, None), (Tracker_Regex, title, None),
                                 (Tracker_Yara, item, None), (Tracker_Typo_Squatting, item, typo)):
        module = module() if module is Tracker_Typo_Squatting else module(queue=False)
        module.obj = obj
        module.add_message_to_queue = lambda **_: None
        module.compute(message)
    found = {name: {obj[0] for obj in Tracker.Tracker(uid).get_objs()} for name, uid in trackers.items()}
    assert found == {'word': {'item'}, 'set': {'item'}, 'regex': {'item', 'title'}, 'title': {'title'},
                     'typo': {'item'}, 'rule': {'item'}, 'shipped': set()}, found
    # A new rule replaces the file, and keeps the matches
    trackers, _ = apply((config % 'other').replace('Smokeword', 'otherword'))
    assert Tracker.Tracker(trackers['word']).get_tracked() == 'otherword'
    rule = Tracker.Tracker(trackers['rule'])
    assert 'other' in Tracker.get_yara_rule_content(rule.get_tracked()) and rule.get_objs()
    print('types of trackers: ok')


def test_watch():
    import re
    import tempfile
    sys.path.append(os.environ['AIL_HOME'])
    import watch
    from lib import Tracker, ail_core, crawlers
    from lib.objects import SSHKeys

    def ok(regex, found, ignored):
        assert all(re.search(regex, x) for x in found) and not any(re.search(regex, x) for x in ignored), regex

    ok(watch.domain('example.com'), ['a@Example.com:x', 'https://www.example.com/'], ['myexample.com', 'example.community'])
    ok(watch.prefix('198.51.100.16/28'), ['198.51.100.16', '198.51.100.31:22'], ['198.51.100.1', '198.51.100.160', '1.198.51.100.16'])
    ok(watch.prefix('10.8.0.0/21'), ['10.8.7.255'], ['10.8.8.1', '110.8.1.1'])
    ok(watch.asn(64496), ['AS64496', 'as 64496'], ['AS644960'])
    ok(watch.brand('Example Corp'), ['example-corp', 'ExampleCorp.'], ['examplecorp.com'])

    def apply(content):
        with tempfile.NamedTemporaryFile('w', suffix='.yaml') as f:
            f.write(content)
            f.flush()
            watch.main(['--once', f.name])
        trackers = {Tracker.Tracker(u).get_description(): u for u in watch.managed(Tracker.get_trackers())}
        sources = {crawlers.CrawlerSchedule(u).get_url(): u for u in watch.managed(crawlers.get_schedulers_uuid())}
        return trackers, sources

    assert watch.OBJECTS == set(ail_core.get_objects_tracked())
    manual = Tracker.create_tracker('word', 'smokemanual', ail_users.get_user_org('admin@admin.test'), 'admin@admin.test', 1)
    first = apply('{searches: {domains: [example.com], texts: [srv-1]}, sources: {sites: ["https://www.example.org/"]}}')
    assert set(first[0]) == {'domain example.com', 'text srv-1'} and len(first[1]) == 1
    assert not SSHKeys.is_passive_ssh_enabled() and crawlers.is_onion_filter_enabled(cache=False)
    # Made by an account that was deleted since
    tracker, schedule = Tracker.Tracker(first[0]['domain example.com']), crawlers.CrawlerSchedule(*first[1].values())
    tracker._set_field('user_id', 'gone@example.org')
    schedule._set_field('user', 'gone@example.org')
    apply('{searches: {domains: [example.com], texts: [srv-1]}, sources: {sites: ["https://www.example.org/"]}}')
    assert tracker.get_user() == schedule.get_user() == watch.OWNER and not ail_users.exists_user(watch.OWNER)
    chatted = apply('{searches: {domains: [example.com]}, sources: {telegram: {frequency: 6h, chats: true, channels: [example]}}}')
    assert not chatted[1], 'a channel is read twice'
    second = apply('{searches: {domains: [example.com]}, sources: {telegram: {frequency: 6h, channels: [example]}}}')
    assert second[0] == {'domain example.com': first[0]['domain example.com']}
    assert list(second[1]) == ['https://t.me/s/example'] and ail_core.is_valid_uuid_v4(second[1]['https://t.me/s/example'])
    assert crawlers.CrawlerSchedule(second[1]['https://t.me/s/example']).get_frequency() == '0:0:0:6:0'
    test_tracker_types(apply)
    for mistake in ('{searches: {domains: [example.com]}}', '{searches: {domain: [a.com]}, sources: {sites: ["https://a.org/"]}}',
                    '{searches: {prefixes: [10.0.0.1/24]}, sources: {sites: ["https://a.org/"]}}',
                    '{trackers: [{name: a, type: yara, value: "rule a {"}], sources: {sites: ["https://a.org/"]}}',
                    '{trackers: [{name: a, type: word, value: ab, objects: [favicon]}], sources: {sites: ["https://a.org/"]}}'):
        try:
            apply(mistake)
        except SystemExit:
            continue
        raise AssertionError(f'accepted: {mistake}')
    assert manual in Tracker.get_trackers()
    last = apply('{searches: {domains: [example.com]}, sources: {sites: ["https://www.example.org/"]}}')
    assert len(last[0]) == 1 and not os.listdir('/data/yara')
    for uuid in (manual, *last[0].values()):
        Tracker.Tracker(uuid).delete()
    for uuid in last[1].values():
        crawlers.CrawlerSchedule(uuid).delete()
    print('watch list: ok')


def test_misp_modules():
    import launcher
    from lib import ail_misp
    client = ail_misp.MISPModuleClient()
    client.save_module_settings('circl_passivedns', {'config': {'username': 'someone', 'password': 'smoke-test'}})
    for enabled in (['dns', 'rdap'], ['dns', 'hashlookup']):
        launcher.set_misp_modules('http://misp-modules.invalid:6666', enabled)
        settings = client.get_settings()
        assert settings['service']['enabled'] and settings['service']['url'] == 'http://misp-modules.invalid:6666'
        assert [module['name'] for module in settings['modules'] if module['enabled']] == enabled
    modules = {module['name']: {field['name']: field for field in module['fields']} for module in settings['modules']}
    assert modules['dns']['nameserver']['value'] == launcher.get_dns()  # not 8.8.8.8
    assert modules['circl_passivedns']['password']['configured'], 'the accounts of the interface are lost'
    try:
        launcher.set_misp_modules('http://misp-modules.invalid:6666', ['nothing'])
    except SystemExit:
        pass
    else:
        sys.exit('an unknown MISP module is accepted')
    print('misp modules: ok')


def test_schedules():
    """A schedule deleted while the crawler reads the list neither stops it nor blocks the others."""
    from unittest import mock
    from lib import crawlers
    scheduler = crawlers.CrawlerScheduler()
    with mock.patch.object(crawlers, 'get_schedulers_uuid', return_value={'smoke-deleted'}):
        scheduler.update_queue()
    crawlers.r_crawler.zadd('scheduler:queue', {'smoke-deleted': 1})
    scheduler.process_queue()
    assert crawlers.r_crawler.zscore('scheduler:queue', 'smoke-deleted') is None
    # Same for its task, deleted before, during and after the capture: the running crawler has to drop it
    db, cache = crawlers.r_crawler, crawlers.r_cache
    db.hset('crawler:task:smoke-no-url', 'domain', 'example.org')
    db.zadd('crawler:queue', {'smoke-no-task': 1000, 'smoke-no-url': 999})
    db.hset('crawler:task:smoke-empty', 'capture', 'smoke-late')
    db.hset('crawler:captures:tasks', 'smoke-late', 'smoke-empty')
    for name in ('smoke-orphan', 'smoke-late'):
        db.zadd('crawler:captures', {name: 1})
        cache.zadd('crawler:captures', {name: 0})

    def all_dropped():
        left = [x for key in ('crawler:queue', 'crawler:captures') for x in db.zrange(key, 0, -1) if x.startswith('smoke-')]
        left += db.keys('crawler:task:smoke-*')
        assert not left, left
    retry(all_dropped, 90)
    print('schedules: ok')


def test_forums():
    """From the pages of a forum to its posts in AIL, found by a tracker."""
    import forums
    from unittest import mock
    from lib import Tracker
    from lib.objects.Forums import Forum

    name = f'smoke-{uuid4().hex[:8]}'
    config = {'name': name, 'url': 'https://forum.example.org/', 'sections': ['Forum-Leaks', 'Forum-Members'],
              'pause': 0, 'dateFormat': '%d-%m-%y, %I:%M %p', 'utcOffset': 5.5}
    forum = forums.parse_forum(config)
    for change in ({'url': 'https://forum.example.org'}, {'sections': []}, {'sections': ['https://other.org/a']},
                   {'direct': True}, {'click': 'Enter'}, {'account': 'a'},
                   {'account': 'a', 'via': 'browser', 'direct': True}, {'dateFormat': '%d-%m'}, {'utcOffset': 20}, {'pages': 0}, {'titles': 'yes'},
                   {'name': 'A b'}, {'frequency': 'daily'}, {'maxThreads': 0}):
        try:
            forums.parse_forum({**config, **change})
        except ValueError:
            continue
        raise AssertionError(f'accepted: {change}')

    def listing(last):
        return f"""<title>Leaks | Example</title><input type="hidden" name="fid" value="7">
          <table><tr class="inline_row"><td><span id="tid_41"><a href="Thread-One?action=newpost">Smokethread one</a></span></td>
          <td><span class="lastpost"><span title="{last}">1 hour ago</span> <a href="#">Last Post</a></span></td></tr></table>"""

    def post(uid, date, body):
        return f"""<div id="post_{uid}"><a href="/member.php?action=profile&amp;uid=9"></a><a href="User-bob"><b>bob</b></a>
          <span class="post_date">{date}<span class="post_edit">(edited 01-01-20, 01:00 AM)</span></span>
          <div class="post_body" id="pid_{uid}">{body}<script>x</script></div></div>"""

    first = post(1, '<span title="20-12-26">Yesterday</span>, 04:39 AM',
                 'smokepost<br>second <a href="https://leak.example.net/x">here</a>')
    second = post(2, '21-12-26, 05:18 PM', 'smokereply')
    pages = {'Forum-Leaks': listing('20-12-26, 04:39 AM'), 'Forum-Leaks?page=2': '<title>Leaks</title>', 'Forum-Members': '<title>Login</title>', 'Thread-One': first}
    asked = []

    def fetch(_, url):
        assert ('sortby=started&order=desc' in url) == ('/Forum-' in url), url
        asked.append(re.sub(r'\?$', '', url.removeprefix(config['url']).replace('sortby=started&order=desc', '').replace('?&', '?')))
        return pages.get(asked[-1], ''), ''

    uuid = Tracker.create_tracker('word', 'smokepost', ail_users.get_user_org('admin@admin.test'), 'admin@admin.test', 1)
    titled = Tracker.create_tracker('word', 'smokethread', ail_users.get_user_org('admin@admin.test'), 'admin@admin.test', 1)
    time.sleep(35)  # the modules read the trackers again every 30 seconds
    state = forums.State()
    with mock.patch.object(forums, 'fetch', fetch):
        assert forums.visit(forum, state) == 1

        def imported():
            assert Forum(name).exists_post('1'), 'post not imported'

        retry(imported, 60)
        assert forums.visit(forum, state) == 0 and asked[-1] == 'Forum-Members', 'thread without a new post read again'
        pages['Forum-Leaks'], pages['Thread-One?page=last'] = listing('21-12-26, 05:18 PM'), first + second
        assert forums.visit(forum, state) == 1 and asked[-1] == 'Thread-One?page=last'
        # The next pages are read until the point where the last visit stopped, the last created first, whatever is
        # pinned at the top, and what exceeds maxThreads waits for the next visit, even once it is no longer on the page
        def some(*threads):
            return ''.join(listing(f'22-12-26, {hour} AM' if hour else '01-01-20, 01:00 AM').replace('tid_41', f'tid_{n}')
                           .replace('Thread-One', f'Thread-{n}') for n, hour in threads)

        busy = {**forum, 'sections': ['Forum-Leaks'], 'maxThreads': 2}
        kept = dict(pages)
        pages.update({'Forum-Leaks': some((50, None), (54, '08:00'), (53, '09:00')), 'Forum-Leaks?page=2': some((52, '07:00'), (51, '06:00')) + listing('21-12-26, 05:18 PM')})
        pages.update({f'Thread-{n}': post(n, '22-12-26, 05:00 AM', f'smokebusy{n}') for n in range(50, 56)})
        assert forums.visit(busy, state) == 2 and asked[-4:] == ['Forum-Leaks', 'Forum-Leaks?page=2', 'Thread-54', 'Thread-53'], asked[-5:]
        pages['Forum-Leaks'] = some((55, '10:00'), (54, '08:00'))
        assert forums.visit(busy, state) == 2 and asked[-3:] == ['Forum-Leaks', 'Thread-55', 'Thread-52'], asked[-4:]
        assert forums.visit(busy, state) == 2 and asked[-3:] == ['Forum-Leaks', 'Thread-51', 'Thread-50'], asked[-4:]
        assert forums.visit(busy, state) == 0 and asked[-1] == 'Forum-Leaks', 'a thread is read twice'
        # A thread that does not answer is tried by three visits, a page that does not answer by the next one
        pages.update({'Forum-Leaks': some((57, '11:00'), (56, '10:30')), 'Thread-57': post(57, '22-12-26, 05:00 AM', 'smokebusy57')})
        assert forums.visit(busy, state) == 1 and asked[-3:] == ['Forum-Leaks?page=2', 'Thread-57', 'Thread-56'], asked[-4:]
        pages['Forum-Leaks'] = some((57, '11:00'))
        for _ in range(2):
            assert forums.visit(busy, state) == 0 and asked[-1] == 'Thread-56', asked[-4:]
        assert forums.visit(busy, state) == 0 and asked[-1] == 'Forum-Leaks', asked[-4:]
        del pages['Forum-Leaks?page=2']
        pages['Forum-Leaks'] = some((58, '11:30'))
        pages['Thread-58'] = post(58, '22-12-26, 05:00 AM', 'smokebusy58')
        assert forums.visit(busy, state) == 1 and forums.visit(busy, state) == 0 and asked[-1] == 'Forum-Leaks?page=2', asked[-4:]
        pages.clear()
        pages.update(kept)

        # The older pages, within maxThreads: one thread is left for the next visit
        old = ''.join(listing('01-12-26, 05:18 PM').replace('tid_41', f'tid_{n}').replace('Thread-One', f'Thread-{word}')
                      for n, word in ((41, 'One'), (42, 'Two'), (43, 'Three')))
        pages.update({'Forum-Leaks?page=2': old, 'Forum-Leaks?page=3': '', 'Thread-Two': post(3, '01-12-26, 05:18 PM', 'smokeold'),
                      'Thread-Three': post(4, '01-12-26, 05:18 PM', 'smokeolder')})
        history = {**forum, 'pages': 2, 'sections': ['Forum-Leaks'], 'maxThreads': 1}
        assert forums.visit(history, state) == 1 and asked[-1] == 'Thread-Two', asked[-3:]
        assert forums.visit(history, state) == 1 and asked[-1] == 'Thread-Three', asked[-3:]
        assert forums.visit(history, state) == 0 and asked[-1] == 'Forum-Leaks', 'old page read again'
        # Only the titles: all the pages at the first visit, then up to a page without a new thread
        def started(*numbers):
            return '<title>Leaks</title><input name="fid" value="7">' + ''.join(
                f"""<table><tr class="inline_row"><td><span id="tid_{n}"><a href="Thread-T{n}">Smoketitle {n}</a></span><div>by
                <a href="/User-alice">alice</a>, 19-12-26, 04:39 AM</div></td><td><span class="lastpost">20-12-26, 04:39 AM</span></td></tr></table>"""
                for n in numbers)

        titles = {**forum, 'name': f'{name}-titles', 'sections': ['Forum-Leaks'], 'pages': 3, 'titles': True}
        pages.clear()
        pages.update({'Forum-Leaks': started(9, 8), 'Forum-Leaks?page=2': started(7, 6), 'Forum-Leaks?page=3': started(5)})
        asked.clear()
        assert forums.visit(titles, state) == 5 and asked == ['Forum-Leaks', 'Forum-Leaks?page=2', 'Forum-Leaks?page=3'], asked
        assert forums.visit(titles, state) == 0 and asked[3:] == ['Forum-Leaks'], asked
        pages.update({'Forum-Leaks': started(11, 10), 'Forum-Leaks?page=2': started(9, 8)})
        assert forums.visit(titles, state) == 2 and asked[4:] == ['Forum-Leaks', 'Forum-Leaks?page=2'], asked
        pages['Forum-Empty'] = '<title>Empty</title><input name="fid" value="8"><td>there are currently no threads in this forum</td>'
        assert forums.visit({**titles, 'name': f'{name}-empty', 'sections': ['Forum-Empty']}, state) == 0, 'empty section'
        # A page that did not answer at the first visit: the next one goes to the end
        late = {**titles, 'name': f'{name}-late'}
        kept_page = pages.pop('Forum-Leaks?page=2')
        assert forums.visit(late, state) == 2
        pages['Forum-Leaks?page=2'] = kept_page
        assert forums.visit(late, state) == 3
        pages.clear()
        assert forums.visit(titles, state) is None
        assert forums.visit(forum, state) is None

    # A forum that refuses is left alone for a day, one that does not answer is asked again after an hour
    for answer, hours in (('challenge', 24), ('blocked by the site', 24), ('timeout', 1), ('', 1)):
        for refused in ({**titles, 'name': f'{name}-refused'}, {**forum, 'name': f'{name}-refused'}):
            with mock.patch.object(forums, 'fetch', lambda *_, error=answer: ('', error)):
                forums.follow('', lambda _, site=refused: [site], forums.visit, state, once=True)
            assert round((state.next_visit(refused['name']) - time.time()) / 3600) == hours, (answer, refused['titles'])

    def titled_too():
        assert Forum(titles['name']).exists_post('t11'), 'title not imported'

    retry(titled_too, 60)
    from lib.objects import ail_objects
    gid = Forum(name).get_post_global_id('1')
    obj = ail_objects.get_obj_from_global_id(gid if gid.startswith('post:') else f'post::{gid}')
    text = obj.get_content()
    assert 'Smokethread one' in text and 'second here' in text and 'https://leak.example.net/x' in text, text
    # 04:39 in UTC+5:30
    assert forums.parse_thread(first, forum)[0]['timestamp'] == 1797721740
    assert forums.parse_thread(first, forum)[0]['author_id'] == '9'

    # A theme of MyBB without the identifiers of the threads, nor the hour of the old dates
    themed, = forums.parse_section("""<title>Example - Leaks</title><a href="forumdisplay.php?fid=7">x</a><div class="tl-row">
        <a href="Thread-Some-Title?action=newpost"></a><a class="tl-title" href="Thread-Some-Title">Some title</a>
        <span class="tl-when">19-12-26</span><div class="tl-last"><span class="lp-date">20-12-26</span></div></div>""", 'https://forum.example.org/Forum-Leaks', forum)['threads']
    assert themed == {'id': 'Thread-Some-Title', 'title': 'Some title', 'url': 'https://forum.example.org/Thread-Some-Title',
                      'last': 1797705000, 'created': 1797618600, 'author': ''}, themed

    def found():
        for tracker in (uuid, titled):
            assert 'post' in {o[0] for o in Tracker.Tracker(tracker).get_objs()}, 'the trackers do not see the posts'

    retry(found, 90)
    for tracker in (uuid, titled):
        Tracker.Tracker(tracker).delete()

    # The API gives who leaked which types of data, without the data
    key = {'X-AIL-AUTH': ail_users.get_default_admin_token()}
    status, _, body = call('/api/v1/forums/announcements?since=1&limit=500', key)
    mine = [a for a in json.loads(body)['announcements'] if a['forum'] == name]
    assert status == 200 and len(mine) == len({a['thread'] for a in mine}) == 11 and mine[0]['title'] == 'Smokethread one' and mine[0]['author'] == 'bob', mine
    assert json.loads(call(f'/api/v1/forums/announcements?since={json.loads(body)["announcements"][-1]["seen"]}', key)[2])['announcements'] == []
    title = next(a for a in json.loads(body)['announcements'] if a['forum'] == titles['name'] and a['thread'] == '9')
    assert (title['title'], title['author'], title['text'], title['url'], title['timestamp']) == (
        'Smoketitle 9', 'alice', '', 'https://forum.example.org/Thread-T9', 1797635340), title
    for query in ('since=x', 'limit=0', 'limit=1000', 'since=nan'):
        assert call(f'/api/v1/forums/announcements?{query}', key)[0] == 400, query
    from lib import forums_viewer
    masked = forums_viewer.mask_announcement(
        'ACME acme.com 1,250,000 rows, 2.500.000 lines 2026 - email, password | bob.x@acme.com;+33 6 12 34 56 78;1980-02-03;192.0.2.7;'
        '5f4dcc3b5aa765d61d8327deb882cf99;4970 1012 3456 7890,302 555 4381,NY')
    assert masked == ('ACME acme.com 1,250,000 rows, 2.500.000 lines 2026 - email, password | [mail];[number];[date];[ip];[hash];[number],[number],NY'), masked

    # The other software: same chain, other pages
    other = forums.parse_forum({'name': f'{name}-bf', 'url': 'https://forum.example.org/', 'sections': ['forums/leaks'],
                                'engine': 'breachforums', 'via': 'browser', 'direct': True, 'pause': 0})
    identifiers = [str(uuid4()), str(uuid4())]

    def row(last):
        return f"""<h1>Leaks</h1><ul><li><h3><span>Reply to view</span><a href="/threads/some-title-x1y2">Smoketitle</a></h3>
          <time datetime="2026-12-20T10:00:00.000Z">1h ago</time><time datetime="{last}">4h ago</time></li><li>menu</li></ul>"""

    def article(number):
        return f"""<article id="post-{identifiers[number - 1]}"><a href="/u/bob"><span class="truncate">Bob</span><span>VIP</span></a>
          <time datetime="2020-01-01T00:00:00.000Z">joined</time><div><div><time datetime="2026-12-20T10:00:0{number}.000Z">1h</time>
          <a href="/threads/some-title-x1y2#post-{identifiers[number - 1]}">#{'<!-- -->' if number == 1 else ''}{number}</a></div><div>smokebody{number}</div></div></article>"""

    hidden = '<p>Reply to view</p><p>This thread hides its content until you reply</p>'
    pages = {'forums/leaks?sort=new': row('2026-12-20T10:00:01.000Z'),
             'threads/some-title-x1y2': article(1).replace('smokebody1', hidden)}
    asked = []

    def browser(url, direct, *_):
        asked.append((url.removeprefix(config['url']), direct))
        return (pages.get(asked[-1][0], ''), '') if direct else ('', 'challenge')

    with mock.patch.object(forums, 'from_browser', browser):
        assert forums.visit(other, state) == 1
        assert asked == [('forums/leaks?sort=new', False), ('forums/leaks?sort=new', True), ('threads/some-title-x1y2', True)], asked

        def imported_too():
            assert Forum(other['name']).exists_post(identifiers[0]), 'post not imported'

        retry(imported_too, 60)
        gid = Forum(other['name']).get_post_global_id(identifiers[0])
        first_post = ail_objects.get_obj_from_global_id(gid if gid.startswith('post:') else f'post::{gid}')
        assert first_post.get_content().strip() == 'Smoketitle', first_post.get_content()
        pages['forums/leaks?sort=new'] = row('2026-12-20T10:00:02.000Z')
        pages['threads/some-title-x1y2'] = article(1) + '<a href="/threads/some-title-x1y2?page=2">2</a>'
        pages['threads/some-title-x1y2?page=2'] = article(2)
        assert forums.visit(other, state) == 1 and asked[-1] == ('threads/some-title-x1y2?page=2', True)
        assert forums.visit(other, state) == 0
    # A site that does not let the browser in is not asked for its other sections
    refused = mock.Mock(return_value=('', 'challenge'))
    with mock.patch.object(forums, 'from_browser', refused):
        try:
            forums.visit({**other, 'sections': ['forums/leaks', 'forums/more'], 'direct': False}, state)
            raise AssertionError('refusal not reported')
        except forums.Refused:
            pass
    assert refused.call_count == 1, refused.call_args_list
    posted, = forums.parse_breachforums_thread(article(2), other)
    assert posted == {'id': identifiers[1], 'timestamp': 1797760802, 'text': 'smokebody2', 'links': [], 'author': 'Bob',
                      'author_id': 'bob'}, posted
    print('forums: ok')


def test_chats():
    """From the preview of a channel to its messages in AIL, found by a tracker."""
    import chats
    import forums
    from unittest import mock
    from lib import Tracker
    from lib.objects.Chats import Chat
    from lib.objects.UsersAccount import UserAccount

    name = f'Smoke{uuid4().hex[:8]}'
    config = {'channels': [name], 'frequency': '6h', 'chats': True, 'pause': 0, 'maxPages': 3}
    channel, = chats.parse_channels(config)
    assert chats.parse_channels({'channels': [name]}) == []
    for change in ({'channels': ['a b']}, {'channels': [name, name.lower()]}, {'frequency': 'x'}, {'maxPages': 0},
                   {'chats': 'yes'}, {'chats': False}, {'comments': ['other']}, {'members': ['a b']}, {'members': [name.lower()]}, {'members': [123]}):
        try:
            chats.parse_channels({**config, **change})
        except ValueError:
            continue
        raise AssertionError(f'accepted: {change}')

    def page(first, last):
        return '<div class="tgme_channel_info_header_title">Smoke channel</div>' + ''.join(
            f"""<div class="tgme_widget_message" data-post="{name}/{i}"><div class="js-message_reply_text">quoted</div>
            <div class="tgme_widget_message_text js-message_text">smokechat{i}<br><a href="https://leak.example.net/{i}">get</a>
            </div><div class="tgme_widget_message_document_title">dump{i}.zip</div><a class="tgme_widget_message_date">
            <time datetime="2026-12-20T10:00:{i:02d}+00:00">10:00</time></a></div>""" for i in range(first, last + 1))

    posts, asked, queued = [10], [], []

    def fetch(_, url):
        asked.append(url.partition('?')[2])
        before = int(asked[-1].removeprefix('before=') or posts[0] + 1)
        return (page(max(1, before - 5), before - 1) if posts[0] else ''), ''

    uuid = Tracker.create_tracker('word', 'smokechat8', ail_users.get_user_org('admin@admin.test'), 'admin@admin.test', 1)
    time.sleep(35)  # the modules read the trackers again every 30 seconds
    state = forums.State(f'test:{name}')
    with mock.patch.object(forums, 'fetch', fetch):
        assert chats.visit(channel, state) == 5 and asked == [''], 'the first visit reads one page'
        assert chats.visit(channel, state) == 0
        with mock.patch.object(forums, 'queue', queued.append):
            posts[0] = 22
            asked.clear()
            assert chats.visit(channel, state) == 12 and asked == ['', 'before=18', 'before=13']
            assert [m['meta']['id'] for m in queued] == list(range(11, 23)), 'lost or repeated messages'
            posts[0] = 0
            assert chats.visit(channel, state) is None and state.last('telegram', name.lower()) == '22'
    # The comments
    def answers(*numbers):
        return '<div class="tgme_post_discussion"></div>' + ''.join(
            f"""<div class="tgme_widget_message" data-post-id="{i}"><div class="tgme_widget_message_author">
            <a class="tgme_widget_message_author_name" {'href="https://t.me/Some_One"' if i % 2 else ''}>Some One</a></div>
            <div class="js-reply_tpl"><span class="tgme_widget_message_author_name">quoted</span></div>
            <div class="js-message_text">comment{i}</div><a class="tgme_widget_message_date">
            <time datetime="2026-12-20T10:00:00+00:00">10:00</time></a></div>""" for i in numbers)

    talk, = chats.parse_channels({**config, 'comments': [name.lower()]})
    pages = {21: '', 22: answers(501, 502)}
    asked.clear()
    queued.clear()
    with mock.patch.object(forums, 'queue', queued.append), mock.patch.object(
            forums, 'fetch', lambda _, url: asked.append(url) or (pages.get(int(url.split('/')[4].split('?')[0]), answers()), '')
            if 'discussion=1' in url else fetch(_, url)):
        posts[0] = 22
        for _ in range(2):
            assert chats.visit(talk, state) == 0
        assert [m['meta']['id'] for m in queued] == [501, 502] and len(asked) == 12, 'five messages at each visit'
        pages[21], pages[22] = answers(499), answers(502, 503)
        chats.visit(talk, state)
        assert [m['meta']['id'] for m in queued] == [501, 502, 499, 503], 'lost or repeated comments'
        senders = [m['meta']['sender'] for m in queued]
        assert senders[0] == {'id': 'some_one', 'username': 'Some_One', 'firstname': 'Some One'}
        assert set(senders[1]) == {'id', 'firstname'} and senders[1]['firstname'] == 'Some One'
        assert queued[0]['meta']['chat'] == {'id': f'{name.lower()}-comments', 'name': 'Smoke channel (comments)', 'info': ''}
    assert chats.parse_comments('<p>Please open Telegram</p>') is None and chats.parse_comments(answers()) == []
    forums.queue(queued[0])
    # With an account
    from types import SimpleNamespace as Fake
    member = chats.parse_channels({**config, 'channels': [], 'members': [-1001234567890]})[0]
    known = {'sender': Fake(first_name='Some', last_name=None, username='someone'), 'sender_id': 42, 'post_author': None, 'post': False,
             'action': None, 'date': datetime.datetime(2026, 12, 20, tzinfo=datetime.timezone.utc)}
    history = [Fake(id=i, message=f'text{i} here', entities=[Fake(url='https://leak.example.net/')], file=Fake(name=f'd{i}.zip'), **known)
               for i in range(1, 101)]
    limits = []

    class Client:
        async def iter_dialogs(self):
            yield Fake(id=-1001234567890, entity=Fake(title='Private group'))

        async def iter_messages(self, _, limit, min_id=0, reverse=False):
            limits.append(limit)
            for m in [m for m in (history if reverse else history[::-1]) if m.id > min_id][:limit]:
                yield m
    queued.clear()
    with mock.patch.object(forums, 'queue', queued.append), mock.patch.object(
            chats, 'from_account', lambda *args: asyncio.run(chats.read_group(Client(), *args))):
        state.read('telegram', member['name'], 30)
        assert [chats.visit(member, state) for _ in range(3)] == [60, 10, 0] and limits == [60] * 3
        assert [m['meta']['id'] for m in queued] == list(range(31, 101)), 'lost or repeated messages'
        assert queued[0]['meta']['sender'] == {'id': '42', 'firstname': 'Some', 'username': 'someone'}
        assert 'username' not in queued[0]['meta']['chat'] and queued[0]['meta']['chat']['name'] == 'Private group'
        assert chats.visit({**member, 'name': '-1009'}, state) is None, 'a group that was not joined'
    assert chats.parse_message(history[0])['text'] == 'text1 here\nhttps://leak.example.net/\nd1.zip'
    forwarded = Fake(**{**vars(history[0]), 'message': '', 'entities': [], 'file': None, 'photo': object(),
                                         'forward': Fake(chat=Fake(title='Origin', username='origin'))})
    assert chats.parse_message(forwarded, 'somegroup')['text'] == \
        f'[photo] https://t.me/somegroup/{forwarded.id}\nForwarded from Origin https://t.me/origin'
    assert chats.visit(member, state) is None, 'without an account'
    message = chats.parse_page(page(7, 7))['messages'][0]
    assert message['text'] == 'smokechat7\nget\nhttps://leak.example.net/7\ndump7.zip', message
    assert message['timestamp'] == 1797760807
    assert chats.get_sender(channel, {'title': 'Smoke channel'}, message) == \
        {'id': name.lower(), 'firstname': 'Smoke channel', 'username': name}
    signed, = chats.parse_page(page(7, 7).replace('<a class="tgme_widget_message_date">',
                                                  '<span class="tgme_widget_message_from_author">Someone</span>'
                                                  '<a class="tgme_widget_message_date">'))['messages']
    assert chats.get_sender(channel, {}, signed)['firstname'] == 'Someone'
    source = '<div>Forwarded from <a class="tgme_widget_message_forwarded_from_name" href="https://t.me/origin/3">Origin</a></div>'
    media = f"""<div class="tgme_widget_message" data-post="{name}/9">{source}<a class="tgme_widget_message_photo_wrap"></a>
        <a class="tgme_widget_message_date"><time datetime="2026-12-20T10:00:00+00:00">10:00</time></a></div>"""
    assert [m['text'] for m in chats.parse_page(media)['messages']] == [
        f'[photo] https://t.me/{name}/9\nForwarded from Origin https://t.me/origin/3']

    def found():
        objs = [o for o in Tracker.Tracker(uuid).get_objs() if o[0] == 'message']
        assert len(objs) == 1, f'the tracker found {objs}'
        instance = objs[0][2].split('/')[0]
        assert Chat(name.lower(), instance).get_name() == 'Smoke channel'
        assert UserAccount(name.lower(), instance).get_first_name() == 'Smoke channel'
        assert Chat(f'{name.lower()}-comments', instance).get_name() == 'Smoke channel (comments)'
        assert UserAccount('some_one', instance).get_first_name() == 'Some One'

    retry(found, 90)
    Tracker.Tracker(uuid).delete()

    # The search accepts a chat protocol that was not there when the interface started
    from unittest import mock
    from lib import search_engine
    with mock.patch.object(search_engine, 'INDEX_NAMES', ['title']):
        assert search_engine.api_check_indexes(['title', 'ctelegram'])[1] == 200
        assert search_engine.api_check_indexes(['cunknown'])[1] == 404
    print('chats: ok')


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
test_without_internet()
test_misp_modules()
test_schedules()
test_watch()
test_forums()
test_chats()
test_lacus()
if '--tor' in sys.argv:
    from lib.crawlers import get_default_user_agent
    # Lacus picks the browser from the user agent: Firefox for the one of AIL, then one that is not in the image.
    capture(TOR_CHECK, '"IsTor":true', get_default_user_agent())
    capture(ONION, 'Tor Project', 'unknown')
print('smoke test passed')
