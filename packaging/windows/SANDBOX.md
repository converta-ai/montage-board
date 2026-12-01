# Проверка в Windows Sandbox

Потребуются Windows Sandbox, установщик из того же релиза и его файл SHA-256. Проверка использует синтетический проект и локальную заглушку провайдера.

1. В Windows создай папки `C:\MontageBoard-Sandbox\input` и `C:\MontageBoard-Sandbox\results`.
2. В `input` положи `MontageBoard-Setup-x64.exe`, `MontageBoard-Setup-x64.exe.sha256` и [smoke.ps1](smoke.ps1). Скачивай установщик и сумму с одной страницы релиза.
3. Открой [MontageBoard.wsb](MontageBoard.wsb). Песочница запустит PowerShell. Сценарий проверит SHA-256, установит и запустит доску, проверит Origin и адрес привязки, настроит провайдера, создаст шот и переустановит доску поверх работающей. Затем проверит проект, защищённые ключи, настройки моделей, автозапуск и удаление программы.
4. На компьютере открой `C:\MontageBoard-Sandbox\results\result.txt`. Ожидается `PASS`. При `FAIL` пришли `error.txt`, `montage.log` и логи установки из этой папки.
5. Если доступен предыдущий релиз, положи его установщик в `input` как `MontageBoard-Previous-x64.exe`. В копии `.wsb` добавь к команде параметр `-PreviousSetup C:\MBTest\MontageBoard-Previous-x64.exe`. По умолчанию сценарий проверяет переустановку текущей сборки.

Чтобы посмотреть мастер вручную, после автоматического прогона открой `C:\MBTest\MontageBoard-Setup-x64.exe` внутри песочницы. Выбери «Открыть Montage Board» и проверь, что мастер открылся в браузере на `http://localhost:8765/setup`. Выбери папку проектов и нажми «Настроить ИИ позже». Доска должна открыться, а база появиться в `%APPDATA%\Montage Board\data`. Закрытие Windows Sandbox удалит профиль и тестовые проекты внутри песочницы. Логи в папке `results` сохранятся.

Ссылки на требования Windows Sandbox и формат конфигурации есть в документации Microsoft. [Установка Windows Sandbox](https://learn.microsoft.com/windows/security/application-security/application-isolation/windows-sandbox/windows-sandbox-install) · [Формат .wsb](https://learn.microsoft.com/windows/security/application-security/application-isolation/windows-sandbox/windows-sandbox-configure-using-wsb-file)
