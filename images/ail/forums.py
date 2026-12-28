"""Read forums into the Forums view of AIL: sections, threads, posts and authors.

    launcher.py forums <file>           read the forums of the watch list, for ever
    launcher.py forums --once <file>    read each of them once

AIL has the pages and the importer of this view, but its public code has no crawler for them. This one reads the
pages that anybody can see, or a member with `account`: no message, no attachment, no image. MyBB, and the software of the last BreachForums.

A section lists its threads, the last created first when the forum can, with the date of their last post. A new thread
is read from its first page, a thread with new posts from its last one, the others are left alone. The first post
starts with the title of its thread, so that the trackers see it. The pages of a section are read until the point where
the last visit stopped. With `pages`, the older ones follow, a few threads at each visit.

With `titles: true`, no thread is opened: the title, the author, the date and the address of each new thread of the first
`pages` pages, and nothing else. Many more threads, with far fewer pages read.

Environment:
    FORUMS_BROWSER_URL   nodriver service, for the forums with `via: browser`
"""
import datetime
import json
import os
import random
import re
import sys
import time
import traceback
import urllib.parse
import urllib.request

import yaml
from bs4 import BeautifulSoup, Comment

KEYS = {'name', 'url', 'sections', 'frequency', 'via', 'direct', 'dateFormat', 'utcOffset', 'maxThreads', 'pause',
        'click', 'engine', 'account', 'pages', 'titles'}
CAPTURE_TIMEOUT = 180
ANNOUNCEMENTS = 20000  # last new threads kept for the API
# Lists sorted by creation: an old thread that gets an answer does not hide the new ones
NEWEST_FIRST = {'mybb': 'sortby=started&order=desc', 'breachforums': 'sort=new'}
REFUSED = re.compile(r'^(challenge|blocked|login)\b|login form')  # the other sections would get the same answer
CATCH_UP = 5  # pages of a section, at most, to find where the last visit stopped
BACKLOG = 1000  # threads of a forum kept for the next visits
TRIES = 3  # visits that try to read a thread that does not answer
EMPTY = re.compile(r'there are currently no threads in this forum', re.I)
RETRY = 3600  # seconds, after a forum that did not answer
REFUSAL = 24 * 3600  # seconds, at least, after a forum that refused: insisting makes it worse
CHALLENGE = re.compile(r'<title>\s*(Just a moment|Attention Required! \| Cloudflare|DDoS-Guard|Making sure you|Checking your browser)|_cf_chl_opt', re.I)


# # # # LIST # # # #

def parse_forum(item):
    """An entry of the list, checked and completed."""
    if not isinstance(item, dict):
        raise ValueError('an entry has at least a name, an url and sections')
    if set(item) - KEYS:
        raise ValueError(f'unknown key {", ".join(sorted(set(item) - KEYS))}')
    forum = {'frequency': '6h', 'via': 'lacus', 'direct': False, 'dateFormat': '%m-%d-%Y, %I:%M %p', 'utcOffset': 0,
             'maxThreads': 30, 'pause': 20, 'click': '', 'engine': 'mybb', 'account': '', 'pages': 1, 'titles': False, **item}
    if not re.fullmatch(r'[a-z0-9][a-z0-9-]{1,40}', str(forum.get('name'))):
        raise ValueError('name: lower case letters, digits and hyphens')
    parts = urllib.parse.urlsplit(str(forum.get('url')))
    if parts.scheme not in ('http', 'https') or '.' not in (parts.hostname or '') or not parts.path.endswith('/'):
        raise ValueError('url: http or https, ending with /')
    if not isinstance(forum.get('sections'), list) or not forum['sections']:
        raise ValueError('sections: a list of pages, such as Forum-Databases')
    for section in forum['sections']:
        if urllib.parse.urlsplit(urllib.parse.urljoin(forum['url'], str(section))).netloc != parts.netloc:
            raise ValueError(f'section {section} is on another site')
    hours = re.fullmatch(r'([1-9]\d*)h', str(forum['frequency']))
    if not hours:
        raise ValueError('frequency: a number of hours, such as 6h')
    forum['hours'] = int(hours[1])
    if forum['engine'] not in ENGINES:
        raise ValueError(f'engine is one of {", ".join(ENGINES)}')
    if forum['via'] not in ('lacus', 'browser'):
        raise ValueError('via is lacus or browser')
    if not isinstance(forum['direct'], bool) or (forum['direct'] and forum['via'] != 'browser'):
        raise ValueError('direct is true or false, with via: browser')
    if not isinstance(forum['titles'], bool):
        raise ValueError('titles is true or false')
    if not isinstance(forum['account'], str) or (forum['account'] and (forum['via'] != 'browser' or forum['direct'])):
        raise ValueError('account: the name of an account, with via: browser and without direct')
    if not isinstance(forum['click'], str) or (forum['click'] and forum['via'] != 'browser'):
        raise ValueError('click: the text of a button, with via: browser')
    if not isinstance(forum['utcOffset'], (int, float)) or not -12 <= forum['utcOffset'] <= 14:
        raise ValueError('utcOffset: hours, from -12 to 14')
    for key, low, high in (('maxThreads', 1, 200), ('pause', 0, 600), ('pages', 1, 50)):
        if not isinstance(forum[key], int) or not low <= forum[key] <= high:
            raise ValueError(f'{key}: from {low} to {high}')
    try:
        sample = datetime.datetime(2026, 12, 21, 16, 5)
        if datetime.datetime.strptime(sample.strftime(forum['dateFormat']), forum['dateFormat']) != sample:
            raise ValueError
    except ValueError:
        raise ValueError('dateFormat: a full date with its time, such as %d-%m-%y, %I:%M %p') from None
    return forum


def load(path):
    with open(path) as f:
        return [parse_forum(item) for item in (yaml.safe_load(f) or {}).get('forums') or []]


# # # # PAGES OF MYBB # # # #

def text_of(element):
    return ' '.join(element.get_text(' ').split()) if element else ''


def date_pattern(date_format):
    """Regex of the dates written with a format."""
    known = {'%d': r'\d{1,2}', '%m': r'\d{1,2}', '%y': r'\d{2}', '%Y': r'\d{4}', '%H': r'\d{1,2}', '%I': r'\d{1,2}',
             '%M': r'\d{2}', '%S': r'\d{2}', '%p': r'[AaPp][Mm]', '%B': r'[A-Za-z]+', '%b': r'[A-Za-z]+', '%A': r'[A-Za-z]+'}
    parts = re.split(r'(%[A-Za-z])', date_format)
    return re.compile(r'(?<!\d)' + ''.join(known.get(p) or re.escape(p).replace(r'\ ', r'\s*') for p in parts))


def read_date(element, forum):
    """Timestamp of a date. MyBB writes "Today" or "1 hour ago" and keeps the date in the title of the element."""
    if not element:
        return None
    text = ''
    for node in element.descendants:
        if isinstance(node, Comment) or not isinstance(node, str):
            continue
        parent = node.find_parent(title=True)
        inside = parent and element in parent.parents
        text += ' ' + (parent['title'] if inside and re.search(r'\d', parent['title']) else node)
    text = re.sub(r'\s+', ' ', text).replace(' ,', ',')
    # Some themes give no hour for the old dates: midnight, then
    day = re.split(r'\W*%[HI]', forum['dateFormat'])[0]
    for date_format in (forum['dateFormat'], day):
        found = date_pattern(date_format).search(text) if date_format else None
        if not found:
            continue
        try:
            # The spaces of the page are not always the ones of the format.
            date = datetime.datetime.strptime(re.sub(r'\s+', '', found[0]), re.sub(r'\s+', '', date_format))
        except ValueError:
            continue
        return int(date.replace(tzinfo=datetime.UTC).timestamp() - forum['utcOffset'] * 3600)
    return None


def clean_url(base, href):
    """Address of a page, without the arguments that change at each visit."""
    parts = urllib.parse.urlsplit(urllib.parse.urljoin(base, href))
    keep = [(k, v) for k, v in urllib.parse.parse_qsl(parts.query) if k in ('tid', 'fid', 'page')]
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, urllib.parse.urlencode(keep), ''))


def read_starter(row, forum):
    """Who started a thread, and when, from its row in a section."""
    links = row.find_all('a', href=re.compile(r'(?i)User-|action=profile|^/u/')) if row else []
    link = next((a for a in links if text_of(a)), None)
    if not link:
        return {'author': '', 'started': None}
    return {'author': text_of(link), 'started': read_date(link.find_parent(['div', 'td']), forum)}


def parse_section(page, url, forum):
    """Identifier, name and threads of a section."""
    soup = BeautifulSoup(page, 'lxml')
    fid = re.search(r'(?:[?&;]fid=|name="fid" value=")(\d+)', page)
    threads = []
    for subject in soup.find_all(id=re.compile(r'^tid_\d+$')):
        link = subject if subject.name == 'a' else subject.find('a', href=True)
        row = subject.find_parent('tr') or subject.find_parent(class_=re.compile('inline_row|thread'))
        if not link or not text_of(link):
            continue
        threads.append({'id': subject['id'][4:], 'title': text_of(link), 'url': clean_url(url, link['href']),
                        'last': read_date(row.find(class_='lastpost') if row else None, forum), **read_starter(row, forum)})
    for link in soup.select('.tl-row a.tl-title[href]'):  # a theme without the identifiers: the address is the only one
        thread = clean_url(url, link['href'])
        threads.append({'id': re.sub(r'\W+', '-', thread.rsplit('/', 1)[-1]).strip('-'), 'title': text_of(link), 'url': thread,
                        'last': read_date(link.find_parent(class_='tl-row').find(class_='lp-date'), forum),
                        'created': read_date(link.find_parent(class_='tl-row').find(class_='tl-when'), forum),
                        'author': read_starter(link.find_parent(class_='tl-row'), forum)['author']})
    title = text_of(soup.title)
    name = re.split(r'\s+[|]\s+', title)[0]
    return {'id': fid[1] if fid else None, 'name': name, 'threads': threads}


def element_text(body):
    """Text of an element, line by line, and its links."""
    for comment in body.find_all(string=lambda s: isinstance(s, Comment)):
        comment.extract()
    for element in body.find_all(['script', 'style']):
        element.decompose()
    links = [a['href'] for a in body.find_all('a', href=True) if a['href'].startswith(('http://', 'https://'))]
    for br in body.find_all('br'):
        br.replace_with('\n')
    text = re.sub(r'\n{3,}', '\n\n', re.sub(r'[ \t\r\xa0]+', ' ', body.get_text()))
    # The address behind the text of a link is often the only trace of a leak.
    hidden = [link for link in dict.fromkeys(links) if link not in text]
    return '\n'.join([text.strip(), *hidden]).strip(), links


def post_body(post):
    body = post.find(id=re.compile(r'^pid_\d+$')) or post.find(class_='post_body')
    return element_text(body) if body else ('', [])


def parse_thread(page, forum):
    """Posts of a page of a thread."""
    soup = BeautifulSoup(page, 'lxml')
    posts = []
    for post in soup.find_all(id=re.compile(r'^post_\d+$')):
        text, links = post_body(post)
        timestamp = read_date(post.find(class_='post_date'), forum)
        author = next((a for a in post.find_all('a', href=re.compile(r'(?i)User-|action=profile')) if text_of(a)), None)
        uid = re.search(r'uid=(\d+)', str(post).split('post_body', 1)[0])
        posts.append({'id': post['id'][5:], 'timestamp': timestamp, 'text': text, 'links': links,
                      'author': text_of(author), 'author_id': uid[1] if uid else '0'})
    return posts


def mybb_last_page(thread, forum):
    return f'{thread["url"]}{"&" if "?" in thread["url"] else "?"}page=last', ''


# # # # PAGES OF BREACHFORUMS # # # #

def iso_date(element):
    try:
        return int(datetime.datetime.fromisoformat(element['datetime']).timestamp()) if element else None
    except (KeyError, ValueError):
        return None


def parse_breachforums_section(page, url, _):
    soup = BeautifulSoup(page, 'lxml')
    threads = []
    for row in soup.find_all('li'):
        link = row.select_one('h3 a[href^="/threads/"]')
        if not link or not text_of(link):
            continue
        dates = [date for date in map(iso_date, row.find_all('time')) if date]
        # /threads/<words of the title>-<identifier>
        threads.append({'id': link['href'].partition('?')[0].rsplit('-', 1)[-1].rsplit('/', 1)[-1], 'title': text_of(link),
                        'url': clean_url(url, link['href']), 'last': max(dates, default=None),
                        'created': min(dates, default=None),
                        'author': next((text_of(a) for a in row.select('a[href^="/u/"]') if text_of(a)), '')})
    slug = urllib.parse.urlsplit(url).path.rstrip('/').rsplit('/', 1)[-1]
    return {'id': slug, 'name': text_of(soup.h1) or slug, 'threads': threads}


def parse_breachforums_thread(page, _):
    posts = []
    for post in BeautifulSoup(page, 'lxml').select('article[id^="post-"]'):
        # Written #<!-- -->1 until the scripts of the page have run
        number = next((a for a in post.find_all('a', href=re.compile(r'#post-[\w-]+$'))
                       if re.fullmatch(r'#\s*\d+', text_of(a))), None)
        body = number.parent.find_next_sibling('div') if number else None
        author = next((a for a in post.select('a[href^="/u/"]') if text_of(a)), None)
        text, links = element_text(body) if body else ('', [])
        if 'This thread hides its content until you reply' in text:
            text, links = '', []  # the title of the thread is still imported
        posts.append({'id': post['id'][5:], 'timestamp': iso_date(number.parent.find('time') if number else None),
                      'text': text, 'links': links, 'author': text_of(author.find(class_='truncate') or author) if author else '',
                      'author_id': author['href'].rsplit('/', 1)[-1] if author else '0'})
    return posts


def breachforums_last_page(thread, forum):
    page, error = fetch(forum, thread['url'])
    path = re.escape(urllib.parse.urlsplit(thread['url']).path)
    numbers = [int(n) for n in re.findall(rf'href="[^"]*{path}\?page=(\d+)', page)]
    return (f'{thread["url"]}?page={max(numbers)}' if numbers else page), error


# Threads of a section, posts of a page, and last page of a thread: its address, or the page itself
ENGINES = {'mybb': (parse_section, parse_thread, mybb_last_page),
           'breachforums': (parse_breachforums_section, parse_breachforums_thread, breachforums_last_page)}


def read_thread(forum, thread, is_new):
    if is_new:
        page, error = fetch(forum, thread['url'])
    else:
        page, error = ENGINES[forum['engine']][2](thread, forum)
        if page.startswith('http'):
            page, error = fetch(forum, page)
    return (ENGINES[forum['engine']][1](page, forum) if page else []), error


def to_feeder(forum, section, thread, posts):
    """What the importer of AIL expects, see importer/feeders/Forum_Extractor.py."""
    section_id = section['id']
    hierarchy = [{'parent_type': 'forum', 'parent_id': forum['name'], 'child_type': 'subforum', 'child_id': section_id,
                  'child_name': section['name']}]
    content = [{
        'post_id': post['id'], 'post_timestamp': post['timestamp'], 'post_state': 'visible',
        'author': {'author_id': post['author_id'], 'author_username': post['author']} if post['author'] else None,
        'content': {'text': post['text'], 'urls': post['links']}} for post in posts]
    return {'source': 'ail_feeder_forum_extractor', 'meta': {
        'status': 'success', 'forum_type': forum['engine'], 'forum_id': forum['name'], 'page_type': 'thread_page',
        'url': thread['url'], 'timestamp': int(time.time()),
        'extracted': {
            'forum_hierarchy': hierarchy,
            'current_subforum': {'subforum_id': section_id, 'subforum_name': section['name'], 'subforum_url': section['url']},
            'thread': {'thread_id': thread['id'], 'thread_title': thread['title'], 'thread_url': thread['url']},
            'posts': content}}}


# # # # CAPTURES # # # #

def from_lacus(url):
    from lib import crawlers
    lacus = crawlers.get_lacus()
    uuid = lacus.enqueue(url=url, proxy='force_tor', general_timeout_in_sec=CAPTURE_TIMEOUT // 2, with_screenshot=False,
                         with_favicon=False, force=True, user_agent=crawlers.get_default_user_agent())
    deadline = time.monotonic() + CAPTURE_TIMEOUT
    while int(lacus.get_capture_status(uuid)) != 1:
        if time.monotonic() > deadline:
            return '', 'no answer from Lacus'
        time.sleep(3)
    result = lacus.get_capture(uuid)
    page = result.get('html') or ''
    if CHALLENGE.search(page):
        return '', 'the site checks the browser: use via: browser'
    return page, '' if page else str(result.get('error') or 'empty page').split('\n')[0][:200]


def from_browser(url, direct, click='', account=''):
    request = urllib.request.Request(
        os.environ['FORUMS_BROWSER_URL'].rstrip('/') + '/capture',
        data=json.dumps({'url': url, 'direct': direct, 'click': click, 'account': account}).encode(), headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(request, timeout=CAPTURE_TIMEOUT * 2) as response:
        result = json.load(response)
    if result.get('status') == 'ok':
        return result.get('html') or '', ''
    return '', f'{result.get("status")} {result.get("error") or ""}'.strip()


def fetch(forum, url):
    """HTML of a page, or the reason why there is none."""
    try:
        if forum['via'] == 'lacus':
            return from_lacus(url)
        if not forum.get('refused'):
            page, error = from_browser(url, False, forum['click'], forum['account'])
            if page or not forum['direct']:
                return page, error
            log(f'{forum["name"]}: {error} through the proxy, going on without it')
        page, error = from_browser(url, True, forum['click'])
        forum['refused'] = bool(page)  # until the next visit
        return page, error
    except Exception as e:
        return '', f'{type(e).__name__}: {e}'


# # # # AIL # # # #

def log(message):
    """On the output, and in the file that AIL shows in Forums > Crawler status > Logs."""
    print(message, flush=True)
    try:
        with open(os.path.join(os.environ['AIL_HOME'], 'logs', 'forum_crawlers.log'), 'a') as f:
            f.write(f'{datetime.datetime.now(datetime.UTC):%Y-%m-%d %H:%M:%S} {message}\n')
    except OSError:
        pass


class State:
    """What was read last in each thread or channel, and the date of the next visits."""

    def __init__(self, prefix='forum:watch'):
        self.prefix = prefix
        from lib.ConfigLoader import ConfigLoader
        self.db = ConfigLoader().get_db_conn('Kvrocks_DB')

    def last(self, group, name):
        return self.db.hget(f'{self.prefix}:last:{group}', name)

    def read(self, group, name, last):
        self.db.hset(f'{self.prefix}:last:{group}', name, last or 0)

    def announce(self, forum, section, thread, post):
        """Keep the start of a new thread for the API, see patches/0014."""
        entry = {'forum': forum['name'], 'section': section['name'], 'thread': thread['id'], 'title': thread['title'],
                 'url': thread['url'], 'author': post['author'], 'timestamp': post['timestamp'], 'text': post['text'][:8000]}
        self.db.zadd('forum:announcements', {json.dumps(entry, ensure_ascii=False, sort_keys=True): time.time()})
        self.db.zremrangebyrank('forum:announcements', 0, -ANNOUNCEMENTS - 1)

    def page(self, group, section):
        """Next old page of a section to read."""
        return int(self.db.hget(f'{self.prefix}:older:{group}', section) or 2)

    def turn(self, group, section, page):
        self.db.hset(f'{self.prefix}:older:{group}', section, page + 1)

    def mark(self, group, section, last=None):
        """Newest thread up to which a section was read, set when it is given."""
        if last is not None:
            self.db.hset(f'{self.prefix}:newest:{group}', section, last)
        return int(self.db.hget(f'{self.prefix}:newest:{group}', section) or 0)

    def backlog(self, group, threads=None):
        """Threads found by a visit that had no room for them, set when they are given."""
        if threads is not None:
            self.db.hset(f'{self.prefix}:backlog', group, json.dumps(threads))
        return json.loads(self.db.hget(f'{self.prefix}:backlog', group) or '[]')

    def next_visit(self, name):
        return float(self.db.hget(f'{self.prefix}:next', name) or 0)

    def visited(self, name, delay):
        self.db.hset(f'{self.prefix}:next', name, int(time.time() + delay))


def queue(result):
    from importer.FeederImporter import add_json_feeder_to_queue
    add_json_feeder_to_queue(result)


def declare(forum):
    """Create the forum in AIL, or bring its name and address up to date."""
    from lib.objects.Forums import Forum
    Forum(forum['name']).create(forum['engine'], name=forum['name'], url=forum['url'])


def known_post(forum, post):
    from lib.objects.Forums import Forum
    return Forum(forum['name']).exists_post(post)


def pause(forum):
    time.sleep(forum['pause'] * random.uniform(0.5, 1.5))  # noqa: S311


class Refused(Exception):
    """The site did not let the browser in: insisting would only make it more visible."""


def list_threads(forum, path, page=1):
    """A page of a section, without threads after its end, or None when there is no answer."""
    url = urllib.parse.urljoin(forum['url'], path)
    query = '&'.join(filter(None, (NEWEST_FIRST.get(forum['engine']), f'page={page}' if page > 1 else '')))
    html, error = fetch(forum, f'{url}{"&" if "?" in url else "?"}{query}' if query else url)
    section = ENGINES[forum['engine']][0](html, url, forum) if html else None
    if section and section['id'] and not section['threads'] and (page > 1 or EMPTY.search(html)):
        return {**section, 'url': url}
    if not section or not section['id'] or not section['threads']:
        log(f'{forum["name"]}: {path}{f", page {page}" if page > 1 else ""}: {error or "no thread, a member page?"}')
        if page == 1 and REFUSED.search(error or ''):
            raise Refused
        return None
    return {**section, 'url': url}


def created(thread):
    """What puts the threads in the order of their creation: a date, or the number that MyBB gives them."""
    return thread.get('created') or (int(thread['id']) if thread['id'].isdigit() else thread['last'] or 0)


def list_new_threads(forum, path, state):
    """The first page of a section, and the next ones until the point where the visit before stopped."""
    mark = state.mark(forum['name'], path)
    order = created if NEWEST_FIRST.get(forum['engine']) else lambda t: t['last'] or 0
    section = more = list_threads(forum, path)
    page, known = 1, set()  # its last thread is the one to compare: the first ones can be old and pinned
    while more and mark and page < CATCH_UP and more['threads'] and order(more['threads'][-1]) > mark:
        if known.issuperset(t['id'] for t in more['threads']):  # MyBB gives its last page again
            break
        known.update(t['id'] for t in more['threads'])
        page += 1
        pause(forum)
        more = list_threads(forum, path, page)
        section['threads'] = section['threads'] + (more['threads'] if more else [])
    if section:  # a missing page is looked for again by the next visit
        section['mark'] = max(map(order, section['threads'])) if more else mark
    return section


def import_thread(forum, state, section, thread, is_new):
    """Send the new posts of a thread to AIL. Returns their number and the number of those without a date, or
    None when the thread did not answer."""
    posts, error = read_thread(forum, thread, is_new)
    if not posts:
        log(f'{forum["name"]}: thread {thread["id"]}: {error or "no post"}')
        return None
    if is_new:
        state.announce(forum, section, thread, posts[0])
        posts[0]['text'] = f'{thread["title"]}\n\n{posts[0]["text"]}'
    undated = sum(post['timestamp'] is None for post in posts)
    posts = [p for p in posts if p['timestamp'] is not None and p['text'] and not known_post(forum, p['id'])]
    if posts:
        queue(to_feeder(forum, section, thread, posts))
    state.read(forum['name'], thread['id'], thread['last'])
    return len(posts), undated


def visit_history(forum, state, room):
    """Threads of the older pages, for what is left of the visit: page 2 of each section, then page 3..."""
    found = undated = 0
    for page in range(2, forum['pages'] + 1):
        for path in forum['sections']:
            if room <= 0:
                return found, undated
            if state.page(forum['name'], path) != page:
                continue
            section = list_threads(forum, path, page)
            pause(forum)
            if not section:
                continue
            threads = [t for t in section['threads'] if state.last(forum['name'], t['id']) is None]
            for thread in threads[:room]:
                counts = import_thread(forum, state, section, thread, True) or (0, 0)
                found, undated = found + counts[0], undated + counts[1]
                pause(forum)
            if len(threads) <= room:  # else the rest of the page is for the next visit
                state.turn(forum['name'], path, page)
            room -= len(threads)
    return found, undated


def import_title(forum, state, section, thread):
    """A thread known by its title only: a post that holds it, with the address of the thread."""
    date = thread.get('created') or thread.get('started') or thread['last'] or int(time.time())
    post = {'id': f't{thread["id"]}', 'timestamp': date, 'text': thread['title'], 'links': [],
            'author': thread.get('author', ''), 'author_id': thread.get('author') or '0'}
    state.announce(forum, section, thread, {**post, 'text': ''})
    queue(to_feeder(forum, section, thread, [post]))
    state.read(forum['name'], thread['id'], thread['last'])


def visit_titles(forum, state):
    """The new titles of the first pages of each section. The first visit reads all these pages, the next ones stop
    at a page without anything new."""
    found, answered = 0, False
    for path in forum['sections']:
        history = f'titles:{path}'
        complete, seen, page = state.mark(forum['name'], history) >= forum['pages'], set(), 1
        while True:
            try:
                section = list_threads(forum, path, page)
            except Refused:
                if answered:
                    return found
                raise
            pause(forum)
            if not section:  # read again by the next visit
                break
            answered = True
            threads = {t['id']: t for t in section['threads'] if t['id'] not in seen}
            seen.update(threads)
            new = [t for t in threads.values() if state.last(forum['name'], t['id']) is None]
            for thread in new:
                import_title(forum, state, section, thread)
            found += len(new)
            if not threads or page == forum['pages'] or (complete and not new):
                if complete and new and page == forum['pages'] > 1 and len(new) == len(threads):
                    log(f'{forum["name"]}: {path}: only new threads up to page {page}, raise pages or the frequency')
                state.mark(forum['name'], history, forum['pages'])
                break
            page += 1
            state.mark(forum['name'], history, 0)  # cut here, the next visit reads all the pages again
    if not answered:
        return None
    log(f'{forum["name"]}: {found} new titles')
    return found


def visit(forum, state):
    """One visit of a forum. Returns the number of posts found, or None when it did not answer. Raises Refused when it was not let in."""
    declare(forum)
    if forum['titles']:
        return visit_titles(forum, state)
    todo, seen, marks, found, undated = [], set(), {}, 0, 0
    for path in forum['sections']:
        try:
            section = list_new_threads(forum, path, state)
        except Refused:
            if marks:
                break
            raise
        if not section:
            continue
        marks[path] = section['mark']
        for thread in section['threads']:
            before = state.last(forum['name'], thread['id'])
            if thread['id'] in seen or (before is not None and int(before) >= (thread['last'] or 0)):
                continue
            seen.add(thread['id'])
            todo.append((before is None, {**section, 'threads': []}, thread))
        pause(forum)
    if not marks:
        return None
    for _, section, thread in state.backlog(forum['name']):
        before = state.last(forum['name'], thread['id'])
        if thread['id'] not in seen and (before is None or int(before) < (thread['last'] or 0)):
            todo.append((before is None, section, thread))
    # An old thread with a new answer comes after the threads created since
    todo.sort(key=lambda t: created(t[2]), reverse=True)
    # Kept before the threads are read: a restart must not lose them
    state.backlog(forum['name'], todo[:BACKLOG])
    for path, last in marks.items():
        state.mark(forum['name'], path, last)
    again = []
    for is_new, section, thread in todo[:forum['maxThreads']]:
        counts = import_thread(forum, state, section, thread, is_new)
        if counts:
            found, undated = found + counts[0], undated + counts[1]
        elif thread.get('tries', 1) < TRIES:
            again.append((is_new, section, {**thread, 'tries': thread.get('tries', 1) + 1}))
        pause(forum)
    state.backlog(forum['name'], (again + todo[forum['maxThreads']:])[:BACKLOG])
    old = visit_history(forum, state, forum['maxThreads'] - len(todo))
    found, undated = found + old[0], undated + old[1]
    late = max(0, len(todo) - forum['maxThreads'])
    log(f'{forum["name"]}: {found} new posts in {min(len(todo), forum["maxThreads"])} threads'
        + (f' and {old[0]} of them in older pages' if old[0] else '')
        + (f', {late} threads left for the next visit' if late else '')
        + (f', {undated} posts without a readable date: check dateFormat' if undated else ''))
    return found


def follow(path, load, visit, state, once=False):
    """Visit what the list asks for, when it is due. The list is read again each time."""
    while True:
        try:
            sites = load(path)
        except (OSError, ValueError, yaml.YAMLError) as e:  # `watch` gives the details
            print(f'list refused: {e}', flush=True)
            sites = []
        for site in sites:
            if not once and state.next_visit(site['name']) > time.time():
                continue
            delay = site['hours'] * 3600
            try:
                if visit(site, state) is None:
                    delay = min(RETRY, delay)
            except Refused:
                delay = max(REFUSAL, delay)
                log(f'{site["name"]}: refused, next try in {delay // 3600} hours')
            except Exception:
                traceback.print_exc()
                delay = min(RETRY, delay)
            state.visited(site['name'], delay)
        if once:
            return
        time.sleep(30)


def run(args, usage, load, visit, prefix):
    mode, path = args if len(args) == 2 else ('', args[0])
    if mode not in ('', '--once'):
        sys.exit(usage)
    sys.path.append(os.environ['AIL_BIN'])
    follow(path, load, visit, State(prefix), once=mode == '--once')


def main(args):
    run(args, __doc__, load, visit, 'forum:watch')
