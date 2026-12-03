from pydantic import BaseModel, Field, ConfigDict
from typing import List, Optional, Literal

from maxbot.fsm import State, StorageKey


class User(BaseModel):
    id: int = Field(alias="user_id")
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    is_bot: Optional[bool] = None
    name: Optional[str] = None
    username: Optional[str] = None
    last_activity_time: Optional[int] = 0

    model_config = ConfigDict(populate_by_name=True)


class Recipient(BaseModel):
    chat_id: int
    chat_type: str
    user_id: Optional[int] = None

class Chat(BaseModel):
    id: int
    type: str


class Attachment(BaseModel):
    type: str
    url: Optional[str] = None
    token: Optional[str] = None
    id: Optional[str] = None
    payload: dict = Field(default_factory=dict)

    async def download(self, bot, dest_path: Optional[str] = None):
        if not self.url:
            raise ValueError("У вложения нет url для скачивания")
        return await bot.download_media(self.url, dest_path)

class Message(BaseModel):
    id: str
    text: str
    chat: Chat
    sender: Optional[User] = None
    forward_from: Optional[User] = None
    forward_mid: Optional[str] = None
    attachments: List[Attachment] = Field(default_factory=list)

    @classmethod
    def from_raw(cls, raw: dict):
        link = raw.get("link") or {}
        forward_user = link.get("sender")
        forward_msg = link.get("message")
        body = raw.get("body", {})

        # Парсим вложения:
        attachments = []
        for att in body.get("attachments") or []:
            payload = att.get("payload") or {}
            attachments.append(Attachment(
                type=att.get("type"),
                url=payload.get("url"),
                token=payload.get("token"),
                id=payload.get("id"),
                payload=payload,
            ))

        return cls(
            id=body["mid"],
            text=body.get("text") or "",
            chat=Chat(id=raw["recipient"]["chat_id"], type=raw["recipient"]["chat_type"]),
            sender=User(**raw["sender"]) if raw.get("sender") else None,
            forward_from=User(**forward_user) if forward_user else None,
            forward_mid=forward_msg["mid"] if forward_msg else None,
            attachments=attachments
        )


    @property
    def dispatcher(self):
        from maxbot.dispatcher import get_current_dispatcher  # 👈 импорт внутри метода
        return get_current_dispatcher()

    @property
    def mid(self):
        return self.id

    @property
    def chat_id(self):
        return self.chat.id

    async def reply(self, text="", **kwargs):
        return await self.dispatcher.bot.message_reply(
            message_id=self.id, chat_id=self.chat.id, text=text, **kwargs)

    def storage_key(self):
        return StorageKey(self.dispatcher.bot_id, self.chat.id, self.user_id())

    def user_id(self) -> int:
        if self.sender is None:
            raise ValueError("У сообщения нет отправителя-пользователя")
        return self.sender.id

    async def set_state(self, state: State):
        return await self.dispatcher.storage.set_state(self.storage_key(), state)

    async def get_state(self) -> Optional[str]:
        return await self.dispatcher.storage.get_state(self.storage_key())

    async def reset_state(self):
        return await self.dispatcher.storage.reset_state(self.storage_key())

    async def update_data(self, **kwargs):
        return await self.dispatcher.storage.update_data(self.storage_key(), **kwargs)

    async def get_data(self) -> dict:
        return await self.dispatcher.storage.get_data(self.storage_key())

    def get_attachment(self, type_: str) -> Optional[Attachment]:
        """
        Вернёт первое вложение указанного типа (например, 'audio', 'image'), либо None.
        """
        return next((a for a in self.attachments if a.type == type_), None)

    def get_attachments(self, type_: str) -> List[Attachment]:
        """
        Вернёт список всех вложений указанного типа.
        """
        return [a for a in self.attachments if a.type == type_]




class Callback(BaseModel):
    callback_id: str
    payload: Optional[str] = None
    user: User
    message: Optional[Message] = None

    @property
    def dispatcher(self):
        from maxbot.dispatcher import get_current_dispatcher  # 👈 импорт внутри метода
        return get_current_dispatcher()

    def storage_key(self):
        chat_id = self.message.chat.id if self.message is not None else None
        return StorageKey(self.dispatcher.bot_id, chat_id, self.user.id)

    def user_id(self) -> int:
        return self.user.id

    async def set_state(self, state: State):
        return await self.dispatcher.storage.set_state(self.storage_key(), state)

    async def get_state(self) -> Optional[str]:
        return await self.dispatcher.storage.get_state(self.storage_key())

    async def reset_state(self):
        return await self.dispatcher.storage.reset_state(self.storage_key())

    async def update_data(self, **kwargs):
        return await self.dispatcher.storage.update_data(self.storage_key(), **kwargs)

    async def get_data(self) -> dict:
        return await self.dispatcher.storage.get_data(self.storage_key())


class InlineKeyboardButton(BaseModel):
    text: str
    callback_data: Optional[str] = None
    url: Optional[str] = None
    type: Optional[Literal["callback", "link", "request_geo_location", "request_contact", "chat", "open_app", "message", "clipboard"]] = None

    payload: Optional[str] = None
    quick: Optional[bool] = None
    web_app: Optional[str] = None
    contact_id: Optional[int] = None

    def to_dict(self):
        btn_type = self.type

        if not btn_type:
            # Автоопределение по наличию полей
            if self.url:
                btn_type = "link"
            else:
                btn_type = "callback"

        data = {
            "type": btn_type,
            "text": self.text,
        }

        if btn_type == "link" and self.url:
            data["url"] = self.url
        elif btn_type in ("callback", "clipboard", "open_app"):
            payload = self.payload if self.payload is not None else self.callback_data
            if payload is not None:
                data["payload"] = payload
        for key in ("quick", "web_app", "contact_id"):
            value = getattr(self, key)
            if value is not None:
                data[key] = value

        return data

class InlineKeyboardMarkup(BaseModel):
    inline_keyboard: List[List[InlineKeyboardButton]]

    def to_attachment(self):
        return {
            "type": "inline_keyboard",
            "payload": {
                "buttons": [
                    [button.to_dict() for button in row]
                    for row in self.inline_keyboard
                ]
            }
        }