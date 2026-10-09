"""Google Calendar (read + write) through the Calendar REST API v3 with OAuth (PKCE, loopback).

Setup: a Google Cloud project with the Calendar API enabled and a "Desktop app" OAuth client;
GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET in .env; then `jarvis google auth` once. The refresh token
is stored in the Windows Credential Manager. Scope: calendar.events (events only, not settings/ACLs).
"""

from __future__ import annotations

import logging
import threading
import time
import urllib.parse
from datetime import date, datetime, timedelta
from typing import Any

from jarvis.errors import ProviderNotConfigured
from jarvis.integrations.calendar_ics import CalendarEvent
from jarvis.integrations.http import Opener, request_json
from jarvis.integrations.oauth import run_loopback_flow
from jarvis.security.credentials import TokenStore

logger = logging.getLogger("jarvis.gcal")

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105 - endpoint, not a secret
API = "https://www.googleapis.com/calendar/v3"
SCOPE = "https://www.googleapis.com/auth/calendar.events"
TOKEN_NAME = "google_calendar"  # noqa: S105 - key name


def _parse_time(value: dict[str, str], tz: Any) -> tuple[datetime, bool]:
    if "dateTime" in value:
        return datetime.fromisoformat(value["dateTime"].replace("Z", "+00:00")).astimezone(tz), False
    d = date.fromisoformat(value["date"])
    return datetime(d.year, d.month, d.day, tzinfo=tz), True


class GoogleCalendarService:
    def __init__(self, client_id: str | None, client_secret: str | None, store: TokenStore, *,
                 calendar_id: str = "primary", opener: Opener | None = None) -> None:
        self.client_id = client_id or ""
        self._client_secret = client_secret or ""
        self.store = store
        self.calendar_id = calendar_id
        self._opener = opener
        self._lock = threading.Lock()
        self._access: tuple[str, float] | None = None

    # --- auth ---------------------------------------------------------------------------------

    @property
    def has_client(self) -> bool:
        return bool(self.client_id)

    @property
    def configured(self) -> bool:
        return self.has_client and self.store.load(TOKEN_NAME) is not None

    def authorize(self, open_browser: Any = None) -> None:
        if not self.has_client:
            raise ProviderNotConfigured("missing GOOGLE_CLIENT_ID")

        def auth_url(redirect: str, state: str, challenge: str) -> str:
            return AUTH_URL + "?" + urllib.parse.urlencode({
                "client_id": self.client_id, "redirect_uri": redirect, "response_type": "code", "scope": SCOPE,
                "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
                "access_type": "offline", "prompt": "consent",
            })

        kwargs = {"open_browser": open_browser} if open_browser else {}
        code, redirect, pkce = run_loopback_flow(auth_url, **kwargs)
        tokens = request_json("POST", TOKEN_URL, service="google", opener=self._opener, form={
            "client_id": self.client_id, "client_secret": self._client_secret, "code": code,
            "code_verifier": pkce.verifier, "grant_type": "authorization_code", "redirect_uri": redirect,
        })
        if not tokens.get("refresh_token"):
            raise ProviderNotConfigured("Google did not return a refresh token")
        self.store.save(TOKEN_NAME, {"refresh_token": tokens["refresh_token"]})
        self._access = (tokens["access_token"], time.time() + int(tokens.get("expires_in", 3600)) - 60)

    def _token(self) -> str:
        with self._lock:
            if self._access and time.time() < self._access[1]:
                return self._access[0]
            saved = self.store.load(TOKEN_NAME)
            if not saved:
                raise ProviderNotConfigured("Google Calendar not authorized: run `jarvis google auth`")
            tokens = request_json("POST", TOKEN_URL, service="google", opener=self._opener, form={
                "client_id": self.client_id, "client_secret": self._client_secret,
                "refresh_token": saved["refresh_token"], "grant_type": "refresh_token",
            })
            self._access = (tokens["access_token"], time.time() + int(tokens.get("expires_in", 3600)) - 60)
            return self._access[0]

    def _api(self, method: str, path: str, **kwargs: Any) -> Any:
        cal = urllib.parse.quote(self.calendar_id, safe="")
        return request_json(method, f"{API}/calendars/{cal}{path}", service="google calendar",
                            token=self._token(), opener=self._opener, **kwargs)

    # --- read ---------------------------------------------------------------------------------

    def events_between(self, start: datetime, end: datetime) -> list[CalendarEvent]:
        tz = start.tzinfo or datetime.now().astimezone().tzinfo
        data = self._api("GET", "/events", params={
            "timeMin": start.isoformat(), "timeMax": end.isoformat(), "singleEvents": "true",
            "orderBy": "startTime", "maxResults": 100,
        })
        out = []
        for item in data.get("items", []):
            if item.get("status") == "cancelled" or "start" not in item:
                continue
            s, all_day = _parse_time(item["start"], tz)
            e, _ = _parse_time(item.get("end", item["start"]), tz)
            out.append(CalendarEvent(str(item.get("summary") or "(sin título)"), s, e, all_day,
                                     str(item.get("location") or ""), str(item.get("id") or "")))
        return out

    def events_on(self, day: date) -> list[CalendarEvent]:
        tz = datetime.now().astimezone().tzinfo
        start = datetime(day.year, day.month, day.day, tzinfo=tz)
        return self.events_between(start, start + timedelta(days=1))

    # --- write --------------------------------------------------------------------------------

    @staticmethod
    def _when(start: datetime, end: datetime, all_day: bool) -> dict[str, Any]:
        if all_day:
            return {"start": {"date": start.date().isoformat()},
                    "end": {"date": (end.date() if end.date() > start.date() else start.date() + timedelta(days=1))
                            .isoformat()}}
        return {"start": {"dateTime": start.isoformat()}, "end": {"dateTime": end.isoformat()}}

    def create_event(self, title: str, start: datetime, end: datetime, *, all_day: bool = False,
                     location: str = "", description: str = "") -> CalendarEvent:
        body: dict[str, Any] = {"summary": title, **self._when(start, end, all_day)}
        if location:
            body["location"] = location
        if description:
            body["description"] = description
        item = self._api("POST", "/events", body=body)
        return CalendarEvent(title, start, end, all_day, location, str(item.get("id", "")))

    def update_event(self, event_id: str, *, title: str | None = None, start: datetime | None = None,
                     end: datetime | None = None, location: str | None = None) -> None:
        body: dict[str, Any] = {}
        if title:
            body["summary"] = title
        if location is not None:
            body["location"] = location
        if start and end:
            body.update(self._when(start, end, False))
        self._api("PATCH", f"/events/{urllib.parse.quote(event_id, safe='')}", body=body)

    def delete_event(self, event_id: str) -> None:
        self._api("DELETE", f"/events/{urllib.parse.quote(event_id, safe='')}")
