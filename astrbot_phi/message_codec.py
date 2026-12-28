"""Message conversion between AstrBot events/components and phi-plugin IPC payloads."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


def _safe_str(value: Any) -> str:
    return "" if value is None else str(value)


def _extract_raw_text_and_ats(event: Any, self_id: str) -> tuple[str, list[str]]:
    at_targets: list[str] = []
    plain_parts: list[str] = []

    messages: list[Any] = []
    if hasattr(event, "get_messages") and callable(event.get_messages):
        try:
            messages = list(event.get_messages() or [])
        except Exception:
            messages = []
    elif getattr(event, "message_obj", None) is not None:
        messages = list(getattr(event.message_obj, "message", None) or [])

    for comp in messages:
        cls_name = type(comp).__name__
        if cls_name == "At" or hasattr(comp, "qq"):
            qq = _safe_str(getattr(comp, "qq", None) or getattr(comp, "user_id", None))
            if qq and qq != "all" and qq != self_id:
                at_targets.append(qq)
        elif cls_name == "Plain" or hasattr(comp, "text"):
            text = getattr(comp, "text", None)
            if isinstance(text, str):
                plain_parts.append(text)

    stripped = _safe_str(getattr(event, "message_str", ""))
    msg_obj = getattr(event, "message_obj", None)
    obj_str = _safe_str(getattr(msg_obj, "message_str", "")) if msg_obj is not None else ""
    joined_plain = "".join(plain_parts)

    # Prefer the most complete raw text before AstrBot's wake_prefix stripping.
    candidates = [obj_str, joined_plain, stripped]
    raw_msg = stripped
    for candidate in candidates:
        if candidate and candidate.lstrip().startswith(("/", "#", "杠", "刚", "钢", "纲")):
            raw_msg = candidate
            break
    else:
        raw_msg = max(candidates, key=len) if any(candidates) else ""

    return raw_msg, at_targets


def _detect_group_admin(event: Any, is_master: bool) -> tuple[bool, str]:
    if is_master:
        return True, "owner"
    msg_obj = getattr(event, "message_obj", None)
    raw = getattr(msg_obj, "raw_message", None) if msg_obj is not None else None
    role = ""
    if isinstance(raw, dict):
        sender = raw.get("sender")
        if isinstance(sender, dict):
            role = _safe_str(sender.get("role")).lower()
    elif raw is not None:
        sender = getattr(raw, "sender", None)
        if isinstance(sender, dict):
            role = _safe_str(sender.get("role")).lower()
        elif sender is not None:
            role = _safe_str(getattr(sender, "role", "")).lower()

    if not role and msg_obj is not None:
        sender = getattr(msg_obj, "sender", None)
        if sender is not None:
            role = _safe_str(getattr(sender, "role", "")).lower()

    return role in {"owner", "admin", "administrator"}, role or "member"


def extract_event_payload(event: Any, event_id: str) -> dict[str, Any]:
    """Serialize an AstrMessageEvent into a Node-friendly JSON payload."""
    user_id = _safe_str(event.get_sender_id() if hasattr(event, "get_sender_id") else "")
    sender_name = _safe_str(event.get_sender_name() if hasattr(event, "get_sender_name") else user_id) or user_id
    group_id = _safe_str(event.get_group_id() if hasattr(event, "get_group_id") else "")
    if hasattr(event, "is_private_chat"):
        is_private = bool(event.is_private_chat())
    else:
        is_private = not bool(group_id)

    platform = _safe_str(event.get_platform_name() if hasattr(event, "get_platform_name") else "astrbot") or "astrbot"
    platform_id = _safe_str(event.get_platform_id() if hasattr(event, "get_platform_id") else "")
    self_id = _safe_str(event.get_self_id() if hasattr(event, "get_self_id") else "")
    is_master = bool(event.is_admin()) if hasattr(event, "is_admin") else False
    is_admin, sender_role = _detect_group_admin(event, is_master)

    msg_obj = getattr(event, "message_obj", None)
    message_id = _safe_str(getattr(msg_obj, "message_id", "")) if msg_obj is not None else ""
    stripped_msg = _safe_str(getattr(event, "message_str", ""))
    raw_msg, at_targets = _extract_raw_text_and_ats(event, self_id)
    is_wake = bool(
        getattr(event, "is_wake", False)
        or getattr(event, "is_at_or_wake_command", False)
    )
    unified_msg_origin = _safe_str(getattr(event, "unified_msg_origin", ""))

    return {
        "eventId": event_id,
        "unifiedMsgOrigin": unified_msg_origin,
        "platform": platform,
        "platformId": platform_id,
        "userId": user_id,
        "senderName": sender_name,
        "senderRole": sender_role,
        "groupId": "" if is_private else group_id,
        "selfId": self_id,
        "isPrivate": is_private,
        "isGroup": not is_private and bool(group_id),
        "isMaster": is_master,
        "isAdmin": is_admin,
        "messageId": message_id,
        "rawMsg": raw_msg,
        "msg": raw_msg or stripped_msg,
        "strippedMsg": stripped_msg,
        "isWake": is_wake,
        "atTargets": at_targets,
    }


def _make_at_component(comp_mod: Any, user_id: str) -> Any:
    at_cls = getattr(comp_mod, "At", None)
    if at_cls is None:
        return comp_mod.Plain(f"@{user_id} ")
    try:
        return at_cls(qq=user_id)
    except TypeError:
        try:
            return at_cls(user_id=user_id)
        except TypeError:
            return comp_mod.Plain(f"@{user_id} ")


def _make_reply_component(comp_mod: Any, message_id: str) -> Any | None:
    reply_cls = getattr(comp_mod, "Reply", None)
    if reply_cls is None or not message_id:
        return None
    try:
        return reply_cls(id=message_id)
    except TypeError:
        try:
            return reply_cls(message_id=message_id)
        except TypeError:
            return None


def _make_file_component(comp_mod: Any, file_path: str, filename: str) -> Any:
    file_cls = getattr(comp_mod, "File", None)
    if file_cls is None:
        return comp_mod.Plain(f"[文件: {filename}] ({file_path})")
    try:
        return file_cls(file=file_path, name=filename)
    except TypeError:
        try:
            return file_cls(name=filename, url=file_path)
        except TypeError:
            return comp_mod.Plain(f"[文件: {filename}] ({file_path})")


def _is_qq_official_platform(platform: str) -> bool:
    normalized = (platform or "").strip().lower()
    return normalized.startswith("qq_official") or normalized.startswith("qqofficial") or normalized == "qq-official"


def build_message_chain(
    segments: list[dict[str, Any]],
    *,
    quote_message_id: str = "",
    platform: str = "",
    sender_id: str = "",
    sender_name: str = "",
    comp_mod: Any = None,
    message_chain_cls: Any = None,
) -> tuple[Any, list[str]]:
    """Build an AstrBot MessageChain from serialized Node outbound segments.

    Returns `(message_chain, temp_files_to_delete_after_send)`.
    """
    if comp_mod is None:
        import astrbot.api.message_components as comp_mod  # type: ignore[import-not-found]
    if message_chain_cls is None:
        from astrbot.api.event import MessageChain as message_chain_cls  # type: ignore[import-not-found]

    chain: list[Any] = []
    temp_files: list[str] = []
    skip_qq_official_at = _is_qq_official_platform(platform)
    just_skipped_at = False

    if quote_message_id:
        reply_comp = _make_reply_component(comp_mod, quote_message_id)
        if reply_comp is not None:
            chain.append(reply_comp)

    for seg in segments or []:
        if not isinstance(seg, dict):
            continue
        seg_type = seg.get("type")
        if seg_type == "text":
            text = _safe_str(seg.get("text"))
            if just_skipped_at and text.startswith(" "):
                text = text[1:]
            just_skipped_at = False
            if text:
                if chain and isinstance(chain[-1], comp_mod.Plain) and hasattr(chain[-1], "text"):
                    chain[-1] = comp_mod.Plain(chain[-1].text + text)
                else:
                    chain.append(comp_mod.Plain(text))
        elif seg_type == "at":
            uid = _safe_str(seg.get("userId"))
            if not uid:
                continue
            if skip_qq_official_at:
                # AstrBot's qq_official adapter serializes Comp.At into literal
                # `<qqbot-at-user id="..." />`, which QQ Official Group Bot does not
                # parse in plain/media messages (msg_type 0/7). Suppress self-at
                # completely and avoid emitting broken XML tags for other mentions.
                just_skipped_at = True
                if uid != sender_id and sender_name and uid == sender_name:
                    chain.append(comp_mod.Plain(f"@{sender_name} "))
                    just_skipped_at = False
                continue
            just_skipped_at = False
            chain.append(_make_at_component(comp_mod, uid))
        elif seg_type == "image":
            just_skipped_at = False
            img_path = _safe_str(seg.get("path"))
            img_url = _safe_str(seg.get("url"))
            img_b64 = _safe_str(seg.get("base64"))
            if img_path and os.path.exists(img_path):
                chain.append(comp_mod.Image.fromFileSystem(img_path))
                if seg.get("temp"):
                    temp_files.append(img_path)
            elif img_url:
                chain.append(comp_mod.Image.fromURL(img_url))
            elif img_b64:
                if hasattr(comp_mod.Image, "fromBase64"):
                    chain.append(comp_mod.Image.fromBase64(img_b64))
        elif seg_type == "file":
            just_skipped_at = False
            file_path = _safe_str(seg.get("path"))
            filename = _safe_str(seg.get("filename")) or (os.path.basename(file_path) if file_path else "file")
            if file_path:
                chain.append(_make_file_component(comp_mod, file_path, filename))
                if seg.get("temp"):
                    temp_files.append(file_path)

    return message_chain_cls(chain), temp_files


class SessionOriginStore:
    """Remembers AstrBot unified_msg_origin values for proactive chat & private sends."""

    def __init__(self, file_path: Path):
        self.file_path = file_path
        self.data: dict[str, str] = {}
        self._load()

    def _load(self) -> None:
        if not self.file_path.exists():
            return
        try:
            loaded = json.loads(self.file_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                self.data = {str(k): str(v) for k, v in loaded.items() if v}
        except Exception:
            self.data = {}

    def _save(self) -> None:
        try:
            self.file_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.file_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.file_path)
        except Exception:
            pass

    def record(self, payload: dict[str, Any]) -> None:
        umo = _safe_str(payload.get("unifiedMsgOrigin"))
        if not umo:
            return
        platform = _safe_str(payload.get("platform"))
        user_id = _safe_str(payload.get("userId"))
        group_id = _safe_str(payload.get("groupId"))
        is_private = bool(payload.get("isPrivate"))

        changed = False
        updates: dict[str, str] = {}
        if is_private and user_id:
            updates[f"private:{user_id}"] = umo
            if platform:
                updates[f"private:{platform}:{user_id}"] = umo
        elif group_id:
            updates[f"group:{group_id}"] = umo
            if platform:
                updates[f"group:{platform}:{group_id}"] = umo
        if platform and payload.get("platformId"):
            updates[f"platform_id:{platform}"] = _safe_str(payload.get("platformId"))

        for key, value in updates.items():
            if self.data.get(key) != value:
                self.data[key] = value
                changed = True
        if changed:
            self._save()

    def resolve_private(self, user_id: str, platform: str = "") -> str:
        if platform:
            found = self.data.get(f"private:{platform}:{user_id}")
            if found:
                return found
        found = self.data.get(f"private:{user_id}")
        if found:
            return found
        # Fallback: construct AstrBot's standard UMO `<platform_id>:FriendMessage:<user_id>`
        # when we have previously seen the platform_id.
        if platform:
            plat_id = self.data.get(f"platform_id:{platform}") or platform
            return f"{plat_id}:FriendMessage:{user_id}"
        for key, value in self.data.items():
            if key.startswith("platform_id:") and value:
                return f"{value}:FriendMessage:{user_id}"
        return ""

    def resolve_target(self, target: dict[str, Any]) -> str:
        scene = _safe_str(target.get("scene"))
        platform = _safe_str(target.get("platform"))
        chat_id = _safe_str(target.get("chatId") or target.get("guildId"))
        user_id = _safe_str(target.get("userId"))

        if scene == "private":
            return self.resolve_private(user_id or chat_id, platform)
        if chat_id:
            if platform:
                found = self.data.get(f"group:{platform}:{chat_id}")
                if found:
                    return found
            found = self.data.get(f"group:{chat_id}")
            if found:
                return found
            if platform:
                plat_id = self.data.get(f"platform_id:{platform}") or platform
                return f"{plat_id}:GroupMessage:{chat_id}"
        return ""
