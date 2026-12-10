# 从任何目录运行此脚本；窗口保持打开，Ctrl+C停止网站。
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $projectRoot
$projectPython = Join-Path $projectRoot '.venv/Scripts/python.exe'
if (-not (Test-Path -LiteralPath $projectPython)) {
    throw '请先创建.venv并安装requirements.txt中的依赖。'
}
$env:DB_ENGINE = 'sqlite'
$env:DEBUG = '1'
$env:PYTHONIOENCODING = 'utf-8'
& $projectPython manage.py migrate --noinput
if ($LASTEXITCODE -ne 0) { throw '数据库迁移失败，网站未启动。' }
Write-Host '本地访问地址：http://127.0.0.1:8000/'
Write-Host '此窗口需要保持打开；Ctrl+C停止服务。'
& $projectPython manage.py runserver 127.0.0.1:8000
exit $LASTEXITCODE
