#!/bin/bash
# Runs on a server, as root, sent by deploy/remote. It makes the server run one version:
#   on-server.sh <dev|prod> <image>
# The image is named by the commit it was built from. A deploy has worked when the
# program itself says it runs that commit, and this script fails when it does not.
# The server switches to the new version only after that version's database changes
# worked. When they fail, it stays on the version it ran before.
set -euo pipefail
env=$1
image=$2
# One deploy at a time. A second one waits here until the first has ended.
exec 9>/run/labrador-deploy.lock
flock 9
commit=${image##*:}
registry=${image%%/*}
region=$(echo "$registry" | cut -d. -f4)

# docker warns about where it keeps the sign-in, so its own words are not shown.
if ! aws ecr get-login-password --region "$region" | docker login --username AWS --password-stdin "$registry" >/dev/null 2>&1; then
    echo "The server could not sign in to the image store $registry" >&2
    exit 1
fi
docker pull --quiet "$image" >/dev/null

# What the server will run, and the command that runs it. Both are written beside the
# ones in use, and take their place only at the switch below.
mkdir -p /etc/labrador
cat > /etc/labrador/server.next <<SERVER
ENV=$env
IMAGE=$image
REGION=$region
SERVER

cat > /usr/local/bin/labrador.next <<'WRAPPER'
#!/bin/bash
# Runs the program in Docker. Its keys come from Parameter Store through the server's
# own role. They are handed to the program as its environment, and Docker keeps them
# only for as long as the container runs. The status page, which the internet reaches,
# gets only its database and its password. Every other command gets every key but that
# password.
set -euo pipefail
. "${LABRADOR_SERVER:-/etc/labrador/server}"
keys=$(aws ssm get-parameters-by-path --region "$REGION" --path "/labrador/$ENV/" --with-decryption \
    --query 'Parameters[].[Name,Value]' --output text | sed -E 's|^/labrador/[^/]+/([^[:space:]]+)[[:space:]]+|\1=|')
if [ "${1:-}" = serve ]; then
    keys=$(printf '%s\n' "$keys" | grep -E '^(DATABASE_URL|STATUS_PASSWORD)=' || true)
else
    keys=$(printf '%s\n' "$keys" | grep -v '^STATUS_PASSWORD=' || true)
fi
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
chmod 755 /usr/local/bin/labrador.next
next() { LABRADOR_SERVER=/etc/labrador/server.next /usr/local/bin/labrador.next "$@"; }

# The new version reads its settings first, and a setting it refuses stops the deploy
# here, before any database change, with the old version still running. Numbers the
# units below need are settings, so the new version says what they are: when the timer
# starts a run, the status page's port, and how long the page may take to start.
calendar=$(next timer)
every=$(next setting run_every_hours)
# A version from before the status page does not know the command, and says so with the
# exit code 2. Going back to one takes the page down. Any other failure stops the deploy,
# so that a passing hiccup can't switch the page off.
setting() {
    local value code=0
    value=$(next setting "$1" 2>/dev/null) || code=$?
    case $code in
        0) echo "$value" ;;
        2) ;;
        *) echo "The new version could not say its setting $1" >&2; return 1 ;;
    esac
}
port=$(setting status_port)
page_start=$(setting status_start_seconds)
# A version from before the deletion service does not know its command, and says so with the
# exit code 2. It does not know the restart delay either, so its services restart as before.
restart="" code=0
next deletions --help >/dev/null 2>&1 || code=$?
case $code in
    0) restart=$(setting service_restart_seconds) ;;
    2) ;;
    *) echo "The new version could not say whether it has the deletion service" >&2; exit 1 ;;
esac

# Simulations asked from the page run where the settings say so, by a worker of their own. A version
# from before them does not know the setting, and has no worker.
simulations=$(next setting simulations_from_page 2>/dev/null || true)

# The database changes of the new version, before anything runs on it.
next migrate

# The switch.
mv /etc/labrador/server.next /etc/labrador/server
mv /usr/local/bin/labrador.next /usr/local/bin/labrador

# The emails of the day's alerts and of new problems. The program writes each, and the server
# sends it to the environment's topic through its role, which the program's container can't
# reach. Each goes once: a stamp keeps the last run sent, and another the newest problem.
cat > /usr/local/bin/labrador-mail <<'MAIL'
#!/bin/bash
#   labrador-mail             the newest live brief with alerts, then the problems opened, not sent yet, as the timer runs it
#   labrador-mail --run <n>   run n's alerts, of any scope, to try the way. It keeps no stamp
set -euo pipefail
. /etc/labrador/server
folder=/var/lib/labrador
# The program's email: its first line is what the stamp keeps, its second the subject, the rest the body.
send() {
    local email=$1 what=$2 stamp=${3:-} first
    [ -n "$email" ] || return 0
    first=$(head -n 1 <<<"$email")
    if ! [[ $first =~ ^[0-9]+$ ]]; then
        echo "labrador-mail: the program's email of $what does not start with its number" >&2
        return 1
    fi
    # The image's registry is named by the account: <account>.dkr.ecr.<region>.amazonaws.com.
    aws sns publish --region "$REGION" --topic-arn "arn:aws:sns:$REGION:${IMAGE%%.*}:labrador-$ENV-alerts" \
        --subject "$(sed -n 2p <<<"$email")" --message "$(tail -n +3 <<<"$email")" >/dev/null
    echo "labrador-mail: sent $what $first"
    if [ -n "$stamp" ]; then
        mkdir -p "$folder"
        echo "$first" > "$folder/$stamp"
    fi
}
if [ "${1:-}" = --run ]; then
    send "$(/usr/local/bin/labrador mail --run "${2:?labrador-mail --run <run>}")" "the alerts of run"
    exit
fi
send "$(/usr/local/bin/labrador mail --after "$(cat "$folder/mailed" 2>/dev/null || echo 0)")" "the alerts of run" mailed
send "$(/usr/local/bin/labrador mail --problems-after "$(cat "$folder/mailed-problem" 2>/dev/null || echo 0)")" \
    "the problems up to" mailed-problem
MAIL
chmod 755 /usr/local/bin/labrador-mail

# A run is marked as the timer's only when the timer started it. systemd names the unit
# that started a service in TRIGGER_UNIT, and a run a person starts has none.
cat > /etc/systemd/system/labrador-fetch.service <<'UNIT'
[Unit]
Description=One run of labrador: fetch, the filter, then step 3's day when it is due
Requires=docker.service
After=docker.service network-online.target
Wants=network-online.target

[Service]
Type=oneshot
# The filter runs after fetch in the same run, also when fetch failed. Then the day's run, which starts
# only when it is due, and opens a problem when its brief is late. Then the AI team's session on today's live run,
# when that run finished and the AI team's session is due, then the register agent's session on the same run, then the
# emails of both teams' alerts and of new problems, and contributors when their days have passed. Each runs whether
# the one before it worked or not.
ExecStart=/bin/bash -c '/usr/local/bin/labrador fetch $${TRIGGER_UNIT:+--timer}; /usr/local/bin/labrador filter; /usr/local/bin/labrador day --timer; /usr/local/bin/labrador ai-team --timer; /usr/local/bin/labrador register-agent --timer; /usr/local/bin/labrador-mail; exec /usr/local/bin/labrador contributors --timer'
UNIT

timer=/etc/systemd/system/labrador-fetch.timer
cat > /run/labrador-fetch.timer <<UNIT
[Unit]
Description=Starts labrador fetch

[Timer]
OnCalendar=$calendar
# A time the timer missed while it was stopped, or the server was off, starts a run when it starts again.
Persistent=true

[Install]
WantedBy=timers.target
UNIT

[ -z "$port" ] || cat > /etc/systemd/system/labrador-status.service <<UNIT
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
${restart:+RestartSec=$restart}

[Install]
WantedBy=multi-user.target
UNIT

# The service that removes the posts deleted on X. Without X's key it ends at once and stays
# ended, as on a server where X was never on.
[ -z "$restart" ] || cat > /etc/systemd/system/labrador-deletions.service <<UNIT
[Unit]
Description=Removes the posts deleted on X, from X's stream of deletions
Requires=docker.service
After=docker.service network-online.target
Wants=network-online.target

[Service]
Environment="DOCKER_ARGS=--name labrador-deletions"
ExecStartPre=-/usr/bin/docker rm --force labrador-deletions
ExecStart=/usr/local/bin/labrador deletions
ExecStop=-/usr/bin/docker stop labrador-deletions
Restart=on-failure
RestartSec=$restart

[Install]
WantedBy=multi-user.target
UNIT

[ "$simulations" != True ] || cat > /etc/systemd/system/labrador-simulations.service <<UNIT
[Unit]
Description=Runs the simulations asked from the page, one day at a time
Requires=docker.service
After=docker.service network-online.target
Wants=network-online.target

[Service]
Environment="DOCKER_ARGS=--name labrador-simulations"
ExecStartPre=-/usr/bin/docker rm --force labrador-simulations
ExecStart=/usr/local/bin/labrador simulate --serve
ExecStop=-/usr/bin/docker stop labrador-simulations
Restart=on-failure
RestartSec=${restart:-60}

[Install]
WantedBy=multi-user.target
UNIT

# The timer is always restarted, and starts a run on the new version at once, so check sees
# that run within minutes and not at the next hour. A plain restart starts one only now and
# then. The timer keeps the time of its last run in a stamp. Set back by two of its intervals,
# it has missed a time, and a persistent timer then starts the run when it starts.
install --mode 644 /run/labrador-fetch.timer "$timer"
systemctl daemon-reload
systemctl enable --quiet labrador-fetch.timer
touch --date "@$(( $(date +%s) - $(awk -v hours="$every" 'BEGIN { printf "%d", hours * 2 * 3600 }') ))" \
    /var/lib/systemd/timers/stamp-labrador-fetch.timer
systemctl restart labrador-fetch.timer

# The status page moves to the new version. Whatever still holds its port is from an
# earlier version and must go, or the new page can't start.
if [ -n "$port" ]; then
    systemctl enable --quiet labrador-status.service
    systemctl stop labrador-status.service
    docker ps --quiet --filter "publish=$port" | xargs --no-run-if-empty docker rm --force >/dev/null
    systemctl start labrador-status.service
else
    systemctl disable --quiet --now labrador-status.service 2>/dev/null || true
fi

if [ -n "$restart" ]; then
    systemctl enable --quiet labrador-deletions.service
    systemctl restart labrador-deletions.service
else
    systemctl disable --quiet --now labrador-deletions.service 2>/dev/null || true
fi

# A day cut off by this restart is run again by the worker.
if [ "$simulations" = True ]; then
    systemctl enable --quiet labrador-simulations.service
    systemctl restart labrador-simulations.service
else
    systemctl disable --quiet --now labrador-simulations.service 2>/dev/null || true
fi

status=$(labrador status)
echo "$status"
running=${status%%$'\n'*}
if [ "$running" != "labrador $commit" ]; then
    echo "The server runs '$running' and not $commit" >&2
    exit 1
fi
# The status page is a container of its own, so it is asked too: it must run this image,
# and it must answer and ask for its password. It needs a moment to start, so curl tries
# again until it answers. curl doubles its wait after each try, so trying for twice
# page_start seconds makes sure of one try after the page has had page_start seconds.
if [ -n "$port" ]; then
    answer=$(curl --silent --output /dev/null --write-out '%{http_code}' --max-time "$page_start" \
        --retry "$page_start" --retry-all-errors --retry-max-time "$((page_start * 2))" "http://localhost:$port/" || true)
    serving=$(docker inspect --format '{{.Config.Image}}' labrador-status 2>/dev/null || true)
    if [ "$serving" != "$image" ] || [ "${answer: -3}" != 401 ]; then
        echo "The status page runs '$serving' and answers '$answer'. It should run $image and answer 401." >&2
        exit 1
    fi
fi

# The deletion service runs on this image, or it ended well because there is no X key. Anything
# else stops the deploy: one that failed, or one that keeps failing and starting again.
if [ -n "$restart" ]; then
    # Its container takes a moment to start.
    for _ in $(seq "$page_start"); do
        deletions=$(systemctl is-active labrador-deletions.service || true)
        serving=$(docker inspect --format '{{.Config.Image}}' labrador-deletions 2>/dev/null || true)
        result=$(systemctl show --property=Result --value labrador-deletions.service)
        well=no
        if [ "$deletions" = active ] && [ "$serving" = "$image" ]; then well=yes; fi
        if [ "$deletions" = inactive ] && [ "$result" = success ]; then well=yes; fi
        [ "$well" = no ] || break
        sleep 1
    done
    echo "The deletion service is $deletions${serving:+, on ${serving##*:}}"
    if [ "$well" = no ]; then
        journalctl --unit labrador-deletions.service --lines 20 --no-pager >&2 || true
        exit 1
    fi
fi

# Images of earlier versions fill the disk. The newest one before this stays, for going back.
docker images --format '{{.CreatedAt}} {{.Repository}}:{{.Tag}}' "$registry/labrador" \
    | grep --invert-match ":$commit\$" | sort --reverse | tail --lines +2 | awk '{print $NF}' \
    | xargs --no-run-if-empty docker rmi >/dev/null 2>&1 || true
