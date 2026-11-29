@echo off
chcp 65001 >nul
title Panel Supernovas - crear usuario o cambiar contraseña
cd /d "%~dp0"
python -c "import werkzeug" 2>nul || (
  echo Instalando lo necesario, un momento...
  python -m pip install --quiet werkzeug
)
python crear_usuario.py
echo.
pause
