"""Local intent and slot rules for the re-attempt conversation."""

import re
import unicodedata
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
SLOT_CLOSE = {"morning": time(12), "afternoon": time(17), "evening": time(21)}
SLOT_WORDS = {
    "morning": ("morning", "subah", "सुबह", "காலை"),
    "afternoon": ("afternoon", "dopahar", "dupehar", "दोपहर", "மதியம்"),
    "evening": ("evening", "shaam", "sham", "शाम", "மாலை"),
}
DAY_WORDS = {
    2: ("day after tomorrow", "parso", "parson", "परसों", "परसो", "நாளை மறுநாள்"),
    1: ("tomorrow", "kal", "कल", "நாளை"),
    0: ("today", "aaj", "आज", "இன்று", "இன்னைக்கு"),
}
YES = {
    "yes", "yes correct", "correct", "confirm", "yes please", "haan", "ha", "haan sahi hai",
    "हाँ", "हां", "हाँ सही है", "जी हाँ", "हाँ पक्का", "ஆம்", "ஆம் சரி", "சரி", "ஆமாம்",
}
NO = {"no", "no thanks", "nahi", "नहीं", "வேண்டாம்", "இல்லை"}
STOP = {
    "stop", "unsubscribe", "opt out", "opt-out", "stop messaging me", "stop sending messages",
    "stop contacting me", "stop texting me", "stop sending me messages",
    "don't message me", "dont message me", "do not message me", "message mat karo",
    "don't contact me", "do not contact me", "no more messages", "msg mat karo",
    "mujhe message mat karo", "stop bhejna band karo", "message bhejna band karo", "मैसेज मत करो",
    "मुझे मैसेज मत करो", "मुझे संदेश मत भेजो", "संदेश भेजना बंद करो",
    "செய்தி அனுப்பாதீர்கள்", "எனக்கு செய்தி அனுப்ப வேண்டாம்",
}


def normalize(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text).casefold().replace("’", "'").replace("‘", "'")
    return " ".join(normalized.split())


def command(text: str) -> str:
    return " ".join(re.sub(r"[,!.?।;:]+", " ", text).split())


def is_opt_out(text: str) -> bool:
    for clause in re.split(r"[,!.?।;:]+", text):
        verb = command(clause)
        for courtesy in ("please", "कृपया", "தயவுசெய்து"):
            verb = verb.removeprefix(courtesy + " ").removesuffix(" " + courtesy)
        if verb in STOP or any(
            verb.startswith(phrase + " ") for phrase in (
                "stop messaging me", "stop contacting me", "stop texting me",
                "don't message me", "do not message me",
            )
        ):
            return True
    return False


def contains(text: str, words: tuple[str, ...]) -> bool:
    return any(re.search(rf"(?<!\w){re.escape(word)}(?!\w)", text) for word in words)


def language_for(text: str, current: str) -> str:
    if re.search(r"[\u0b80-\u0bff]", text):
        return "ta"
    if re.search(r"[\u0900-\u097f]", text):
        return "hi"
    if contains(text, ("haan", "kal", "aaj", "parso", "subah", "dopahar", "shaam",
                       "bhej", "nahi", "galat", "paas", "karo", "chahiye")):
        return "hinglish"
    if contains(text, ("deliver", "tomorrow", "today", "please")):
        return "en"
    return current


def parse_slot(text: str, today: date) -> tuple[date | None, str | None, bool]:
    slots = [slot for slot, words in SLOT_WORDS.items() if contains(text, words)]
    negated = re.search(r"\b(?:not|no)\s+(?:in\s+)?(?:the\s+)?(?:morning|afternoon|evening)\b", text)
    local_denial = contains(text, ("subah nahi", "dopahar nahi", "shaam nahi", "सुबह नहीं",
                                   "दोपहर नहीं", "शाम नहीं", "காலை வேண்டாம்", "மதியம் வேண்டாம்",
                                   "மாலை வேண்டாம்"))
    if negated or local_denial:
        return None, None, True
    dates = set()
    for raw in re.findall(r"(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)", text):
        try:
            dates.add(date.fromisoformat(raw))
        except ValueError:
            return None, None, True
    remaining = text
    for offset, words in DAY_WORDS.items():
        for word in words:
            pattern = rf"(?<!\w){re.escape(word)}(?!\w)"
            remaining, matches = re.subn(pattern, " ", remaining)
            if matches:
                dates.add(today + timedelta(days=offset))
    return next(iter(dates), None), next(iter(slots), None), len(dates) > 1 or len(slots) > 1


def valid_slot(day: date, slot: str | None, now: datetime) -> bool:
    local = now.astimezone(IST)
    return (
        local.date() <= day <= local.date() + timedelta(days=3)
        and day.weekday() != 6
        and (day != local.date() or slot is None or local.time() < SLOT_CLOSE[slot])
    )
