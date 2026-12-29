import os
import sys
from pathlib import Path

from django.contrib.staticfiles.handlers import StaticFilesHandler
from django.core.management import call_command
from django.db import connections
from waitress import serve

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config.wsgi import application
from approval.models import User


def main():
    call_command('migrate', interactive=False)
    if os.getenv('DEMO_PASSWORD') and not User.objects.exists():
        call_command('seed_demo')
    call_command('collectstatic', interactive=False, verbosity=0)
    connections.close_all()
    serve(StaticFilesHandler(application), host='0.0.0.0', port=8000, threads=8)


if __name__ == '__main__':
    main()
