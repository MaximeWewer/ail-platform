#!/bin/bash
# Pin an AIL commit, then regenerate requirements/requirements.lock (needs git and uv).
#
#   ./update.sh            keep the commit pinned in the Dockerfile
#   ./update.sh master     pin the last commit of a branch, or a tag, or a commit
set -euo pipefail
cd "$(dirname "$0")"

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

ref=${1:-$(sed -n 's/^ARG AIL_COMMIT=//p' Dockerfile)}

git clone -q --filter=blob:none --no-checkout https://github.com/ail-project/ail-framework.git "$tmp/ail"
commit=$(git -C "$tmp/ail" rev-parse -q --verify "origin/$ref^{commit}" || git -C "$tmp/ail" rev-parse --verify "$ref^{commit}")
version=$(git -C "$tmp/ail" describe --abbrev=0 --tags "$commit")
git -C "$tmp/ail" checkout -q "$commit"

curl -fsS https://data.iana.org/TLD/tlds-alpha-by-domain.txt -o build/tlds

# Stop here if a patch needs a rework. One by one: several can change the same file.
for patch in "$PWD"/patches/*.patch; do git -C "$tmp/ail" apply "$patch"; done
git -C "$tmp/ail" reset -q --hard

pinned_archive() {
    # A git branch moves and cannot be hashed: use the archive of its commit.
    local head
    head=$(git ls-remote "https://github.com/$2" HEAD | cut -f1)
    echo "$1 @ https://github.com/$2/archive/${head}.tar.gz"
}

exclude=$(grep -vE '^(#|$)' requirements/requirements.exclude | paste -sd'|')
{
    grep -vE '^\s*(#|$)|^git\+' "$tmp/ail/requirements.txt" | grep -vE "^(${exclude})([<>=]|\$)"
    pinned_archive pytaxonomies MISP/PyTaxonomies
    pinned_archive pymispgalaxies MISP/PyMISPGalaxies
    pinned_archive demoji ail-project/demoji
    echo py-tlsh
    # Imported by AIL, but missing from its requirements.
    echo shapely
    echo lxml
    # Used by our patches.
    echo "rapidocr[rtl]"
    echo opencv-python-headless
    echo "DomainClassifier>=1.4"
    echo "pyjwt[crypto]"
    # Used by chats.py.
    echo telethon
} > "$tmp/requirements.in"

# Optional dependency of DomainClassifier, no longer published on PyPI. Without
# this line, the resolution falls back to an old and incompatible release.
echo "pybgpranking ; python_version < '3'" > "$tmp/overrides.in"

uv pip compile "$tmp/requirements.in" --overrides "$tmp/overrides.in" --generate-hashes \
    --python-version 3.14 --python-platform x86_64-manylinux_2_40 --no-annotate \
    --custom-compile-command ./update.sh -o requirements/requirements.lock -q

sed -i "s/^ARG AIL_VERSION=.*/ARG AIL_VERSION=$version/; s/^ARG AIL_COMMIT=.*/ARG AIL_COMMIT=$commit/" Dockerfile
echo "AIL $version, commit $commit"
