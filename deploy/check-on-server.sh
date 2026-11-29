#!/bin/bash
# Runs on a server, sent by deploy/remote. The program reads its own environment and says what is wrong.
#   check-on-server.sh <commit that was pushed or shipped>
set -euo pipefail
exec labrador check --commit "$1"
