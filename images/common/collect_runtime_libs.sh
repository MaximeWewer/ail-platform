#!/bin/bash
# Copy the shared libraries needed by the given files or directories into a
# root filesystem, skipping what the base image already ships.
#
# usage: collect_runtime_libs.sh <base rootfs> <output rootfs> <path>...
#
# The owning Debian packages are declared in /var/lib/dpkg/status.d, as
# distroless does, so that vulnerability scanners still see them.
set -euo pipefail

base=$1
out=$2
shift 2

declare -A seen=()

copy_file() {
    local real pkg
    real=$(realpath "$1")
    if [[ -n "${seen[$real]:-}" ]]; then return; fi
    seen[$real]=1
    if [[ -e "$base$real" ]]; then return; fi
    install -D -m "$(stat -c %a "$real")" "$real" "$out$real"
    pkg=$(dpkg -S "$real" 2>/dev/null | head -n1 | cut -d: -f1 || true)
    if [[ -n "$pkg" && ! -e "$base/var/lib/dpkg/status.d/$pkg" ]]; then
        mkdir -p "$out/var/lib/dpkg/status.d"
        dpkg-query -s "$pkg" > "$out/var/lib/dpkg/status.d/$pkg"
    fi
}

copy_lib() {
    local target
    copy_file "$1"
    # Keep the soname the loader looks for.
    target=$(realpath "$1")
    local link
    link="$(dirname "$target")/$(basename "$1")"
    if [[ "$link" != "$target" && ! -e "$base$link" ]]; then
        mkdir -p "$out$(dirname "$link")"
        ln -sfn "$(basename "$target")" "$out$link"
    fi
}

scan() {
    local lib missing
    missing=$(ldd "$1" 2>/dev/null | awk '/not found/ {print $1}' || true)
    if [[ -n "$missing" ]]; then
        echo "unresolved in $1: $missing" >&2
    fi
    while read -r lib; do
        # Libraries bundled next to the binary are copied with it.
        case "$lib" in
            /lib/*|/usr/lib/*) copy_lib "$lib" ;;
        esac
    done < <(ldd "$1" 2>/dev/null | awk '$3 ~ /^\// {print $3} $1 ~ /^\// {print $1}')
}

for path in "$@"; do
    if [[ -f "$path" && "$path" == /usr/lib/* ]]; then
        # Loaded with dlopen(): invisible to ldd, so named explicitly.
        copy_lib "$path"
        scan "$path"
        continue
    fi
    while IFS= read -r -d '' file; do
        if [[ "$(head -c4 "$file" | tr -d '\0')" == $'\x7fELF' ]]; then
            scan "$file"
        fi
    done < <(find "$path" -type f \( -perm -u+x -o -name '*.so*' \) -print0)
done
