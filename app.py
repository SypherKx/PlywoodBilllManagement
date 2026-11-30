import os
from pathlib import Path

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "profit_tracker.settings")

_staticfiles_dir = Path(__file__).resolve().parent / "staticfiles"
if not _staticfiles_dir.exists():
    import django
    from django.core.management import call_command

    django.setup()
    call_command("collectstatic", interactive=False, verbosity=0)

from profit_tracker.wsgi import application as app
