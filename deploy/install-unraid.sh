#!/usr/bin/env bash
#
# Install or update Andvari on docker-host.
#
#   ./deploy/install-unraid.sh             sync source, build andvari:latest on the host, recreate
#   ./deploy/install-unraid.sh --swag      also copy the SWAG vhost and reload SWAG
#
# Documented exception to constitution §5 (GHCR): the repo has no remote yet, so the
# image is built on the host (same as frigg). update_container cannot recreate a
# container whose image is in no registry (it pulls first and stops on the error), so
# this script runs the exact command Unraid makes from the template
# (unraid/template-command.php). The Docker tab can still edit the container.
#
# Settings live in unraid/my-andvari.xml. The ingest key lives in
# /mnt/user/appdata/andvari/secrets/ingest_key (600, 99:100); it is made once here.

set -euo pipefail

SERVER="${ANDVARI_SERVER:-docker-host}"
APP=andvari
SRC=/mnt/user/appdata/$APP-src
DATA=/mnt/user/appdata/$APP
TPL=/boot/config/plugins/dockerMan/templates-user/my-$APP.xml
here="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$here"

[ -z "$(git status --porcelain)" ] || { echo "uncommitted changes: commit first" >&2; exit 1; }
uv run pytest -q >/dev/null || { echo "tests fail" >&2; exit 1; }

for arg in "$@"; do
  case "$arg" in
    --swag)
      scp -q deploy/andvari.subdomain.conf "$SERVER:/mnt/user/appdata/swag/nginx/proxy-confs/andvari.subdomain.conf"
      ssh "$SERVER" "chown nobody:users /mnt/user/appdata/swag/nginx/proxy-confs/andvari.subdomain.conf \
        && docker exec swag nginx -t && docker exec swag nginx -s reload"
      echo "swag vhost copied and reloaded"
      ;;
  esac
done

rsync -az --delete --exclude-from=.dockerignore ./ "$SERVER:$SRC/"
ssh "$SERVER" "docker build -q -t $APP:latest $SRC" >/dev/null
echo "image $APP:latest built at $(git rev-parse --short HEAD)"

scp -q unraid/my-$APP.xml "$SERVER:$TPL"
scp -q unraid/template-command.php "$SERVER:/tmp/$APP-template-command.php"
ssh "$SERVER" bash -s <<REMOTE
set -euo pipefail
install -d -o 99 -g 100 $DATA
install -d -m 700 -o 99 -g 100 $DATA/secrets
if [ ! -s $DATA/secrets/ingest_key ]; then
  (umask 077; head -c 32 /dev/urandom | base64 | tr -d '/+=\n' > $DATA/secrets/ingest_key)
  chown 99:100 $DATA/secrets/ingest_key
  echo "new ingest key made in $DATA/secrets/ingest_key"
fi
cmd=\$(php /tmp/$APP-template-command.php $TPL)
[ -n "\$cmd" ] || { echo "no command from the template" >&2; exit 1; }
docker rm -f $APP >/dev/null 2>&1 || true
eval "\$cmd" >/dev/null
grep -qx $APP /var/lib/docker/unraid-autostart || echo $APP >> /var/lib/docker/unraid-autostart
ok=0
for i in \$(seq 1 20); do curl -sf http://127.0.0.1:4195/api/health >/dev/null && { ok=1; break; }; sleep 2; done
[ "\$ok" = 1 ] || { echo "health check failed" >&2; docker logs --tail 40 $APP; exit 1; }
echo "managed=\$(docker inspect -f '{{index .Config.Labels "net.unraid.docker.managed"}}' $APP)"
REMOTE
echo "andvari is up: http://192.168.1.10:4195/"
