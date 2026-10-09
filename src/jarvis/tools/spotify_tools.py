"""Spotify tools (Premium)."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from jarvis.integrations.spotify import SpotifyService
from jarvis.tools.base import RiskLevel, Tool, ToolContext, ToolInput, ToolResult
from jarvis.tools.registry import ToolRegistry


class NoInput(ToolInput):
    pass


class PlayInput(ToolInput):
    query: str = Field(min_length=1, max_length=200, description="What to play, e.g. 'Bohemian Rhapsody Queen'.")
    kind: Literal["track", "playlist", "album", "artist"] = "track"


class ControlInput(ToolInput):
    action: Literal["pause", "resume", "next", "previous", "volume", "shuffle_on", "shuffle_off"]
    volume: int | None = Field(default=None, ge=0, le=100, description="Only for action=volume (0-100).")


def register_spotify_tools(registry: ToolRegistry, spotify: SpotifyService) -> None:
    def _now(inp: NoInput, ctx: ToolContext) -> ToolResult:
        info = spotify.now_playing()
        if not info:
            return ToolResult.success("Nothing is playing.")
        state = "sonando" if info["playing"] else "en pausa"
        return ToolResult.success(f"{info['title']} — {info['artist']} ({info['album']}), {state} en "
                                  f"{info['device']}, volumen {info['volume']}%", **info)

    def _play(inp: PlayInput, ctx: ToolContext) -> ToolResult:
        return ToolResult.success(spotify.play(inp.query, inp.kind))

    def _control(inp: ControlInput, ctx: ToolContext) -> ToolResult:
        spotify.control(inp.action, inp.volume)
        return ToolResult.success(f"{inp.action} ok")

    registry.register(Tool(name="spotify_now_playing", description="What is playing on Spotify right now.",
                           input_model=NoInput, handler=_now, risk=RiskLevel.READ_ONLY, log_arguments=True,
                           timeout_seconds=15))
    registry.register(Tool(name="spotify_play",
                           description="Search Spotify and play a song, playlist, album or artist.",
                           input_model=PlayInput, handler=_play, risk=RiskLevel.LOW_RISK, log_arguments=True,
                           timeout_seconds=20))
    registry.register(Tool(name="spotify_control",
                           description="Pause, resume, skip, go back, set volume or shuffle on Spotify.",
                           input_model=ControlInput, handler=_control, risk=RiskLevel.LOW_RISK, log_arguments=True,
                           timeout_seconds=15))
