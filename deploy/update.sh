#!/usr/bin/env bash
# Ship a new version to the VPS. Run as root inside /opt/aiflow after
# updating the code there (git pull, or scp + unzip over the top).
set -euo pipefail

APP_DIR="/opt/aiflow"
cd "$APP_DIR"

if [ -d .git ]; then
    echo "==> git pull"
    sudo -u aiflow git pull --ff-only
fi

echo "==> deps + migrations + static"
"$APP_DIR/venv/bin/pip" install -q -r requirements.txt gunicorn
chown -R aiflow:aiflow "$APP_DIR"  # files copied over as root must be readable by the app user
sudo -u aiflow "$APP_DIR/venv/bin/python" manage.py migrate -v 0
sudo -u aiflow "$APP_DIR/venv/bin/python" manage.py collectstatic -v 0 --noinput

if grep -qs "location /media/" /etc/nginx/sites-available/aiflow; then
    echo "!!  nginx still serves uploads to anyone at /media/. In /etc/nginx/sites-available/aiflow"
    echo "    replace the 'location /media/' block with the '/protected-media/' one from deploy/nginx.conf,"
    echo "    add X_ACCEL_PREFIX=/protected-media/ to .env, then: nginx -t && systemctl reload nginx"
fi

echo "==> restart"
systemctl restart aiflow aiflow-worker
systemctl --no-pager --lines=0 status aiflow aiflow-worker || true
echo "✔ updated"
