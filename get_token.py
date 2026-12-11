#!/usr/bin/env python3
"""
Получение токена Moodle Web Services (сервис moodle_mobile_app).

В NU вход идёт через SSO (Microsoft), поэтому обычный login/token.php
с логином и паролем, скорее всего, не сработает. Скрипт поддерживает три способа:

  1) keys    — взять готовый ключ на странице Security keys (/user/managetoken.php)
  2) launch  — поймать редирект moodlemobile://token=<base64> после SSO-логина в браузере
               и декодировать его (рекомендуется для NU)
  3) password — классический login/token.php (только если у аккаунта есть пароль Moodle)

Запуск:
    python get_token.py            # интерактивное меню
    python get_token.py launch     # сразу способ 2
    python get_token.py decode 'moodlemobile://token=...'   # только декодировать строку

Зависимостей нет — только стандартная библиотека.
Токен нигде не логируется; в конце можно сохранить его в .env (права 600).
"""
from __future__ import annotations

import base64
import getpass
import hashlib
import json
import os
import re
import secrets
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

SERVICE = "moodle_mobile_app"
DEFAULT_URL = "https://moodle.nu.edu.kz"
ENV_PATH = Path(__file__).resolve().parent / ".env"


# --------------------------------------------------------------------------- utils

def read_env_file(path: Path = ENV_PATH) -> dict[str, str]:
    data: dict[str, str] = {}
    if not path.exists():
        return data
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        data[key.strip()] = value.strip().strip('"').strip("'")
    return data


def get_moodle_url() -> str:
    url = os.environ.get("MOODLE_URL") or read_env_file().get("MOODLE_URL") or ""
    if not url:
        entered = input(f"MOODLE_URL [{DEFAULT_URL}]: ").strip()
        url = entered or DEFAULT_URL
    return url.rstrip("/")


def mask(token: str) -> str:
    if len(token) <= 8:
        return "*" * len(token)
    return f"{token[:4]}…{token[-4:]} (длина {len(token)})"


def http_post(url: str, data: dict[str, str], timeout: float = 30) -> dict | list:
    body = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "User-Agent": "moodle-notify-bot/1.0",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def validate_token(base_url: str, token: str) -> bool:
    """Проверяем токен вызовом core_webservice_get_site_info."""
    try:
        info = http_post(
            f"{base_url}/webservice/rest/server.php",
            {
                "wstoken": token,
                "wsfunction": "core_webservice_get_site_info",
                "moodlewsrestformat": "json",
            },
        )
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
        print(f"⚠️  Не удалось проверить токен (сеть/ответ): {e}")
        return False
    if isinstance(info, dict) and "exception" in info:
        print(f"❌ Moodle отклонил токен: {info.get('errorcode')} — {info.get('message')}")
        return False
    if isinstance(info, dict):
        print(
            "✅ Токен рабочий: "
            f"{info.get('fullname')} (userid={info.get('userid')}), "
            f"сайт «{info.get('sitename')}», Moodle {info.get('release')}"
        )
        return True
    print("⚠️  Неожиданный ответ сервера")
    return False


def save_token_to_env(token: str, base_url: str, path: Path = ENV_PATH) -> None:
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    found_token = found_url = False
    out: list[str] = []
    for line in lines:
        key = line.split("=", 1)[0].strip()
        if key == "MOODLE_TOKEN":
            out.append(f"MOODLE_TOKEN={token}")
            found_token = True
        elif key == "MOODLE_URL":
            out.append(line)
            found_url = True
        else:
            out.append(line)
    if not found_url:
        out.insert(0, f"MOODLE_URL={base_url}")
    if not found_token:
        out.append(f"MOODLE_TOKEN={token}")
    path.write_text("\n".join(out) + "\n", encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    print(f"💾 Токен записан в {path}")


def finish(base_url: str, token: str) -> None:
    token = token.strip()
    if not re.fullmatch(r"[A-Za-z0-9]{16,64}", token):
        print("⚠️  Токен выглядит необычно (ожидается 32 hex-символа), но попробуем.")
    print(f"Токен: {mask(token)}")
    ok = validate_token(base_url, token)
    if not ok:
        ans = input("Токен не прошёл проверку. Всё равно сохранить в .env? [y/N]: ").strip().lower()
        if ans != "y":
            return
    ans = input(f"Сохранить MOODLE_TOKEN в {ENV_PATH.name}? [Y/n]: ").strip().lower()
    if ans in ("", "y", "yes", "д", "да"):
        save_token_to_env(token, base_url)
    else:
        print("Ок, не сохраняю. Пропиши MOODLE_TOKEN в .env вручную.")


# --------------------------------------------------------------- способ 1: keys

def method_keys(base_url: str) -> None:
    print(
        f"""
Способ 1 — Security keys
------------------------
1. Открой в браузере: {base_url}/user/managetoken.php
   (или: аватар → Preferences → User account → Security keys)
2. Найди строку с сервисом «Moodle mobile web service».
   • Если её нет — один раз залогинься в официальное приложение Moodle
     на телефоне (сайт {base_url}), после этого ключ появится.
   • Если страница недоступна (её может отключить админ) — используй способ 2.
3. Скопируй значение из колонки «Key» и вставь ниже.
"""
    )
    token = getpass.getpass("Key (ввод скрыт): ").strip()
    if token:
        finish(base_url, token)


# ------------------------------------------------------------- способ 2: launch

def decode_launch_string(raw: str, base_url: str | None = None, passport: str | None = None) -> str:
    """
    Принимает 'moodlemobile://token=BASE64' (или просто BASE64), возвращает токен.
    Формат после base64: md5(siteurl + passport):::token[:::privatetoken].
    """
    s = raw.strip().strip('"').strip("'")
    s = urllib.parse.unquote(s)
    m = re.search(r"token=([A-Za-z0-9+/=_\-]+)", s)
    b64 = m.group(1) if m else s
    b64 = b64.replace("-", "+").replace("_", "/")
    b64 += "=" * (-len(b64) % 4)
    try:
        decoded = base64.b64decode(b64).decode("utf-8")
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"Не получилось декодировать base64: {e}") from e

    parts = decoded.split(":::")
    if len(parts) < 2:
        raise ValueError("Ожидался формат signature:::token:::privatetoken")
    signature, token = parts[0], parts[1]

    if base_url and passport:
        expected = hashlib.md5(f"{base_url}{passport}".encode()).hexdigest()
        if signature == expected:
            print("✅ Подпись совпала (md5(siteurl + passport)) — строка точно от этого сайта.")
        else:
            print(
                "ℹ️  Подпись не совпала. Это нормально, если MOODLE_URL отличается от wwwroot сайта "
                "(http/https, www, слэш) или passport был другой. Токен всё равно извлечён."
            )
    return token


def method_launch(base_url: str) -> None:
    passport = str(secrets.randbelow(10**9))
    launch = (
        f"{base_url}/admin/tool/mobile/launch.php"
        f"?service={SERVICE}&passport={passport}&urlscheme=moodlemobile"
    )
    print(
        f"""
Способ 2 — SSO launch (рекомендуется для NU)
--------------------------------------------
1. Открой в браузере (Chrome/Edge/Firefox) DevTools (F12) → вкладка Network,
   поставь галочку «Preserve log».
2. В ЭТОЙ ЖЕ вкладке перейди по ссылке:

   {launch}

3. Залогинься через Microsoft, как обычно. Если уже залогинен — редирект будет сразу.
4. Браузер попытается открыть ссылку вида  moodlemobile://token=XXXXXXXX...
   Где её найти:
   • Chrome/Edge: в Console будет ошибка
       «Failed to launch 'moodlemobile://token=...' because the scheme does not have a registered handler»
     — скопируй ссылку оттуда; либо в Network кликни запрос launch.php → Headers →
       Response Headers → Location.
   • Firefox: появится диалог «Открыть ссылку moodlemobile?» или ссылка будет
     в Network → launch.php → Location.
   • Иногда она видна прямо в адресной строке.
5. Вставь сюда всю строку moodlemobile://token=... (или только часть после token=).
"""
    )
    raw = getpass.getpass("moodlemobile://token=... (ввод скрыт): ").strip()
    if not raw:
        return
    try:
        token = decode_launch_string(raw, base_url, passport)
    except ValueError as e:
        print(f"❌ {e}")
        return
    finish(base_url, token)


# ----------------------------------------------------------- способ 3: password

def method_password(base_url: str) -> None:
    print(
        """
Способ 3 — логин/пароль (login/token.php)
-----------------------------------------
Сработает, только если у аккаунта есть «родной» пароль Moodle.
При входе через Microsoft SSO почти наверняка будет ошибка — тогда используй способ 2.
"""
    )
    username = input("Username: ").strip()
    password = getpass.getpass("Password (ввод скрыт): ")
    try:
        resp = http_post(
            f"{base_url}/login/token.php",
            {"username": username, "password": password, "service": SERVICE},
        )
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
        print(f"❌ Сетевая ошибка: {e}")
        return
    if isinstance(resp, dict) and resp.get("token"):
        finish(base_url, resp["token"])
    else:
        err = resp.get("errorcode") if isinstance(resp, dict) else None
        msg = resp.get("error") if isinstance(resp, dict) else resp
        print(f"❌ Не вышло: {err} — {msg}")
        print("   Используй способ 2 (launch) или 1 (Security keys).")


# ------------------------------------------------------------------------- main

def main(argv: list[str]) -> None:
    if len(argv) >= 2 and argv[1] == "decode":
        if len(argv) < 3:
            print("Использование: python get_token.py decode 'moodlemobile://token=...'")
            sys.exit(2)
        print(f"Токен: {decode_launch_string(argv[2])}")
        return

    base_url = get_moodle_url()
    print(f"Moodle: {base_url}")

    choice = argv[1] if len(argv) >= 2 else ""
    if not choice:
        print(
            "\nКак получить токен?\n"
            "  1) Security keys (/user/managetoken.php)\n"
            "  2) SSO launch → moodlemobile://token=... (рекомендуется для NU)\n"
            "  3) Логин/пароль (login/token.php, скорее всего не сработает с SSO)\n"
        )
        choice = input("Выбор [2]: ").strip() or "2"

    if choice in ("1", "keys"):
        method_keys(base_url)
    elif choice in ("2", "launch"):
        method_launch(base_url)
    elif choice in ("3", "password"):
        method_password(base_url)
    else:
        print("Неизвестный вариант")
        sys.exit(2)


if __name__ == "__main__":
    try:
        main(sys.argv)
    except KeyboardInterrupt:
        print("\nОтменено.")
