#!/bin/zsh
cd -- "$(dirname -- "$0")" || exit 1
python3 server.py --port 8787
