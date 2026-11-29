#!/bin/bash
# Runs on a server, as root, sent by deploy/remote. It loads the seed rows from the
# environment's private bucket into the four register tables. It runs once.
#   seed-on-server.sh <bucket>
set -euo pipefail
bucket=$1
. /etc/labrador/server

# /tmp is memory on this system, and the rows are removed when the script ends.
rows=$(mktemp -d)
trap 'rm -rf "$rows"' EXIT
aws s3 cp --recursive --only-show-errors --region "$REGION" "s3://$bucket/seed/" "$rows"
chmod -R a+rX "$rows"
DOCKER_ARGS="--volume $rows:/seed:ro" labrador seed /seed
