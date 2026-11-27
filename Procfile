web: python manage.py migrate --noinput && gunicorn profit_tracker.wsgi:application --bind 0.0.0.0:$PORT --workers 2
