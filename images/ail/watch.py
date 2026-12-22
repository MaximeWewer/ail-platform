"""Apply a watch list to AIL: what to search (trackers) and where to look (scheduled crawls).

    launcher.py watch <file>           add, change and remove what differs, again when the file changes
    launcher.py watch --once <file>    the same, once
    launcher.py watch --check <file>   only check the file, without AIL

The whole file is checked first: a mistake changes nothing in AIL. The entries of the file have an UUID derived
from their name, with a reserved prefix. What is created in the interface of AIL is never touched.
"""
import contextlib
import hashlib
import io
import ipaddress
import os
import re
import sys
import time
import traceback
import urllib.parse
import uuid

import yaml
import yara

from chats import KEYS as TELEGRAM_KEYS, parse_channels
from forums import parse_forum

OWNER = 'watch-list'  # not an account: nobody can delete it
PREFIX = 'ea5ea110'
OBJECTS = {'barcode', 'decoded', 'file-name', 'item', 'message', 'ocr', 'pgp', 'post', 'qrcode', 'title'}
FILTERS = {'mimetypes', 'sources', 'subtypes'}
FREQUENCIES = {'hourly', 'daily', 'weekly', 'monthly'}
RELOAD = 900  # seconds: also restores what was changed by hand
OCTET = r'(?:25[0-5]|2[0-4]\d|1?\d?\d)'


# # # # SEARCHES # # # #

def domain(value):
    if not re.fullmatch(r'(?:[a-z0-9-]+\.)+[a-z0-9-]{2,}', value):
        raise ValueError('invalid domain')
    return rf'(?i)(?<![a-z0-9-]){re.escape(value)}(?![a-z0-9-])'


def prefix(value):
    net = ipaddress.ip_network(value)
    if net.version != 4 or net.prefixlen < 16:
        raise ValueError('only IPv4 prefixes from /16 to /32')
    parts = []
    for low, high in zip(net[0].packed, net[-1].packed):
        if low == high:
            parts.append(str(low))
        elif (low, high) == (0, 255):
            parts.append(OCTET)
        else:
            parts.append('(?:' + '|'.join(map(str, range(low, high + 1))) + ')')
    return r'(?<![\d.])' + r'\.'.join(parts) + r'(?!\d)'


def asn(value):
    return rf'(?i)\bAS ?{int(value)}\b'


def brand(value):
    # Followed by a dot, it is a domain name
    return rf'(?i)(?<![a-z0-9]){"[ _-]?".join(map(re.escape, value.split()))}(?![a-z0-9])(?!\.[a-z])'


def text(value):
    return rf'(?i)(?<![a-z0-9]){re.escape(value)}(?![a-z0-9])'


SEARCHES = {'domains': ('domain', domain), 'prefixes': ('prefix', prefix), 'asns': ('AS', asn),
            'brands': ('brand', brand), 'texts': ('text', text)}


# # # # TRACKERS # # # #

def words(value, minimum=None):
    """What AIL stores for a word, or for a set of words."""
    listed = sorted({str(word).lower() for word in (value if isinstance(value, list) else [value])})
    if not listed or any(not re.fullmatch(r'\w+', word) or '_' in word for word in listed):
        raise ValueError('a word only has letters and digits: use a regex')
    if minimum is None:
        return listed[0]
    if not 1 <= minimum <= len(listed):
        raise ValueError('min is between 1 and the number of words')
    return f'{",".join(listed)};{minimum}'


def regex(value):
    re.compile(value)
    return value


def typosquatting(value):
    domain(value)
    return value


def yara_rule(value):
    yara.compile(source=value)
    return value


def yara_default(value):
    rules = os.path.join(os.environ.get('AIL_BIN', ''), 'trackers/yara/ail-yara-rules/rules')
    path = os.path.normpath(os.path.join(rules, value))
    if 'AIL_BIN' in os.environ and not (path.startswith(rules + '/') and os.path.isfile(path)):
        raise ValueError('AIL has no such rule')
    return value


TRACKERS = {'word': words, 'set': words, 'regex': regex, 'typosquatting': typosquatting,
            'yara': yara_rule, 'yara_default': yara_default}


def parse_objects(objects):
    """Types of objects to look at, as the filters of AIL. Empty: all of them."""
    filters = {name: {} for name in objects} if isinstance(objects, list) else dict(objects)
    for name, options in filters.items():
        if name not in OBJECTS:
            raise ValueError(f'AIL cannot track the object {name}, only {", ".join(sorted(OBJECTS))}')
        if set(options or {}) - FILTERS:
            raise ValueError(f'filters of an object: {", ".join(sorted(FILTERS))}')
        filters[name] = options or {}
    return {} if filters == {name: {} for name in OBJECTS} else filters


# # # # FILE # # # #

class Watch:
    def __init__(self, path):
        with open(path) as f:
            data = yaml.safe_load(f) or {}
        self.errors, self.trackers, self.sources, self.forums, self.channels = [], {}, {}, {}, []
        self.check_keys(data, {'searches', 'trackers', 'sources', 'forums', 'options'}, 'file')
        self.load_options(data.get('options') or {})
        self.load_searches(data.get('searches') or {})
        self.load_trackers(data.get('trackers') or [])
        self.load_sources(data.get('sources') or {})
        self.load_forums(data.get('forums') or [])
        if not self.trackers or not (self.sources or self.channels):
            self.errors.append('no search or no source: an empty list is taken for a mistake')
        if self.errors:
            raise ValueError('\n'.join(['list refused, AIL is unchanged:', *self.errors]))

    def check_keys(self, data, known, place):
        self.errors += [f'{place}: unknown key {key}' for key in data if key not in known]

    def add(self, target, name, value):
        if name in target:
            self.errors.append(f'{name}: listed twice')
        target[name] = value

    def load_options(self, options):
        self.check_keys(options, {'onionFilter', 'passiveSsh', 'tag', 'userAgent'}, 'options')
        self.onion_filter, self.passive_ssh = options.get('onionFilter', True), options.get('passiveSsh', False)
        self.tag, self.user_agent = options.get('tag') or 'watch', options.get('userAgent') or None
        if not isinstance(self.onion_filter, bool) or not isinstance(self.passive_ssh, bool):
            self.errors.append('options: onionFilter and passiveSsh are true or false')

    def load_searches(self, searches):
        self.check_keys(searches, set(SEARCHES), 'searches')
        for key, (label, build) in SEARCHES.items():
            for value in searches.get(key) or []:
                try:
                    self.add(self.trackers, f'{label} {value}', ('regex', build(value), {}, {self.tag}))
                except (ValueError, TypeError, AttributeError) as e:
                    self.errors.append(f'{key}, {value}: {e}')

    def load_trackers(self, trackers):
        for item in trackers:
            try:
                name, kind, value = str(item['name']), item['type'], item['value']
                self.check_keys(item, {'name', 'type', 'value', 'objects', 'tags', *(['min'] if kind == 'set' else [])}, name)
                if kind not in TRACKERS:
                    raise ValueError(f'type is one of {", ".join(TRACKERS)}')
                tracked = words(value, int(item.get('min', 1))) if kind == 'set' else TRACKERS[kind](value)
                self.add(self.trackers, name, (kind, tracked, parse_objects(item.get('objects') or {}),
                                               {self.tag, *(item.get('tags') or [])}))
            except (ValueError, KeyError, TypeError, AttributeError, re.error, yara.Error) as e:
                self.errors.append(f'trackers, {item.get("name") if isinstance(item, dict) else item}: {type(e).__name__} {e}')

    def load_sources(self, sources):
        self.check_keys(sources, {'sites', 'telegram'}, 'sources')
        telegram = sources.get('telegram') or {}
        self.check_keys(telegram, TELEGRAM_KEYS, 'telegram')
        try:
            self.channels = parse_channels(telegram)
        except (ValueError, TypeError) as e:
            self.errors.append(f'telegram: {e}')
        # The public preview of a channel: no account, no attachment.
        entries = [*(sources.get('sites') or []), *(
            {'url': f'https://t.me/s/{name}', 'frequency': telegram.get('frequency', 'daily')}
            for name in telegram.get('channels') or [] if not telegram.get('chats'))]
        for item in entries:
            item = {'url': item} if isinstance(item, str) else item
            try:
                self.check_keys(item, {'url', 'frequency', 'depth'}, item['url'])
                self.add(self.sources, item['url'], self.parse_source(**item))
            except (ValueError, KeyError, TypeError) as e:
                self.errors.append(f'sources, {item}: {e}')

    def load_forums(self, forums):
        for item in forums:
            try:
                forum = parse_forum(item)
                self.add(self.forums, forum['name'], forum)
            except (ValueError, TypeError) as e:
                self.errors.append(f'forums, {item.get("name") if isinstance(item, dict) else item}: {e}')

    @staticmethod
    def parse_source(url, frequency='daily', depth=0, **_):
        hours = re.fullmatch(r'([1-9]\d*)h', str(frequency))
        if hours:
            frequency = f'0:0:0:{hours[1]}:0'
        elif frequency not in FREQUENCIES:
            raise ValueError(f'unknown frequency {frequency}')
        parts = urllib.parse.urlsplit(url)
        if parts.scheme not in ('http', 'https') or '.' not in (parts.hostname or '') or parts.fragment:
            raise ValueError('invalid address')
        if not 0 <= int(depth) <= 2:
            raise ValueError('depth is 0, 1 or 2')
        return frequency, int(depth)


# # # # AIL # # # #

def make_uuid(name):
    # The interface of AIL only accepts UUID v4
    return str(uuid.UUID(hex=PREFIX + hashlib.sha256(name.encode()).hexdigest()[:24], version=4))


def managed(uuids):
    return {u for u in uuids if u.startswith(PREFIX)}


def apply_options(watch):
    from lib import crawlers
    from lib.objects import SSHKeys
    onion_filter = watch.onion_filter
    if not onion_filter and crawlers.is_crawler_activated():
        print('! AIL crawls by itself the onions that it finds: the onion filter stays on')
        onion_filter = True
    if crawlers.change_onion_filter_state(onion_filter):
        print('~ onion filter', 'on' if onion_filter else 'off')
    if not SSHKeys.get_passive_ssh_url():
        SSHKeys.set_default_passive_ssh()
    if SSHKeys.is_passive_ssh_enabled() != watch.passive_ssh:
        SSHKeys.enable_passive_ssh() if watch.passive_ssh else SSHKeys.disable_passive_ssh()
        print('~ Passive SSH', 'on' if watch.passive_ssh else 'off', '(read by the crawler when it starts)')


def is_current(Tracker, tracker, kind, tracked):
    """Is it already what the list asks for? AIL keeps the YARA rules in files."""
    if kind == 'yara':
        return tracker.get_type() == 'yara' and Tracker.get_yara_rule_content(tracker.get_tracked()) == tracked
    if kind == 'yara_default':
        kind, tracked = 'yara', f'ail-yara-rules/rules/{tracked}'
    return (tracker.get_type(), tracker.get_tracked()) == (kind, tracked)


def create_tracker(Tracker, uid, kind, tracked, org, options):
    Tracker.r_tracker.delete(f'tracker:{uid}')  # what is left when a creation was interrupted
    # Level 1: every account of AIL sees it. AIL prints each lookalike of a domain.
    with contextlib.redirect_stdout(io.StringIO()):
        Tracker.create_tracker(kind, tracked, org, OWNER, 1, tracker_uuid=uid, **options)


def apply_trackers(watch):
    from lib import Tracker, ail_orgs
    org = min(ail_orgs.get_orgs(), default='')
    wanted = {make_uuid(name): (name, *tracker) for name, tracker in watch.trackers.items()}
    present = managed(Tracker.get_trackers())
    for uid, (name, kind, tracked, filters, tags) in wanted.items():
        tracker = Tracker.Tracker(uid)
        options = {'description': Tracker.escape(name), 'filters': filters, 'tags': sorted(tags)}
        ail_kind = 'yara_custom' if kind == 'yara' else kind
        if uid not in present:
            create_tracker(Tracker, uid, ail_kind, tracked, org, options)
            print('+ tracker', name)
        elif not is_current(Tracker, tracker, kind, tracked) or tracker.get_filters() != filters \
                or set(tracker.get_tags()) != tags:
            if kind == 'typosquatting':  # AIL does not compute the names again when it edits one
                tracker.delete()
                create_tracker(Tracker, uid, ail_kind, tracked, org, options)
            else:
                tracker.edit(ail_kind, tracked, 1, org, webhook='', **options)
            print('~ tracker', name)
        elif not filters:
            tracker._add_active_indexes()  # a new version of AIL may track more types of objects
        tracker._set_field('user_id', OWNER)  # an account, before
    for uid in present - set(wanted):
        tracker = Tracker.Tracker(uid)
        print('- tracker', tracker.get_description())
        tracker.delete()


def apply_sources(watch):
    from lib import crawlers
    wanted = {make_uuid(url): (url, *options) for url, options in watch.sources.items()}
    present = managed(crawlers.get_schedulers_uuid())
    start = time.time()
    for uid, (url, frequency, depth) in wanted.items():
        schedule = crawlers.CrawlerSchedule(uid)
        if uid in present:
            if (schedule.get_frequency(), str(schedule.get_depth()), schedule.get_user_agent()) \
                    == (frequency, str(depth), watch.user_agent):
                schedule._set_field('user', OWNER)
                continue
            schedule.delete()
        # Text only: no image is kept
        schedule.create(frequency, OWNER, url, depth=depth, har=False, screenshot=False, proxy='force_tor',
                        user_agent=watch.user_agent)
        # AIL would wait for a whole period. Not all at once, though.
        schedule.set_next_run(start)
        start += 20
        print('~' if uid in present else '+', 'source', url)
    for uid in present - set(wanted):
        schedule = crawlers.CrawlerSchedule(uid)
        print('- source', schedule.get_url())
        schedule.delete()


def apply(path):
    watch = Watch(path)
    apply_options(watch)
    apply_trackers(watch)
    apply_sources(watch)
    return f'{len(watch.trackers)} trackers, {len(watch.sources)} sources, {len(watch.forums)} forums, ' \
           f'{len(watch.channels)} channels'


def follow(path):
    last, deadline = None, 0
    while True:
        try:
            with open(path, 'rb') as f:
                content = f.read()
            if content != last or time.monotonic() > deadline:
                result = apply(path)
                if content != last:
                    print('applied:', result, flush=True)
                last, deadline = content, time.monotonic() + RELOAD
        except ValueError as e:
            print(e, flush=True)
            last, deadline = content, time.monotonic() + RELOAD
        except Exception:  # a database that restarts: try again
            traceback.print_exc()
        time.sleep(10)


def main(args):
    mode, path = args if len(args) == 2 else ('', args[0])
    if mode not in ('', '--once', '--check'):
        sys.exit(__doc__)
    try:
        if mode == '--check':
            watch = Watch(path)
            print(f'valid: {len(watch.trackers)} trackers, {len(watch.sources)} sources, {len(watch.forums)} forums, '
                  f'{len(watch.channels)} channels')
            return
        sys.path.append(os.environ['AIL_BIN'])
        if mode == '--once':
            print('applied:', apply(path))
        else:
            follow(path)
    except ValueError as e:
        sys.exit(str(e))
