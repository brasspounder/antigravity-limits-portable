# Antigravity Limits (Windows Portable и Python)

[English](README.md) | Русский

Лёгкий плавающий **оверлей лимитов и переключатель до 5 аккаунтов с шифрованием Windows DPAPI** для **Google Antigravity IDE** на Windows 10/11 (x64): переключение в 1 клик, интерфейс **EN / RU** (по умолчанию английский) и корректное завершение фоновых процессов при выходе.

Доступно два варианта:
1. **Windows Portable (`.zip`)** — сборка PyInstaller `--onedir --windowed` (`AntigravityFullExit.exe`), не требует установленных Python или Qt.
2. **Чистый Python (`antigravity-limits/`)** — лёгкий запуск из исходников (~100 КБ) через `requirements.txt`.

> **Примечание о сети и регионах (Option A — без релея):** публичная сборка запускает `Antigravity.exe` напрямую **без прокси/релея** и **не требует `oauth_client.json`**. Живые лимиты активного слота читаются локально из `language_server.exe` (loopback ConnectRPC), а для неактивных слотов показывается последний кэш, снятый, пока слот был активен. В регионах, где Antigravity не подключается к Google напрямую без VPN/прокси, для получения живых лимитов понадобится собственное подключение.

![Оверлей Antigravity Limits поверх окна Antigravity IDE](assets/screenshot.jpg)

## Возможности

- **Значок в заголовке окна**: аккуратно прикрепляется слева от кнопки сворачивания (`AG свободно/всего · %`), учитывает DWM-рамки и DPI каждого монитора, автоматически скрывается при сворачивании, закрытии или перекрытии окна Antigravity.
- **До 5 изолированных слотов аккаунтов (Windows DPAPI)**:
  - При первом запуске автоматически подхватывает текущий вход из Windows Credential Manager (`gemini:antigravity`) в **слот 1** (`Antigravity (main)`).
  - Дополнительные аккаунты добавляются через вход Google прямо в окне Antigravity.
  - Переключение в 1 клик с транзакционным бэкапом/откатом (`pending_tx.json`), защитой `switch.lock` (reaping мёртвых PID) и ретраями `heartbeat()`.
  - Переименование, повторный вход и очистка неактивных слотов через меню `⋯` на карточке.
- **Шкалы Gemini и Claude/GPT**: окна 5 часов и неделя, таймер до сброса и пометка кэшированных значений.
- **Меню настроек (`⋯` между `↻` и `×`)**:
  - Переключение **Remaining % / Used %** (осталось / израсходовано).
  - Переключение языка интерфейса **English (EN)** *(по умолчанию)* ↔ **Русский (RU)** (сохраняется в `slots.json`).
- **Настоящий portable-режим (без инсталлятора, реестра и автозапуска)**:
  - Пока рядом с `AntigravityFullExit.exe` есть папка `data\` (или файл-маркер `portable`), все слоты, бэкапы, блокировки, состояние ярлыка и санитизированные логи хранятся строго внутри `data\`.
  - При первом запуске (и при переносе папки) автоматически создаётся/обновляется ярлык `Antigravity (Full Exit)` на рабочем столе (не перезаписывает чужой ярлык с тем же именем).
  - Удаление = закрыть Antigravity → удалить ярлык с рабочего стола → удалить папку.

## Вариант 1 — Быстрый старт (Windows Portable `.exe`)

1. Скачайте `AntigravityLimits-Portable.zip` из раздела [Releases](https://github.com/brasspounder/antigravity-limits-portable/releases).
2. Распакуйте папку **`AntigravityLimits-Portable`** в каталог с правами записи (например, `C:\Apps\AntigravityLimits-Portable\`). Не кладите в `Program Files`.
3. Запустите **`AntigravityFullExit.exe`** двойным кликом:
   - при первом запуске создастся ярлык `Antigravity (Full Exit)` на рабочем столе с родной иконкой;
   - текущий вход `gemini:antigravity` сохранится в `data\slot-1\` (зашифрован DPAPI под текущего пользователя Windows).
4. Далее запускайте Antigravity через ярлык **`Antigravity (Full Exit)`**.

Внутри `.zip` лежат обе инструкции: английская (`README.txt`) и русская (`README_RU.txt`).

### Флаги командной строки (portable)

```text
AntigravityFullExit.exe --create-shortcut   Создать/обновить ярлык на рабочем столе и выйти
AntigravityFullExit.exe --no-shortcut       Не создавать ярлык автоматически
AntigravityFullExit.exe --no-limits         Запустить Antigravity без оверлея лимитов
AntigravityFullExit.exe --allow-tray        Не завершать фоновые процессы при выходе
AntigravityFullExit.exe --standalone        Запустить только оверлей
AntigravityFullExit.exe --print-paths       Вывести пути portable-режима в JSON и выйти
AntigravityFullExit.exe --smoke-test        Запустить offscreen-проверку UI и выйти
```

## Вариант 2 — Запуск из исходников Python

Требования: Windows 10/11 (x64), Python 3.12+ (`python` в `PATH`), установленный Google Antigravity IDE.

```powershell
git clone https://github.com/brasspounder/antigravity-limits-portable.git
cd antigravity-limits-portable

python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt

# Запуск только оверлея (слоты DPAPI хранятся в %USERPROFILE%\.antigravity-slots\)
.venv\Scripts\pythonw antigravity-limits\antigravity_limits.pyw

# Или запуск через единую точку входа Option A (прямой Antigravity.exe + оверлей + полный выход)
.venv\Scripts\pythonw windows-version\app_entry.py
```

## Управление

- **ЛКМ по значку** — открыть / скрыть панель лимитов
- **`Shift` + перетаскивание значка** — переместить вдоль заголовка (позиция сохраняется)
- **ПКМ по значку** — открыть/скрыть панель, обновить, сбросить позицию, выйти из виджета
- **`↻`** — обновить лимиты сейчас (автообновление: `15 мин` активный / `30 мин` фон)
- **`⋯` (в шапке панели)** — переключить `Remaining % / Used %` и `English (EN) / Русский (RU)`

## Хранение данных и приватность

| Файл / папка | Содержимое |
| :--- | :--- |
| `slots.json` | Названия слотов, активный слот, отступы, режим, язык, кэш лимитов и короткие SHA-256 хэши *(без токенов и email)* |
| `slot-1\` .. `slot-5\` | Зашифрованные через Windows DPAPI учётные данные (`credential.dpapi`) |
| `last_active_backup.dpapi` | Резервная копия предыдущего активного входа |
| `pending_tx.json` | Маркер восстановления после прерванной операции |
| `switch.lock` | Эксклюзивная блокировка переключения аккаунта |
| `overlay.shutdown` | Флаг кооперативного завершения оверлея |
| `shortcut_state.json` | Последний путь к `.exe` для управления ярлыком *(в portable-режиме)* |
| `limits.log`, `launcher.log` | Санитизированные логи (email, JWT, OAuth-токены и заголовки авторизации маскируются) |

> **Безопасность и DPAPI:**
> - **Никогда не передавайте папку `data\`** (или `%USERPROFILE%\.antigravity-slots\`) после входа в аккаунты.
> - Windows DPAPI привязывает `credential.dpapi` к **текущему пользователю Windows на этом ПК** — копирование `data\` на другой ПК или другому пользователю не перенесёт логины.
> - Активный вход в Windows Credential Manager (`gemini:antigravity`) автоматически не удаляется при удалении программы.

## Сборка и проверка из исходников

```powershell
# Проверки
powershell -NoProfile -ExecutionPolicy Bypass -File .\antigravity-limits\scripts\check.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File .\windows-version\scripts\check.ps1

# Сборка чистого portable-пакета -> windows-version\dist\AntigravityLimits-Portable\
powershell -NoProfile -ExecutionPolicy Bypass -File .\windows-version\build_portable.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File .\windows-version\scripts\check.ps1 -RequireExe
```

`build_portable.ps1` собирает пакет в изолированном staging-каталоге, проверяет физические границы и отсутствие NTFS reparse points, валидирует точный список файлов и пустоту `data\` до замены и выполняет атомарную замену с откатом.

## Структура репозитория

- `antigravity-limits/` — чистый Python-оверлей на PySide6 (`antigravity_limits.pyw`), бэкенд 5 DPAPI-слотов (`antigravity_limits_core.py`), Win32-трекер окон (`window_tracker.py`), тесты и `scripts/check.ps1`
- `windows-version/` — точка входа portable-версии Option A (`app_entry.py`), защищённый сборщик PyInstaller (`build_portable.ps1`), инструкции (`PORTABLE_README_EN.txt`, `PORTABLE_README.txt`), `antigravity.ico`, тесты и `scripts/check.ps1`
- `requirements.txt` — зависимость Python (`PySide6>=6.6`)
- `assets/screenshot.jpg` — скриншот интерфейса

## Примечания

- Поскольку portable-сборка упакована через PyInstaller (`--onedir --windowed`), Windows Defender / SmartScreen может показать предупреждение при первом запуске неподписанного `.exe`.
- Google Antigravity — отдельный сторонний продукт; этот репозиторий предоставляет только локальный просмотр лимитов и переключение слотов Credential Manager.
