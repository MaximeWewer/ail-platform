#!/usr/bin/env python3
# -*-coding:UTF-8 -*
"""
AIL container launcher: what bin/LAUNCH.sh does, without screen nor shell.

    launcher.py gen-config <directory>   write core.cfg and kvrocks.conf
    launcher.py init                     apply the database updates and create the first admin
    launcher.py run <group|script>...    run modules and restart the ones that stop
    launcher.py watch [--check] <file>   keep AIL in line with a list of searches and sources, see watch.py
    launcher.py forums <file>            read the forums of this list, see forums.py
    launcher.py chats <file>             read its Telegram channels, see chats.py
    launcher.py telegram-login           open the session of a Telegram account, see chats.py

Environment of gen-config:
    AIL_SECRET               derive the passwords from this value instead of drawing them: every
                             container that shares it writes the same files
    AIL_CONFIG_OVERRIDES     file in the format of core.cfg, merged into it
    AIL_VALKEY_HOST, AIL_KVROCKS_HOST
    AIL_MEILISEARCH_URL, AIL_MEILISEARCH_KEY
    AIL_DNS                  resolver of the domains found by AIL, by default the one of the container

Environment of init:
    AIL_LACUS_URL            Lacus server used by the crawler
"""

import configparser
import hashlib
import hmac
import os
import re
import secrets
import signal
import subprocess
import sys
import time

from pathlib import Path

AIL_HOME = Path(os.environ['AIL_HOME'])
AIL_BIN = Path(os.environ['AIL_BIN'])
DATA_DIR = Path(os.environ.get('AIL_DATA', '/data'))

GROUPS = {
    'importers': ['importer/ZMQImporter.py', 'importer/FeederImporter.py', 'importer/CrawlerImporter.py',
                  'core/D4_client.py', 'update-background.py'],
    'crawler': ['crawlers/Crawler.py'],
    'modules': [f'modules/{name}.py' for name in (
        'Mixer', 'Global', 'Categ', 'Tags', 'SubmitPaste', 'ApiKey', 'Credential', 'CreditCards',
        'Cryptocurrencies', 'CveModule', 'Decoder', 'Duplicates', 'Iban', 'IPAddress', 'Keys', 'Languages',
        'Mail', 'Onion', 'PgpDump', 'Phone', 'Telegram', 'Tools', 'TrackingId', 'Hosts', 'DomClassifier',
        'Urls', 'SQLInjectionDetection', 'Indexer', 'MISP_Thehive_Auto_Push', 'Translation', 'Exif',
        'ImageSimilarity', 'CEDetector')],
    'images': ['modules/OcrExtractor.py', 'modules/CodeReader.py'],
    'trackers': [f'trackers/{name}.py' for name in (
        'Tracker_Term', 'Tracker_Typo_Squatting', 'Tracker_Regex', 'Tracker_Yara', 'Retro_Hunt')],
    # Synchronisation with other AIL servers, off by default
    'sync': [f'core/{name}.py' for name in ('ail_2_ail_server', 'Sync_importer', 'Sync_manager', 'Sync_module')],
}
# Scripts that do their job and exit
ONE_SHOT = {'update-background.py'}

MAX_BACKOFF = 60


# # # # CONFIG # # # #

def get_password(name):
    secret = os.environ.get('AIL_SECRET')
    if not secret:
        return secrets.token_hex(32)
    if len(secret) < 32:
        sys.exit('AIL_SECRET is too short: 32 characters at least')
    return hmac.new(secret.encode(), name.encode(), hashlib.sha256).hexdigest()


def get_dns():
    if os.environ.get('AIL_DNS'):
        return os.environ['AIL_DNS']
    with open('/etc/resolv.conf') as f:
        return next(line.split()[1] for line in f if line.startswith('nameserver'))


def apply_environment(cfg):
    # AIL uses 8.8.8.8 by default: it would send there what it finds.
    cfg['Mail']['dns'] = cfg['DomClassifier']['dns'] = get_dns()
    for section in cfg.sections():
        if section.startswith('Kvrocks_'):
            cfg[section]['host'] = os.environ.get('AIL_KVROCKS_HOST', cfg[section]['host'])
        elif cfg[section].get('host') == 'valkey':
            cfg[section]['host'] = os.environ.get('AIL_VALKEY_HOST', 'valkey')
    if os.environ.get('AIL_MEILISEARCH_URL'):
        cfg['Indexer'].update(meilisearch='True', meilisearch_url=os.environ['AIL_MEILISEARCH_URL'],
                              meilisearch_key=os.environ.get('AIL_MEILISEARCH_KEY', ''))
    overrides = os.environ.get('AIL_CONFIG_OVERRIDES')
    if overrides:
        with open(overrides) as f:
            cfg.read_file(f)


def gen_config(directory):
    directory = Path(directory)
    core_path = directory / 'core.cfg'
    kvrocks_path = directory / 'kvrocks.conf'
    if not os.environ.get('AIL_SECRET'):
        if core_path.exists() and kvrocks_path.exists():
            print(f'{directory} already contains a configuration, nothing done')
            return
        if core_path.exists() or kvrocks_path.exists():
            sys.exit(f'{directory} contains a partial configuration')

    cfg = configparser.ConfigParser(interpolation=None)
    cfg.read(AIL_HOME / 'configs' / 'core.cfg.docker')
    kvrocks = (AIL_HOME / 'configs' / '6383.conf').read_text()

    for section in cfg.sections():
        if not section.startswith('Kvrocks_'):
            continue
        default = cfg[section]['password']
        password = get_password(section)
        cfg[section]['password'] = password
        kvrocks, nb = re.subn(rf'^(requirepass|namespace\.\w+) {re.escape(default)}$', rf'\g<1> {password}',
                              kvrocks, flags=re.MULTILINE)
        if nb != 1:
            sys.exit(f'{section}: password not found in 6383.conf')
    # Remaining default namespace passwords are unused by AIL, but still open a door
    kvrocks = re.sub(r'^(namespace\.\w+) ail_\w+$', lambda m: f'{m.group(1)} {get_password(m.group(1))}',
                     kvrocks, flags=re.MULTILINE)
    for key, value in {'bind': '0.0.0.0', 'dir': '/kvrocks-data', 'backup-dir': '/kvrocks-data/backup',
                       'pidfile': '/tmp/kvrocks.pid', 'log-dir': 'stdout'}.items():
        kvrocks = re.sub(rf'^#?\s*{key} .*\n', '', kvrocks, flags=re.MULTILINE) + f'{key} {value}\n'

    apply_environment(cfg)

    for path, write in ((core_path, cfg.write), (kvrocks_path, lambda f: f.write(kvrocks))):
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w') as f:
            write(f)
        print(f'{path} created')


# # # # INIT # # # #

def _version_key(version):
    return tuple(int(part) for part in version.lstrip('v').split('.'))


def wait_databases(timeout=120):
    import redis
    from lib.ConfigLoader import ConfigLoader
    config = ConfigLoader()
    deadline = time.monotonic() + timeout
    for name, connection in (('valkey', config.get_redis_conn('Redis_Cache')),
                             ('kvrocks', config.get_db_conn('Kvrocks_DB'))):
        while True:
            try:
                connection.ping()
                break
            except redis.exceptions.AuthenticationError:
                sys.exit(f'{name}: wrong password')
            except redis.exceptions.RedisError as e:
                if time.monotonic() > deadline:
                    sys.exit(f'{name} is not reachable: {e}')
                time.sleep(2)


def init():
    sys.path.append(str(AIL_BIN))
    # Kubernetes gives an empty volume, unlike Docker.
    for name in ('logs', 'temp/import', 'PASTES', 'submitted', 'yara'):
        (DATA_DIR / name).mkdir(parents=True, exist_ok=True)
    wait_databases()
    from lib import ail_core, ail_orgs, ail_queues, ail_updates, ail_users

    image_version = (AIL_HOME / 'update' / 'current_version').read_text().strip()
    db_version = ail_updates.get_ail_version()
    if not db_version:
        ail_updates.add_ail_update(image_version)
        print(f'new database, AIL {image_version}')
    else:
        if _version_key(db_version) > _version_key(image_version):
            sys.exit(f'database is in {db_version}, newer than this image ({image_version})')
        versions = [path.name for path in (AIL_HOME / 'update').glob('v*') if (path / 'Update.py').is_file()]
        for version in sorted(versions, key=_version_key):
            if _version_key(db_version) < _version_key(version) <= _version_key(image_version):
                print(f'updating the database to {version}', flush=True)
                subprocess.run([sys.executable, AIL_HOME / 'update' / version / 'Update.py'], check=True)

    ail_queues.clear_modules_queues_stats()
    print(f"AIL {ail_core.get_ail_uuid()}")  # creates the UUID, used by the synchronisation

    ail_users._create_roles()
    user_id = 'admin@admin.test'
    if not ail_users.get_users():
        password = ail_users.gen_password()
        org = ail_orgs.create_default_org()
        ail_users.create_user(user_id, password=password, admin_id=user_id, org_uuid=org.get_uuid(), role='admin')
        password_file = DATA_DIR / 'DEFAULT_PASSWORD'
        fd = os.open(password_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w') as f:
            f.write(f'email={user_id}\npassword={password}\n')
        # Never print it: container logs are collected
        print(f'user {user_id} created, its password is in {password_file}: change it, then delete this file')

    if os.environ.get('AIL_LACUS_URL'):
        from lib import crawlers
        crawlers.save_lacus_url_api(os.environ['AIL_LACUS_URL'], None)
        print(f"Lacus: {os.environ['AIL_LACUS_URL']}")
    if os.environ.get('AIL_MISP_MODULES_URL'):
        set_misp_modules(os.environ['AIL_MISP_MODULES_URL'], os.environ.get('AIL_MISP_MODULES', '').split(','))


def set_misp_modules(url, enabled):
    """The credentials of the modules stay those of the interface."""
    from lib import ail_misp
    enabled = {name for name in enabled if name}
    if unknown := enabled - set(ail_misp.SUPPORTED_MODULES):
        sys.exit(f'unknown MISP modules: {", ".join(sorted(unknown))}')
    client = ail_misp.MISPModuleClient()
    client.save_service_settings({'enabled': True, 'url': url})
    for name in ail_misp.SUPPORTED_MODULES:
        settings = {'enabled': name in enabled}
        if name in ('dns', 'reversedns'):  # 8.8.8.8 by default
            settings['config'] = {'nameserver': get_dns()}
        client.save_module_settings(name, settings)
    print(f'MISP modules: {url}, {", ".join(sorted(enabled)) or "none"}')


# # # # RUN # # # #

class Script:
    def __init__(self, path):
        self.path = AIL_BIN / path
        self.name = path
        if not self.path.is_file():
            sys.exit(f'unknown group or script: {path}')
        self.process = None
        self.started = 0.0
        self.restart_at = 0.0
        self.backoff = 1
        self.done = False

    def start(self):
        # Modules import each other relatively to their own directory
        self.process = subprocess.Popen([sys.executable, self.path.name], cwd=self.path.parent)
        self.started = time.monotonic()
        print(f'[launcher] {self.name} started, pid {self.process.pid}', flush=True)

    def check(self):
        now = time.monotonic()
        if self.done:
            return
        if self.process is None:
            if now >= self.restart_at:
                self.start()
            return
        code = self.process.poll()
        if code is None:
            return
        self.process = None
        if self.name in ONE_SHOT and code == 0:
            self.done = True
            return
        self.backoff = 1 if now - self.started > MAX_BACKOFF else min(self.backoff * 2, MAX_BACKOFF)
        self.restart_at = now + self.backoff
        print(f'[launcher] {self.name} exited with {code}, restart in {self.backoff}s', flush=True)


def run(targets):
    scripts = [Script(path) for target in targets for path in GROUPS.get(target, [target])]
    stopping = False

    def stop(signum, frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    while not stopping:
        for script in scripts:
            script.check()
            if stopping:
                break
        time.sleep(0.5)

    running = [script.process for script in scripts if script.process]
    for process in running:
        process.terminate()
    deadline = time.monotonic() + 20
    for process in running:
        try:
            process.wait(max(0.1, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            process.kill()


if __name__ == '__main__':
    command, args = (sys.argv[1], sys.argv[2:]) if len(sys.argv) > 1 else ('', [])
    if command == 'gen-config' and len(args) == 1:
        gen_config(args[0])
    elif command == 'init' and not args:
        init()
    elif command == 'run' and args:
        run(args)
    elif command == 'watch' and args:
        import watch
        watch.main(args)
    elif command == 'forums' and args:
        import forums
        forums.main(args)
    elif command == 'chats' and args:
        import chats
        chats.main(args)
    elif command == 'telegram-login' and not args:
        import chats
        chats.login()
    else:
        sys.exit(__doc__)
