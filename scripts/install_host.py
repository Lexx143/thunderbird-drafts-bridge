#!/usr/bin/env python3
"""Зарегистрировать (или снять) хост native messaging для Agent Drafts Bridge у текущего пользователя.

Пишет два файла вне профиля Thunderbird:
  ~/Library/Application Support/agent-drafts-bridge/host     — запускалка хоста (абсолютные пути),
                                                               пишет время запусков в host.log рядом
  ~/Library/Mozilla/NativeMessagingHosts/agent_drafts_bridge.json — манифест хоста (так Thunderbird ищет на macOS)
Настройки и профиль Thunderbird не меняются. Без установленного дополнения файлы ничего не делают.

  python3 scripts/install_host.py            установить или обновить
  python3 scripts/install_host.py --remove   снять
"""

import json
import os
import shlex
import stat
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NAME = "agent_drafts_bridge"
EXTENSION_ID = "agent-drafts-bridge@example.com"
STATE = Path.home() / "Library/Application Support/agent-drafts-bridge"
MANIFEST = Path.home() / "Library/Mozilla/NativeMessagingHosts" / f"{NAME}.json"
LAUNCHER = STATE / "host"


def install():
    if MANIFEST.exists():
        current = json.loads(MANIFEST.read_text(encoding="utf-8"))
        if current.get("allowed_extensions") != [EXTENSION_ID] or current.get("path") != str(LAUNCHER):
            raise SystemExit("Another native host is already registered")
    STATE.mkdir(parents=True, exist_ok=True)
    os.chmod(STATE, 0o700)
    python = sys.executable
    script = ROOT / "host" / "agent_drafts_host.py"
    # host.log: время каждого запуска и служебные строки хоста (без содержимого писем), обрезается до 200 строк.
    log = STATE / "host.log"
    LAUNCHER.write_text(
        "#!/bin/sh\n"
        f"LOG={shlex.quote(str(log))}\n"
        '[ -f "$LOG" ] && tail -n 200 "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"\n'
        'echo "$(date \'+%Y-%m-%d %H:%M:%S\') запуск хоста" >> "$LOG"\n'
        f'exec {shlex.quote(python)} -I {shlex.quote(str(script))} "$@" 2>>"$LOG"\n'
    )
    os.chmod(LAUNCHER, stat.S_IRWXU)
    MANIFEST.parent.mkdir(parents=True, exist_ok=True)
    MANIFEST.write_text(
        json.dumps(
            {
                "name": NAME,
                "description": "Agent Drafts Bridge host: relays a local socket to the extension",
                "path": str(LAUNCHER),
                "type": "stdio",
                "allowed_extensions": [EXTENSION_ID],
            },
            indent=2,
        )
        + "\n"
    )
    print(f"хост: {LAUNCHER}\nманифест: {MANIFEST}\npython: {python}")


def remove():
    if not MANIFEST.exists():
        return
    current = json.loads(MANIFEST.read_text(encoding="utf-8"))
    if current.get("allowed_extensions") != [EXTENSION_ID] or current.get("path") != str(LAUNCHER):
        raise SystemExit("Refusing to remove a different host")
    for path in (MANIFEST, LAUNCHER):
        if path.exists():
            path.unlink()
            print(f"удалён {path}")


if __name__ == "__main__":
    remove() if "--remove" in sys.argv else install()
