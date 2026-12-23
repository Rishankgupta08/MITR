#!/bin/bash
set -e

echo "Running collectstatic..."
python manage.py collectstatic --noinput

echo "Running migrations..."
python manage.py migrate --noinput

echo "Ensuring SuperAdmin (if SUPERADMIN_EMAIL is set)..."
python manage.py ensure_superadmin

echo "Setting up schedules..."
python manage.py setup_schedules

echo "Starting supervisord..."
exec /usr/bin/supervisord -n -c /etc/supervisor/conf.d/mitr.conf

