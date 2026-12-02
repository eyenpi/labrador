#!/bin/bash
# Runs on a server, as root, sent by deploy/remote. It loads ai_cases.csv and ai_case_events.csv from
# the environment's private bucket into case and case_event, in place of the AI team's cases only.
#   ai-cases-on-server.sh <bucket>
set -euo pipefail
bucket=$1
. /etc/labrador/server

# /tmp is memory on this system, and the files are removed when the script ends.
rows=$(mktemp -d)
trap 'rm -rf "$rows"' EXIT
for file in ai_cases.csv ai_case_events.csv; do
    aws s3 cp --only-show-errors --region "$REGION" "s3://$bucket/seed/$file" "$rows/$file"
done
chmod -R a+rX "$rows"
DOCKER_ARGS="--volume $rows:/seed:ro" labrador cases /seed --ai
