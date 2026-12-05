@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo === Compilation de l'installateur ATROPOS (une seule fois) ===
where node >nul 2>nul || (echo Node.js est requis : https://nodejs.org & pause & exit /b 1)
where cargo >nul 2>nul || (echo Rust est requis : https://rustup.rs & pause & exit /b 1)
call npm install || goto :err
if not exist app-icon.png (call python make_icon.py)
call npx tauri icon app-icon.png || goto :err
call npm run tauri build || goto :err
echo.
echo Termine. L'installateur se trouve dans : src-tauri\target\release\bundle\nsis\
explorer "src-tauri\target\release\bundle\nsis"
pause
exit /b 0
:err
echo.
echo Une etape a echoue : copie le message ci-dessus pour obtenir de l'aide.
pause
exit /b 1
