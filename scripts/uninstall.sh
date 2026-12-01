#!/bin/sh
set -eu
exec /usr/bin/python3 -I "$(/usr/bin/dirname -- "$0")/host.py" uninstall "$@"
