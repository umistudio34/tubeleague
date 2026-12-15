@echo off
chcp 65001 > nul
cd /d "%~dp0app"
title LukaStudio
rem ComfyUI ポータブル版に入っている Python があればそれを使う
set "PY="
for %%P in ("%~dp0..\python_embeded\python.exe" "%~dp0..\..\python_embeded\python.exe" "%~dp0..\..\..\python_embeded\python.exe") do if exist %%P if not defined PY set "PY=%%~P"
if defined PY ("%PY%" -s luka_studio.py & goto end)
where py > nul 2>&1 && (py -3 luka_studio.py & goto end)
where python > nul 2>&1 && (python luka_studio.py & goto end)
echo Python が見つかりません。
echo https://www.python.org/downloads/ から Python 3.10〜3.12 を入れてください。
echo （インストール画面で「Add python.exe to PATH」にチェックを入れる）
:end
pause
