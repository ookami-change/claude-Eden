#!/bin/sh
set -eu
/usr/bin/xcrun --sdk macosx clang -arch arm64 -O2 examples/builder/hello.c -o out/hello
/usr/bin/codesign --force --sign - --timestamp=none out/hello
