#!/bin/bash
# Runs on a server, as root, sent by deploy/remote. It loads holdings.csv from the environment's
# private bucket into holding, in place of what it held.
#   holdings-on-server.sh <bucket>
set -euo pipefail
bucket=$1
. /etc/labrador/server

# /tmp is memory on this system, and the file is removed when the script ends.
rows=$(mktemp -d)
trap 'rm -rf "$rows"' EXIT
aws s3 cp --only-show-errors --region "$REGION" "s3://$bucket/seed/holdings.csv" "$rows/holdings.csv"
chmod -R a+rX "$rows"
DOCKER_ARGS="--volume $rows:/seed:ro" labrador holdings /seed
