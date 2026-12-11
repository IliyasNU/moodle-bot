# moodle-bot

Личный Telegram-бот, который следит за Moodle (Nazarbayev University) и присылает уведомления
о любых изменениях по курсам: оценки, задания, квизы, файлы, форумы, уведомления.

> 🚧 Сейчас готов только шаг 1: получение токена и проверка доступных функций API.

## Шаг 1. Токен и проверка API

Нужен Python 3.11+. Зависимостей для этих двух скриптов нет.

```bash
cp .env.example .env
python get_token.py      # получить токен moodle_mobile_app (SSO → способ 2)
python probe.py          # какие функции Web Services реально доступны
```

`probe.py` печатает блок «ОТЧЁТ ДЛЯ ПЕРЕДАЧИ»: там нет токена, имени и содержимого курсов,
только доступность функций и количества элементов.

### Способы получить токен

1. **Security keys**: `{MOODLE_URL}/user/managetoken.php` → строка «Moodle mobile web service» → Key.
   Если строки нет, один раз войди в официальное приложение Moodle на телефоне.
2. **SSO launch** (рекомендуется для NU): открыть
   `{MOODLE_URL}/admin/tool/mobile/launch.php?service=moodle_mobile_app&passport=12345&urlscheme=moodlemobile`,
   залогиниться через Microsoft и поймать редирект `moodlemobile://token=<base64>`
   (DevTools → Console/Network → launch.php → Location). Декодированная строка имеет вид
   `signature:::token:::privatetoken`, токен в середине. `get_token.py` делает это сам и проверяет токен.
3. **Логин/пароль** через `login/token.php`: с SSO-аккаунтом скорее всего не сработает.
