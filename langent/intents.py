"""A deliberately small, deterministic allowlist for durable actions and memory."""
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Kolkata")
TIME = r"(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s*(?P<ampm>am|pm)?"

FACTS = {
    "name": (r"(?:my name is|call me)\s+", ("name", "call me")),
    "city": (r"(?:i (?:live|am based) in|my city is)\s+", ("city", "live", "where", "based")),
    "preference": (r"(?:i prefer|my preference is)\s+", ("prefer", "preference", "like")),
    "occupation": (r"(?:i work as|my occupation is|my job is)\s+", ("occupation", "job", "work")),
}


def get_fact_write(text):
    if re.search(r"\b(?:for this (?:chat|conversation)|temporarily|just for now)\b", text, re.I):
        return None
    # Persist only declarative, narrowly recognized facts. Questions never mutate memory.
    if "?" in text:
        return None
    prefix = r"^\s*(?:(?:actually|correction|remember(?: that)?|update(?: that)?)[,:]?\s+)*"
    for key, (pattern, _) in FACTS.items():
        match = re.fullmatch(prefix + pattern + r"([^\n.!?]{1,160})[.!]?\s*", text, re.I)
        if match:
            return key, match.group(1).strip()
    return None


def temporary_fact(text):
    match = re.match(r"^\s*(?:for this (?:chat|conversation)|temporarily|just for now)[,:]?\s+(.+)$", text, re.I)
    return get_fact_write(match[1]) if match else None


def fact_keys(text):
    lower = text.lower()
    if re.search(r"what do you (?:remember|know) about me|my (?:saved )?(?:information|details|profile)", lower):
        return list(FACTS)
    return [key for key, (_, aliases) in FACTS.items()
            if any(re.search(r"\b" + re.escape(alias) + r"\b", lower) for alias in aliases)]


def is_fact_question(text):
    return bool(re.search(r"^(?:what|where|who|do you|tell me|how)", text.strip(), re.I)
                and re.search(r"\b(?:my|me|i|about me)\b", text, re.I)
                and fact_keys(text))


def due_time(match, text, now=None):
    now = now or datetime.now(TZ)
    hour, minute = int(match["hour"]), int(match["minute"] or 0)
    ampm = match["ampm"]
    if ampm:
        if not 1 <= hour <= 12:
            raise ValueError("Use an hour from 1 to 12 with AM or PM.")
        hour = hour % 12 + (12 if ampm.lower() == "pm" else 0)
    elif not (0 <= hour <= 23 and match["minute"] is not None):
        raise ValueError("Please include AM/PM or a 24-hour time such as 19:00.")
    if not 0 <= minute <= 59:
        raise ValueError("Minutes must be between 00 and 59.")
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if re.search(r"\btomorrow\b", text, re.I):
        target += timedelta(days=1)
    elif target <= now:
        if re.search(r"\btoday\b", text, re.I):
            raise ValueError("That time has already passed today.")
        target += timedelta(days=1)
    return target.astimezone(timezone.utc).isoformat(), target.strftime("%d %b %Y, %I:%M %p IST")


def reminder_intent(text, previous, now=None):
    """Returns (intent, clarification). Only explicit supported reminder shapes qualify."""
    text = text.strip()
    if re.fullmatch(r"(?:actually[, ]+)?cancel (?:that|the|my) reminder[.!]?", text, re.I):
        return ({"kind": "cancel", "reminder_id": previous["reminder_id"], "task": previous["task"]}
                if previous else None, None if previous else "There is no earlier reminder in this conversation to cancel.")
    correction = re.fullmatch(
        r"(?:actually[, ]+|instead[, ]+|correction[, ]+)?(?:make (?:that|it)|change (?:that|it|the reminder) to|move (?:that|it|the reminder) to)\s+"
        + TIME + r"(?:\s+(?:today|tomorrow))?[.!]?", text, re.I)
    new = re.fullmatch(r"(?:please\s+)?remind me to\s+(.+?)\s+at\s+" + TIME +
                       r"(?:\s+(?:today|tomorrow))?[.!]?", text, re.I)
    match = correction or new
    if match:
        if correction and not previous:
            return None, "Which reminder should I change? Please specify the task and time."
        try:
            due, display = due_time(match, text, now)
        except ValueError as exc:
            return None, str(exc)
        return {"kind": "schedule", "task": previous["task"] if correction else new[1].strip(),
                "due_at": due, "display": display,
                "reminder_id": previous["reminder_id"] if correction else None,
                "correction": bool(correction)}, None
    if re.match(r"^(?:please\s+)?remind me\b", text, re.I):
        return None, "Please use a task and exact time, e.g. “Remind me to call Rahul at 7 PM tomorrow.”"
    return None, None
