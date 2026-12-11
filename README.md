# moodle-bot

Личный Telegram-бот: каждые N минут проверяет Moodle (Nazarbayev University) через официальный
Web Services REST API и присылает уведомление о **любом** изменении по твоим курсам: что поменялось,
где, как было и как стало, плюс прямая ссылка на элемент.

```
📊 Оценка изменена
Курс: CSCI 341 — Database Systems
Элемент: Assignment 3
Было: 78.00/100 → Стало: 85.00/100
Фидбэк: «Хорошая работа, но …»
🔗 Открыть в Moodle
```

## Что отслеживается

| Раздел | Что именно | Функции API |
|---|---|---|
| 📊 Оценки | новая оценка, изменение, фидбэк, итог за курс | `gradereport_user_get_grade_items` |
| 📝 Задания | новое задание, дедлайн / описание / файлы, статус сдачи, продление, фидбэк (текст и файлы) | `mod_assign_get_assignments`, `mod_assign_get_submission_status` |
| 📝 Квизы | новый квиз, даты открытия/закрытия, лимит, попытки и оценка | `mod_quiz_get_quizzes_by_courses`, `mod_quiz_get_user_attempts`, `mod_quiz_get_user_best_grade` |
| 📁 Контент | секции и модули (новые, удалённые, переименованные, скрытые, перемещённые), описания, даты, файлы (имя + размер + timemodified) | `core_course_get_contents` |
| 📢 Форумы | новые обсуждения/объявления, новые и изменённые посты | `mod_forum_get_forums_by_courses`, `mod_forum_get_forum_discussions`, `mod_forum_get_discussion_posts` (или старые аналоги) |
| 🔔 Колокольчик | все новые уведомления Moodle | `message_popup_get_popup_notifications` (fallback: `core_message_get_messages`) |
| 🆕 Курсы | запись на курс и отписка | `core_enrol_get_users_courses` |
| ⏰ Дедлайны | `/deadlines` и напоминания за 24 ч и за 3 ч, если не сдано | `core_calendar_get_action_events_by_timesort` (fallback: даты из заданий и квизов) |

При каждом цикле бот вызывает `core_webservice_get_site_info`. Если какой-то функции на сайте нет,
соответствующий раздел молча отключается, и это видно в `/status` и в первом сообщении после запуска.

## Как определяются изменения

* Каждая сущность (курс, секция, модуль, файл, grade item, сдача, пост, уведомление…) хранится
  в SQLite отдельной строкой: стабильный ключ (`module:1234`), нормализованный JSON и хеш.
* На каждом цикле строится новый снапшот и сравнивается со старым. Получаются события
  `added / removed / changed` со списком полей «было → стало».
* **Шум игнорируется**: `lastaccess`, `timeaccessed`, состояние completion, токены в `fileurl`,
  порядок элементов в массивах, вес категорий и т.п. Список лежит в `config.py`
  (`GLOBAL_IGNORED_FIELDS`, `KIND_IGNORED_FIELDS`), дополнить его можно через `IGNORE_FIELDS` в `.env`.
* **Первый запуск** сохраняет только базовый снимок: «👀 Отслеживаю X курсов, Y элементов».
  Так же молча снимается базовый снимок нового курса или нового форума.
* **Ошибка или пустой ответ API** по курсу или разделу не считается удалением: эта область
  просто пропускается в текущем цикле.
* События по одному курсу склеиваются в одно сообщение, если их ≥ `GROUP_THRESHOLD` (по умолчанию 3).
  Длинные сообщения режутся по 4096 символов, не разрывая HTML.
* Одна и та же оценка из журнала и из квиза или задания не дублируется.

## 1. Получить токен Moodle

В NU вход идёт через Microsoft SSO, поэтому пароль Moodle обычно не подходит. Запусти:

```bash
python3 get_token.py
```

Скрипт предложит три способа:

1. **Security keys**: `https://moodle.nu.edu.kz/user/managetoken.php` → строка
   «Moodle mobile web service» → колонка *Key*. Если строки нет, один раз войди в официальное
   приложение Moodle на телефоне.
2. **SSO launch (рекомендуется)**: скрипт выдаст ссылку вида
   `https://moodle.nu.edu.kz/admin/tool/mobile/launch.php?service=moodle_mobile_app&passport=…&urlscheme=moodlemobile`.
   Открой DevTools (F12) → Network → «Preserve log», перейди по ссылке, войди через Microsoft.
   Браузер попробует открыть `moodlemobile://token=<base64>`. Эта строка будет в Console
   (ошибка *Failed to launch …*) или в Network → `launch.php` → заголовок `Location`.
   Вставь её в скрипт: он декодирует `signature:::token:::privatetoken`, возьмёт середину,
   проверит токен и предложит сохранить его в `.env`.
3. **Логин/пароль** через `login/token.php`: с SSO-аккаунтом почти наверняка не сработает.

Проверить, какие функции API открыты:

```bash
python3 probe.py
```

Если токен протухнет (`invalidtoken`), бот сразу напишет в Telegram. Новый токен можно прислать
командой `/token <токен>` (бот сразу удалит это сообщение) или прописать в `.env` и перезапустить бота.

## 2. Создать Telegram-бота

1. Напиши [@BotFather](https://t.me/BotFather) → `/newbot` → имя и username.
2. Скопируй токен вида `123456789:AA…` в `TELEGRAM_BOT_TOKEN`.
3. Узнай свой `chat_id`:
   * напиши своему боту что угодно, затем открой
     `https://api.telegram.org/bot<TELEGRAM_BOT_TOKEN>/getUpdates` и найди `"chat":{"id": …}`;
   * или напиши [@userinfobot](https://t.me/userinfobot), он ответит твоим id.
4. Впиши его в `TELEGRAM_CHAT_ID`. Сообщения от всех остальных бот молча игнорирует.

## 3. Настроить `.env`

```bash
cp .env.example .env
```

| Переменная | По умолчанию | |
|---|---|---|
| `MOODLE_URL` | `https://moodle.nu.edu.kz` | |
| `MOODLE_TOKEN` | — | из `get_token.py` |
| `TELEGRAM_BOT_TOKEN` | — | от @BotFather |
| `TELEGRAM_CHAT_ID` | — | твой chat_id |
| `POLL_INTERVAL_MIN` | `10` | минимум 5 |
| `TZ` | `Asia/Almaty` | для дат в сообщениях |

Остальные необязательные параметры описаны в `.env.example`.

## 4. Запуск

### Локально

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python main.py
```

### Docker (VPS, 24/7)

```bash
docker compose up -d --build
docker compose logs -f
```

База лежит в `./data`, логи в `./logs`. Обе папки смонтированы с хоста и переживают пересборку контейнера.

### systemd (без Docker)

```bash
sudo useradd --system --home /opt/moodle-bot moodlebot
sudo git clone https://github.com/IliyasNU/moodle-bot /opt/moodle-bot
cd /opt/moodle-bot
sudo python3 -m venv .venv && sudo .venv/bin/pip install -r requirements.txt
sudo cp .env.example .env && sudo nano .env
sudo mkdir -p data logs && sudo chown -R moodlebot:moodlebot /opt/moodle-bot && sudo chmod 600 .env
sudo cp deploy/moodle-bot.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now moodle-bot
journalctl -u moodle-bot -f
```

## Команды

| Команда | |
|---|---|
| `/start`, `/status` | последняя и следующая проверка, сколько курсов и элементов, ошибки, что недоступно |
| `/check` | проверить прямо сейчас |
| `/grades` | текущие оценки по всем курсам |
| `/deadlines` | дедлайны на 7 дней (✅ сдано / ⏳ нет) |
| `/mute <курс>` | выключить уведомления по курсу (id, код или часть названия; без аргумента выводит список) |
| `/unmute <курс>` / `/unmute all` | включить обратно |
| `/interval <мин>` | интервал проверки (≥ 5) |
| `/token <токен>` | заменить протухший токен Moodle |

## Структура

```
get_token.py      получение токена (Security keys / SSO launch / пароль)
probe.py          какие функции Web Services доступны + пробные вызовы
config.py         .env и списки шумных полей
moodle_client.py  async httpx-клиент: ретраи с backoff, семафор, обработка invalidtoken
snapshot.py       сбор данных и нормализация в сущности
differ.py         сравнение снапшотов → события added/removed/changed
formatter.py      события → HTML-сообщения Telegram (экранирование, группировка, 4096)
storage.py        SQLite
monitor.py        цикл проверки, алерты, напоминания о дедлайнах
bot.py            команды aiogram 3 и отправка
main.py           точка входа
tests/            pytest: differ, formatter, полный цикл на фейковом Moodle, команды бота
```

## Тесты

```bash
pip install -r requirements-dev.txt
pytest -q
```

## Ограничения

* Форумы: смотрятся последние `DISCUSSIONS_PER_FORUM` обсуждений каждого форума (по умолчанию 10).
  Посты перезапрашиваются только у обсуждений, где что-то поменялось.
* Скрытые от студента модули Moodle обычно вообще не отдаёт, поэтому «модуль скрыли» часто
  приходит как «❌ Модуль удалён».
* Комментарии к сдаче (submission comments) и содержимое отдельных вопросов квиза не отслеживаются.
* Скрапинга HTML нет: всё берётся из REST API.
