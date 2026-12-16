#!/usr/bin/env python3
"""Build time: default configuration, where every capture goes through Tor."""
import json
import sys

source, destination = sys.argv[1:]

with open(source) as f:
    config = json.load(f)

proxy = 'socks5://tor:9050'
config['tor_proxy'] = {'server': proxy}
config['global_proxy'] = {'enable': True, 'server': proxy, 'username': '', 'password': ''}

with open(destination, 'w') as f:
    json.dump(config, f, indent=4)
