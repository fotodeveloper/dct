#!/bin/bash
# DCT's own version contract. The generic project template lives in dct/assets.
set -euo pipefail

VERSION="${1:?Usage: $0 <new_version>}"
PROJECT_ROOT="$(cd "$(dirname "$0")/.." && pwd)"

# The preview runs offline before approval. Change only the local package's
# version in the lock, without resolving or updating any dependency.
python3 -I - "$PROJECT_ROOT" "$VERSION" <<'PY'
import re
import sys
from pathlib import Path

root = Path(sys.argv[1])
version = sys.argv[2].encode("ascii")
if not re.fullmatch(rb"\d+\.\d+\.\d+", version):
    raise SystemExit("Expected a numeric major.minor.patch version")
patterns = {
    "pyproject.toml": rb'(?m)^(version = ")[^"]+(")\r?$',
    "dct/__init__.py": rb'(?m)^(    __version__ = ")[^"]+(")\r?$',
    "uv.lock": rb'(?m)^(name = "dctracker"\r?\nversion = ")[^"]+(")\r?$',
}
updates = {}
for name, pattern in patterns.items():
    path = root / name
    data = path.read_bytes()
    matches = list(re.finditer(pattern, data))
    if len(matches) != 1:
        raise SystemExit(f"{name}: expected exactly one DCT version")
    match = matches[0]
    updates[path] = data[:match.end(1)] + version + data[match.start(2):]
for path, data in updates.items():
    path.write_bytes(data)
PY
