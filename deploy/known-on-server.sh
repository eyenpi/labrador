#!/bin/bash
# Runs on a server, as root, sent by deploy/remote. It loads known_items.csv from the
# environment's private bucket into known_item, in place of what the table held.
#   known-on-server.sh <bucket>
set -euo pipefail
bucket=$1
. /etc/labrador/server

# /tmp is memory on this system, and the file is removed when the script ends.
rows=$(mktemp -d)
trap 'rm -rf "$rows"' EXIT
aws s3 cp --only-show-errors --region "$REGION" "s3://$bucket/seed/known_items.csv" "$rows/known_items.csv"
chmod -R a+rX "$rows"
DOCKER_ARGS="--volume $rows:/seed:ro" labrador known /seed
