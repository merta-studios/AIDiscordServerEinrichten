"""Voice-Verbindungen und Soundboard-Wiedergabe des Bots."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import discord

from ...util import ApiError, as_id, sf
from ..channel_ops import resolve_channel_by_ref
from ..context import Ctx, guard
from ..registry import route


VOICE_CHANNEL_TYPES = (discord.VoiceChannel, discord.StageChannel)


def _voice_client(ctx: Ctx) -> Optional[discord.VoiceClient]:
    return next(
        (vc for vc in getattr(ctx.client, "voice_clients", [])
         if getattr(getattr(vc, "guild", None), "id", None) == ctx.guild.id),
        None,
    )


def _sound_field(sound: Any, key: str, default: Any = None) -> Any:
    return sound.get(key, default) if isinstance(sound, dict) else getattr(sound, key, default)


def _sound_data(sound: Any, *, source_guild_id: Optional[int]) -> Dict[str, Any]:
    emoji = _sound_field(sound, "emoji")
    emoji_id = _sound_field(emoji, "id") if emoji else _sound_field(sound, "emoji_id")
    emoji_name = _sound_field(emoji, "name") if emoji else _sound_field(sound, "emoji_name")
    return {
        "id": sf(_sound_field(sound, "id", _sound_field(sound, "sound_id"))),
        "name": _sound_field(sound, "name"),
        "volume": _sound_field(sound, "volume"),
        "available": _sound_field(sound, "available", True),
        "emoji": {"id": sf(emoji_id), "name": emoji_name} if emoji_id or emoji_name else None,
        "source_guild_id": sf(source_guild_id),
        "is_default": source_guild_id is None,
    }


def _bot_channel_permissions(ctx: Ctx, channel: Any) -> discord.Permissions:
    me = ctx.guild.me
    if me is None:
        raise ApiError.unavailable(
            "Der Bot-Mitgliedsstatus ist für diesen Server noch nicht geladen.",
            hint="Kurz warten und erneut versuchen.", code="BOT_MEMBER_UNAVAILABLE",
        )
    return channel.permissions_for(me)


@route(
    "GET", "/api/v1/voice", scope="read", tags=("voice",),
    summary="Voice-Verbindung des Bots und Voice-Kanäle anzeigen",
    response="Aktuelle Bot-Verbindung sowie Voice- und Stage-Kanäle.",
)
async def voice_status(ctx: Ctx) -> Dict[str, Any]:
    guild = ctx.guild
    vc = _voice_client(ctx)
    channel = getattr(vc, "channel", None) if vc else None
    channels = sorted(
        list(guild.voice_channels) + list(getattr(guild, "stage_channels", [])),
        key=lambda item: (getattr(item, "position", 0), item.name.lower()),
    )
    return {
        "connected": bool(vc and getattr(vc, "is_connected", lambda: True)()),
        "channel": {"id": sf(channel.id), "name": channel.name,
                    "type": "stage" if isinstance(channel, discord.StageChannel) else "voice"}
                   if channel else None,
        "channels": [{"id": sf(item.id), "name": item.name,
                      "type": "stage" if isinstance(item, discord.StageChannel) else "voice",
                      "user_limit": getattr(item, "user_limit", 0),
                      "members": len(getattr(item, "members", []))}
                     for item in channels],
    }


@route(
    "POST", "/api/v1/voice/join", scope="write", tags=("voice",),
    summary="Bot einem Voice- oder Stage-Kanal beitreten lassen",
    body={"channel": "Kanal-ID, <#ID> oder eindeutiger Name (Pflicht)",
          "self_deaf": "bool (Standard false)", "self_mute": "bool (Standard false)"},
    response="Status und Zielkanal der Voice-Verbindung.",
    examples=[{"body": {"channel": "123456789012345678"}}],
)
async def join_voice(ctx: Ctx) -> Dict[str, Any]:
    data = await ctx.body()
    if data.get("channel") is None:
        raise ApiError.bad_request("'channel' fehlt.", hint="GET /api/v1/voice zeigt Voice-Kanäle und IDs.")
    channel = resolve_channel_by_ref(
        ctx.guild, data["channel"], field="channel", kinds=VOICE_CHANNEL_TYPES,
    )
    permissions = _bot_channel_permissions(ctx, channel)
    if not permissions.view_channel or not permissions.connect:
        raise ApiError.forbidden(
            f"Der Bot darf '{channel.name}' nicht betreten.",
            hint="Dem Bot im Kanal die Rechte 'View Channel' und 'Connect' geben.",
            code="VOICE_CONNECT_FORBIDDEN",
        )
    self_deaf = data.get("self_deaf", False)
    self_mute = data.get("self_mute", False)
    if not isinstance(self_deaf, bool) or not isinstance(self_mute, bool):
        raise ApiError.bad_request("'self_deaf' und 'self_mute' müssen boolesche Werte sein.")

    vc = _voice_client(ctx)
    reused_connection = bool(vc and getattr(vc, "is_connected", lambda: True)())
    try:
        if reused_connection and vc:
            await guard(vc.move_to(channel), action=f"Voice-Kanal '{channel.name}' wechseln")
        else:
            await guard(channel.connect(self_deaf=self_deaf, self_mute=self_mute, timeout=30),
                        action=f"Voice-Kanal '{channel.name}' beitreten",
                        hint="Prüfe 'View Channel' und 'Connect'. Für Voice-Unterstützung muss PyNaCl "
                             "installiert sein (requirements.txt: discord.py[voice]).")
    except RuntimeError as exc:
        if "nacl" in str(exc).lower() or "voice" in str(exc).lower():
            raise ApiError.unavailable(
                "Voice-Verbindungen sind in dieser Installation nicht verfügbar.",
                hint="discord.py[voice] (enthält PyNaCl) installieren und den Bot neu starten.",
                code="VOICE_DEPENDENCY_MISSING",
            ) from exc
        raise
    current = _voice_client(ctx)
    return {"connected": True, "channel": {"id": sf(channel.id), "name": channel.name},
            "reused_connection": reused_connection,
            "self_deaf": self_deaf, "self_mute": self_mute,
            "voice_client": bool(current)}


@route(
    "POST", "/api/v1/voice/leave", scope="write", tags=("voice",),
    summary="Bot aus seinem Voice-Kanal trennen",
    response="Ob eine bestehende Verbindung getrennt wurde.",
)
async def leave_voice(ctx: Ctx) -> Dict[str, Any]:
    vc = _voice_client(ctx)
    if not vc:
        return {"disconnected": False, "message": "Der Bot war in keinem Voice-Kanal."}
    channel = getattr(vc, "channel", None)
    await guard(vc.disconnect(force=True), action="Voice-Verbindung trennen")
    return {"disconnected": True,
            "channel": {"id": sf(channel.id), "name": channel.name} if channel else None}


@route(
    "GET", "/api/v1/soundboard/sounds", scope="read", tags=("voice", "soundboard"),
    summary="Server- und Standard-Soundboard-Sounds auflisten",
    response="Sounds mit ID, Quelle, Name und Verfügbarkeit.",
)
async def list_soundboard_sounds(ctx: Ctx) -> Dict[str, Any]:
    guild = ctx.guild
    custom = [_sound_data(sound, source_guild_id=guild.id)
              for sound in getattr(guild, "soundboard_sounds", [])]
    defaults_raw = await guard(
        ctx.client.fetch_soundboard_default_sounds(),
        action="Standard-Soundboard-Sounds laden",
    )
    defaults = [_sound_data(sound, source_guild_id=None) for sound in (defaults_raw or [])]
    return {"count": len(custom) + len(defaults), "guild_sounds": custom,
            "default_sounds": defaults,
            "note": "Zum Abspielen sound_id an POST /api/v1/soundboard/play senden. "
                    "Der Bot muss dem Voice-Kanal bereits beigetreten sein."}


@route(
    "POST", "/api/v1/soundboard/play", scope="write", tags=("voice", "soundboard"),
    summary="Soundboard-Sound im Voice-Kanal des Bots abspielen",
    body={"sound_id": "Sound-ID aus GET /api/v1/soundboard/sounds (Pflicht)",
          "source_guild_id": "Server-ID bei Server-Sounds; für Standard-Sounds weglassen"},
    response="Bestätigung der angeforderten Soundboard-Wiedergabe.",
    examples=[{"body": {"sound_id": "123456789012345678"}}],
)
async def play_soundboard_sound(ctx: Ctx) -> Dict[str, Any]:
    data = await ctx.body()
    sound_id = as_id(data.get("sound_id"), field="sound_id")
    vc = _voice_client(ctx)
    if not vc or not getattr(vc, "is_connected", lambda: True)():
        raise ApiError.conflict(
            "Der Bot ist mit keinem Voice-Kanal verbunden.",
            hint="Zuerst POST /api/v1/voice/join ausführen.", code="VOICE_NOT_CONNECTED",
        )
    channel = getattr(vc, "channel", None)
    if channel is None:
        raise ApiError.conflict("Der verbundene Voice-Kanal ist nicht verfügbar.", code="VOICE_CHANNEL_UNAVAILABLE")
    permissions = _bot_channel_permissions(ctx, channel)
    if not getattr(permissions, "speak", False) or not getattr(permissions, "use_soundboard", False):
        raise ApiError.forbidden(
            "Dem Bot fehlen im Voice-Kanal 'Speak' und/oder 'Use Soundboard'.",
            hint="Dem Bot im Kanal 'Speak' und 'Use Soundboard' erlauben. Für Sounds anderer Server "
                 "zusätzlich 'Use External Sounds' erlauben.", code="SOUNDBOARD_PERMISSION_MISSING",
        )

    supplied_source = as_id(data.get("source_guild_id"), field="source_guild_id", required=False)
    guild_sound = next((sound for sound in getattr(ctx.guild, "soundboard_sounds", [])
                        if int(sound.id) == sound_id), None)
    playback_sound: Any = None
    if supplied_source is not None:
        source_guild_id = supplied_source
        if supplied_source != ctx.guild.id and not getattr(permissions, "use_external_sounds", False):
            raise ApiError.forbidden(
                "Dem Bot fehlt 'Use External Sounds' für einen Sound aus einem anderen Server.",
                code="EXTERNAL_SOUND_PERMISSION_MISSING",
            )
        if supplied_source == ctx.guild.id and guild_sound is not None:
            if not getattr(guild_sound, "available", True):
                raise ApiError.conflict("Dieser Server-Sound ist aktuell nicht verfügbar.", code="SOUND_UNAVAILABLE")
            playback_sound = guild_sound
        elif supplied_source != ctx.guild.id:
            source_guild = ctx.client.get_guild(supplied_source)
            playback_sound = next((sound for sound in getattr(source_guild, "soundboard_sounds", [])
                                   if int(sound.id) == sound_id), None) if source_guild else None
    elif guild_sound is not None:
        source_guild_id = ctx.guild.id
        if not getattr(guild_sound, "available", True):
            raise ApiError.conflict("Dieser Server-Sound ist aktuell nicht verfügbar.", code="SOUND_UNAVAILABLE")
        playback_sound = guild_sound
    else:
        source_guild_id = None
        defaults = await guard(ctx.client.fetch_soundboard_default_sounds(),
                               action="Standard-Soundboard-Sounds laden")
        playback_sound = next((sound for sound in (defaults or []) if int(sound.id) == sound_id), None)
        if playback_sound is None:
            raise ApiError.not_found(
                f"Soundboard-Sound {sound_id} wurde nicht gefunden.",
                hint="GET /api/v1/soundboard/sounds zeigt die verfügbaren Sound-IDs.",
                code="SOUNDBOARD_SOUND_NOT_FOUND",
            )

    if playback_sound is not None:
        await guard(channel.send_sound(playback_sound), action="Soundboard-Sound abspielen")
    else:
        # Falls der Quellserver nicht im Bot-Cache liegt, nutzt Discords REST-Aufruf die Source-ID.
        await guard(
            ctx.client.http.send_soundboard_sound(
                channel.id, sound_id=sound_id, source_guild_id=source_guild_id,
            ),
            action="Soundboard-Sound abspielen",
        )
    return {"played": True, "sound_id": sf(sound_id), "source_guild_id": sf(source_guild_id),
            "channel": {"id": sf(channel.id), "name": channel.name}}
