@echo off
setlocal
if not exist "%~dp0env\Scripts\python.exe" (
  echo Python environment missing. Check env\Scripts\python.exe in the training folder.
  pause
  exit /b 1
)
cd /d "%~dp0LlamaFactory" || (
  echo Missing LlamaFactory folder.
  pause
  exit /b 1
)
set "PATH=%~dp0env\Scripts;%PATH%"
set "GRADIO_SERVER_NAME=127.0.0.1"
set "GRADIO_SERVER_PORT=7860"
set "GRADIO_SHARE=0"
set "GRADIO_ANALYTICS_ENABLED=False"
set "HF_HUB_DISABLE_TELEMETRY=1"
set "PYTHONUTF8=1"
set "PYTHONPATH=%~dp0LlamaFactory\src;%PYTHONPATH%"
echo Opening local training board...
"%~dp0env\Scripts\python.exe" "%~dp0open_board.py" webui
if errorlevel 1 pause
