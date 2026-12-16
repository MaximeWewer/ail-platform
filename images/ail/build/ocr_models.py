#!/usr/bin/env python3
"""Build time: download the models named in OCR_MODELS (patch 0004)."""
import hashlib
import sys
import urllib.request

from pathlib import Path

import rapidocr
import yaml

MODELS = ('eslav', 'cyrillic', 'arabic', 'korean', 'devanagari', 'th')

package = Path(rapidocr.__file__).parent


def find(node, name):
    if isinstance(node, dict):
        if name in node and 'model_dir' in node[name]:
            return node[name]
        node = list(node.values())
    if isinstance(node, list):
        for child in node:
            found = find(child, name)
            if found:
                return found


# The package is checked against the lock file, and gives the hash of each model.
models = yaml.safe_load((package / 'default_models.yaml').read_text())
for name in MODELS:
    model = find(models['onnxruntime'], f'{name}_PP-OCRv5_rec_mobile')
    with urllib.request.urlopen(model['model_dir'], timeout=60) as response:
        content = response.read()
    if hashlib.sha256(content).hexdigest() != model['SHA256']:
        sys.exit(f'{name}: wrong hash')
    path = package / 'models' / Path(model['model_dir']).name
    path.write_bytes(content)
    print(f'{path.name}: {len(content) // 1000} kB')
