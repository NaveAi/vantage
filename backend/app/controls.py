"""In-process pause, resume, stop, and time-limit guards for a collection run."""

from __future__ import annotations

import asyncio
import time


class RunControl:
    def __init__(self, time_limit_sec: float = 180):
        self.pause = asyncio.Event()
        self.pause.set()
        self.stop = False
        try:
            limit = float(time_limit_sec)
        except (TypeError, ValueError):
            limit = 180.0
        self.time_limit_sec = min(900.0, max(15.0, limit))
        self.started = time.monotonic()

    def elapsed(self) -> float:
        return time.monotonic() - self.started

    def request_pause(self) -> None:
        self.pause.clear()

    def request_resume(self) -> None:
        self.pause.set()

    def request_stop(self) -> None:
        self.stop = True
        self.pause.set()

    def timed_out(self) -> bool:
        return self.elapsed() >= self.time_limit_sec


def ensure_control(state, run_id: str, time_limit_sec: float | None = None) -> RunControl:
    controls = getattr(state, "controls", None)
    if controls is None:
        controls = {}
        state.controls = controls
    current = controls.get(run_id)
    if current is None:
        current = RunControl(180 if time_limit_sec is None else time_limit_sec)
        controls[run_id] = current
    return current


async def guard(control: RunControl, on_pause=None, on_resume=None) -> str | None:
    """Block while paused. Return a stop code, or None to keep going.

    Stop codes: stopped, time.
    """
    if control.stop:
        return "stopped"
    if control.timed_out():
        return "time"
    if control.pause.is_set():
        return None
    if on_pause is not None:
        on_pause()
    await control.pause.wait()
    if control.stop:
        return "stopped"
    if control.timed_out():
        return "time"
    if on_resume is not None:
        on_resume()
    return None


def stop_sentence(code: str, locale: str) -> str:
    table = {
        "budget": (
            "הליקוט נעצר כי תקציב הצעדים מוצה.",
            "Collection stopped because the step budget was reached.",
        ),
        "time": (
            "הליקוט נעצר כי מגבלת הזמן הושגה.",
            "Collection stopped because the time limit was reached.",
        ),
        "empty": (
            "הליקוט נעצר כי לא נותרו קצוות חדשים.",
            "Collection stopped because there were no new leads.",
        ),
        "stopped": (
            "הליקוט נעצר כי האנליסט לחץ על עצירה.",
            "Collection stopped because the analyst pressed stop.",
        ),
    }
    he, en = table.get(code, table["empty"])
    return he if locale == "he" else en
