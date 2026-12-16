#!/bin/bash
# Copy the Python of the official image into a root filesystem, without pip and
# the tools that a program does not need at run time.
#
# usage: python_runtime.sh <output rootfs>
set -euo pipefail

out=$1
version=${PYTHON_VERSION%.*}

mkdir -p "$out/usr/bin" "$out/usr/local/bin"
cp -a /usr/local/lib "$out/usr/local/"
cp -a "/usr/local/bin/python$version" /usr/local/bin/python3 "$out/usr/local/bin/"
ln -s /usr/local/bin/python3 "$out/usr/bin/python3"

lib="$out/usr/local/lib/python$version"
rm -rf "$lib"/{ensurepip,idlelib,tkinter,turtledemo,pydoc_data,config-*} "$lib"/lib-dynload/_tkinter.* \
    "$lib"/site-packages/* "$out/usr/local/lib/pkgconfig"
find "$out/usr/local" -name __pycache__ -prune -exec rm -rf {} +
