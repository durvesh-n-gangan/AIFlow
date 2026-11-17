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
sudo -u aiflow "$APP_DIR/venv/bin/python" manage.py makemigrations -v 0 \
    accounts connectors pipelines execution knowledge_base usage templates_library || true
sudo -u aiflow "$APP_DIR/venv/bin/python" manage.py migrate -v 0
sudo -u aiflow "$APP_DIR/venv/bin/python" manage.py collectstatic -v 0 --noinput
chown -R aiflow:aiflow "$APP_DIR"

echo "==> restart"
systemctl restart aiflow aiflow-worker
systemctl --no-pager --lines=0 status aiflow aiflow-worker || true
echo "✔ updated"
