"""Composable synchronous and asynchronous event filters."""
import inspect
import re

from .fsm import State


async def check_filter(filter_, event):
    value = filter_.check(event) if hasattr(filter_, "check") else filter_(event)
    return bool(await value if inspect.isawaitable(value) else value)


class Filter:
    def __and__(self, other):
        return CombinedFilter(self, other, "and")

    def __or__(self, other):
        return CombinedFilter(self, other, "or")

    def __invert__(self):
        return CombinedFilter(self, None, "not")

    def __bool__(self):
        raise TypeError("Объединяйте фильтры через &, | и ~ вместо and/or/not")


class CombinedFilter(Filter):
    def __init__(self, left, right, op):
        self.left, self.right, self.op = left, right, op

    async def check(self, event):
        left = await check_filter(self.left, event)
        if self.op == "not":
            return not left
        if self.op == "and":
            return left and await check_filter(self.right, event)
        return left or await check_filter(self.right, event)


class FilterExpression(Filter):
    def __init__(self, attr, op=None, value=None):
        self.attr, self.op, self.value = attr, op, value

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return FilterExpression(f"{self.attr}.{name}")

    def __eq__(self, value):
        return FilterExpression(self.attr, "eq", value)

    def __ne__(self, value):
        return FilterExpression(self.attr, "ne", value)

    def startswith(self, value):
        return FilterExpression(self.attr, "startswith", value)

    def contains(self, value):
        return FilterExpression(self.attr, "contains", value)

    def in_(self, values):
        return FilterExpression(self.attr, "in", tuple(values))

    def check(self, event):
        value = event
        for part in self.attr.split("."):
            value = value.get(part) if isinstance(value, dict) else getattr(value, part, None)
            if value is None:
                break
        if self.op == "eq":
            return value == self.value
        if self.op == "ne":
            return value != self.value
        if self.op == "startswith":
            return isinstance(value, str) and value.startswith(self.value)
        if self.op == "contains":
            return isinstance(value, (str, list, tuple, set, dict)) and self.value in value
        if self.op == "in":
            return value in self.value
        return bool(value)


class FMeta:
    def __getattr__(self, name):
        return FilterExpression(name)


F = FMeta()


class Command(Filter):
    def __init__(self, *commands, ignore_case=False, bot_username=None):
        if not commands:
            raise ValueError("Укажите хотя бы одну команду")
        self.commands = {command.lstrip("/") for command in commands}
        self.ignore_case = ignore_case
        self.bot_username = bot_username.lstrip("@").casefold() if bot_username else None
        if ignore_case:
            self.commands = {command.casefold() for command in self.commands}

    def check(self, event):
        text = event.get("text") if isinstance(event, dict) else getattr(event, "text", None)
        if not isinstance(text, str):
            return False
        match = re.match(r"^/([\w-]+)(?:@([\w]+))?(?=\s|$)", text)
        if not match:
            return False
        command, mention = match.groups()
        if mention and (self.bot_username is None or mention.casefold() != self.bot_username):
            return False
        return (command.casefold() if self.ignore_case else command) in self.commands


class StateFilter(Filter):
    def __init__(self, state):
        self.state = state.full_name() if isinstance(state, State) else state

    async def check(self, event):
        try:
            key = event.storage_key()
        except (ValueError, AttributeError):
            return False
        return await event.dispatcher.storage.get_state(key) == self.state


class TextStartsFilter(Filter):
    def __init__(self, prefix):
        self.prefix = prefix

    def check(self, event):
        # Prefer message text; retain callback payload support.
        text = getattr(event, "text", None)
        if text is None:
            text = getattr(event, "payload", None)
        return isinstance(text, str) and text.startswith(self.prefix)
