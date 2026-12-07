# XIVIVERITY — рабочая схема без VPN

## Основной адрес (пользоваться им)
**https://xiviverity-proxy.xiviverity.workers.dev**

Traffic идёт: браузер → Cloudflare Worker → бэкенд на Bot-Hosting.
С твоего компьютера без VPN грузится полностью (проверено: страница 39 615 байт, вход, сообщения, реакции).
Логин: `test` / `test123`.

## Устройство
- **Bot-Hosting.net**: деплой `xiviverity`, ID `762c194f-9f53-4bc3-8185-b5ef790e055f`, Python 3.14, `STARTUP_FILE=server.py`, HTTPS на `https://xiviverity.apps.bot-hosting.cloud`. Прямой IP ноды плохо ходит из РФ без VPN — поэтому используется Worker.
- **Cloudflare Worker** `xiviverity-proxy` (аккаунт `xiviverity@gmail.com`): проксирует все запросы на бэкенд, куки/POST/редиректы сохраняет. Плюс подменяет в HTML частоту опросов (324 мс → 1.5 с и т.д.), чтобы уложиться в лимит бесплатного Workers — 100 000 запросов/сутки.
- Файлы Worker: `deploy/worker-sw.js` (залит через Cloudflare API).

## Продление
1. Bot-Hosting: раз в 4 дня https://bot-hosting.net/a/billings → **Renew free plan** → **Renew for 4 days**.
2. Cloudflare Workers бесплатно, продления не требует.

## Осталось (не критично)
В панели Bot-Hosting в переменных окружения сейчас `XIV_BASE_URL=https://xiviverity.apps.bot-hosting.cloud`.
Из-за этого ссылки в письмах подтверждения/сброса пароля будут вести на прямой адрес (работает только с VPN).
Чтобы исправить — залогинься в Bot-Hosting (Discord) и замени переменную на
`https://xiviverity-proxy.xiviverity.workers.dev`. До регистрации новых пользователей можно не трогать.

## Резервный адрес (пока включён компьютер)
`https://acres-develops-balanced-harvard.trycloudflare.com` — локальный сервер + Cloudflare-туннель.
Основной Worker от него не зависит.
