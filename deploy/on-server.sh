#!/bin/bash
# Runs on a server, as root, sent by deploy/remote. It makes the server run one version:
#   on-server.sh <dev|prod> <image>
# The image is named by the commit it was built from. A deploy has worked when the
# program itself says it runs that commit, and this script fails when it does not.
set -euo pipefail
env=$1
image=$2
commit=${image##*:}
registry=${image%%/*}
region=$(echo "$registry" | cut -d. -f4)

aws ecr get-login-password --region "$region" | docker login --username AWS --password-stdin "$registry" >/dev/null 2>&1
docker pull --quiet "$image" >/dev/null

mkdir -p /etc/labrador
cat > /etc/labrador/server <<SERVER
ENV=$env
IMAGE=$image
REGION=$region
SERVER

cat > /usr/local/bin/labrador <<'WRAPPER'
#!/bin/bash
# Runs the program in Docker. Its keys come from Parameter Store through the server's
# own role. They are handed to the program and written to no disk.
set -euo pipefail
. /etc/labrador/server
keys=$(aws ssm get-parameters-by-path --region "$REGION" --path "/labrador/$ENV/" --with-decryption \
    --query 'Parameters[].[Name,Value]' --output text | sed -E 's|^/labrador/[^/]+/([^[:space:]]+)[[:space:]]+|\1=|')
# --init gives the program a first process that passes a stop signal on. Without it the
# program ignores the signal, and a stopped service would leave its container running.
# shellcheck disable=SC2086
exec docker run --rm --init ${DOCKER_ARGS:-} \
    --env-file <(printf '%s\n' "$keys") \
    --env "LABRADOR_SETTINGS=/app/settings/$ENV.toml" \
    --log-driver awslogs --log-opt "awslogs-region=$REGION" \
    --log-opt "awslogs-group=/labrador/$ENV" --log-opt "awslogs-stream=${1:-labrador}" \
    "$IMAGE" "$@"
WRAPPER
chmod 755 /usr/local/bin/labrador

# The database changes of this version, before anything runs on it.
labrador migrate

cat > /etc/systemd/system/labrador-fetch.service <<'UNIT'
[Unit]
Description=One run of labrador fetch
Requires=docker.service
After=docker.service network-online.target
Wants=network-online.target

[Service]
Type=oneshot
ExecStart=/usr/local/bin/labrador fetch --timer
UNIT

# How often the timer starts a run is a setting, so the program says when.
cat > /etc/systemd/system/labrador-fetch.timer <<UNIT
[Unit]
Description=Starts labrador fetch

[Timer]
OnCalendar=$(labrador timer)
AccuracySec=1s

[Install]
WantedBy=timers.target
UNIT

# The status page. Its port is a setting, so the program says which.
port=$(labrador setting status_port)
cat > /etc/systemd/system/labrador-status.service <<UNIT
[Unit]
Description=The labrador status page
Requires=docker.service
After=docker.service network-online.target
Wants=network-online.target

[Service]
Environment="DOCKER_ARGS=--name labrador-status --publish $port:$port"
# A container left from before would keep the port, and the name.
ExecStartPre=-/usr/bin/docker rm --force labrador-status
ExecStart=/usr/local/bin/labrador serve
ExecStop=-/usr/bin/docker stop labrador-status
Restart=always

[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
systemctl enable --quiet labrador-fetch.timer
systemctl restart labrador-fetch.timer
systemctl enable --quiet labrador-status.service
systemctl stop labrador-status.service
# Whatever still holds the page's port is from an earlier version. It must go, or the new page can't start.
docker ps --quiet --filter "publish=$port" | xargs --no-run-if-empty docker rm --force >/dev/null
systemctl start labrador-status.service

labrador status
running=$(labrador status | head -1)
if [ "$running" != "labrador $commit" ]; then
    echo "The server runs '$running' and not $commit" >&2
    exit 1
fi
# The status page is a container of its own, so it is asked too. It needs a moment to start.
serving=""
for _ in $(seq "$(labrador setting status_start_seconds)"); do
    serving=$(docker inspect --format '{{.Config.Image}}' labrador-status 2>/dev/null || true)
    [ "$serving" = "$image" ] && break
    sleep 1
done
if [ "$serving" != "$image" ]; then
    echo "The status page runs '$serving' and not $image" >&2
    exit 1
fi
