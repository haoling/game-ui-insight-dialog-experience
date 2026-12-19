@echo off
rem GUIDE をまとめて起動する(神経・目・プラグイン)。ダブルクリックで動きます。
rem 何を起動するかは guide-launch.toml(guide-launch.example.toml をコピー)、設定は .env に書きます。
chcp 65001 >nul
cd /d "%~dp0"
where uv >nul 2>nul
if errorlevel 1 (
  echo uv が見つかりません。https://docs.astral.sh/uv/ の手順で入れてから、もう一度開いてください。
  echo PowerShell: powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 ^| iex"
  pause
  exit /b 1
)
title GUIDE
uv run --extra screen guide-launch %*
if errorlevel 1 pause
