#!/bin/sh
# hassnvr-AIdetektor accepttest, del 1 (lokal, Linux). Se SPEC.md.
set -e
cd "$(dirname "$0")/../.."
python3 -m pip show amqtt >/dev/null 2>&1 || python3 -m pip install --break-system-packages -q -r requirements.txt pytest amqtt
python3 -m pytest -q -p no:cacheprovider tests "$@"
