#!/usr/bin/env python3
"""Build time: let the captures use the global proxy, even at a private address.

Lacus refuses a proxy at a private address, unless it is in proxies.json. The global
proxy is set by the administrator, but Lacus forgets it. proxies.json is not enough:
a proxy that is not up yet when Lacus reads the file is left out for good.
"""
import sys

path = sys.argv[1]
before = "        return [settings['proxy_url'] for settings in self.get_proxies().values()]\n"
after = """        urls = [settings['proxy_url'] for settings in self.get_proxies().values()]
        if self.global_proxy:
            urls.append(self.global_proxy['server'])
        return urls
"""

with open(path) as f:
    source = f.read()
if source.count(before) != 1:
    sys.exit(f'{path}: get_proxies_urls has changed, check this patch')
with open(path, 'w') as f:
    f.write(source.replace(before, after))
