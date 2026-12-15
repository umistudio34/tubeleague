@echo off
rem ルカスタジオを開く。ComfyUI を移動したら次の行の場所を書き換える。
set "COMFY_ROOT=D:\ComfyUI"

if not exist "%COMFY_ROOT%\python_embeded\pythonw.exe" (
  echo ComfyUI was not found: %COMFY_ROOT%
  echo Edit COMFY_ROOT in this file and try again.
  pause
  exit /b 1
)
start "" "%COMFY_ROOT%\python_embeded\pythonw.exe" -s "%~dp0app\luka_studio.py"
