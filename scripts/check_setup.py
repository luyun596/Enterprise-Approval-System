"""在临时SQLite数据库上检查从零启动，不修改现有业务数据库。"""
import os
import socket
import time
from urllib.request import urlopen
from urllib.error import URLError
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent.parent


def run_manage(env, *args):
    subprocess.run(
        [sys.executable, str(ROOT / "manage.py"), *args],
        cwd=ROOT, env=env, check=True,
    )


def main():
    with tempfile.TemporaryDirectory(prefix="approval_setup_") as directory:
        env = os.environ.copy()
        env.update({
            "DJANGO_SETTINGS_MODULE": "config.settings",
            "DB_ENGINE": "sqlite",
            "SQLITE_PATH": str(Path(directory) / "fresh.sqlite3"),
            "DEBUG": "1",
            "ALLOWED_HOSTS": "localhost,127.0.0.1,testserver",
            "DEMO_PASSWORD": "Setup-Temporary-Only!",
            "PYTHONIOENCODING": "utf-8",
        })
        run_manage(env, "check")
        run_manage(env, "makemigrations", "--check", "--dry-run")
        run_manage(env, "migrate", "--noinput")
        run_manage(env, "seed_demo")
        run_manage(env, "seed_demo")
        code = '''
from django.test import Client
from django.contrib.staticfiles import finders
from approval.models import User, Department, ApproverAssignment, Role
assert User.objects.count() == 9
assert Department.objects.count() == 3
assert Role.objects.count() == 5
assert ApproverAssignment.objects.count() == 5
assert User.objects.get(username="employee").check_password("Setup-Temporary-Only!")
assert not User.objects.get(username="employee").manager
client = Client()
for url in ["/accounts/login/", "/accounts/register/"]:
    assert client.get(url).status_code == 200, url
assert client.get("/").status_code == 302
client.force_login(User.objects.get(username="employee"))
for url in ["/", "/applications/", "/tasks/", "/tasks/done/", "/notifications/", "/statistics/", "/accounts/profile/", "/workflow/"]:
    assert client.get(url).status_code == 200, url
assert client.get("/manage/").status_code == 403
assert client.get("/workflow/templates/").status_code == 403
client.force_login(User.objects.get(username="admin"))
assert client.get("/manage/").status_code == 200
assert client.get("/workflow/templates/").status_code == 200
assert client.get("/workflow/templates/new/").status_code == 200
for asset in ["vendor/bootstrap.min.css", "app.css", "app.js", "editor.js", "workflow-designer.js"]:
    assert finders.find(asset), asset
print("PASS: fresh migrations, repeatable seed, public/authenticated pages and local assets")
'''
        run_manage(env, "shell", "-c", code)
        # 真正启动HTTP服务，结束后停止自建进程。
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        server = subprocess.Popen(
            [sys.executable, str(ROOT / "manage.py"), "runserver",
             f"127.0.0.1:{port}", "--noreload"],
            cwd=ROOT, env=env, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            deadline = time.monotonic() + 15
            while True:
                if server.poll() is not None:
                    raise RuntimeError("HTTP server stopped before readiness check")
                try:
                    with urlopen(f"http://127.0.0.1:{port}/accounts/login/", timeout=1) as response:
                        assert response.status == 200
                        assert "登录工作台" in response.read().decode("utf-8")
                    break
                except URLError:
                    if time.monotonic() > deadline:
                        raise RuntimeError("HTTP readiness timed out")
                    time.sleep(0.2)
            for asset in ["app.css", "app.js", "editor.js", "workflow-designer.js", "vendor/bootstrap.min.css"]:
                with urlopen(f"http://127.0.0.1:{port}/static/{asset}", timeout=5) as response:
                    assert response.status == 200, asset
                    assert response.read(100), asset
            print("PASS: real HTTP login page and all local static assets")
        finally:
            server.terminate()
            server.wait(timeout=10)
    print("Setup smoke check passed. Existing development database was not used.")


if __name__ == "__main__":
    main()
