#!/bin/bash
# Runs on dev's server, sent by deploy/remote. It replaces everything in dev's database with the
# copy of prod's that dump-on-server.sh left in prod's bucket, then applies dev's own database
# changes on top, since dev may run a newer version than prod.
#   restore-on-server.sh <prod's bucket>
set -euo pipefail
bucket=$1
# The tools of the database's major version, var.db_version in infra/env.
postgres=postgres:17-alpine
. /etc/labrador/server
if [ "$ENV" != dev ]; then
    echo "This replaces a database's data. It runs on dev only." >&2
    exit 1
fi
# No deploy starts while the data is replaced, and this waits for one that is going.
exec 9>/run/labrador-deploy.lock
flock 9
url=$(aws ssm get-parameter --region "$REGION" --name "/labrador/$ENV/DATABASE_URL" --with-decryption \
    --query Parameter.Value --output text)

# The copy is fetched whole and read through before anything of dev's is touched. /var/tmp is on disk.
dump=$(mktemp -p /var/tmp labrador-copy.XXXXXX)
trap 'rm -f "$dump"' EXIT
aws s3 cp --region "$REGION" --only-show-errors "s3://$bucket/copy/prod.dump" "$dump"
docker run --rm --log-driver none --volume "$dump:/copy.dump:ro" "$postgres" \
    pg_restore --file /dev/null /copy.dump

# Nothing may use the database while its data is replaced: no run, no status page, no deletion
# service. They start again however this ends, and the timer starts a run on dev's version at once.
again() {
    systemctl start labrador-status.service labrador-deletions.service || true
    # The timer runs at least once a day, so a stamp two days old has missed a time.
    touch --date "2 days ago" /var/lib/systemd/timers/stamp-labrador-fetch.timer
    systemctl start labrador-fetch.timer
    rm -f "$dump"
}
trap again EXIT
# A run that is going is stopped too. A run stopped in the middle loses nothing.
systemctl stop labrador-fetch.timer labrador-fetch.service labrador-status.service labrador-deletions.service

# The tables are dropped whole and made again from the copy, so a table that only dev's newer
# version has is made again, empty, by its migration below. All of it is one transaction, which
# commits only when the whole copy was read: a failure leaves dev's data as it was.
PGURL=$url docker run --rm --log-driver none --env PGURL --volume "$dump:/copy.dump:ro" "$postgres" sh -c \
    '{ echo "SET client_min_messages = warning; BEGIN; DROP SCHEMA public CASCADE; CREATE SCHEMA public;"
       pg_restore --no-owner --no-acl --file - /copy.dump && echo "COMMIT;"; } \
     | psql "$PGURL" -X -q --output /dev/null -v ON_ERROR_STOP=1'
labrador migrate
labrador status
