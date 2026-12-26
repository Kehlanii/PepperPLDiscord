from __future__ import annotations

import asyncio
import datetime
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import discord
from yarl import URL

if TYPE_CHECKING:
    from .pepper import Deal
    from .sim import Sim

BOT_USER_ID = 900
APPLICATION_ID = 900
GUILD_ID = 800
ADMIN_ROLE_ID = 801
DEALS_CHANNEL_ID = 1001
GENERAL_CHANNEL_ID = 1002
ADMIN_USER_ID = 2
MEMBER_USER_ID = 3
OWNER_USER_ID = 4
DM_CHANNEL_BASE = 70_000
DISCORD_EPOCH_MS = 1_420_070_400_000
DISCORD_EPOCH = datetime.datetime(2015, 1, 1, tzinfo=datetime.timezone.utc)
NONCE_WINDOW = datetime.timedelta(minutes=5)


def _unix_ms(moment: datetime.datetime) -> int:
    delta = moment.astimezone(datetime.timezone.utc) - DISCORD_EPOCH
    return delta.days * 86_400_000 + delta.seconds * 1000 + delta.microseconds // 1000


EVERYONE_PERMS = discord.Permissions(
    view_channel=True,
    send_messages=True,
    embed_links=True,
    read_message_history=True,
    use_application_commands=True,
)
ADMIN_PERMS = discord.Permissions(administrator=True)
ALL_PERMS = discord.Permissions.all()
MAX_EMBED_TEXT = 6000


def _collect_strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        parts: list[str] = []
        for item in value.values():
            parts.extend(_collect_strings(item))
        return parts
    if isinstance(value, (list, tuple)):
        parts = []
        for item in value:
            parts.extend(_collect_strings(item))
        return parts
    return []


@dataclass
class Message:
    id: int
    at: datetime.datetime
    channel_id: int
    user_id: int | None
    content: str
    embeds: list[dict[str, Any]]
    author_id: int
    kind: str
    deleted: bool = False

    @property
    def text(self) -> str:
        parts = [self.content] if self.content else []
        for embed in self.embeds:
            parts.extend(_collect_strings(embed))
        return "\n".join(parts)

    def shows(self, deal: Deal | int) -> bool:
        deal_id = deal if isinstance(deal, int) else deal.id
        return re.search(rf"(?<!\d){deal_id}(?!\d)", self.text) is not None


@dataclass
class _Fault:
    kind: str
    status: int
    code: int = 0
    message: str = ""
    user: int | None = None
    channel: int | None = None


def _user_payload(user_id: int, *, bot: bool = False) -> dict[str, Any]:
    return {
        "id": str(user_id),
        "username": f"user{user_id}",
        "discriminator": "0",
        "avatar": None,
        "global_name": None,
        "bot": bot,
        "system": False,
        "public_flags": 0,
        "flags": 0,
    }


def _member_permissions(admin: bool) -> discord.Permissions:
    return ALL_PERMS if admin else EVERYONE_PERMS


def _member_payload(user_id: int, *, admin: bool) -> dict[str, Any]:
    return {
        "user": _user_payload(user_id),
        "roles": [str(ADMIN_ROLE_ID)] if admin else [],
        "joined_at": "2026-01-01T00:00:00+00:00",
        "deaf": False,
        "mute": False,
        "flags": 0,
        "permissions": str(_member_permissions(admin).value),
    }


def _role_payload(role_id: int, name: str, permissions: int, position: int) -> dict[str, Any]:
    return {
        "id": str(role_id),
        "name": name,
        "permissions": str(permissions),
        "position": position,
        "color": 0,
        "colors": {"primary_color": 0, "secondary_color": None, "tertiary_color": None},
        "hoist": False,
        "managed": False,
        "mentionable": False,
        "flags": 0,
    }


def _channel_payload(channel_id: int) -> dict[str, Any]:
    names = {DEALS_CHANNEL_ID: "deals", GENERAL_CHANNEL_ID: "general"}
    position = 0 if channel_id == DEALS_CHANNEL_ID else 1
    return {
        "id": str(channel_id),
        "type": 0,
        "guild_id": str(GUILD_ID),
        "name": names.get(channel_id, f"channel{channel_id}"),
        "position": position,
        "permission_overwrites": [],
        "parent_id": None,
        "nsfw": False,
        "topic": None,
        "rate_limit_per_user": 0,
        "last_message_id": None,
        "flags": 0,
        "permissions": str(EVERYONE_PERMS.value),
    }


def _dm_channel_payload(user_id: int) -> dict[str, Any]:
    return {
        "id": str(DM_CHANNEL_BASE + user_id),
        "type": 1,
        "last_message_id": None,
        "recipients": [_user_payload(user_id)],
    }


def _validate_embed(embed: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    title = embed.get("title")
    if isinstance(title, str) and len(title) > 256:
        errors.append("title")
    description = embed.get("description")
    if isinstance(description, str) and len(description) > 4096:
        errors.append("description")
    footer = embed.get("footer")
    if isinstance(footer, dict):
        footer_text = footer.get("text")
        if isinstance(footer_text, str) and len(footer_text) > 2048:
            errors.append("footer")
    fields = embed.get("fields")
    if isinstance(fields, list):
        if len(fields) > 25:
            errors.append("fields")
        for field_data in fields:
            if not isinstance(field_data, dict):
                continue
            name = field_data.get("name")
            value = field_data.get("value")
            if not name or not isinstance(name, str):
                errors.append("field_name_empty")
            elif len(name) > 256:
                errors.append("field_name")
            if not value or not isinstance(value, str):
                errors.append("field_value_empty")
            elif len(value) > 1024:
                errors.append("field_value")
    return errors


def _embed_text_length(embed: dict[str, Any]) -> int:
    total = 0
    for key in ("title", "description"):
        value = embed.get(key)
        if isinstance(value, str):
            total += len(value)
    footer = embed.get("footer")
    if isinstance(footer, dict):
        text = footer.get("text")
        if isinstance(text, str):
            total += len(text)
    author = embed.get("author")
    if isinstance(author, dict):
        name = author.get("name")
        if isinstance(name, str):
            total += len(name)
    fields = embed.get("fields")
    if isinstance(fields, list):
        for field_data in fields:
            if not isinstance(field_data, dict):
                continue
            name = field_data.get("name")
            value = field_data.get("value")
            if isinstance(name, str):
                total += len(name)
            if isinstance(value, str):
                total += len(value)
    return total


class FakeDiscord:
    def __init__(self, sim: Sim) -> None:
        self.sim = sim
        self.messages: list[Message] = []
        self.refused: list[dict[str, Any]] = []
        self.fault_hits: list[str] = []
        self.commands: list[dict[str, Any]] = []
        self.guild_available = True
        self._faults: list[_Fault] = []
        self._crash: bool | None = None
        self._crash_after = 0
        self._last_snowflake_ms = -1
        self._snowflake_counter = 0
        self._nonces: dict[int, dict[str, tuple[int, datetime.datetime]]] = {}
        self._payloads: dict[int, dict[str, Any]] = {}
        self._deleted: set[int] = set()
        self._dm_channels: dict[int, int] = {}
        self._interaction_channels: dict[str, int] = {}
        self._original_messages: dict[str, int] = {}

    def bot_user_payload(self) -> dict[str, Any]:
        return _user_payload(BOT_USER_ID, bot=True)

    def app_payload(self) -> dict[str, Any]:
        return {
            "id": str(APPLICATION_ID),
            "name": "pepper",
            "description": "",
            "bot_public": True,
            "bot_require_code_grant": False,
            "icon": None,
            "verify_key": "x",
            "flags": 0,
            "owner": _user_payload(OWNER_USER_ID),
            "team": None,
            "summary": "",
            "rpc_origins": [],
            "tags": [],
            "redirect_uris": [],
            "approximate_guild_count": 1,
        }

    def guild_payload(self) -> dict[str, Any]:
        joined = "2026-01-01T00:00:00+00:00"
        # members intent is off, so Discord sends only the bot's own member
        members = [
            {
                "user": self.bot_user_payload(),
                "roles": [str(ADMIN_ROLE_ID)],
                "joined_at": joined,
                "deaf": False,
                "mute": False,
                "flags": 0,
            },
        ]
        return {
            "id": str(GUILD_ID),
            "name": "guild",
            "owner_id": "1",
            "member_count": 3,
            "unavailable": False,
            "roles": [
                _role_payload(GUILD_ID, "@everyone", EVERYONE_PERMS.value, 0),
                _role_payload(ADMIN_ROLE_ID, "admin", ADMIN_PERMS.value, 1),
            ],
            "channels": [
                _channel_payload(DEALS_CHANNEL_ID),
                _channel_payload(GENERAL_CHANNEL_ID),
            ],
            "members": members,
            "emojis": [],
            "features": [],
        }

    def ready_payload(self) -> dict[str, Any]:
        return {
            "user": self.bot_user_payload(),
            "guilds": [{"id": str(GUILD_ID), "unavailable": True}],
            "session_id": "session",
            "application": {"id": str(APPLICATION_ID), "flags": 0},
        }

    def restore_guild(self) -> None:
        self.guild_available = True
        bot = self.sim.bot
        if bot is not None:
            bot._connection.parse_guild_create(self.guild_payload())

    def fail(
        self,
        kind: str,
        status: int,
        code: int = 0,
        message: str = "",
        user: int | None = None,
        channel: int | None = None,
    ) -> None:
        self._faults.append(
            _Fault(
                kind=kind,
                status=status,
                code=code,
                message=message,
                user=user,
                channel=channel,
            )
        )

    def heal(self) -> None:
        self._faults.clear()

    def crash_on_send(self, *, accepted: bool, after: int = 0) -> None:
        self._crash = accepted
        self._crash_after = after

    def sent(
        self,
        *,
        user: Any = None,
        channel: Any = None,
    ) -> list[Message]:
        return [
            message
            for message in self.messages
            if message.kind == "send" and self._matches(message, user=user, channel=channel)
        ]

    def delivered(
        self,
        deal: Deal | int,
        *,
        user: Any = None,
        channel: Any = None,
    ) -> list[Message]:
        return [message for message in self.sent(user=user, channel=channel) if message.shows(deal)]

    def _matches(self, message: Message, *, user: Any, channel: Any) -> bool:
        if message.author_id != BOT_USER_ID:
            return False
        if user is not None:
            user_id = getattr(user, "id", user)
            if message.user_id != user_id:
                return False
        if channel is not None:
            channel_id = getattr(channel, "id", channel)
            if message.channel_id != channel_id:
                return False
        return True

    def register_interaction(self, token: str, channel_id: int) -> None:
        self._interaction_channels[token] = channel_id

    def gateway_message_payload(
        self, user_id: int, text: str, *, admin: bool, channel_id: int
    ) -> dict[str, Any]:
        now = self.sim.now
        message_id = self._new_snowflake(now)
        payload: dict[str, Any] = {
            "id": str(message_id),
            "channel_id": str(channel_id),
            "guild_id": str(GUILD_ID),
            "author": _user_payload(user_id),
            "member": _member_payload(user_id, admin=admin),
            "content": text,
            "timestamp": now.astimezone(datetime.timezone.utc).isoformat(),
            "edited_timestamp": None,
            "tts": False,
            "mention_everyone": False,
            "mentions": [],
            "mention_roles": [],
            "attachments": [],
            "embeds": [],
            "pinned": False,
            "type": 0,
            "flags": 0,
            "components": [],
        }
        self._payloads[message_id] = payload
        return payload

    def _new_snowflake(self, moment: datetime.datetime | None = None) -> int:
        now = self.sim.now if moment is None else moment
        ms = DISCORD_EPOCH_MS + _unix_ms(now)
        if ms > self._last_snowflake_ms:
            self._snowflake_counter = 0
        else:
            ms = max(ms, self._last_snowflake_ms)
            self._snowflake_counter += 1
        if self._snowflake_counter >= 4096:
            ms += 1
            self._snowflake_counter = 0
        self._last_snowflake_ms = ms
        return ((ms - DISCORD_EPOCH_MS) << 22) | self._snowflake_counter

    def _new_interaction_id(self) -> int:
        return self._new_snowflake()

    def _remember_nonce(
        self, channel_id: int, nonce: Any, message_id: int, at: datetime.datetime
    ) -> None:
        if nonce is None:
            return
        self._nonces.setdefault(channel_id, {})[str(nonce)] = (message_id, at)

    def _nonce_message_id(self, channel_id: int, nonce: Any, at: datetime.datetime) -> int | None:
        if nonce is None:
            return None
        entries = self._nonces.get(channel_id)
        if entries is None:
            return None
        key = str(nonce)
        entry = entries.get(key)
        if entry is None:
            return None
        message_id, sent_at = entry
        if at - sent_at > NONCE_WINDOW:
            return None
        return message_id

    def _fault_for(self, kind: str, *, user: int | None, channel: int | None) -> _Fault | None:
        for fault in reversed(self._faults):
            if fault.kind != kind:
                continue
            if fault.user is not None and fault.user != user:
                continue
            if fault.channel is not None and fault.channel != channel:
                continue
            return fault
        return None

    def _refuse(self, status: int, code: int, body: Any) -> None:
        self.refused.append(
            {
                "at": self.sim.now,
                "status": status,
                "code": code,
                "body": body,
            }
        )

    def _validate_message(self, body: dict[str, Any]) -> tuple[int, Any] | None:
        content = body.get("content")
        content_text = "" if content is None else str(content)
        embeds = body.get("embeds") or []
        errors: dict[str, Any] = {}
        if len(content_text) > 2000:
            errors["content"] = "must be 2000 or fewer in length"
        if not isinstance(embeds, list):
            embeds = []
        if len(embeds) > 10:
            errors["embeds"] = "must be 10 or fewer"
        total = 0
        for embed in embeds:
            if not isinstance(embed, dict):
                continue
            embed_errors = _validate_embed(embed)
            if embed_errors:
                errors["embed"] = embed_errors
            total += _embed_text_length(embed)
        if total > MAX_EMBED_TEXT:
            errors["embed_total"] = "must be 6000 or fewer in length"
        nonce = body.get("nonce")
        if nonce is not None and len(str(nonce)) > 25:
            errors["nonce"] = "must be 25 or fewer in length"
        if not content_text and not embeds:
            errors["message"] = "Cannot send an empty message"
        if not errors:
            return None
        return 400, {"code": 50035, "message": "Invalid Form Body", "errors": errors}

    def _message_payload(
        self,
        message_id: int,
        channel_id: int,
        body: dict[str, Any],
        at: datetime.datetime,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "id": str(message_id),
            "channel_id": str(channel_id),
            "author": self.bot_user_payload(),
            "content": body.get("content") or "",
            "timestamp": at.astimezone(datetime.timezone.utc).isoformat(),
            "edited_timestamp": None,
            "tts": False,
            "mention_everyone": False,
            "mentions": [],
            "mention_roles": [],
            "attachments": [],
            "embeds": list(body.get("embeds") or []),
            "pinned": False,
            "type": 0,
            "flags": int(body.get("flags") or 0),
            "components": [],
        }
        if "message_reference" in body:
            payload["message_reference"] = body["message_reference"]
        return payload

    def _create_message(
        self,
        channel_id: int,
        body: dict[str, Any],
        kind: str,
        user_id: int | None,
    ) -> Message:
        now = self.sim.now
        message_id = self._new_snowflake(now)
        embeds = list(body.get("embeds") or [])
        message = Message(
            id=message_id,
            at=now,
            channel_id=channel_id,
            user_id=user_id,
            content=str(body.get("content") or ""),
            embeds=embeds,
            author_id=BOT_USER_ID,
            kind=kind,
        )
        self.messages.append(message)
        self._payloads[message_id] = self._message_payload(message_id, channel_id, body, now)
        self._remember_nonce(channel_id, body.get("nonce"), message_id, now)
        return message

    async def _send_request(
        self,
        channel_id: int,
        body: dict[str, Any],
        kind: str,
        user_id: int | None,
    ) -> tuple[int, Any]:
        fault = self._fault_for("send", user=user_id, channel=channel_id)
        if fault is not None:
            self.fault_hits.append("send")
            self._refuse(fault.status, fault.code, body)
            return fault.status, {"code": fault.code, "message": fault.message}
        invalid = self._validate_message(body)
        if invalid is not None:
            status, payload = invalid
            self._refuse(status, int(payload["code"]), body)
            return status, payload
        if body.get("enforce_nonce"):
            repeated_id = self._nonce_message_id(channel_id, body.get("nonce"), self.sim.now)
            if repeated_id is not None:
                repeated = self._payloads.get(repeated_id)
                if repeated is not None:
                    return 200, repeated
        if self._crash is not None:
            if self._crash_after > 0:
                self._crash_after -= 1
            else:
                accepted = self._crash
                self._crash = None
                if accepted:
                    self._create_message(channel_id, body, kind, user_id)
                self.sim.crash()
                loop = asyncio.get_running_loop()
                await loop.create_future()
                return 0, None
        message = self._create_message(channel_id, body, kind, user_id)
        return 200, self._payloads[message.id]

    def _channel_info(self, channel_id: int) -> tuple[str, int | None] | None:
        if channel_id in (DEALS_CHANNEL_ID, GENERAL_CHANNEL_ID):
            return "guild", None
        if channel_id in self._dm_channels:
            return "dm", self._dm_channels[channel_id]
        return None

    def _update_payload(self, message_id: int, body: dict[str, Any]) -> tuple[int, Any]:
        existing = self._payloads.get(message_id)
        if existing is None or message_id in self._deleted:
            return 404, {"code": 10008, "message": "Unknown Message"}
        content = body.get("content", existing.get("content", ""))
        embeds = body.get("embeds", existing.get("embeds", []))
        check = self._validate_message({"content": content, "embeds": embeds})
        if check is not None:
            status, payload = check
            self._refuse(status, int(payload["code"]), body)
            return status, payload
        existing["content"] = content or ""
        existing["embeds"] = list(embeds or [])
        for message in self.messages:
            if message.id == message_id:
                message.content = str(content or "")
                message.embeds = list(embeds or [])
        return 200, existing

    async def dispatch(self, method: str, url: URL, body: Any) -> tuple[int, Any]:
        path = re.sub(r"^/api/v\d+", "", url.path)
        try:
            return await self._route(method, path, url, body)
        except Exception as exc:  # noqa: BLE001
            self.sim.faults.append(
                f"FakeDiscord error {method} {path}: {type(exc).__name__}: {exc}"
            )
            return 500, {"code": 0, "message": "fake discord error"}

    def _unknown(self, method: str, path: str) -> tuple[int, Any]:
        self.sim.faults.append(f"unknown Discord route: {method} {path}")
        return 404, {"code": 0, "message": f"unknown route {method} {path}"}

    async def _route(self, method: str, path: str, url: URL, body: Any) -> tuple[int, Any]:
        if method == "GET" and path == "/users/@me":
            return 200, self.bot_user_payload()
        if method == "GET" and path == "/oauth2/applications/@me":
            return 200, self.app_payload()
        if method == "POST" and path == "/users/@me/channels":
            return self._open_dm(body or {})
        if method == "GET" and path.startswith("/users/"):
            return self._get_user(path)
        if method == "PUT" and path.startswith("/applications/") and path.endswith("/commands"):
            return self._sync_commands(body)
        if path.startswith("/interactions/"):
            return await self._interaction_route(method, path, body or {})
        if path.startswith("/webhooks/"):
            return await self._webhook_route(method, path, url, body or {})
        if path.startswith("/channels/"):
            return await self._channel_route(method, path, url, body or {})
        return self._unknown(method, path)

    def _open_dm(self, body: dict[str, Any]) -> tuple[int, Any]:
        recipient = int(body.get("recipient_id", 0))
        fault = self._fault_for("open_dm", user=recipient, channel=None)
        if fault is not None:
            self.fault_hits.append("open_dm")
            return fault.status, {"code": fault.code, "message": fault.message}
        channel_id = DM_CHANNEL_BASE + recipient
        self._dm_channels[channel_id] = recipient
        return 200, _dm_channel_payload(recipient)

    def _get_user(self, path: str) -> tuple[int, Any]:
        raw = path[len("/users/") :]
        try:
            user_id = int(raw)
        except ValueError:
            return self._unknown("GET", path)
        fault = self._fault_for("fetch_user", user=user_id, channel=None)
        if fault is not None:
            self.fault_hits.append("fetch_user")
            return fault.status, {"code": fault.code, "message": fault.message}
        return 200, _user_payload(user_id)

    def _sync_commands(self, body: Any) -> tuple[int, Any]:
        if not isinstance(body, list):
            return 400, {"code": 50035, "message": "Invalid Form Body"}
        commands: list[dict[str, Any]] = []
        for index, command in enumerate(body):
            if not isinstance(command, dict):
                continue
            item = dict(command)
            item["id"] = str(5000 + index)
            item["application_id"] = str(APPLICATION_ID)
            item["version"] = "1"
            commands.append(item)
        self.commands = commands
        return 200, commands

    async def _interaction_route(
        self, method: str, path: str, body: dict[str, Any]
    ) -> tuple[int, Any]:
        parts = path.strip("/").split("/")
        if method != "POST" or len(parts) != 4 or parts[3] != "callback":
            return self._unknown(method, path)
        interaction_id = parts[1]
        token = parts[2]
        kind = body.get("type")
        data = body.get("data") or {}
        channel_id = self._interaction_channels.get(token, DEALS_CHANNEL_ID)
        if kind == 4:
            status, payload = await self._send_request(channel_id, data, "interaction", None)
            if status != 200:
                return status, payload
            message_id = int(payload["id"])
            self._original_messages[token] = message_id
            ephemeral = bool(int(data.get("flags") or 0) & 64)
            return 200, {
                "interaction": {
                    "id": interaction_id,
                    "type": 2,
                    "response_message_id": str(message_id),
                    "response_message_ephemeral": ephemeral,
                },
                "resource": {"type": 4, "message": payload},
            }
        if kind == 5:
            ephemeral = bool(int(data.get("flags") or 0) & 64)
            return 200, {
                "interaction": {
                    "id": interaction_id,
                    "type": 2,
                    "response_message_loading": True,
                    "response_message_ephemeral": ephemeral,
                }
            }
        if kind in (6, 7):
            return 200, {"interaction": {"id": interaction_id, "type": 2}}
        return 204, None

    async def _webhook_route(
        self, method: str, path: str, url: URL, body: dict[str, Any]
    ) -> tuple[int, Any]:
        parts = path.strip("/").split("/")
        if len(parts) == 3 and method == "POST":
            token = parts[2]
            channel_id = self._interaction_channels.get(token, DEALS_CHANNEL_ID)
            return await self._send_request(channel_id, body, "interaction", None)
        if len(parts) == 5 and parts[3] == "messages":
            token = parts[2]
            raw_message_id = parts[4]
            if raw_message_id == "@original":
                return self._original_route(method, token, body)
            try:
                message_id = int(raw_message_id)
            except ValueError:
                return self._unknown(method, path)
            return self._message_by_id_route(method, message_id, body)
        return self._unknown(method, path)

    def _original_route(self, method: str, token: str, body: dict[str, Any]) -> tuple[int, Any]:
        message_id = self._original_messages.get(token)
        if method == "GET":
            if message_id is None:
                return 404, {"code": 10008, "message": "Unknown Message"}
            payload = self._payloads.get(message_id)
            if payload is None or message_id in self._deleted:
                return 404, {"code": 10008, "message": "Unknown Message"}
            return 200, payload
        if method == "PATCH":
            if message_id is None:
                channel_id = self._interaction_channels.get(token, DEALS_CHANNEL_ID)
                invalid = self._validate_message(body)
                if invalid is not None:
                    status, payload = invalid
                    self._refuse(status, int(payload["code"]), body)
                    return status, payload
                message = self._create_message(channel_id, body, "interaction", None)
                self._original_messages[token] = message.id
                return 200, self._payloads[message.id]
            return self._update_payload(message_id, body)
        if method == "DELETE":
            if message_id is None:
                return 404, {"code": 10008, "message": "Unknown Message"}
            if message_id in self._deleted:
                return 404, {"code": 10008, "message": "Unknown Message"}
            self._mark_deleted(message_id)
            return 204, None
        return self._unknown(method, f"/webhooks/{token}/messages/@original")

    def _message_by_id_route(
        self, method: str, message_id: int, body: dict[str, Any]
    ) -> tuple[int, Any]:
        if method == "GET":
            payload = self._payloads.get(message_id)
            if payload is None or message_id in self._deleted:
                return 404, {"code": 10008, "message": "Unknown Message"}
            return 200, payload
        if method == "PATCH":
            return self._update_payload(message_id, body)
        if method == "DELETE":
            if message_id not in self._payloads or message_id in self._deleted:
                return 404, {"code": 10008, "message": "Unknown Message"}
            self._mark_deleted(message_id)
            return 204, None
        return self._unknown(method, f"/webhooks/messages/{message_id}")

    def _mark_deleted(self, message_id: int) -> None:
        self._deleted.add(message_id)
        for message in self.messages:
            if message.id == message_id:
                message.deleted = True

    async def _channel_route(
        self, method: str, path: str, url: URL, body: dict[str, Any]
    ) -> tuple[int, Any]:
        parts = path.strip("/").split("/")
        if len(parts) < 2:
            return self._unknown(method, path)
        try:
            channel_id = int(parts[1])
        except ValueError:
            return self._unknown(method, path)
        if len(parts) == 2 and method == "GET":
            fault = self._fault_for("fetch_channel", user=None, channel=channel_id)
            if fault is not None:
                self.fault_hits.append("fetch_channel")
                return fault.status, {"code": fault.code, "message": fault.message}
            info = self._channel_info(channel_id)
            if info is None:
                return 404, {"code": 10003, "message": "Unknown Channel"}
            if info[0] == "dm":
                return 200, _dm_channel_payload(info[1] or 0)
            return 200, _channel_payload(channel_id)
        if len(parts) == 3 and parts[2] == "messages":
            if method == "GET":
                return self._message_history(channel_id, url)
            if method == "POST":
                info = self._channel_info(channel_id)
                if info is None:
                    self._refuse(404, 10003, body)
                    return 404, {"code": 10003, "message": "Unknown Channel"}
                kind = "reply" if body.get("message_reference") else "send"
                user_id = info[1] if info[0] == "dm" else None
                return await self._send_request(channel_id, body, kind, user_id)
        if len(parts) == 4 and parts[2] == "messages":
            if parts[3] == "bulk-delete" and method == "POST":
                ids = body.get("messages") or []
                for raw in ids:
                    self._mark_deleted(int(raw))
                return 204, None
            try:
                message_id = int(parts[3])
            except ValueError:
                return self._unknown(method, path)
            if method == "DELETE":
                if message_id not in self._payloads or message_id in self._deleted:
                    return 404, {"code": 10008, "message": "Unknown Message"}
                self._mark_deleted(message_id)
                return 204, None
            if method == "PATCH":
                return self._update_payload(message_id, body)
        return self._unknown(method, path)

    def _message_history(self, channel_id: int, url: URL) -> tuple[int, Any]:
        info = self._channel_info(channel_id)
        if info is None:
            return 404, {"code": 10003, "message": "Unknown Channel"}
        fault = self._fault_for("history", user=info[1], channel=channel_id)
        if fault is not None:
            self.fault_hits.append("history")
            return fault.status, {"code": fault.code, "message": fault.message}
        messages = [
            payload
            for message_id, payload in self._payloads.items()
            if int(payload["channel_id"]) == channel_id and message_id not in self._deleted
        ]
        before = url.query.get("before")
        if before is not None:
            try:
                before_id = int(before)
            except ValueError:
                before_id = None
            if before_id is not None:
                messages = [m for m in messages if int(m["id"]) < before_id]
        after = url.query.get("after")
        after_id: int | None = None
        if after is not None:
            try:
                after_id = int(after)
            except ValueError:
                after_id = None
            if after_id is not None:
                messages = [m for m in messages if int(m["id"]) > after_id]
        raw_limit = url.query.get("limit")
        limit = 50
        if raw_limit is not None:
            try:
                limit = max(1, min(100, int(raw_limit)))
            except ValueError:
                limit = 50
        messages.sort(key=lambda m: int(m["id"]))
        if after_id is not None:
            return 200, list(reversed(messages[:limit]))
        messages.reverse()
        return 200, messages[:limit]
