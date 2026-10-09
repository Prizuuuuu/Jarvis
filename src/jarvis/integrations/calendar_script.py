"""Google Calendar through a personal Google Apps Script web app (no Google Cloud, no OAuth expiry).

The script (apps_script/jarvis_calendar.gs) runs inside the user's own Google account and accepts
POST requests that carry a long random secret. Setup: `jarvis google script`, paste the generated code
at script.google.com, deploy as Web app (Execute as: Me · Who has access: Anyone), put the /exec URL in
.env as GCAL_SCRIPT_URL. The secret is generated locally and stored only in .env.
"""

from __future__ import annotations

import secrets
from datetime import date, datetime, timedelta
from importlib import resources
from typing import Any

from jarvis.errors import ProviderError, ProviderNotConfigured
from jarvis.integrations.calendar_ics import CalendarEvent
from jarvis.integrations.http import Opener, request_json

PLACEHOLDER = "__JARVIS_SECRET__"


def new_secret() -> str:
    return secrets.token_urlsafe(36)


def script_source(secret: str) -> str:
    code = (resources.files("jarvis.integrations.apps_script") / "jarvis_calendar.gs").read_text(encoding="utf-8")
    return code.replace(PLACEHOLDER, secret)


class AppsScriptCalendar:
    def __init__(self, url: str | None, secret: str | None, *, opener: Opener | None = None,
                 timeout: float = 30.0) -> None:
        self.url = (url or "").strip()
        self._secret = (secret or "").strip()
        self._opener = opener
        self.timeout = timeout

    @property
    def configured(self) -> bool:
        return self.url.startswith("https://script.google.com/") and len(self._secret) >= 32

    def _call(self, action: str, **params: Any) -> Any:
        if not self.configured:
            raise ProviderNotConfigured("missing GCAL_SCRIPT_URL / GCAL_SCRIPT_SECRET")
        data = request_json("POST", self.url, service="google calendar script", opener=self._opener,
                            body={"secret": self._secret, "action": action, **params}, timeout=self.timeout)
        if not isinstance(data, dict):
            raise ProviderError("calendar script returned an unexpected response")
        if not data.get("ok"):
            error = str(data.get("error", "error"))
            if error == "unauthorized":
                raise ProviderNotConfigured("the calendar script rejected the secret (re-run `jarvis google script`)")
            raise ProviderError(f"calendar script: {error[:200]}")
        return data

    # --- read ---------------------------------------------------------------------------------

    def ping(self) -> dict[str, Any]:
        return dict(self._call("ping"))

    @staticmethod
    def _event(item: dict[str, Any], tz: Any) -> CalendarEvent:
        if item.get("allDay"):
            s = date.fromisoformat(item["start"])
            e = date.fromisoformat(item["end"])
            start = datetime(s.year, s.month, s.day, tzinfo=tz)
            end = datetime(e.year, e.month, e.day, tzinfo=tz)
            return CalendarEvent(str(item.get("title") or "(sin título)"), start, end, True,
                                 str(item.get("location") or ""), str(item.get("id") or ""))
        start = datetime.fromisoformat(str(item["start"]).replace("Z", "+00:00")).astimezone(tz)
        end = datetime.fromisoformat(str(item["end"]).replace("Z", "+00:00")).astimezone(tz)
        return CalendarEvent(str(item.get("title") or "(sin título)"), start, end, False,
                             str(item.get("location") or ""), str(item.get("id") or ""))

    def events_between(self, start: datetime, end: datetime) -> list[CalendarEvent]:
        tz = start.tzinfo or datetime.now().astimezone().tzinfo
        data = self._call("list", start=start.isoformat(), end=end.isoformat())
        return sorted((self._event(i, tz) for i in data.get("events", [])), key=lambda e: e.start)

    def events_on(self, day: date) -> list[CalendarEvent]:
        tz = datetime.now().astimezone().tzinfo
        start = datetime(day.year, day.month, day.day, tzinfo=tz)
        return self.events_between(start, start + timedelta(days=1))

    # --- write --------------------------------------------------------------------------------

    def create_event(self, title: str, start: datetime, end: datetime, *, all_day: bool = False,
                     location: str = "", description: str = "") -> CalendarEvent:
        if all_day:
            data = self._call("create", title=title, allDay=True, date=start.date().isoformat(),
                              location=location, description=description)
        else:
            data = self._call("create", title=title, start=start.isoformat(), end=end.isoformat(),
                              location=location, description=description)
        return self._event(data["event"], start.tzinfo or datetime.now().astimezone().tzinfo)

    def update_event(self, event_id: str, *, title: str | None = None, start: datetime | None = None,
                     end: datetime | None = None, location: str | None = None) -> None:
        params: dict[str, Any] = {"id": event_id}
        if title:
            params["title"] = title
        if location is not None:
            params["location"] = location
        if start and end:
            params.update(start=start.isoformat(), end=end.isoformat())
        self._call("update", **params)

    def delete_event(self, event_id: str) -> None:
        self._call("delete", id=event_id)
