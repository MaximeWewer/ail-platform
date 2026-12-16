"""Launch Chromium when the browser that is asked for is not in the image.

Lacus picks the browser from the user agent: Firefox for the one of AIL, WebKit for any unknown one.
Usage: browser_fallback.py <site-packages>
"""
import sys

from pathlib import Path

path = Path(sys.argv[1]) / 'playwrightcapture' / 'capture.py'
code = path.read_text()
anchor = '        args: list[str] = []\n        if self.browser_name == "chromium":\n'
if code.count(anchor) != 1:
    sys.exit(f'{path}: the code that launches the browser has changed')
path.write_text(code.replace(anchor, f"""        if self.browser_name == 'webkit':
            self.browser_name = 'chromium'
{anchor}"""))
