"""Bounded event scheduling with FIFO processing per chat."""
import asyncio
import hashlib
import logging
from collections import deque
from contextvars import ContextVar
from dataclasses import dataclass

from .filters import check_filter
from .fsm import MemoryStorage
from .router import Router
from .types import Message, Callback

logger = logging.getLogger(__name__)
_current_dispatcher = ContextVar("_current_dispatcher", default=None)
_in_handler = ContextVar("_in_handler", default=False)


class DispatcherStopped(RuntimeError):
    pass


@dataclass
class ErrorEvent:
    exception: Exception
    update: dict
    handler: object = None
    event: object = None


@dataclass
class _Envelope:
    update: dict
    completion: object = None


class Dispatcher(Router):
    def __init__(self, bot, workers=10, max_tasks=100, *, queue_size=1000,
                 shutdown_timeout=30.0, storage=None, bot_id=None, error_policy="log"):
        super().__init__()
        for name, value in (("workers", workers), ("max_tasks", max_tasks), ("queue_size", queue_size)):
            if not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} должен быть положительным целым числом")
        if shutdown_timeout <= 0:
            raise ValueError("shutdown_timeout должен быть положительным")
        if error_policy not in ("log", "raise"):
            raise ValueError("error_policy: log или raise")
        self.bot = bot
        self.bot_id = bot_id if bot_id is not None else hashlib.sha256(bot.token.encode()).hexdigest()[:16]
        self.storage = storage if storage is not None else MemoryStorage()
        self.routers = []
        self.workers_count = workers
        self.semaphore = asyncio.Semaphore(max_tasks)
        self.queue_size = queue_size
        # Ready chat keys only. _count bounds ALL accepted events, including running ones.
        self.queue = asyncio.Queue(maxsize=queue_size)
        self._pending = {}
        self._count = 0
        self._capacity = asyncio.Condition()
        self._idle = asyncio.Event()
        self._idle.set()
        self._workers = []
        self._poller = None
        self._shutdown_task = None
        self._accepting = False
        self._stopped = False
        self.shutdown_timeout = shutdown_timeout
        self.error_policy = error_policy

    @property
    def pending_count(self):
        return self._count

    def include_router(self, router):
        self.routers.append(router)

    @staticmethod
    def _chat_key(update):
        message = update.get("message") or update.get("comment") or {}
        recipient = message.get("recipient") or {}
        chat_id = update.get("chat_id")
        if chat_id is None:
            chat_id = recipient.get("chat_id")
        if chat_id is not None:
            return ("chat", chat_id)
        user = (update.get("callback") or {}).get("user") or update.get("user") or message.get("sender") or {}
        if user.get("user_id") is not None:
            return ("user", user["user_id"])
        # No conversation identity: events need not serialize with unrelated events.
        return object()

    async def start(self):
        if self._shutdown_task is not None and not self._shutdown_task.done():
            raise DispatcherStopped("Dispatcher останавливается")
        if self._workers:
            return
        self._stopped = False
        self._shutdown_task = None
        self._accepting = True
        self._workers = [asyncio.create_task(self.worker(), name=f"umaxbot-worker-{n}")
                         for n in range(self.workers_count)]

    async def __aenter__(self):
        await self.start()
        return self

    async def __aexit__(self, *args):
        await self.stop()

    async def _submit(self, update, completion=None):
        if not self._workers and not self._stopped:
            await self.start()
        async with self._capacity:
            while self._count >= self.queue_size and self._accepting:
                if _current_dispatcher.get() is self and _in_handler.get():
                    raise RuntimeError("Нельзя ожидать место в полной очереди из её обработчика")
                await self._capacity.wait()
            if not self._accepting:
                raise DispatcherStopped("Dispatcher не принимает события; вызовите start() для перезапуска")
            key = self._chat_key(update)
            if key not in self._pending:
                self._pending[key] = deque()
                self.queue.put_nowait(key)
            self._pending[key].append(_Envelope(update, completion))
            self._count += 1
            self._idle.clear()

    async def enqueue_update(self, update):
        """Wait for capacity and accept an event; processing happens in background."""
        await self._submit(update)

    async def feed_update(self, update):
        """Accept an event and await its processing. Unhandled errors follow error_policy."""
        if _current_dispatcher.get() is self and _in_handler.get():
            raise RuntimeError("Нельзя ожидать feed_update внутри обработчика этого Dispatcher")
        completion = asyncio.get_running_loop().create_future()
        # Retrieve any exception even if the caller is cancelled after admission.
        completion.add_done_callback(lambda future: future.exception() if not future.cancelled() else None)
        await self._submit(update, completion)
        await asyncio.shield(completion)

    async def wait_idle(self):
        await self._idle.wait()

    async def _handle_error(self, exception, update, handler, event):
        error = ErrorEvent(exception, update, handler, event)
        for source in [self, *self.routers]:
            for callback in source.error_handlers:
                try:
                    if await callback(error) is True:
                        return
                except Exception:
                    logger.exception("Error handler failed: %s", getattr(callback, "__name__", type(callback).__name__))
        logger.error("Update processing failed: type=%s handler=%s", update.get("update_type"),
                     getattr(handler, "__name__", None), exc_info=(type(exception), exception, exception.__traceback__))
        if self.error_policy == "raise":
            raise exception

    async def _process_update(self, update):
        context = _current_dispatcher.set(self)
        handler_context = _in_handler.set(True)
        handler, event = None, update
        try:
            sources = [self, *self.routers]
            for source in sources:
                for handler, event_type in source.update_handlers:
                    if event_type is None or event_type == update.get("update_type"):
                        await handler(update)
            handler = None
            kind = update.get("update_type")
            if kind == "message_created":
                event = Message.from_raw(update["message"])
                attribute = "message_handlers"
            elif kind == "message_callback":
                event = Callback(**update["callback"], message=Message.from_raw(update["message"])
                                 if update.get("message") else None)
                attribute = "callback_handlers"
            elif kind == "bot_started":
                for source in sources:
                    for handler in source.bot_started_handlers:
                        await handler(update)
                return
            else:
                return
            for source in sources:
                for handler, filter_ in getattr(source, attribute):
                    if filter_ is None or await check_filter(filter_, event):
                        await handler(event)
        except Exception as exception:
            await self._handle_error(exception, update, handler, event)
        finally:
            _in_handler.reset(handler_context)
            _current_dispatcher.reset(context)

    async def worker(self):
        while True:
            key = await self.queue.get()
            envelope = self._pending[key].popleft()
            failure = None
            try:
                async with self.semaphore:
                    await self._process_update(envelope.update)
            except asyncio.CancelledError:
                failure = DispatcherStopped("Обработка прервана при остановке")
                raise
            except Exception as exception:
                # _process_update already reported this to error handlers/logging.
                # Do not expose the suspended worker frame to traceback consumers.
                failure = exception.with_traceback(exception.__traceback__.tb_next)
            finally:
                if envelope.completion is not None and not envelope.completion.done():
                    if failure is not None:
                        envelope.completion.set_exception(failure)
                    else:
                        envelope.completion.set_result(None)
                async with self._capacity:
                    self._count -= 1
                    if self._pending[key]:
                        self.queue.put_nowait(key)
                    else:
                        del self._pending[key]
                    self.queue.task_done()
                    if self._count == 0:
                        self._idle.set()
                    self._capacity.notify_all()

    async def stop(self, timeout=None):
        """Stop accepting, stop polling, drain accepted work, cancel on timeout."""
        if _current_dispatcher.get() is self and _in_handler.get():
            raise RuntimeError("Вызывайте stop() вне обработчика, чтобы избежать взаимного ожидания")
        if timeout is not None and timeout <= 0:
            raise ValueError("timeout должен быть положительным")
        if self._shutdown_task is None:
            self._shutdown_task = asyncio.create_task(self._shutdown(
                self.shutdown_timeout if timeout is None else timeout))
        await asyncio.shield(self._shutdown_task)

    async def _shutdown(self, timeout):
        async with self._capacity:
            self._accepting = False
            self._stopped = True
            self._capacity.notify_all()
        if self._poller is not None:
            self._poller.cancel()
            await asyncio.gather(self._poller, return_exceptions=True)
        try:
            await asyncio.wait_for(self.wait_idle(), timeout)
        except asyncio.TimeoutError:
            logger.warning("Shutdown timeout: abandoning %d accepted events", self._count)
        finally:
            for task in self._workers:
                task.cancel()
            await asyncio.gather(*self._workers, return_exceptions=True)
            self._workers.clear()
            for pending in self._pending.values():
                for envelope in pending:
                    if envelope.completion is not None and not envelope.completion.done():
                        envelope.completion.set_exception(DispatcherStopped("Событие не обработано до остановки"))
            self._pending.clear()
            while not self.queue.empty():
                self.queue.get_nowait()
                self.queue.task_done()
            self._count = 0
            self._idle.set()

    async def _polling(self):
        marker = None
        while True:
            try:
                response = await self.bot.get_updates(marker=marker)
                for update in response.get("updates", []):
                    await self.enqueue_update(update)
                marker = response.get("marker", marker)
                if not response.get("updates"):
                    await asyncio.sleep(0.2)
            except DispatcherStopped:
                return
            except Exception:
                logger.exception("Polling failed")
                await asyncio.sleep(1)

    async def run_polling(self):
        if self._poller is not None and not self._poller.done():
            raise RuntimeError("Polling уже запущен")
        me = await self.bot.get_me()
        logger.info("Bot started: username=%s user_id=%s", me.get("username"), me.get("user_id"))
        await self.start()
        self._poller = asyncio.create_task(self._polling(), name="umaxbot-polling")
        try:
            await self._poller
        except asyncio.CancelledError:
            if getattr(asyncio.current_task(), "cancelling", lambda: not self._stopped)():
                raise
        finally:
            await self.stop()
            self._poller = None


def get_current_dispatcher():
    dispatcher = _current_dispatcher.get()
    if dispatcher is None:
        raise RuntimeError("Dispatcher not set in context")
    return dispatcher


def set_current_dispatcher(dispatcher):
    return _current_dispatcher.set(dispatcher)
