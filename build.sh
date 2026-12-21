#!/bin/sh
set -eu
cd "$(dirname "$0")"
python3 check_refs.py
python3 build_site.py
