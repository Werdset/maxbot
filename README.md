# umaxbot

Асинхронная Python-библиотека для ботов MAX с обработчиками, роутерами и FSM.

## Установка

Требуются Python 3.10+ и Pydantic 2.

```bash
pip install -U umaxbot
```

Из локальной копии:

```bash
pip install -e .
```

## Быстрый старт

```python
import asyncio
import os
from maxbot.bot import Bot
from maxbot.dispatcher import Dispatcher
from maxbot.types import InlineKeyboardMarkup, InlineKeyboardButton

async def main():
    async with Bot(os.environ["MAX_BOT_TOKEN"]) as bot:
        dp = Dispatcher(bot, workers=10, max_tasks=100)

        @dp.message()
        async def on_message(message):
            keyboard = InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="Привет", callback_data="hello")
            ]])
            await message.reply("Привет!", reply_markup=keyboard)

        @dp.callback()
        async def on_callback(callback):
            await bot.answer_callback(callback.callback_id, "Готово")

        await dp.run_polling()

asyncio.run(main())
```

Polling предназначен для разработки и тестирования. Для production MAX требует
Webhook; одновременно использовать Webhook и polling одного бота нельзя.

## Изменения в 0.4.0

- Ограниченная очередь, последовательная обработка событий одного чата и
  параллельная обработка разных чатов.
- Остановка с завершением принятых событий и отменой по тайм-ауту.
- Асинхронные `MemoryStorage` и `RedisStorage`, изоляция FSM по боту, чату и
  пользователю, общий TTL состояния и данных.
- `Command`, вложенные поля `F`, `startswith`, `contains`, `in_`, операции `&`,
  `|`, `~`, асинхронные фильтры.
- `logging`, обработчики `@dp.error()` / `@router.error()` и политики ошибок.

### Совместимость

`message.set_state/get_state/update_data/get_data/reset_state` и аналогичные
методы callback по-прежнему вызываются через `await`.
Если вы обращались к хранилищу напрямую, теперь все его методы асинхронные и
используют `StorageKey(bot_id, chat_id, user_id)` вместо одного `user_id`.
`FSMStorage` оставлен как псевдоним `MemoryStorage`. Старые записи FSM по одному
пользователю автоматически не переносятся. `StateFilter.check` теперь также
асинхронный; диспетчер ожидает его автоматически.

`feed_update` запускает воркеры при первом вызове. Завершайте работу через
`await dp.stop()` или `async with dp`; `run_polling()` делает это в `finally`.
Публичные методы приёма событий — `feed_update` и `enqueue_update`; внутренняя
`dp.queue` теперь хранит готовые к обработке ключи чатов, а не исходные события.

## Изменения в 0.3.0

Обновлено по [документации MAX](https://dev.max.ru/docs-api/) и
[истории изменений](https://dev.max.ru/docs-api/changelog-api/) на 26 ноября 2026:

- Адрес API: `https://platform-api2.max.ru`. Токен передаётся только в
  `Authorization`, без префикса `Bearer`.
- Polling использует `marker`, а HTTP timeout превышает время ожидания сервера.
  Сетевые ошибки больше не превращаются в пустой успешный ответ.
- `MaxAPIError` содержит `code`, `message`, `data` и HTTP `response`.
  Ошибки распознаются также при HTTP 200 и `success: false`.
  Класс наследует `httpx.HTTPStatusError` для совместимости обработчиков ошибок.
- Сообщения разбираются без устаревшего `sender.name`, с `sender: null`,
  `text: null` и `attachments: null`. Callback может не содержать сообщения.
- Добавлены методы команд, подписок и комментариев, а также обработчики любых
  событий, включая `bot_added` без `user` и `bot_admin_permissions_changed`.
- `send_file` теперь возвращает JSON-словарь, как остальные методы, и поднимает
  исключение при ошибке. Исправлены `notify`, клавиатура и повторные попытки
  по коду `attachment.not.ready`. Последняя неудачная попытка поднимает исключение.
- `update_message` сохраняет вложения, если замена не передана. Для удаления
  вложений и клавиатуры передайте `attachments=[]`.
- Доступны `bot.reply(...)`, `message.reply(...)`, `message.mid`, `message.chat_id`.
- `Bot` поддерживает `async with` и `await bot.close()`.

## Сертификаты TLS

MAX требует доверия к сертификату Минцифры. Установите доверенные сертификаты
из официального источника и передайте настроенный SSLContext:

```python
import ssl
from maxbot.bot import Bot

context = ssl.create_default_context()
context.load_verify_locations(cafile="path/to/trusted-ca.pem")
bot = Bot("TOKEN", verify=context)
```

Проверка TLS по умолчанию включена. Сертификаты автоматически не скачиваются
и не устанавливаются. Параметр `base_url` позволяет настроить адрес API.

## Отправка сообщений и файлов

```python
await bot.send_message(user_id=123, text="Привет")
await bot.reply(message_id="mid.example", chat_id=456, text="Ответ")
await bot.send_file(
    chat_id=456, file_path="video.mp4", media_type="video",
    text="Видео", reply_markup=keyboard, notify=True,
)
await bot.update_message("mid.example", "Новый текст")
await bot.update_message("mid.example", "Без вложений", attachments=[])
```

Передавайте ровно один адресат: `chat_id` или `user_id`. Для текста используются
именованные аргументы. `send_message` также принимает `attachments`, `link`
и `disable_link_preview`. Текст ограничен 4000 символами.

`upload_file` возвращает `{"token": "..."}` для передачи в `attachments.payload`.
Для image токен извлекается из `photos` в ответе загрузки, для file — из JSON;
для audio/video используется токен из `/uploads` после подтверждения XML `retval=1`.
Токены можно сохранять и переиспользовать.

Проверяются тип (`image`, `video`, `audio`, `file`), имя файла до 200 символов и
размер: image до 50 МБ, video до 250 МБ, audio до 256 МБ, file до 4 ГБ.
Размеры изображений до 7680×7680, длительность аудио до 60 минут и поддерживаемые
форматы дополнительно проверяет сервер MAX.

Учитывайте лимиты: до 30 запросов в секунду к API и до двух сообщений в секунду
одному получателю. Библиотека не ограничивает частоту автоматически; используйте
очередь или задержки в приложении. Для каналов `notify` должен быть `True`.

## Webhook и события

```python
await bot.subscribe(
    "https://example.com/max-webhook",
    update_types=["message_created", "bot_added", "bot_admin_permissions_changed"],
    secret="your-webhook-secret",
)

@dp.update("bot_added")
async def on_added(update):
    print(update["chat_id"])  # поле user больше не приходит

@dp.update("comment_created")
async def on_comment(update):
    print(update)

# В своём HTTP-обработчике после проверки X-Max-Bot-Api-Secret:
await dp.feed_update(update_json)
```

HTTP-сервер в библиотеку не входит. Webhook должен работать по HTTPS на порту
443 без порта в URL, с доверенным сертификатом. Проверяйте секрет заголовка
через `hmac.compare_digest`; возвращайте HTTP 200 в течение 30 секунд.
Обработчики `@dp.update(...)` и `@router.update(...)` получают исходный словарь.
Без аргумента декоратор принимает все типы событий. Событие изменения прав
администратора доступно только через Webhook.

Методы подписок: `get_subscriptions()`, `subscribe(...)`, `unsubscribe(url)`.
Метод `GET /chats` удалён из API: храните ID чатов по событиям Webhook.

## Команды и комментарии

```python
await bot.set_commands([{"name": "start", "description": "Начать"}])
await bot.set_commands([])  # удалить все команды
await bot.send_comment("mid.post", "Комментарий")
await bot.get_comments("mid.post", count=50)
await bot.get_comment("mid.post", "mid.comment")
await bot.update_comment("mid.post", "mid.comment", "Исправленный текст")
await bot.delete_comment("mid.post", "mid.comment")
```

Доступность операций зависит от прав бота и ограничений MAX.

## Очередь, порядок и остановка

```python
dp = Dispatcher(
    bot,
    workers=10,
    max_tasks=10,
    queue_size=1000,
    shutdown_timeout=30,
    error_policy="log",
)

async with dp:
    await dp.enqueue_update(update_json)  # дождаться свободного места и принять событие
    await dp.wait_idle()                  # дождаться завершения всех принятых событий

# Или явное управление:
await dp.start()
await dp.feed_update(update_json)         # дождаться также выполнения обработчиков
await dp.stop(timeout=30)
```

`queue_size` ограничивает суммарное число принятых событий, включая выполняемые.
При заполнении методы приёма ожидают освобождения места: события не отбрасываются.
`pending_count` показывает число ещё не завершённых событий. Число одновременно
обрабатываемых событий не превышает `min(workers, max_tasks)`.

События одного чата обрабатываются последовательно в порядке приёма библиотекой.
Разные чаты работают параллельно; ожидающие события занятого чата не занимают
остальные воркеры. Если у события нет ID чата, используется ID пользователя;
callback без сообщения не разделяет очередь с событиями чата, ID которого неизвестен.
Порядок доставки по сети библиотека не восстанавливает.

`stop()` прекращает приём, останавливает polling и ожидает завершения уже принятых
событий. По истечении тайм-аута воркеры отменяются, незавершённые события удаляются
с предупреждением в журнале. Ожидающие `feed_update` получают `DispatcherStopped`.
Ожидающие места отправители также получают `DispatcherStopped` при остановке.
После остановки для возобновления явно вызовите `start()`.

Обработчики должны корректно пропускать `asyncio.CancelledError` и не блокировать
цикл событий синхронной работой: отмена в asyncio кооперативная. Отмена вызывающего
`feed_update` не отменяет уже принятое событие. `feed_update` и `stop` нельзя
ожидать из обработчика того же диспетчера; остановкой управляйте из внешней задачи.
Если обработчик вызывает `enqueue_update` при полной очереди, библиотека поднимает
`RuntimeError`, чтобы обработчик не ожидал освобождения собственного места.
Очередь находится в памяти: при аварийном завершении процесса её содержимое теряется.

Для Webhook запускайте диспетчер при старте HTTP-приложения, а после проверки
секрета вызывайте `enqueue_update`. Возвращайте HTTP 200 только после принятия
события. Если ожидание места не укладывается в срок ответа Webhook, верните ошибку
доставки, чтобы MAX повторил запрос. `feed_update` подходит, когда нужно дождаться
всей обработки в текущем запросе.

## Роутеры и фильтры

```python
from maxbot.router import Router
from maxbot.filters import F, Command, StateFilter, TextStartsFilter

router = Router()
dp.include_router(router)

@router.message(Command("start", "help"))
async def command(message):
    await message.reply("Привет!")

@router.message(
    (F.sender.id.in_([123, 456]))
    & (F.text.startswith("заказ") | F.text.contains("доставка"))
    & ~(F.text == "отмена")
)
async def order(message):
    await message.reply("Обрабатываю заказ")

@router.callback(F.payload.startswith("order:"))
async def order_callback(callback):
    await bot.answer_callback(callback.callback_id, "Принято")
```

`F` поддерживает вложенные атрибуты и словари, `==`, `!=`, `startswith`, `contains`,
`in_` и проверку наличия/истинности поля (`@dp.message(F.text)`). Отсутствующие поля
считаются `None`; строковые фильтры безопасны для `None`.
Группируйте сравнения скобками и используйте `&`, `|`, `~` вместо `and`, `or`, `not`.
Комбинации выполняются с коротким замыканием, включая асинхронные фильтры.

`Command("start")` распознаёт `/start` и `/start аргументы`, но не `/starter`.
Для `/start@my_bot` передайте `bot_username="my_bot"`; без него команды с упоминанием
не принимаются. Для нечувствительности к регистру укажите `ignore_case=True`.
`TextStartsFilter` проверяет текст сообщения или payload callback; `None` даёт `False`.
Можно передавать синхронную/асинхронную функцию или объект с методом `check(event)`.
Все подходящие обработчики запускаются последовательно, пока не возникнет ошибка.

## FSM и хранилища

```python
from maxbot.fsm import MemoryStorage, State, StatesGroup
from maxbot.filters import Command, StateFilter

storage = MemoryStorage(ttl=3600)
dp = Dispatcher(bot, storage=storage, bot_id=123)

class Form(StatesGroup):
    name = State()

@dp.message(Command("form"))
async def begin(message):
    await message.set_state(Form.name)
    await message.reply("Как вас зовут?")

@dp.message(StateFilter(Form.name) & ~Command("form"))
async def save_name(message):
    await message.update_data(name=message.text)
    data = await message.get_data()
    await message.reply(f"Сохранено: {data['name']}")
    await message.reset_state()
```

FSM использует ключ `(bot_id, chat_id, user_id)`: один пользователь может вести
независимые сценарии в разных чатах. Для стабильного пространства ключей задайте
числовой `bot_id` из `get_me()["user_id"]`. Без явного `bot_id` используется
отпечаток токена; при замене токена пространство ключей изменится.
Для callback без сообщения `chat_id=None`, поэтому его состояние отделено от чатов.
Для публикаций без пользователя FSM недоступен, `StateFilter` возвращает `False`.

По умолчанию используется `MemoryStorage()` без TTL. При указанном `ttl` секунды
отсчитываются с последней записи состояния или данных; чтение не продлевает срок.
Состояние и данные истекают вместе. `reset_state` удаляет и состояние, и данные;
`set_state(None)` очищает только состояние. `get_data` возвращает копию.
Истёкшие записи памяти удаляются при обращении, следующих записях или явном
`storage.purge_expired()`. После перезапуска процесса память не сохраняется.

### Redis

```bash
pip install "umaxbot[redis]"
```

```python
from maxbot.fsm import RedisStorage

storage = RedisStorage.from_url("redis://localhost:6379/0", ttl=3600)
try:
    dp = Dispatcher(bot, storage=storage, bot_id=123)
    await dp.run_polling()
finally:
    await storage.close()
```

Можно передать собственный `redis.asyncio.Redis` в `RedisStorage(client)`.
Такой клиент закрывает вызывающий код; `from_url` создаёт и закрывает свой клиент.
Диспетчер не закрывает хранилище и бота автоматически при `stop`, поэтому их можно
использовать повторно или разделять между диспетчерами.

Redis хранит данные в JSON, поэтому значения должны быть JSON-совместимыми.
Обновление отдельных полей не затирает параллельные записи других полей;
запись и обновление TTL выполняются в транзакции. Порядок обработчиков гарантируется
внутри одного экземпляра диспетчера. Для нескольких процессов, обрабатывающих один
чат, потребуется внешнее распределение событий или распределённая блокировка.

Для своего хранилища реализуйте асинхронный интерфейс `BaseStorage` из `maxbot.fsm`:
`set_state`, `get_state`, `reset_state`, `update_data`, `get_data`, `close`.

## Ошибки и журналирование

```python
import logging
from maxbot.bot import MaxAPIError

logging.basicConfig(level=logging.INFO)
dp = Dispatcher(bot, error_policy="raise")

@dp.error()
async def on_error(error):
    if isinstance(error.exception, MaxAPIError):
        logging.getLogger("my_bot").warning("MAX error: %s", error.exception.code)
        return True  # ошибка обработана
    return False
```

Объект `ErrorEvent` содержит `exception`, исходный `update`, текущие `handler`
и `event`. Ошибки разбора событий, фильтров и обработчиков поступают сюда одинаково.
Сначала вызываются обработчики ошибок диспетчера, затем подключённых роутеров;
первый результат `True` завершает обработку ошибки. Ошибка в самом обработчике
ошибок записывается в журнал, после чего проверяются следующие обработчики.

Необработанные исключения записываются с traceback в `maxbot.dispatcher`.
При `error_policy="log"` (по умолчанию) `feed_update` завершается без исключения.
При `"raise"` исключение передаётся ожидающему `feed_update`; воркер продолжает работу.
`enqueue_update` и polling выполняются в фоне: ошибки там доступны через обработчики
и журнал, поскольку отправитель не ожидает результата обработки.
При ошибке выполнение остальных обработчиков текущего события прекращается.
Контекст текущего диспетчера восстанавливается после каждой обработки.
Библиотека не настраивает root logger и не печатает содержимое событий в консоль.

Медиа: `message.get_attachment("audio")`, `message.get_attachments("image")`,
`await attachment.download(bot, "file.bin")`. Полный исходный payload вложения
сохраняется в `attachment.payload`.

Кнопки поддерживают `callback`, `link`, `request_geo_location`, `request_contact`,
`open_app`, `message`, `clipboard`; специфичные поля передаются через `payload`,
`quick`, `web_app`, `contact_id`. Старое значение `chat` оставлено для совместимости,
но отсутствует в актуальном списке типов MAX.

## Проверки

```bash
pip install -e ".[test]"
python -m unittest discover -s tests -v
```

Без дополнительной зависимости `fakeredis` тесты Redis пропускаются.
Redis проверяется на эмуляторе, отдельный сервер не требуется. Тесты покрывают
перегрузку очереди, FIFO, параллелизм, остановку, ошибки, фильтры, FSM и TTL.

Тесты используют имитацию HTTP API и не требуют токена бота.
