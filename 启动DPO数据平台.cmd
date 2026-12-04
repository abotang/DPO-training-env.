@echo off
chcp 65001 >nul
cd /d "%~dp0"
python launch_dpo_workbench.py %*
if errorlevel 1 (
  echo.
  echo 平台启动失败，请检查是否已安装 Python 3.10 或更新版本。
  pause
)
