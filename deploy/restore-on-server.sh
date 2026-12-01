#!/bin/bash
# Runs on dev's server, sent by deploy/remote. It replaces everything in dev's database with the
# copy of prod's that dump-on-server.sh left in prod's bucket, then applies dev's own database
# changes on top, since dev may run a newer version than prod.
#   restore-on-server.sh <prod's bucket>
set -euo pipefail
bucket=$1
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
docker run --rm --log-driver none --volume "$dump:/copy.dump:ro" postgres:17-alpine \
    pg_restore --list /copy.dump >/dev/null

# Nothing may use the database while its data is replaced: no run, no status page, no deletion
# service. They start again however this ends, and the timer starts a run on dev's version at once.
again() {
    systemctl start labrador-status.service labrador-deletions.service || true
    every=$(labrador setting run_every_hours || echo 1)
    touch --date "@$(($(date +%s) - $(awk -v hours="$every" 'BEGIN { printf "%d", hours * 2 * 3600 }')))" \
        /var/lib/systemd/timers/stamp-labrador-fetch.timer
    systemctl start labrador-fetch.timer
    rm -f "$dump"
}
trap again EXIT
systemctl stop labrador-fetch.timer labrador-status.service labrador-deletions.service
# A run that is going is waited for. A oneshot service is activating while it runs.
while :; do
    case $(systemctl show --property=ActiveState --value labrador-fetch.service) in
        inactive | failed) break ;;
        *) sleep 5 ;;
    esac
done

# The tables are dropped whole and made again from the copy, so a table that only dev's newer
# version has is made again, empty, by its migration below.
PGURL=$url docker run --rm --log-driver none --env PGURL --volume "$dump:/copy.dump:ro" postgres:17-alpine sh -c \
    'psql "$PGURL" -X -q -v ON_ERROR_STOP=1 -c "DROP SCHEMA public CASCADE" -c "CREATE SCHEMA public" \
     && pg_restore --no-owner --no-acl --exit-on-error --dbname "$PGURL" /copy.dump'
labrador migrate
labrador status
