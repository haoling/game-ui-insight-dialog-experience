@echo off
rem GUIDE をまとめて起動する(神経・目・プラグイン)。ダブルクリックで動きます。
rem 開くとブラウザに設定と起動の画面が出ます。窓だけで動かすなら: guide.cmd --no-ui
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title GUIDE

where uv >nul 2>nul && goto run
rem 入れた直後は PATH にまだ無いことがあるので、uv の既定の置き場所も見る
if exist "%USERPROFILE%\.local\bin\uv.exe" (
  set "PATH=%USERPROFILE%\.local\bin;%PATH%"
  goto run
)

echo.
echo GUIDE を動かすには「uv」という道具が要ります(Python も uv が用意します)。
echo 公式の手順(https://docs.astral.sh/uv/)で、いまこのPCに入れられます。
echo.
choice /c YN /m "uv を入れますか"
if errorlevel 2 goto nouv
powershell -NoProfile -ExecutionPolicy ByPass -Command "irm https://astral.sh/uv/install.ps1 | iex"
set "PATH=%USERPROFILE%\.local\bin;%PATH%"
where uv >nul 2>nul && goto installed
echo.
echo uv を入れられませんでした。上のメッセージを確かめてください。
goto nouv

:installed
echo.
echo uv を入れました。

:run
echo 起動しています。はじめての起動は、必要なものをダウンロードするので数分かかります…
uv run --extra screen --extra ear guide-launch %*
if errorlevel 1 pause
exit /b

:nouv
echo.
echo 手で入れるときは https://docs.astral.sh/uv/getting-started/installation/ を開き、
echo 入れ終わったらこのファイルをもう一度ダブルクリックしてください。
start "" "https://docs.astral.sh/uv/getting-started/installation/"
pause
exit /b 1
