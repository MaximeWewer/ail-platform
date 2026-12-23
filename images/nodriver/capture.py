#!/usr/bin/env python3
"""Open pages in a real browser window and print what they show, one JSON object per line.

    capture.py --proxy socks5://tor:9050 URL [URL...]
    capture.py --direct URL                    without any proxy: the site sees the address of this host
    capture.py --serve 7200 --proxy ...        POST /capture {"url": "...", "direct": false, "click": "Enter"},
                                               one page at a time. "click" is optional, as --click.
                                               "direct" is refused unless ALLOW_DIRECT=true

For the pages that Lacus cannot read because they check the browser first. The text of the page is
returned, never its images. "status" is one of:

    ok          the page itself
    challenge   the check was not passed before --timeout. The boxes of Cloudflare and ALTCHA are ticked, the pages that only
                ask to wait are waited for, and --click names the button of a site that has its own
    blocked     the site refuses this address: another browser changes nothing
    login       the account was refused: no other try before the service restarts
    error       no answer

Accounts, for the MyBB forums that only their members can read. The service takes them from --accounts, a directory
with the files <name>.url, <name>.username and <name>.password, and a request names one: {"url": "...", "account":
"<name>"}. An account is only sent to the site of its url, and never without the proxy.
"""
import argparse
import asyncio
import contextlib
import hashlib
import http.server
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import nodriver
from nodriver import cdp
from nodriver.core.browser import HTTPApi

CHALLENGE = re.compile(r'<title>\s*Just a moment|_cf_chl_opt', re.I)
# Pages that let the browser in by themselves: DDoS-Guard, Anubis and the like.
WAITING = re.compile(r"<title>\s*(DDoS-Guard|Making sure you(?:'|&#39;|&#x27;|’)re not a bot|Checking your browser)"
                     r'|id="anubis_challenge"', re.I)
# A page that only holds the box of ALTCHA. The same box in a form of the site is not a check at the door.
ALTCHA = re.compile(r'<title>[^<]*(?:verif|human|robot|security check)[^<]*</title>.*<altcha-widget', re.I | re.S)
TICK_ALTCHA = """(() => {
    const box = document.querySelector('altcha-widget input[type=checkbox]');
    if (!box || box.checked) return false;
    box.click();
    return true;
})()"""
BLOCKED = re.compile(r'<title>\s*(Attention Required! \| Cloudflare|Access denied)|you have been blocked', re.I)
NET_ERROR = re.compile(r'\bERR_[A-Z0-9_]+')
MEMBER = 'action=logout'
SIZE = (1280, 900)
# Centre of the visible button that has this text, or nothing.
FIND_BUTTON = """(text => {
    for (const e of document.querySelectorAll('button, a, label, input[type=submit], input[type=button], [role=button]')) {
        const box = e.getBoundingClientRect();
        if ((e.innerText || e.value || '').trim().toLowerCase() !== text.toLowerCase() || !box.width || !box.height) continue;
        e.scrollIntoView({block: 'center'});
        const now = e.getBoundingClientRect();
        return `${now.x + now.width / 2} ${now.y + now.height / 2}`;
    }
    return '';
})(%s)"""
PROFILES = os.path.join(tempfile.gettempdir(), 'profiles')


def classify(html, address=''):
    """Status of a page, from its HTML and its address."""
    if address.startswith('chrome-error://') or 'id="main-frame-error"' in html:
        return 'error'
    if BLOCKED.search(html):
        return 'blocked'
    if CHALLENGE.search(html) or WAITING.search(html) or ALTCHA.search(html):
        return 'challenge'
    return 'ok' if len(html) > 200 else 'error'


def browser_args(proxy, url=''):
    args = [f'--window-size={SIZE[0]},{SIZE[1]}', '--disable-dev-shm-usage', '--disable-gpu',
            '--mute-audio']
    if proxy:
        host = urlsplit(proxy).hostname
        # Names are resolved by the proxy, and nothing goes around it.
        args += [f'--proxy-server={proxy}', f'--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE {host}',
                 '--force-webrtc-ip-handling-policy=disable_non_proxied_udp', '--disable-quic']
    site = urlsplit(url)
    if (site.hostname or '').endswith('.onion') and site.scheme == 'http':
        # Tor already encrypts it. As in Tor Browser, such a page may compute hashes, which ALTCHA needs.
        args.append(f'--unsafely-treat-insecure-origin-as-secure=http://{site.netloc}')
    return args


async def read(tab):
    html = await tab.get_content()
    address = await tab.evaluate('location.href')
    return html, address if isinstance(address, str) else ''


# The box of the login form, either ALTCHA or a button of the site.
FIND_LOGIN_BOX = """(() => {
    const form = document.querySelector('[name=password]').form;
    const box = form.querySelector('altcha-widget input[type=checkbox], [role=checkbox]');
    if (!box) return 'none';
    box.scrollIntoView({block: 'center'});
    const at = box.getBoundingClientRect();
    return `${at.x + at.width / 2} ${at.y + at.height / 2}`;
})()"""
FILL_LOGIN = """((name, password) => {
    const form = document.querySelector('[name=password]').form;
    for (const [field, value] of [['username', name], ['password', password]]) {
        const input = form.querySelector(`[name=${field}]`);
        input.value = value;
        for (const event of ['input', 'change']) input.dispatchEvent(new Event(event, {bubbles: true}));
    }
    const remember = form.querySelector('[name=remember]');
    if (remember && !remember.checked) remember.click();
})(%s, %s)"""
LOGIN_TOKEN = """[...document.querySelector('[name=password]').form.querySelectorAll('[name=altcha], input[name$=_token]')]
    .some(x => x.value.length > 0)"""
SEND_LOGIN = "document.querySelector('[name=password]').form.querySelector('[type=submit]').click()"


class Refused(Exception):
    pass


class Account:
    """An account of a forum, and its session, kept between two pages."""

    def __init__(self, directory, name):
        if not re.fullmatch(r'[a-z0-9][a-z0-9-]{1,40}', name):
            raise ValueError('name of an account: lower case letters, digits and hyphens')
        try:
            self.url, self.username, self.password = (
                Path(directory, f'{name}.{field}').read_text().strip() for field in ('url', 'username', 'password'))
        except OSError:
            raise ValueError(f'no account {name}') from None
        if not self.url.endswith('/') or not self.username or not self.password:
            raise ValueError(f'account {name}: an url that ends with /, a username and a password')
        self.session = Path(tempfile.gettempdir(), f'session-{name}.json')
        self.refused = Path(tempfile.gettempdir(), f'refused-{name}')

    def allows(self, url):
        return urlsplit(url)[:2] == urlsplit(self.url)[:2]

    async def restore(self, tab):
        """The browser forgets the session when it stops: it is put back."""
        if self.session.exists():
            cookies = [cdp.network.Cookie.from_json(c) for c in json.loads(self.session.read_text())]
            await tab.send(cdp.network.set_cookies([cdp.network.CookieParam(
                name=c.name, value=c.value, domain=c.domain, path=c.path, secure=c.secure, http_only=c.http_only)
                for c in cookies]))

    async def save(self, tab):
        cookies = await tab.send(cdp.network.get_cookies([self.url]))
        self.session.touch(mode=0o600)
        self.session.write_text(json.dumps([c.to_json() for c in cookies]))

    async def login(self, tab):
        """One try. A refusal is remembered: insisting is how an account gets banned."""
        if self.refused.exists():
            raise Refused(self.refused.read_text())
        await tab.get(f'{self.url}member.php?action=login')
        for _ in range(10):
            await asyncio.sleep(2)
            if 'name="password"' in await tab.get_content():
                break
        else:
            raise RuntimeError('no login form')
        await asyncio.sleep(3)  # the box is there before it works
        await tab.evaluate(FILL_LOGIN % (json.dumps(self.username), json.dumps(self.password)))
        if await tab.evaluate(FIND_LOGIN_BOX) != 'none':
            for second in range(50):
                if second % 20 == 0:  # a click during the check would start it again
                    await tab.mouse_click(*map(float, (await tab.evaluate(FIND_LOGIN_BOX)).split()))
                await asyncio.sleep(1)
                if await tab.evaluate(LOGIN_TOKEN) is True:
                    break
            else:
                raise RuntimeError('the box of the login form was not accepted')
        await tab.evaluate(SEND_LOGIN)
        for _ in range(10):
            await asyncio.sleep(2)
            with contextlib.suppress(Exception):  # the page is being replaced
                if MEMBER in await tab.get_content():
                    return
        self.refused.write_text('login refused: check the account by hand, then restart the service')
        raise Refused(self.refused.read_text())


def profile(url, proxy, directory):
    """Where the browser keeps its cookies: a new directory for each page, or one for each site and way out."""
    if not directory:
        return tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    name = hashlib.sha256(f'{urlsplit(url).netloc} {proxy}'.encode()).hexdigest()[:24]
    path = os.path.join(directory, name)
    os.makedirs(path, mode=0o700, exist_ok=True)
    for lock in ('SingletonLock', 'SingletonCookie', 'SingletonSocket'):  # left by a browser that was killed
        with contextlib.suppress(FileNotFoundError):
            os.unlink(os.path.join(path, lock))
    return contextlib.nullcontext(path)


class PatientApi(HTTPApi):
    """nodriver gives the browser 3 seconds to start: not enough for the first one in a sandbox such as gVisor."""

    async def get(self, endpoint):
        end = time.monotonic() + 30
        while True:
            try:
                return await super().get(endpoint)
            except OSError:
                if time.monotonic() > end:
                    raise
                await asyncio.sleep(0.5)


nodriver.core.browser.HTTPApi = PatientApi


async def loaded(tab, timeout=25):
    """Wait for the end of the page: through Tor, it can arrive slowly."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        with contextlib.suppress(Exception):  # the page is being replaced
            if await tab.evaluate('document.readyState') == 'complete':
                return
        await asyncio.sleep(0.5)


async def button(tab, text):
    """Position of the button of the site, None when the page has no such button."""
    found = await tab.evaluate(FIND_BUTTON % json.dumps(text)) if text else ''
    return [float(x) for x in found.split()] if found and isinstance(found, str) else None


async def capture(url, proxy, timeout, profiles=None, click=None, account=None):
    """A new browser for each page: nothing is carried from one site to another."""
    start = time.monotonic()
    result = {'url': url, 'proxy': bool(proxy), 'status': 'error', 'clicks': 0}
    with profile(url, proxy, profiles) as directory:
        browser = await nodriver.start(
            headless=False, sandbox=False, user_data_dir=directory, browser_args=browser_args(proxy, url),
            browser_executable_path=os.environ.get('BROWSER') or None)
        end = time.monotonic() + timeout  # the start of the browser does not count
        try:
            if account:
                await account.restore(await browser.get('about:blank'))
            tab = await browser.get(url)
            html, address = '', ''
            while time.monotonic() < end:
                await asyncio.sleep(3)
                try:
                    html, address = await read(tab)
                    place = await button(tab, click)
                except Exception as e:  # the page is being replaced
                    result['error'] = type(e).__name__
                    continue
                result['status'] = classify(html, address)
                if place and result['status'] == 'ok':
                    result['status'] = 'challenge'
                    await tab.mouse_click(*place)
                    result['clicks'] += 1
                    continue
                if result['status'] in ('ok', 'blocked') or (result['status'] == 'error' and address):
                    break
                if ALTCHA.search(html):
                    with contextlib.suppress(Exception):  # the page is being replaced
                        result['clicks'] += await tab.evaluate(TICK_ALTCHA) is True
                if CHALLENGE.search(html) and time.monotonic() - start > 9:
                    try:
                        await asyncio.wait_for(tab.verify_cf(), 15)
                        result['clicks'] += 1
                    except Exception:  # no box to tick yet
                        pass
            if result['status'] == 'ok':
                member = not account or MEMBER in html
                if not member and result['clicks']:  # the page that follows a check does not tell who is logged in
                    await tab.get(url)
                    await loaded(tab)
                    await asyncio.sleep(2)
                    member = MEMBER in await tab.get_content()
                    if member:
                        await account.save(tab)  # with the pass that the check gave
                if not member:
                    await account.login(tab)
                    await loaded(tab)
                    await account.save(tab)
                if result['clicks'] or not member:  # what follows a check is not always the page that was asked for
                    await tab.get(url)
                    await asyncio.sleep(2)
                await loaded(tab)
                await asyncio.sleep(2)
                html, address = await read(tab)
                result['status'] = classify(html, address)
                result.pop('error', None)
            elif result['status'] == 'error' and (found := NET_ERROR.search(html)):
                result['error'] = found[0]
            title = re.search(r'<title[^>]*>(.*?)</title>', html, re.S | re.I)
            result.update(final_url=address, title=title[1].strip() if title else '', html=html)
        except Refused as e:
            result.update(status='login', error=str(e))
        finally:
            browser.stop()
            await asyncio.sleep(1)
    result['seconds'] = round(time.monotonic() - start, 1)
    return result


def start_display():
    """Browsers without a window are easier to refuse: give them a screen in memory."""
    if os.environ.get('DISPLAY'):
        return None
    read_end, write_end = os.pipe()
    server = subprocess.Popen(
        ['Xvfb', '-displayfd', str(write_end), '-screen', '0', f'{SIZE[0]}x{SIZE[1]}x24', '-nolisten', 'tcp'],
        pass_fds=[write_end], stderr=subprocess.DEVNULL)
    os.close(write_end)
    with os.fdopen(read_end) as pipe:
        number = pipe.readline().strip()
    if not number:
        sys.exit('Xvfb did not start')
    os.environ['DISPLAY'] = f':{number}'
    return server


async def run(args):
    failed = 0
    account = Account(args.accounts, args.account) if args.account else None
    for url in args.urls:
        try:
            result = await asyncio.wait_for(capture(url, args.proxy, args.timeout, args.profiles, args.click, account), args.timeout + 80)
        except Exception as e:
            result = {'url': url, 'proxy': bool(args.proxy), 'status': 'error', 'error': f'{type(e).__name__}: {e}'}
        failed += result['status'] != 'ok'
        if args.summary:
            result['length'] = len(result.pop('html', ''))
        print(json.dumps(result, ensure_ascii=False), flush=True)
    return failed


class Handler(http.server.BaseHTTPRequestHandler):
    """Each page is read by a process of its own, killed with its browser when it takes too long."""
    lock = threading.Lock()
    args = None

    def answer(self, code, body):
        body = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.answer(*((200, {'status': 'up'}) if self.path == '/health' else (404, {'error': 'not found'})))

    def do_POST(self):
        try:
            data = json.loads(self.rfile.read(min(int(self.headers.get('Content-Length') or 0), 10000)))
            url, direct, click = data['url'], data.get('direct', False), data.get('click') or ''
            account = data.get('account') or ''
            if self.path != '/capture' or urlsplit(url).scheme not in ('http', 'https') \
                    or not isinstance(direct, bool) or not isinstance(click, str) or not isinstance(account, str):
                raise ValueError
        except (ValueError, KeyError, TypeError, AttributeError):
            return self.answer(400, {'status': 'error', 'error': 'expected {"url": "http...", "direct": false}'})
        if direct and os.environ.get('ALLOW_DIRECT') != 'true':
            return self.answer(403, {'status': 'error', 'error': 'direct access is not allowed'})
        if account:
            try:
                if direct or not Account(self.args.accounts or '', account).allows(url):
                    raise ValueError('an account is only for its own site, through the proxy')
            except ValueError as e:
                return self.answer(400, {'status': 'error', 'error': str(e)})
        way = ['--direct'] if direct else ['--proxy', self.args.proxy]
        command = [sys.executable, os.path.abspath(__file__), *way, '--timeout', str(self.args.timeout),
                   '--profiles', PROFILES, f'--click={click}',
                   f'--accounts={self.args.accounts or ""}', f'--account={account}', '--', url]
        with self.lock:
            process = subprocess.Popen(command, stdout=subprocess.PIPE, start_new_session=True)
            try:
                output, _ = process.communicate(timeout=self.args.timeout + 100)
            except subprocess.TimeoutExpired:
                output = b''
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, 9)
            process.wait()
        lines = [line for line in output.splitlines() if line.startswith(b'{')]
        result = lines[-1] if lines else json.dumps({'url': url, 'status': 'error', 'error': 'no result'}).encode()
        print(json.dumps({k: v for k, v in json.loads(result).items() if k != 'html'}, ensure_ascii=False), flush=True)
        self.answer(200, result)

    def log_message(self, *_):
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    way = parser.add_mutually_exclusive_group(required=True)
    way.add_argument('--proxy', help='socks5://host:port')
    way.add_argument('--direct', action='store_true', help='no proxy, on purpose')
    parser.add_argument('--timeout', type=int, default=75, help='seconds for each page (75)')
    parser.add_argument('--summary', action='store_true', help='length of the page instead of its content')
    parser.add_argument('--click', metavar='TEXT', help='text of a button to press before the page')
    parser.add_argument('--accounts', metavar='DIRECTORY', help='files of the accounts')
    parser.add_argument('--account', metavar='NAME', help='account to read the pages with')
    parser.add_argument('--profiles', help='directory where the cookies of each site are kept')
    parser.add_argument('--serve', type=int, metavar='PORT')
    parser.add_argument('urls', nargs='*')
    args = parser.parse_args()
    if args.proxy and not re.fullmatch(r'socks5://[\w.-]+:\d+', args.proxy):
        parser.error('--proxy must be socks5://host:port')
    if any(urlsplit(u).scheme not in ('http', 'https') for u in args.urls):
        parser.error('only http and https addresses')
    if args.account:
        account = Account(args.accounts or '', args.account)
        if args.direct or not all(map(account.allows, args.urls)):
            parser.error('an account is only for its own site, through the proxy')
    if bool(args.serve) == bool(args.urls) or (args.serve and args.direct):
        parser.error('give addresses, or --serve with --proxy')
    if args.serve:
        Handler.args = args
        start_display()
        return http.server.ThreadingHTTPServer(('', args.serve), Handler).serve_forever()
    os.chdir(tempfile.gettempdir())  # nodriver writes its screenshots there
    server = start_display()
    try:
        return 1 if nodriver.loop().run_until_complete(run(args)) else 0
    finally:
        if server:
            server.terminate()


if __name__ == '__main__':
    sys.exit(main())
