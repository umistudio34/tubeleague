@echo off
chcp 65001 > nul
cd /d "%~dp0app"
title ルカスタジオ
where py > nul 2>&1 && (py -3 luka_studio.py & goto end)
where python > nul 2>&1 && (python luka_studio.py & goto end)
echo Python が見つかりません。
echo https://www.python.org/downloads/ から Python 3.10〜3.12 を入れてください。
echo （インストール画面で「Add python.exe to PATH」にチェックを入れる）
:end
pause
