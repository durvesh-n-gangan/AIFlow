# AIFlow — self-contained image (gunicorn + whitenoise serve everything,
# so panel hosts like Coolify/Dokploy/CapRover just need this + a volume).
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /opt/aiflow

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt gunicorn whitenoise

COPY . .

# bake static files into the image (dummy secret — runtime uses the real .env)
RUN SECRET_KEY=build-only python manage.py collectstatic --noinput -v 0

# pipeline data, SQLite DBs, uploads, vectors — mount this
VOLUME /opt/aiflow/data

EXPOSE 8000
COPY deploy/docker-entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh
ENTRYPOINT ["/entrypoint.sh"]
CMD ["web"]
