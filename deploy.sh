#!/usr/bin/env bash
#
# deploy.sh — one-command release of Andvari to an Unraid host (house deploy pipeline).
#
#   ./deploy.sh                 deploy the current branch
#   ./deploy.sh --template      also copy unraid/my-andvari.xml to the server first
#   ./deploy.sh --swag          also copy the SWAG vhost and reload SWAG
#   BRANCH=main ./deploy.sh     deploy a specific branch
#
# Put your own host, domain and log paths in deploy.local.sh (gitignored). The values below
# are examples.
#
# What happens, in order:
#   1. preflight  — tools present, working tree clean, branch pushed
#   2. CI         — wait until GitHub Actions is green for this commit
#   3. main       — fast-forward main to this commit (triggers the image build)
#   4. image      — wait until GHCR publishes ghcr.io/morphem/andvari:latest
#   5. backup     — snapshot the SQLite database on the server BEFORE touching it
#   6. update     — Unraid's update_container pulls the image and recreates the container
#   7. smoke      — health, the Authelia door on the public URL, a neighbour app
#
# Settings are in the Unraid template (unraid/my-andvari.xml). Step 5 creates each ingest key
# under /mnt/user/appdata/andvari/secrets/ with mode 600 and owner 99:100.

set -euo pipefail

# ── CONFIG (the only block you edit for a new app) ──────────────────────────
APP_NAME="andvari"
SERVER="docker-host"                               # ssh alias, root on Unraid
DATA_DIR="/mnt/user/appdata/${APP_NAME}"           # /data in the container
LAN_IP="192.168.1.10"                              # host address on the LAN
APP_HOST="andvari.example.com"                     # public name behind SWAG + Authelia
AUTH_HOST="auth.example.com"                       # Authelia portal on the same zone
SWAG_PORT="1443"                                   # SWAG's HTTPS port on the host
NEIGHBOUR_HOST="demo.example.com"                  # must stay alive after deploy
SPACES="lab-host:owner:/logs/lab-host"             # machine:person:/root for the template
LOG_ROOT="/mnt/user/appdata/lab-host"              # log source root for the template
CI_WORKFLOW="ci.yml"                               # tests on every push
PUBLISH_WORKFLOW="docker-publish.yml"              # builds :latest on main
TEMPLATE="/boot/config/plugins/dockerMan/templates-user/my-${APP_NAME}.xml"
# ─────────────────────────────────────────────────────────────────────────────

# Local overrides are not in the repository.
LOCAL_CONF="$(dirname "$0")/deploy.local.sh"
[ -f "$LOCAL_CONF" ] && . "$LOCAL_CONF"
LAN_URL="${LAN_URL:-http://${LAN_IP}:4195}"        # direct port (LAN)

cd "$(dirname "$0")"
tmpdir=$(mktemp -d); trap 'rm -rf "$tmpdir"' EXIT
BRANCH="${BRANCH:-$(git rev-parse --abbrev-ref HEAD)}"

bold=$(tput bold 2>/dev/null || true); dim=$(tput dim 2>/dev/null || true)
green=$(tput setaf 2 2>/dev/null || true); red=$(tput setaf 1 2>/dev/null || true)
reset=$(tput sgr0 2>/dev/null || true)
step() { echo; echo "${bold}==> $1${reset}"; }
ok()   { echo "    ${green}✔${reset} $1"; }
die()  { echo "    ${red}✘ $1${reset}"; exit 1; }

# Poll a GitHub Actions run for COMMIT in WORKFLOW until it finishes.
wait_for_run() { # $1=workflow $2=commit-sha $3=label $4=branch
  local run_id="" tries=0
  until [ -n "$run_id" ]; do
    run_id=$(gh run list --workflow "$1" --commit "$2" --branch "$4" \
      --json databaseId --jq '.[0].databaseId' 2>/dev/null || true)
    [ -n "$run_id" ] && break
    tries=$((tries + 1)); [ "$tries" -gt 30 ] && die "$3: run for $2 never appeared"
    echo "    ${dim}waiting for $3 run to start…${reset}"; sleep 10
  done
  echo "    ${dim}$3 run: https://github.com/morphem/${APP_NAME}/actions/runs/${run_id}${reset}"
  while true; do
    local s
    s=$(gh run view "$run_id" --json status,conclusion \
      --jq '"\(.status) \(.conclusion)"' 2>/dev/null || echo "poll-fail")
    case "$s" in
      "completed success") ok "$3 green"; return 0 ;;
      "completed "*)       die "$3 failed ($s) — fix and rerun" ;;
    esac
    echo "    ${dim}$3: ${s}…${reset}"; sleep 20
  done
}

# HTTP code (and redirect target) of a request to SWAG on the server, by host name.
swag() { # $1=host $2=path
  ssh "$SERVER" "curl -sk -o /dev/null -w '%{http_code} %{redirect_url}' \
    --connect-to $1:443:127.0.0.1:$SWAG_PORT https://$1$2"
}

VERSION=$(sed -n 's/^version = "\(.*\)"/\1/p' pyproject.toml)
step "Deploying ${APP_NAME} v${VERSION} from branch '${BRANCH}'"

step "1/7 Preflight"
for tool in git gh ssh scp curl uv; do
  command -v "$tool" >/dev/null || die "missing tool: $tool"
done
[ -z "$(git status --porcelain)" ] || die "working tree not clean — commit or stash first"
git fetch origin --quiet
SHA=$(git rev-parse "$BRANCH")
[ "$SHA" = "$(git rev-parse "origin/$BRANCH")" ] \
  || die "branch '$BRANCH' not pushed — run: git push origin $BRANCH"
ok "clean tree, ${BRANCH}@${SHA:0:7} pushed"

step "2/7 CI on the branch (tests must be green before anything moves)"
wait_for_run "$CI_WORKFLOW" "$SHA" "CI" "$BRANCH"

step "3/7 Fast-forward main (this is the release decision)"
if [ "$(git rev-parse origin/main)" = "$SHA" ]; then
  ok "main already at ${SHA:0:7}"
else
  git push origin "$SHA:refs/heads/main"
  ok "main -> ${SHA:0:7}"
fi

step "4/7 Container image (GitHub builds ghcr :latest from main)"
wait_for_run "$PUBLISH_WORKFLOW" "$SHA" "image publish" "main"

step "5/7 Template, SWAG vhost, keys + backup /data (always BEFORE the update)"
for arg in "$@"; do
  case "$arg" in
    --template)
      LOG_TARGET="${SPACES##*:}"
      LOG_MACHINE="${SPACES%%:*}"
      sed -e "s|lab-host:owner:/logs/lab-host|${SPACES}|g" \
          -e "s|/logs/lab-host|${LOG_TARGET}|g" \
          -e "s|/mnt/user/appdata/lab-host|${LOG_ROOT}|g" \
          -e "s|Name=\"lab-host|Name=\"${LOG_MACHINE}|g" \
          "unraid/my-${APP_NAME}.xml" > "$tmpdir/my-${APP_NAME}.xml"
      scp -q "$tmpdir/my-${APP_NAME}.xml" "$SERVER:$TEMPLATE"
      ok "template copied" ;;
    --swag)
      sed -e "s|andvari\.example\.com|${APP_HOST}|g" \
          -e "s|192\.168\.1\.10|${LAN_IP}|g" \
          "deploy/${APP_NAME}.subdomain.conf" > "$tmpdir/${APP_NAME}.subdomain.conf"
      scp -q "$tmpdir/${APP_NAME}.subdomain.conf" "$SERVER:/mnt/user/appdata/swag/nginx/proxy-confs/"
      ssh "$SERVER" "chown nobody:users /mnt/user/appdata/swag/nginx/proxy-confs/${APP_NAME}.subdomain.conf \
        && docker exec swag nginx -t 2>/dev/null && docker exec swag nginx -s reload"
      ok "swag vhost copied, swag reloaded" ;;
  esac
done
ssh "$SERVER" "test -f $TEMPLATE" || die "no Unraid template on the server: run with --template"
r=$(swag "$APP_HOST" "/api/quota/ingest")
[ "${r%% *}" = "404" ] || die "SWAG does not block quota ingest: run with --swag"
ssh "$SERVER" bash -s <<REMOTE | sed 's/^/    /'
set -euo pipefail
install -d -o 99 -g 100 $DATA_DIR $DATA_DIR/backups
install -d -m 700 -o 99 -g 100 $DATA_DIR/secrets
for key in ingest_key quota_key; do
  path=$DATA_DIR/secrets/\$key
  if [ ! -s "\$path" ]; then
    (umask 077; head -c 32 /dev/urandom | base64 | tr -d '/+=\n' > "\$path")
    chmod 600 "\$path"
    chown 99:100 "\$path"
    echo "Created \$path"
  fi
done
if [ -f $DATA_DIR/andvari.sqlite ] && docker inspect -f '{{.State.Running}}' $APP_NAME 2>/dev/null | grep -q true; then
  # Online backup through SQLite itself, so a write in progress cannot tear the copy.
  docker exec $APP_NAME python -c "import sqlite3,sys; s=sqlite3.connect('/data/andvari.sqlite'); d=sqlite3.connect(sys.argv[1]); s.backup(d); d.close(); print(sys.argv[1], s.execute('select count(*) from usage_daily').fetchone()[0], 'rows')" \
    /data/backups/andvari-\$(date +%Y%m%d-%H%M%S).sqlite
  ls -1t $DATA_DIR/backups/andvari-*.sqlite | tail -n +11 | xargs -r rm -f
else
  echo "no running container with data: nothing to back up"
fi
REMOTE
ok "backup done"

step "6/7 Update the container (Unraid's update_container: pull :latest, recreate)"
ssh "$SERVER" bash -s <<REMOTE | sed 's/^/    /'
set -euo pipefail
# update_container finds the template by parsing it; invalid XML makes it a silent no-op.
php -r '\$d=new DOMDocument(); exit(@\$d->load("$TEMPLATE") ? 0 : 1);' \
  || { echo "template is not valid XML: $TEMPLATE" >&2; exit 1; }
want=\$(grep -o '<Repository>[^<]*' $TEMPLATE | sed 's/<Repository>//')
/usr/local/emhttp/plugins/dynamix.docker.manager/scripts/update_container $APP_NAME >/dev/null
docker inspect $APP_NAME >/dev/null 2>&1 || { echo "update_container made no container (pull failed?)" >&2; exit 1; }
have=\$(docker inspect -f '{{.Config.Image}}' $APP_NAME)
[ "\$have" = "\$want" ] || { echo "container runs \$have, template says \$want: not recreated" >&2; exit 1; }
# update_container leaves a new container stopped: start it, keep the Docker tab's autostart on.
[ "\$(docker inspect -f '{{.State.Running}}' $APP_NAME)" = true ] || docker start $APP_NAME >/dev/null
grep -qx $APP_NAME /var/lib/docker/unraid-autostart || echo $APP_NAME >> /var/lib/docker/unraid-autostart
img=\$(docker inspect -f '{{.Config.Image}}' $APP_NAME)
echo "image \$img, managed=\$(docker inspect -f '{{index .Config.Labels "net.unraid.docker.managed"}}' $APP_NAME)"
jq -c --arg i "\$img" '.[\$i] | {status, same: (.local == .remote)}' /var/lib/docker/unraid-update-status.json
REMOTE
ok "container recreated from the template"

step "7/7 Smoke test"
for i in $(seq 1 20); do curl -sf "$LAN_URL/api/health" | grep -q '"ok":true' && break; sleep 3; done \
  || die "health check failed: ssh $SERVER docker logs --tail 40 $APP_NAME"
ok "health: ok (${LAN_URL})"
r=$(swag "$APP_HOST" "/")
case "$r" in "302 https://${AUTH_HOST}/"*) ok "public door: Authelia login (302)";; *) die "public door: $r";; esac
r=$(swag "$NEIGHBOUR_HOST" "/")
[ "${r%% *}" = "200" ] && ok "neighbour (${NEIGHBOUR_HOST}): 200" || die "neighbour app broken: $r"

echo
echo "${bold}${green}✔ ${APP_NAME} v${VERSION} is live: https://${APP_HOST} (LAN ${LAN_URL})${reset}"
