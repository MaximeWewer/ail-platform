"""Read public Telegram channels into the Chats view of AIL, message by message.

    launcher.py chats <file>           read the channels of the watch list, for ever
    launcher.py chats --once <file>    read each of them once

`channels` need no account: this is the web preview that Telegram shows to anybody. A page has about twenty messages,
so the older pages are read too, up to the last message already known. The first visit only reads one page: no old alert.

`comments` are the channels of this list whose readers may answer: the comments of their last messages are public too,
with the names of their authors. They go into a chat of their own, <channel>-comments.

`members` are read with an account, TELEGRAM_API_ID, TELEGRAM_API_HASH and TELEGRAM_SESSION: public groups, channels
without a preview, and the private groups that the account already joined. It never joins, writes nor downloads.
"""
import asyncio
import base64
import datetime
import gzip
import getpass
import hashlib
import os
import re
import time

import yaml
from bs4 import BeautifulSoup

import forums

KEYS = {'channels', 'comments', 'members', 'frequency', 'chats', 'maxPages', 'pause'}
PAGE = 20  # messages
COMMENTED = 5  # last messages of a channel whose comments are read
HOURS = {'hourly': 1, 'daily': 24, 'weekly': 168, 'monthly': 720}


def parse_channels(telegram):
    """The channels of the list, checked. Empty when they are read as pages by the crawler."""
    if not telegram.get('chats', False):
        if {'comments', 'maxPages', 'members', 'pause'} & set(telegram):
            raise ValueError('comments, maxPages, members and pause need chats: true')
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
    members = [str(name) for name in telegram.get('members') or []]
    for name in members:
        if not re.fullmatch(r'[A-Za-z]\w{3,31}|-[1-9]\d{4,15}', name, re.ASCII):
            raise ValueError(f'{name} is neither the name of a group nor its identifier, such as -1001234567890')
    if len({name.lower() for name in channels + members}) != len(channels + members):
        raise ValueError('a channel is listed twice')
    comments = {str(name).lower() for name in telegram.get('comments') or []}
    if unknown := comments - {name.lower() for name in channels}:
        raise ValueError(f'comments: {", ".join(sorted(unknown))} is not in channels')
    hours = int(hours[1]) if hours else HOURS[frequency]
    return [{'name': name, 'via': via, 'hours': hours, 'comments': name.lower() in comments, **options}
            for via, names in (('lacus', channels), ('account', members)) for name in names]


def load(path):
    with open(path) as f:
        data = yaml.safe_load(f) or {}
    return parse_channels((data.get('sources') or {}).get('telegram') or {})


MEDIA = {'photo': '.tgme_widget_message_photo_wrap', 'video': '.tgme_widget_message_video_player, .tgme_widget_message_roundvideo_player',
         'voice': '.tgme_widget_message_voice_player', 'sticker': '.tgme_widget_message_sticker_wrap', 'poll': '.tgme_widget_message_poll'}


def extra_lines(element, text):
    """What the text of a message does not say: the kind of a media without text, a poll, and where it was forwarded from."""
    lines = []
    if not text:
        kinds = [kind for kind, selector in MEDIA.items() if element.select_one(selector)]
        poll = element.select_one('.tgme_widget_message_poll_question')
        options = [forums.text_of(e) for e in element.select('.tgme_widget_message_poll_option_text')]
        if kinds:
            lines.append(' '.join([f'[{", ".join(kinds)}]', f'https://t.me/{element["data-post"]}']))
        lines += [forums.text_of(poll), *options] if poll else []
    source = element.select_one('.tgme_widget_message_forwarded_from_name')
    name, link = forums.text_of(source), (source.get('href') or '') if source else ''
    if name or link:
        lines.append(' '.join(filter(None, ['Forwarded from', name, link])))
    return lines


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
                         'text': '\n'.join([text, *files, *extra_lines(element, text or files)]).strip(),
                         'timestamp': int(datetime.datetime.fromisoformat(date['datetime']).timestamp())})
    return {'title': forums.text_of(soup.select_one('.tgme_channel_info_header_title')),
            'info': forums.text_of(soup.select_one('.tgme_channel_info_description')),
            'messages': sorted(messages, key=lambda m: m['id'])}


def parse_comments(page):
    """The comments of a message, None when the page is not the one of a discussion."""
    soup = BeautifulSoup(page, 'lxml')
    comments = []
    for element in soup.select('.tgme_widget_message[data-post-id]'):
        date = element.select_one('.tgme_widget_message_date time[datetime]')
        body = element.select_one('.js-message_text')
        author = element.select_one('.tgme_widget_message_author .tgme_widget_message_author_name')
        if not element['data-post-id'].isdigit() or not date or not body:
            continue
        link = re.fullmatch(r'https://t\.me/([A-Za-z]\w{3,31})', author.get('href') or '', re.ASCII) if author else None
        sender = {'id': link[1].lower(), 'username': link[1], 'firstname': forums.text_of(author)} if link else None
        comments.append({'id': int(element['data-post-id']), 'files': [], 'author': forums.text_of(author), 'sender': sender,
                         'text': forums.element_text(body)[0].strip(),
                         'timestamp': int(datetime.datetime.fromisoformat(date['datetime']).timestamp())})
    return comments if comments or soup.select_one('.tgme_post_discussion, .js-header') else None


def get_sender(channel, page, message):
    """A channel speaks in its own name, unless it signs its messages. Telegram gives no account in both cases."""
    if message.get('sender'):
        return message['sender']
    name = channel['name'].lower()
    if message['author']:
        return {'id': hashlib.sha256(f'{name}:{message["author"]}'.encode()).hexdigest()[:16], 'firstname': message['author']}
    return {'id': name, 'firstname': page['title'] or channel['name'], 'username': channel['name']}


def to_feeder(channel, page, message):
    """What the importer of AIL expects, see importer/feeders/abstract_chats_feeder.py."""
    content = message['text'].encode()
    meta = {'id': message['id'], 'type': 'message', 'date': {'timestamp': message['timestamp']},
            'chat': {'id': channel['name'].lower(), 'name': page['title'] or channel['name'], 'info': page['info'],
                     **({} if '-' in channel['name'] else {'username': channel['name']})},
            'sender': get_sender(channel, page, message)}
    if message['files']:
        meta['media'] = {'name': message['files'][0]}
    return {'source': 'ail_feeder_telegram', 'timestamp': int(time.time()), 'default_encoding': 'UTF-8', 'meta': meta,
            'data-sha256': hashlib.sha256(content).hexdigest(), 'data': base64.b64encode(gzip.compress(content)).decode()}


# # # # ACCOUNT # # # #

def open_client(session, api_id, api_hash):
    from telethon import TelegramClient
    from telethon.sessions import StringSession
    return TelegramClient(StringSession(session), int(api_id), api_hash, receive_updates=False, device_model='Desktop',
                          flood_sleep_threshold=60)


def login():
    """Interactive, once, on the computer of the owner of the account."""
    print('Create the API keys on https://my.telegram.org first, with this account.')
    api_id, api_hash = input('api_id: ').strip(), getpass.getpass('api_hash: ').strip()

    async def start():
        client = open_client('', api_id, api_hash)
        await client.start(phone=lambda: input('phone, such as +33612345678: '), password=lambda: getpass.getpass('password: '))
        try:
            return client.session.save()
        finally:
            await client.disconnect()
    print('\nSession, to keep like a password: it opens the whole account.\n' + asyncio.run(start()))


def message_extra(message, text, chat):
    """The same lines as extra_lines, for a message of Telethon."""
    lines = []
    if not text:
        kinds = [kind for kind in MEDIA if getattr(message, kind, None)]
        if kinds:
            lines.append(' '.join(filter(None, [f'[{", ".join(kinds)}]', f'https://t.me/{chat}/{message.id}' if chat else ''])))
        poll = getattr(getattr(message, 'poll', None), 'poll', None)
        if poll:
            lines += [getattr(t, 'text', t) for t in (poll.question, *(answer.text for answer in poll.answers))]
    forward = getattr(message, 'forward', None)
    if forward:
        source = getattr(forward, 'chat', None) or getattr(forward, 'sender', None)
        name = getattr(source, 'title', None) or getattr(source, 'first_name', None) or getattr(forward, 'from_name', None)
        link = f'https://t.me/{source.username}' if getattr(source, 'username', None) else ''
        if name or link:
            lines.append(' '.join(filter(None, ['Forwarded from', name, link])))
    return lines


def parse_message(message, chat=''):
    """A message of Telethon."""
    text = message.message or ''
    links = [e.url for e in message.entities or [] if getattr(e, 'url', None) and e.url not in text]
    files = [message.file.name] if message.file and message.file.name else []
    sender = message.sender
    if sender is not None:
        first = getattr(sender, 'first_name', None) or getattr(sender, 'title', None)
        sender = {'id': str(message.sender_id), 'firstname': first, 'lastname': getattr(sender, 'last_name', None),
                  'username': getattr(sender, 'username', None)}
        sender = {key: value for key, value in sender.items() if value}
    signed = message.post_author or ''
    return {'id': message.id, 'files': files, 'author': signed, 'sender': None if message.post else sender,
            'text': '\n'.join([text, *links, *files, *message_extra(message, text or files, chat)]).strip(),
            'timestamp': int(message.date.timestamp())}


async def read_group(client, name, last, limit):
    """Its messages after the last one known, oldest first: what is left is for the next visit."""
    from telethon.tl.types import User
    if name.startswith('-'):  # a session does not know the groups before their list was read
        found = [dialog.entity async for dialog in client.iter_dialogs() if dialog.id == int(name)]
        if not found:
            raise ValueError('the account is not a member of this group')
        group = found[0]
    else:
        group = await client.get_entity(name)
    if isinstance(group, User):
        raise ValueError('this is a person, not a group')
    options = {'min_id': last, 'reverse': True, 'limit': limit} if last else {'limit': PAGE}
    messages = [parse_message(m, getattr(group, 'username', None)) async for m in client.iter_messages(group, **options) if m.action is None]
    return {'title': group.title, 'info': '', 'messages': sorted(messages, key=lambda m: m['id'])}


def from_account(name, last, limit):
    names = ('TELEGRAM_SESSION', 'TELEGRAM_API_ID', 'TELEGRAM_API_HASH')
    if not all(os.environ.get(key) for key in names):
        raise ValueError('no Telegram account')

    async def read():
        client = open_client(*(os.environ[key].strip() for key in names))
        await client.connect()
        try:
            if not await client.is_user_authorized():
                raise ValueError('the session of the Telegram account is closed: open a new one')
            return await read_group(client, name, last, limit)
        finally:
            await client.disconnect()
    return asyncio.run(asyncio.wait_for(read(), 600))


def visit_group(channel, state):
    name = channel['name']
    last = int(state.last('telegram', name.lower()) or 0)
    try:
        page = from_account(name, last, channel['maxPages'] * PAGE)
    except Exception as e:
        print(f'{name}: {type(e).__name__}: {e}', flush=True)
        return None
    for message in page['messages']:
        if message['text']:
            forums.queue(to_feeder(channel, page, message))
    state.read('telegram', name.lower(), max([last, *(m['id'] for m in page['messages'])]))
    print(f'{name}: {len(page["messages"])} new messages', flush=True)
    forums.pause(channel)
    return len(page['messages'])


# # # # VISITS # # # #

def visit_comments(channel, page, state):
    """The new comments of the last messages. A page that does not answer is read again at the next visit."""
    name = f'{channel["name"]}-comments'
    found = failed = 0
    for message in page['messages'][-COMMENTED:]:
        forums.pause(channel)
        html, _ = forums.fetch(channel, f'https://t.me/{channel["name"]}/{message["id"]}?embed=1&discussion=1&comments_limit=50')
        comments = parse_comments(html) if html else None
        if comments is None:
            failed += 1
            continue
        key = f'{name.lower()}/{message["id"]}'
        last = int(state.last('telegram', key) or 0)
        for comment in comments:
            if comment['id'] > last and comment['text']:
                forums.queue(to_feeder({'name': name}, {'title': f'{page["title"] or channel["name"]} (comments)', 'info': ''}, comment))
                found += 1
        if comments:
            state.read('telegram', key, max(last, *(c['id'] for c in comments)))
    print(f'{name}: {found} new comments' + (f', {failed} messages without an answer' if failed else ''), flush=True)


def visit(channel, state):
    """One visit of a channel. Returns the number of new messages, or None when it did not answer."""
    if channel['via'] == 'account':
        return visit_group(channel, state)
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
    if channel['comments']:
        visit_comments(channel, first, state)
    return len(new)


def main(args):
    forums.run(args, __doc__, load, visit, 'chat:watch')
