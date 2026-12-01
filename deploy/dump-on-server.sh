#!/bin/bash
# Runs on prod's server, sent by deploy/remote. It writes a copy of prod's database into prod's own
# bucket, under copy/, where dev's server may read it and the bucket removes it after a day. It
# reads prod and changes nothing in it.
#   dump-on-server.sh <prod's bucket>
set -euo pipefail
bucket=$1
. /etc/labrador/server
url=$(aws ssm get-parameter --region "$REGION" --name "/labrador/$ENV/DATABASE_URL" --with-decryption \
    --query Parameter.Value --output text)
# The address reaches the container through its environment, so it is on no command line on the
# server. pg_dump's own command line, inside the container, holds it while it runs. The dump goes
# to the bucket only: Docker's log would keep a copy of it on the server's disk.
PGURL=$url docker run --rm --log-driver none --env PGURL postgres:17-alpine \
    sh -c 'pg_dump --format=custom --no-owner --no-acl "$PGURL"' \
    | aws s3 cp --region "$REGION" --only-show-errors - "s3://$bucket/copy/prod.dump"
echo "A copy of prod's data is in s3://$bucket/copy/prod.dump"
