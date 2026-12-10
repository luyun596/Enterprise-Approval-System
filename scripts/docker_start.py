import os, subprocess, sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
os.environ.setdefault('DJANGO_SETTINGS_MODULE','config.settings')
subprocess.run([sys.executable,'manage.py','migrate','--noinput'],check=True)
subprocess.run([sys.executable,'manage.py','collectstatic','--noinput'],check=True)
from config.wsgi import application
from django.contrib.staticfiles.handlers import StaticFilesHandler
from waitress import serve
# 课程演示：只包装公开static文件，私有附件始终经过受控视图。
serve(StaticFilesHandler(application),host='0.0.0.0',port=8000,threads=8)
