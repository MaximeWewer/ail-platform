#!/usr/bin/env python3
"""Open pages in a real browser window and print what they show, one JSON object per line.

    capture.py --proxy socks5://tor:9050 URL [URL...]
    capture.py --direct URL                    without any proxy: the site sees the address of this host

For the pages that Lacus cannot read because they check the browser first. The text of the page is
returned, never its images. "status" is one of:

    ok          the page itself
    challenge   the check was not passed before --timeout
    blocked     the site refuses this address: another browser changes nothing
    error       no answer
"""
import argparse
import asyncio
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit

import nodriver

CHALLENGE = re.compile(r'<title>\s*Just a moment|_cf_chl_opt', re.I)
BLOCKED = re.compile(r'<title>\s*(Attention Required! \| Cloudflare|Access denied)|you have been blocked', re.I)
NET_ERROR = re.compile(r'\bERR_[A-Z0-9_]+')
SIZE = (1280, 900)


def classify(html, address=''):
    """Status of a page, from its HTML and its address."""
    if address.startswith('chrome-error://') or 'id="main-frame-error"' in html:
        return 'error'
    if BLOCKED.search(html):
        return 'blocked'
    if CHALLENGE.search(html):
        return 'challenge'
    return 'ok' if len(html) > 200 else 'error'


def browser_args(proxy):
    args = [f'--window-size={SIZE[0]},{SIZE[1]}', '--disable-dev-shm-usage', '--disable-gpu',
            '--mute-audio']
    if proxy:
        host = urlsplit(proxy).hostname
        # Names are resolved by the proxy, and nothing goes around it.
        args += [f'--proxy-server={proxy}', f'--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE {host}',
                 '--force-webrtc-ip-handling-policy=disable_non_proxied_udp', '--disable-quic']
    return args


async def read(tab):
    html = await tab.get_content()
    address = await tab.evaluate('location.href')
    return html, address if isinstance(address, str) else ''


async def capture(url, proxy, timeout):
    """A new browser and a new profile for each page: nothing is carried from one site to another."""
    start = time.monotonic()
    result = {'url': url, 'proxy': bool(proxy), 'status': 'error', 'clicks': 0}
    with tempfile.TemporaryDirectory() as profile:
        browser = await nodriver.start(
            headless=False, sandbox=False, user_data_dir=profile, browser_args=browser_args(proxy),
            browser_executable_path=os.environ.get('BROWSER') or None)
        try:
            tab = await browser.get(url)
            html, address = '', ''
            while time.monotonic() - start < timeout:
                await asyncio.sleep(3)
                try:
                    html, address = await read(tab)
                except Exception as e:  # the page is being replaced
                    result['error'] = type(e).__name__
                    continue
                result['status'] = classify(html, address)
                if result['status'] in ('ok', 'blocked') or (result['status'] == 'error' and address):
                    break
                if result['status'] == 'challenge' and time.monotonic() - start > 9:
                    try:
                        await asyncio.wait_for(tab.verify_cf(), 15)
                        result['clicks'] += 1
                    except Exception:  # no box to tick yet
                        pass
            if result['status'] == 'ok':
                await asyncio.sleep(2)
                html, address = await read(tab)
                result.pop('error', None)
            elif result['status'] == 'error' and (found := NET_ERROR.search(html)):
                result['error'] = found[0]
            title = re.search(r'<title[^>]*>(.*?)</title>', html, re.S | re.I)
            result.update(final_url=address, title=title[1].strip() if title else '', html=html)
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
    for url in args.urls:
        try:
            result = await asyncio.wait_for(capture(url, args.proxy, args.timeout), args.timeout + 40)
        except Exception as e:
            result = {'url': url, 'proxy': bool(args.proxy), 'status': 'error', 'error': f'{type(e).__name__}: {e}'}
        failed += result['status'] != 'ok'
        if args.summary:
            result['length'] = len(result.pop('html', ''))
        print(json.dumps(result, ensure_ascii=False), flush=True)
    return failed


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    way = parser.add_mutually_exclusive_group(required=True)
    way.add_argument('--proxy', help='socks5://host:port')
    way.add_argument('--direct', action='store_true', help='no proxy, on purpose')
    parser.add_argument('--timeout', type=int, default=75, help='seconds for each page (75)')
    parser.add_argument('--summary', action='store_true', help='length of the page instead of its content')
    parser.add_argument('urls', nargs='+')
    args = parser.parse_args()
    if args.proxy and not re.fullmatch(r'socks5://[\w.-]+:\d+', args.proxy):
        parser.error('--proxy must be socks5://host:port')
    if any(urlsplit(u).scheme not in ('http', 'https') for u in args.urls):
        parser.error('only http and https addresses')
    os.chdir(tempfile.gettempdir())  # nodriver writes its screenshots there
    server = start_display()
    try:
        return 1 if nodriver.loop().run_until_complete(run(args)) else 0
    finally:
        if server:
            server.terminate()


if __name__ == '__main__':
    sys.exit(main())
