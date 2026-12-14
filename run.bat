@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title Vinted Checker

rem ---- find Python 3.10+ (py launcher first: "python" may be a Microsoft Store stub) ----
set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY (
  where python >nul 2>nul && set "PY=python"
)
if not defined PY goto :nopython
%PY% -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if errorlevel 1 goto :nopython

rem ---- first run: virtual environment and dependencies ----
if not exist ".venv\Scripts\python.exe" (
  echo Создаю виртуальное окружение...
  %PY% -m venv .venv
  if errorlevel 1 goto :fail
)
if not exist ".venv\.installed" (
  echo Устанавливаю зависимости, это нужно только один раз...
  ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt
  if errorlevel 1 goto :fail
  echo ok> ".venv\.installed"
)

rem ---- demo mode uses its own database so fake listings never mix with real ones ----
if /i "%~1"=="demo" (
  set "VC_DEMO=1"
  set "VC_DB=%~dp0data\demo.db"
  echo Режим: ДЕМО ^(фейковые объявления^)
) else (
  echo Режим: реальный Vinted
)
if not defined PORT set "PORT=8000"

echo.
echo Чекер запущен: http://127.0.0.1:%PORT%
echo Чтобы остановить, закройте это окно или нажмите Ctrl+C.
echo.
start "" cmd /c "timeout /t 3 /nobreak >nul & start "" http://127.0.0.1:%PORT%"
".venv\Scripts\python.exe" -m uvicorn app.main:app --host 127.0.0.1 --port %PORT%
echo.
echo Сервер остановлен.
pause
exit /b 0

:nopython
echo Не найден Python 3.10 или новее.
echo Установите его с https://www.python.org/downloads/
echo и в установщике отметьте галочку "Add python.exe to PATH".
echo Затем запустите этот файл снова.
pause
exit /b 1

:fail
echo.
echo Ошибка при установке. Проверьте интернет и запустите файл снова.
echo Если не помогло, удалите папку .venv и попробуйте ещё раз.
pause
exit /b 1
