import mimetypes
import asyncio
import xml.etree.ElementTree as ET
import httpx
from typing import Optional
from .types import InlineKeyboardMarkup

class MaxAPIError(httpx.HTTPStatusError):
    """MAX API failure, including HTTP 200 responses with success=false."""

    def __init__(self, response, data):
        self.code = data.get("code")
        self.message = data.get("message")
        self.data = data
        super().__init__(
            f"MAX API {response.status_code}: {self.code or 'unknown'}: {self.message or ''}",
            request=response.request, response=response,
        )


class Bot:
    BASE_URL = "https://platform-api2.max.ru"

    def __init__(self, token: str, *, base_url=None, verify=True, transport=None):
        self.token = token
        self.base_url = (base_url or self.BASE_URL).rstrip("/")
        self.client = httpx.AsyncClient(verify=verify, transport=transport)

    async def close(self):
        await self.client.aclose()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        await self.close()

    @staticmethod
    def _recipient(chat_id, user_id):
        if (chat_id is None) == (user_id is None):
            raise ValueError("Передайте ровно один из chat_id или user_id")
        return {"chat_id": chat_id} if chat_id is not None else {"user_id": user_id}

    async def _request(self, method: str, path: str, params=None, json=None, headers=None, timeout=30.0):
        if isinstance(json, dict) and isinstance(json.get("text"), str) and len(json["text"]) > 4000:
            raise ValueError("Текст не должен превышать 4000 символов")
        params = dict(params or {})
        if "access_token" in params:
            raise ValueError("Используйте Authorization вместо access_token в query")
        params = {k: ",".join(map(str, v)) if isinstance(v, (list, tuple)) else v
                  for k, v in params.items() if v is not None}
        request_headers = dict(headers or {})
        request_headers["Authorization"] = self.token
        response = await self.client.request(
            method, self.base_url + path, params=params, json=json,
            headers=request_headers, timeout=timeout,
        )
        try:
            data = response.json()
        except ValueError:
            response.raise_for_status()
            raise
        if isinstance(data, dict) and (data.get("success") is False or response.is_error):
            raise MaxAPIError(response, data)
        response.raise_for_status()
        return data

    async def get_updates(self, marker=None, limit=100, timeout=30, types=None):
        if not 1 <= limit <= 1000 or not 0 <= timeout <= 90:
            raise ValueError("limit: 1..1000, timeout: 0..90")
        return await self._request("GET", "/updates", params={
            "marker": marker, "limit": limit, "timeout": timeout, "types": types,
        }, timeout=timeout + 10)

    async def set_commands(self, commands):
        return await self._request("PATCH", "/me/commands", json={"commands": commands})

    async def get_subscriptions(self):
        return await self._request("GET", "/subscriptions")

    async def subscribe(self, url, update_types=None, secret=None):
        from urllib.parse import urlsplit
        parsed = urlsplit(url)
        if parsed.scheme != "https" or not parsed.hostname or parsed.port is not None:
            raise ValueError("Webhook URL должен использовать HTTPS без указания порта")
        body = {"url": url}
        if update_types is not None:
            body["update_types"] = update_types
        if secret is not None:
            body["secret"] = secret
        return await self._request("POST", "/subscriptions", json=body)

    async def unsubscribe(self, url):
        return await self._request("DELETE", "/subscriptions", params={"url": url})

    async def get_comments(self, message_id, *, after=None, before=None, count=None, comment_ids=None):
        return await self._request("GET", f"/messages/{message_id}/comments",
                                   params={"after": after, "before": before, "count": count, "comment_ids": comment_ids})

    async def get_comment(self, message_id, comment_id):
        return await self._request("GET", f"/messages/{message_id}/comments/{comment_id}")

    async def send_comment(self, message_id, text, *, link=None, format=None):
        body = {"text": text}
        if link is not None:
            body["link"] = link
        if format is not None:
            body["format"] = format
        return await self._request("POST", f"/messages/{message_id}/comments", json=body)

    async def update_comment(self, message_id, comment_id, text, *, link=None, format=None):
        body = {"text": text}
        if link is not None:
            body["link"] = link
        if format is not None:
            body["format"] = format
        return await self._request("PUT", f"/messages/{message_id}/comments",
                                   params={"comment_id": comment_id}, json=body)

    async def delete_comment(self, message_id, comment_id):
        return await self._request("DELETE", f"/messages/{message_id}/comments",
                                   params={"comment_id": comment_id})

    async def get_me(self):
        return await self._request("GET", "/me")

    async def send_message(
        self,
        chat_id: Optional[int] = None,
        user_id: Optional[int] = None,
        text: str = "",
        reply_markup: Optional[InlineKeyboardMarkup] = None,
        notify: bool = True,
        format: Optional[str] = None,
        attachments=None,
        link=None,
        disable_link_preview=None,
    ):
        params = self._recipient(chat_id, user_id)

        json_body = {
            "text": text,
            "notify": notify  # ✅ bool, не строка
        }

        if format:
            json_body["format"] = format

        if attachments is not None:
            json_body["attachments"] = list(attachments)
        if reply_markup is not None:
            json_body.setdefault("attachments", []).append(reply_markup.to_attachment())
        if link is not None:
            json_body["link"] = link
        if disable_link_preview is not None:
            params["disable_link_preview"] = disable_link_preview

        return await self._request(
            "POST",
            "/messages",
            params=params,
            json=json_body
        )

    async def answer_callback(self, callback_id: str, notification: str):
        return await self._request(
            "POST",
            "/answers",
            params={"callback_id": callback_id},
            json={"notification": notification}
        )

    async def update_message(
        self,
        message_id: str,
        text: str,
        reply_markup: Optional[InlineKeyboardMarkup] = None,
        notify: bool = True,
        format: Optional[str] = None,
        attachments=None):

        params = {
        "message_id": message_id,
        }

        json_body = {
        "text": text,
        "notify": notify,
        }

        if format:
            json_body["format"] = format

        if attachments is not None:
            json_body["attachments"] = list(attachments)
        if reply_markup is not None:
            json_body.setdefault("attachments", []).append(reply_markup.to_attachment())

        return await self._request( "PUT", "/messages", params=params, json=json_body)

    async def delete_message(self, message_id: str):
        return await self._request("DELETE", "/messages", params={"message_id": message_id})

    async def upload_file(self, file_path: str, media_type: str) -> dict:
        from pathlib import Path
        path = Path(file_path)
        limits = {"image": 50 * 1024**2, "video": 250 * 1024**2,
                  "audio": 256 * 1024**2, "file": 4 * 1024**3}
        if media_type not in limits:
            raise ValueError("media_type: image, video, audio или file")
        if len(path.name) > 200:
            raise ValueError("Название файла не должно превышать 200 символов")
        if path.stat().st_size > limits[media_type]:
            raise ValueError("Превышен максимальный размер файла для " + media_type)
        upload = await self._request("POST", "/uploads", params={"type": media_type})
        mime_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        with path.open("rb") as file:
            response = await self.client.post(
                upload["url"], files={"data": (path.name, file, mime_type)}, timeout=120,
                headers={"Authorization": self.token} if media_type == "image" else None,
            )
        response.raise_for_status()
        # Audio/video upload returns XML retval, with the token from /uploads.
        if media_type in ("audio", "video"):
            try:
                retval = ET.fromstring(response.text)
            except ET.ParseError as exc:
                raise ValueError("MAX вернул некорректное подтверждение загрузки") from exc
            if retval.tag != "retval" or (retval.text or "").strip() != "1":
                raise ValueError("MAX не подтвердил загрузку аудио/видео")
            token = upload.get("token")
        else:
            result = response.json()
            if media_type == "image":
                token = next((photo.get("token") for photo in result.get("photos", {}).values()
                              if photo.get("token")), None)
            else:
                token = result.get("token")
        if not token:
            raise ValueError("MAX не вернул токен загруженного файла")
        return {"token": token}

    async def message_reply(
        self,
        message_id: str,  # mid — на что отвечаем
        chat_id: Optional[int] = None,
        user_id: Optional[int] = None,
        text: str = "",
        reply_markup: Optional[InlineKeyboardMarkup] = None,
        notify: bool = True,
        format: Optional[str] = None
        ):
        params = self._recipient(chat_id, user_id)

        json_body = {
            "text": text,
            "notify": notify,
            "link": {
                "type": "reply",   # ❗ ключевой момент
                "mid": message_id  # ❗ id сообщения
            }
        }

        if format:
            json_body["format"] = format

        if reply_markup:
            json_body["attachments"] = [reply_markup.to_attachment()]

        return await self._request("POST", "/messages", params=params, json=json_body)

    async def reply(self, *args, **kwargs):
        return await self.message_reply(*args, **kwargs)

    async def send_file(
        self, file_path: str, media_type: str, chat_id: Optional[int] = None,
        user_id: Optional[int] = None, text: str = "",
        reply_markup: Optional[InlineKeyboardMarkup] = None,
        notify: bool = True, format: Optional[str] = None, max_retries: int = 10,
    ):
        params = self._recipient(chat_id, user_id)
        if max_retries < 1:
            raise ValueError("max_retries должен быть положительным")
        payload = await self.upload_file(file_path, media_type)
        attachments = [{"type": media_type, "payload": payload}]
        if reply_markup is not None:
            attachments.append(reply_markup.to_attachment())
        body = {"text": text, "notify": notify, "attachments": attachments}
        if format is not None:
            body["format"] = format
        for attempt in range(max_retries):
            try:
                return await self._request("POST", "/messages", params=params, json=body, timeout=60)
            except MaxAPIError as exc:
                if exc.code != "attachment.not.ready" or attempt == max_retries - 1:
                    raise
                await asyncio.sleep(min(2 ** (attempt + 1), 60))

    async def download_media(self, url: str, dest_path: str = None):
        """
        Скачивает медиафайл по прямой ссылке (url) и сохраняет на диск.
        Если dest_path не указан — берётся имя файла из url.
        """
        if dest_path is None:
            filename = url.split("?")[0].split("/")[-1] or "file.bin"
            ext = mimetypes.guess_extension((await self._get_content_type(url)) or "")
            if ext and not filename.endswith(ext):
                filename += ext
            dest_path = filename

        async with self.client.stream("GET", url, timeout=120) as response:
            response.raise_for_status()
            with open(dest_path, "wb") as f:
                async for chunk in response.aiter_bytes(1024 * 1024):
                    f.write(chunk)
        return dest_path

    async def _get_content_type(self, url):
        resp = await self.client.head(url)
        resp.raise_for_status()
        return resp.headers.get("content-type")
