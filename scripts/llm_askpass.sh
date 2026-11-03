#!/bin/sh
# SSH_ASKPASS helper for scripts/llm_tunnel.py: ssh runs this to get the server
# password, which is read from .env and written only to ssh's pipe.
exec python3 "$(dirname "$0")/llm_tunnel.py" askpass
