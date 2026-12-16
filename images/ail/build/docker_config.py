#!/usr/bin/env python3
"""Build time: derive core.cfg.docker from core.cfg.sample."""

import configparser
import sys

source, destination = sys.argv[1:]

cfg = configparser.ConfigParser(interpolation=None)
cfg.read(source)

# One valkey instead of three: each usage gets its own database
REDIS_DB = {'Redis_Cache': 0, 'Redis_Log': 1, 'Redis_Log_submit': 2, 'Redis_Queues': 3,
            'Redis_Process': 4, 'Redis_Mixer_Cache': 5, 'RedisPubSub': 3}
for section, db in REDIS_DB.items():
    cfg[section].update(host='valkey', port='6379', db=str(db))

for section in cfg.sections():
    if section.startswith('Kvrocks_'):
        cfg[section]['host'] = 'kvrocks'

# Everything that is written goes to the data volume
for key, path in {'bloomfilters': 'Blooms', 'dicofilters': 'Dicos', 'pastes': 'PASTES', 'hash': 'HASHS',
                  'har': 'CRAWLED_SCREENSHOT', 'files': 'FILES', 'translated_pdf': 'temp/pdf',
                  'screenshot': 'CRAWLED_SCREENSHOT/screenshot',
                  'cookiejar_local_storage': 'CRAWLED_SCREENSHOT/cookiejar_local_storage',
                  'images': 'IMAGES', 'favicons': 'FAVICONS'}.items():
    if key not in cfg['Directories']:
        sys.exit(f'{key}: unknown directory')
    cfg['Directories'][key] = f'/data/{path}'

cfg['Flask']['host'] = '0.0.0.0'
cfg['Images']['ollama_enabled'] = 'False'

with open(destination, 'w') as f:
    cfg.write(f)
