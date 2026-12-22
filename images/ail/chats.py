"""Read public Telegram channels into the Chats view of AIL, message by message.

    launcher.py chats <file>           read the channels of the watch list, for ever
    launcher.py chats --once <file>    read each of them once

Without an account: the web preview that Telegram shows to anybody. A page has about twenty messages, so the older
pages are read too, up to the last message already known. The first visit only reads one page: no old alert.
"""
import base64
import datetime
import gzip
import hashlib
import re
import time

import yaml
from bs4 import BeautifulSoup

import forums

KEYS = {'channels', 'frequency', 'chats', 'maxPages', 'pause'}
HOURS = {'hourly': 1, 'daily': 24, 'weekly': 168, 'monthly': 720}


def parse_channels(telegram):
    """The channels of the list, checked. Empty when they are read as pages by the crawler."""
    if not telegram.get('chats', False):
        if {'maxPages', 'pause'} & set(telegram):
            raise ValueError('maxPages and pause need chats: true')
        return []
    if telegram['chats'] is not True:
        raise ValueError('chats is true or false')
    frequency = str(telegram.get('frequency', 'daily'))
    hours = re.fullmatch(r'([1-9]\d*)h', frequency)
    if not hours and frequency not in HOURS:
        raise ValueError(f'frequency: {", ".join(HOURS)} or a number of hours, such as 6h')
    options = {'maxPages': telegram.get('maxPages', 10), 'pause': telegram.get('pause', 5)}
    for key, low, high in (('maxPages', 1, 100), ('pause', 0, 600)):
        if type(options[key]) is not int or not low <= options[key] <= high:
            raise ValueError(f'{key}: from {low} to {high}')
    channels = [str(name) for name in telegram.get('channels') or []]
    for name in channels:
        if not re.fullmatch(r'[A-Za-z]\w{3,31}', name, re.ASCII):
            raise ValueError(f'{name} is not the name of a channel')
    if len({name.lower() for name in channels}) != len(channels):
        raise ValueError('a channel is listed twice')
    return [{'name': name, 'via': 'lacus', 'hours': int(hours[1]) if hours else HOURS[frequency], **options}
            for name in channels]


def load(path):
    with open(path) as f:
        data = yaml.safe_load(f) or {}
    return parse_channels((data.get('sources') or {}).get('telegram') or {})


def parse_page(page):
    """Name and description of the channel, and its messages, oldest first."""
    soup = BeautifulSoup(page, 'lxml')
    messages = []
    for element in soup.select('.tgme_widget_message[data-post]'):
        number = element['data-post'].rsplit('/', 1)[-1]
        date = element.select_one('.tgme_widget_message_date time[datetime]')
        if not number.isdigit() or not date:
            continue
        files = [forums.text_of(e) for e in element.select('.tgme_widget_message_document_title')]
        body = element.select_one('.js-message_text')
        text, _ = forums.element_text(body) if body else ('', [])
        messages.append({'id': int(number), 'files': files,
                         'author': forums.text_of(element.select_one('.tgme_widget_message_from_author')),
                         'text': '\n'.join([text, *files]).strip(),
                         'timestamp': int(datetime.datetime.fromisoformat(date['datetime']).timestamp())})
    return {'title': forums.text_of(soup.select_one('.tgme_channel_info_header_title')),
            'info': forums.text_of(soup.select_one('.tgme_channel_info_description')),
            'messages': sorted(messages, key=lambda m: m['id'])}


def get_sender(channel, page, message):
    """A channel speaks in its own name, unless it signs its messages. Telegram gives no account in both cases."""
    name = channel['name'].lower()
    if message['author']:
        return {'id': hashlib.sha256(f'{name}:{message["author"]}'.encode()).hexdigest()[:16], 'firstname': message['author']}
    return {'id': name, 'firstname': page['title'] or channel['name'], 'username': channel['name']}


def to_feeder(channel, page, message):
    """What the importer of AIL expects, see importer/feeders/abstract_chats_feeder.py."""
    content = message['text'].encode()
    meta = {'id': message['id'], 'type': 'message', 'date': {'timestamp': message['timestamp']},
            'chat': {'id': channel['name'].lower(), 'name': page['title'] or channel['name'], 'username': channel['name'],
                     'info': page['info']},
            'sender': get_sender(channel, page, message)}
    if message['files']:
        meta['media'] = {'name': message['files'][0]}
    return {'source': 'ail_feeder_telegram', 'timestamp': int(time.time()), 'default_encoding': 'UTF-8', 'meta': meta,
            'data-sha256': hashlib.sha256(content).hexdigest(), 'data': base64.b64encode(gzip.compress(content)).decode()}


def visit(channel, state):
    """One visit of a channel. Returns the number of new messages, or None when it did not answer."""
    name = channel['name']
    last = int(state.last('telegram', name.lower()) or 0)
    url = f'https://t.me/s/{name}'
    first, messages, complete = None, {}, False
    for number in range(channel['maxPages'] if last else 1):
        if number:
            forums.pause(channel)
        html, error = forums.fetch(channel, f'{url}?before={min(messages)}' if messages else url)
        page = parse_page(html) if html else None
        if not page or (not page['messages'] and not messages):
            # Nothing is kept: the next visit starts again from the same message.
            print(f'{name}: {error or "no message, is the preview open?"}', flush=True)
            return None
        first = first or page
        older = {m['id']: m for m in page['messages'] if m['id'] not in messages}
        messages.update(older)
        if not older or min(messages) <= last + 1:
            complete = True
            break
    new = [messages[i] for i in sorted(messages) if i > last]
    for message in new:
        if message['text']:
            forums.queue(to_feeder(channel, first, message))
    state.read('telegram', name.lower(), max(last, *messages))
    print(f'{name}: {len(new)} new messages' + (
        ', older ones were not read: raise maxPages or the frequency' if last and not complete else ''), flush=True)
    return len(new)


def main(args):
    forums.run(args, __doc__, load, visit, 'chat:watch')
