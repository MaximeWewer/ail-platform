#!/bin/bash
# Pin a Lacus release. The dependencies come from its own poetry.lock.
#
#   ./update.sh            last release
#   ./update.sh v1.28.2    a given tag
set -euo pipefail
cd "$(dirname "$0")"

repository=https://github.com/ail-project/lacus.git
tags=$(git ls-remote --tags "$repository")
version=${1:-$(sed -n 's|.*refs/tags/\(v[0-9.]*\)$|\1|p' <<< "$tags" | sort -V | tail -1)}
# The commit behind an annotated tag is on the line ending with ^{}.
commit=$(awk -v t="refs/tags/$version" '$2 == t || $2 == t "^{}" {c = $1} END {print c}' <<< "$tags")
[ -n "$commit" ] || { echo "no tag $version"; exit 1; }

sed -i "s/^ARG LACUS_VERSION=.*/ARG LACUS_VERSION=$version/; s/^ARG LACUS_COMMIT=.*/ARG LACUS_COMMIT=$commit/" Dockerfile
echo "Lacus $version, commit $commit"
