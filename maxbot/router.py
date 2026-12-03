"""Handler registration shared by Dispatcher and Router."""


class Router:
    def __init__(self):
        self.message_handlers = []
        self.callback_handlers = []
        self.bot_started_handlers = []
        self.update_handlers = []
        self.error_handlers = []

    def message(self, filter=None):
        def decorator(func):
            self.message_handlers.append((func, filter))
            return func
        return decorator

    def callback(self, filter=None):
        def decorator(func):
            self.callback_handlers.append((func, filter))
            return func
        return decorator

    def update(self, update_type=None):
        def decorator(func):
            self.update_handlers.append((func, update_type))
            return func
        return decorator

    def bot_started(self, func):
        self.bot_started_handlers.append(func)
        return func

    def error(self):
        """Return True from an error handler to mark an exception handled."""
        def decorator(func):
            self.error_handlers.append(func)
            return func
        return decorator
