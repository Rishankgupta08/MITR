#!/bin/bash
set -e

cd "$(dirname "$0")"
source .venv/bin/activate

echo "Setting up django-q2 mail schedules..."
python manage.py setup_schedules

echo "Starting django-q2 mail queue & scheduler worker (qcluster)..."
python manage.py qcluster &
QCLUSTER_PID=$!

cleanup() {
    echo ""
    echo "Stopping django-q2 worker (PID $QCLUSTER_PID)..."
    kill "$QCLUSTER_PID" 2>/dev/null || true
}
trap cleanup EXIT INT TERM

echo "Starting MITR web server on http://localhost:9000 ..."
python manage.py runserver 9000
