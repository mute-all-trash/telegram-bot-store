# Telegram Bot Store

Telegram-магазин физических товаров: бот на aiogram 3, общий backend на FastAPI, PostgreSQL, Redis и отдельная веб-панель администратора на React.

## Стек

Python 3.12, FastAPI, SQLAlchemy 2, Alembic, PostgreSQL 16, Redis 7, aiogram 3, Telegram Payments. Панель администратора: React 18, TypeScript, Vite, Tailwind CSS, TanStack Query. Запуск через Docker Compose.

## Что умеет

- Каталог категорий и товаров, постраничный просмотр в Telegram.
- Корзина и оформление заказа с адресом доставки и 15-минутным резервом товара.
- Счета Telegram Payments, проверка `pre_checkout` и идемпотентная запись успешной оплаты.
- Ручная сверка платежей в `payment_review`: подтверждение выполнения или фиксация возврата, уже выполненного у провайдера.
- Сверка нескольких успешных списаний по одному заказу и освобождение зависшего checkout после проверки у провайдера.
- Панель администратора: дашборд, товары, категории, заказы, команда и журнал аудита.
- Роли `owner`, `admin`, `manager`, подписанные bearer-токены и ограничение попыток входа.
- Неизменяемый складской журнал `inventory_movements`, отчёты сверки остатков и проверка целостности цепочки.
- Очередь событий оплаты с повторами и локальным spool-файлом на случай недоступности PostgreSQL.

## Требования

- Docker Engine и Docker Compose v2.
- Git.
- Для запуска без Docker: Python 3.12, PostgreSQL 16, Redis 7, Node.js 20 или новее и npm.
- Токен Telegram-бота от @BotFather для работы бота и токен тестового платёжного провайдера для оплаты.

## Установка

Скопируйте `.env.example` в `.env`:

```bash
cp .env.example .env
```

В Windows PowerShell:

```powershell
Copy-Item .env.example .env
```

Заполните переменные из раздела ниже. Никогда не коммитьте `.env` и настоящие токены. Для запуска API без бота нужны PostgreSQL, Redis и параметры из `.env`; `BOT_TOKEN` не требуется.

Запустите сервисы и примените миграции:

```bash
docker compose up --build
docker compose exec api alembic upgrade head
```

Проверьте сервис:

- `http://localhost:8000/health` - процесс API жив.
- `http://localhost:8000/ready` - PostgreSQL и Redis доступны, иначе возвращается 503.
- `http://localhost:8000/api/v1/catalog/products` - каталог.
- `http://localhost:8000/docs` - интерактивная документация API.

Docker Compose публикует PostgreSQL и Redis только на `127.0.0.1`. Worker истечения резервов запускается с Compose и каждые 30 секунд освобождает просроченные резервы.

### Первый владелец

Примените миграции, укажите `ADMIN_BOOTSTRAP_EMAIL`, `ADMIN_BOOTSTRAP_PASSWORD` (не менее 12 символов) и при необходимости `ADMIN_BOOTSTRAP_NAME` в `.env`, затем один раз выполните:

```bash
docker compose exec api python -m app.admin.bootstrap
```

Команда берёт транзакционную advisory-блокировку PostgreSQL и отказывается создавать второго владельца. После успешной настройки удалите переменные bootstrap из `.env`.

### Запуск бота

Укажите `BOT_TOKEN`, `BOT_MODE=polling` и при необходимости `TELEGRAM_PAYMENT_PROVIDER_TOKEN`, затем запустите profile `bot`:

```bash
docker compose --profile bot up --build
```

Polling - единственный реализованный режим, webhook не поддерживается. Процесс бота запускает worker событий оплаты и worker истечения резервов и использует том `payment_spool` для локального fallback-хранилища. После оформления заказа отправьте `/pay TS-ORDER_NUMBER` в личный чат с ботом, чтобы получить счёт.

## Переменные окружения

| Переменная | Обязательно | Описание |
|---|---|---|
| `APP_NAME` | Нет | Название приложения, по умолчанию `Telegram Bot Store`. |
| `APP_ENV` | Нет | `development` по умолчанию. Вне `development` и `test` проверяет `ADMIN_TOKEN_SECRET`; в `production`/`prod` запрещает `DEBUG=true`, локальную БД и пароль `store_dev_password`. |
| `DEBUG` | Нет | Режим отладки. В production должен быть `false`. |
| `DB_ECHO` | Нет | Логирует SQL-запросы при `true`. По умолчанию `false`. |
| `API_PORT` | Нет | Порт API на хосте для Docker Compose, по умолчанию `8000`. |
| `LOG_LEVEL` | Нет | Уровень логирования, по умолчанию `INFO`. |
| `POSTGRES_PASSWORD` | Нет | Пароль PostgreSQL для Compose, по умолчанию `store_dev_password`. Измените для общего окружения. |
| `DATABASE_URL` | Нет | Строка подключения приложения. В Compose указывает на контейнер `postgres`; для production нужен внешний PostgreSQL. |
| `REDIS_URL` | Нет | Строка подключения Redis. В Compose указывает на `redis:6379`. |
| `BOT_TOKEN` | Да для `bot` | Токен Telegram-бота от @BotFather. |
| `BOT_MODE` | Нет | Режим бота. Поддерживается только `polling`. |
| `TELEGRAM_PAYMENT_PROVIDER_TOKEN` | Да для `/pay` | Токен провайдера из @BotFather. Во время разработки используйте Stripe TEST MODE. |
| `PAYMENT_CURRENCY` | Нет | Валюта платежей. Сейчас поддерживается только `EUR`. |
| `ADMIN_TOKEN_SECRET` | Да вне `development` и `test` | Уникальный случайный ключ подписи bearer-токенов не короче 32 символов, не начинающийся с `dev-only` или `change-this`. |
| `ADMIN_ACCESS_TOKEN_MINUTES` | Нет | Время жизни access-токена в минутах, по умолчанию `30` (от 5 до 1440). |
| `CORS_ORIGINS` | Нет | Разрешённые origin панели через запятую, например `http://localhost:5173`. Пустое значение разрешает только тот же origin. |
| `ADMIN_BOOTSTRAP_EMAIL` | Нет | Email первого владельца для одноразового bootstrap. |
| `ADMIN_BOOTSTRAP_PASSWORD` | Нет | Пароль первого владельца, не менее 12 символов. Нужен только для bootstrap. |
| `ADMIN_BOOTSTRAP_NAME` | Нет | Имя первого владельца, по умолчанию `Store Owner`. |
| `ADMIN_LOGIN_MAX_ATTEMPTS` | Нет | Максимум неудачных входов по email в окне, по умолчанию `10`. |
| `ADMIN_LOGIN_IP_MAX_ATTEMPTS` | Нет | Максимум неудачных входов с одного IP в окне, по умолчанию `30`. |
| `ADMIN_LOGIN_WINDOW_SECONDS` | Нет | Окно учёта неудачных входов в секундах, по умолчанию `900`. |
| `PAYMENT_SPOOL_PATH` | Нет | Путь к локальному spool-файлу событий оплаты, по умолчанию `data/payment-spool.jsonl`. |
| `PAYMENT_WORKER_INTERVAL_SECONDS` | Нет | Интервал опроса очереди событий оплаты, по умолчанию `2`. |
| `PAYMENT_WORKER_BATCH_SIZE` | Нет | Размер пачки событий оплаты, по умолчанию `20`. |
| `PAYMENT_WORKER_MAX_ATTEMPTS` | Нет | Максимум попыток обработки события, по умолчанию `8`. |
| `PAYMENT_WORKER_STALE_SECONDS` | Нет | Через сколько секунд зависшее событие `processing` возвращается в `pending`, по умолчанию `300`. |

Переменные панели администратора из `admin-web/.env`:

| Переменная | Обязательно | Описание |
|---|---|---|
| `VITE_API_BASE_URL` | Нет | Абсолютный адрес API. Пустое значение использует прокси Vite `/api` при разработке. |
| `VITE_PROXY_TARGET` | Нет | Адрес backend для локального прокси Vite, по умолчанию `http://localhost:8000`. |

## Команды

Покупатель:

- `/start` - начало работы и главное меню.
- `/catalog` - каталог категорий и товаров.
- `/cart` - корзина.
- `/checkout` - оформление заказа.
- `/orders` - последние заказы.
- `/pay TS-ORDER_NUMBER` - счёт на оплату заказа.
- `/cancel` - отменить ввод адреса доставки.

Администратор работает через панель `admin-web` и API `/api/v1/admin`:

- `POST /auth/login`, `GET /auth/me`, `POST /auth/change-password` - вход и смена пароля.
- `GET/POST /categories`, `PATCH /categories/{id}`, `GET/POST /products`, `PATCH /products/{id}` - каталог и остатки.
- `GET /orders`, `GET /orders/{id}`, `PATCH /orders/{id}/status` - просмотр и выполнение заказов.
- `GET/POST /orders/{id}/payment-review`, `POST /orders/{id}/payment-checkout/release` и маршруты сверки нескольких платежей - ручная сверка оплаты.
- `GET /inventory/reconciliation`, `GET /inventory/ledger-integrity`, `GET /products/{id}/inventory-movements` - складские отчёты.
- `GET /payment-events`, `POST /payment-events/{id}/retry` - очередь событий оплаты.
- `GET/POST /users`, `PATCH /users/{id}` и `GET /audit-logs` - администраторы и аудит; маршруты `/users` доступны только владельцу.

Владельцы и администраторы управляют каталогом и разрешают заказы в `payment_review`. Менеджеры читают каталог и заказы и переводят заказы по цепочке `paid -> processing -> shipped -> delivered`. Только владелец создаёт, просматривает и изменяет администраторов. `PATCH /users/{id}` меняет роль между `admin` и `manager` или отключает учётную запись, изменять владельца через него нельзя. Смена пароля, роли или активности отзывает существующие токены.

## Панель администратора

Исходники панели находятся в `admin-web`, для сборки нужен Node.js 20 или новее:

```bash
cd admin-web
npm install
npm run dev
```

В разработке Vite проксирует `/api` на `http://localhost:8000`. Проверки панели:

```bash
npm ci
npm run lint
npm run build
npm audit --omit=dev
```

На странице входа есть кнопка «Посмотреть демо-админку». Она открывает вымышленные товары, категории и заказы без обращения к API; изменение данных отключено, реальная сессия администратора не создаётся. Токен администратора хранится в `sessionStorage` вкладки, перед публичным доступом проверьте выбранную схему хранения токенов.

## Оплата

Платёжный сценарий рассчитан на тестовый режим провайдера, пока не пройдёт отдельная проверка готовности к production. Бот переводит заказ в `paid` только после обработки события `successful_payment`.

Первый валидный `pre_checkout` проверяет владельца, валюту, сумму и полный набор действующих резервов, затем переводит платёж в `processing`. Событие оплаты записывается в очередь `payment_events`, где Telegram charge ID служит ключом идемпотентности. Worker забирает события через `FOR UPDATE SKIP LOCKED`, выполняет транзакцию оплаты и отправляет покупателю результат. Временные ошибки повторяются до `PAYMENT_WORKER_MAX_ATTEMPTS`; ошибки валидации и исчерпанные попытки получают `failed`, после чего администратор проверяет событие и при необходимости запускает retry. Зависшие события `processing` возвращаются в `pending` через `PAYMENT_WORKER_STALE_SECONDS`.

Если PostgreSQL недоступен во время успешного платежа, событие после трёх неудачных попыток записи сохраняется в `PAYMENT_SPOOL_PATH` и сбрасывается на диск через fsync. Когда база доступна, worker переносит очередь в `payment_events`. Если недоступны и база, и файловая система spool, бот пишет критический лог с идентификаторами платежа и списания для ручной сверки.

Если успешное списание приходит после истечения резерва, платёж сохраняется, а заказ переходит в `payment_review`. Автоматический возврат или выполнение заказа не выполняются. Владелец или администратор выбирает `fulfill` (повторно списывает освободившийся остаток под блокировками и переводит заказ в `paid`) или `refund_confirmed` (фиксирует возврат, уже выполненный у провайдера, помечает платёж как `refunded` и отменяет заказ). API не вызывает возврат у провайдера. Оба решения требуют `external_reference` и `note`, которые попадают в аудит.

Несколько успешных списаний разбираются через `GET /orders/{id}/payment-review/payments`, `POST /orders/{id}/payment-review/settle-multiple` и `POST /orders/{id}/payment-review/refund-all`. Зависший checkout освобождается через `POST /orders/{id}/payment-checkout/release` только после проверки у провайдера, что списания и незавершённой операции нет. Для активного заказа это разрешает новую попытку оплаты, истёкший заказ остаётся истёкшим. Полные правила описаны в [docs/PAYMENT_CHECKOUT.md](docs/PAYMENT_CHECKOUT.md).

## Данные

Каталог, заказы, платежи, резервы, события оплаты, аудит и складской журнал хранятся в PostgreSQL. Redis используется для состояния бота и проверки готовности. Изображения товаров хранятся по URL; бинарные файлы в репозитории и базе не сохраняются.

Журнал `inventory_movements` хранит каждое изменение остатка вместе с товаром, заказом, резервом и администратором. Триггеры защищают его от изменения, удаления и `TRUNCATE`. Отчёты сверки и проверка непрерывности цепочки описаны в [docs/INVENTORY_LEDGER.md](docs/INVENTORY_LEDGER.md).

Схема базы данных управляется Alembic. После обновления кода применяйте миграции командой `docker compose exec api alembic upgrade head`. Для production нужны резервное копирование и проверенное восстановление PostgreSQL: локальный spool не заменяет резервную копию базы.

## Структура проекта

```text
app/
  api/v1/             FastAPI: каталог, Admin API и аутентификация
  bot/                aiogram-бот, команды покупателя и платежи
  core/               настройки и валюты
  db/                 модели SQLAlchemy и подключение к PostgreSQL
  schemas/            Pydantic-схемы запросов и ответов
  security/           пароли, bearer-токены и проверка ролей
  services/           заказы, резервы, платежи, очередь событий, склад
  admin/              bootstrap первого владельца
  main.py             сборка FastAPI-приложения
  worker.py           worker истечения резервов
admin-web/            React-панель администратора
migrations/versions/  миграции Alembic
docs/                 описание платежей и складского журнала
tests/                unit- и PostgreSQL-интеграционные тесты
Dockerfile            образ приложения
docker-compose.yml    API, бот, worker, PostgreSQL и Redis
RUN_TESTS_WINDOWS.*   локальный запуск проверок в Windows
```

## Разработка и проверки

Установите зависимости в окружение Python 3.12:

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

Запуск backend-проверок:

```bash
ruff check .
mypy app
pytest
```

Интеграционные тесты требуют PostgreSQL и переменную `TEST_DATABASE_URL` на отдельную базу с `test` в имени: тесты сбрасывают таблицы только в ней. Без `TEST_DATABASE_URL` интеграционные тесты пропускаются.

В Windows 10/11 создайте окружение один раз командой `py -3.12 -m venv .venv`, затем запустите `RUN_TESTS_WINDOWS.bat` или `RUN_TESTS_WINDOWS.ps1`. Runner проверяет Python 3.12 и Docker Compose, поднимает PostgreSQL, создаёт при необходимости базу `telegram_store_test`, применяет миграции Alembic, запускает Ruff, mypy и pytest, затем проверяет `admin-web` командами `npm ci`, `npm run lint` и `npm run build`. Лог с меткой времени сохраняется в `test-logs/`.

GitHub Actions не запускается на каждый push или pull request. Workflow `.github/workflows/ci.yml` запускается только вручную через `workflow_dispatch`, пока действуют ограничения на лимиты. Он применяет миграции Alembic и запускает Ruff, mypy и pytest на PostgreSQL. Автоматического деплоя нет.

## Эксплуатация

- Никогда не коммитьте `.env`, пароли, токены и production-секреты. Для разработки используйте только тестовый токен платёжного провайдера.
- Вне `development` и `test` задайте уникальный `ADMIN_TOKEN_SECRET` не короче 32 символов. В production приложение отклоняет `DEBUG=true`, локальную базу и пароль `store_dev_password`.
- Неудачные входы администратора учитываются по email и IP клиента. IP берётся из прямого соединения, поэтому за reverse proxy настройте доверенную передачу адреса и ограничение запросов на уровне edge или WAF.
- Для публичного доступа нужны HTTPS, доверенный reverse proxy, проверенная схема хранения bearer-токена, мониторинг и резервное копирование PostgreSQL. При открытии панели с другого origin задайте `CORS_ORIGINS` явным списком.
- Текущий бот поддерживает только polling; для webhook нужен отдельно реализованный и проверенный приёмник. Автоматической сверки с API платёжного провайдера нет: события `failed` и спорные платежи требуют действий оператора.
