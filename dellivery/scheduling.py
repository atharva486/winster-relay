"""Local intent and slot rules for the re-attempt conversation."""

import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
SLOT_CLOSE = {"morning": time(12), "afternoon": time(17), "evening": time(21)}
SLOT_WORDS = {
    "morning": ("morning", "before noon", "before lunch", "subah", "सुबह", "காலை", "kaalai"),
    "afternoon": ("afternoon", "after lunch", "dopahar", "dupehar", "दोपहर", "மதியம்", "madhiyam"),
    "evening": ("evening", "evng", "shaam", "sham", "शाम", "மாலை", "maalai"),
}
DAY_WORDS = {
    2: ("day after tomorrow", "in two days", "two days from now", "in 2 days", "2 days from now",
        "parso", "parson", "परसों", "परसो", "நாளை மறுநாள்"),
    1: ("tomorrow", "kal", "कल", "நாளை", "naalaiku", "naalaikku"),
    0: ("today", "aaj", "आज", "இன்று", "இன்னைக்கு"),
}
YES = {
    "yes", "yes correct", "correct", "confirm", "yes please", "haan", "ha", "haan sahi hai",
    "हाँ", "हां", "हाँ सही है", "जी हाँ", "हाँ पक्का", "ஆம்", "ஆம் சரி", "சரி", "ஆமாம்",
    "ok", "okay", "theek hai", "thik hai", "haan theek hai", "kar dijiye", "ठीक है",
}
CHAT_YES = frozenset({
    "yeah", "yep", "yup", "sure", "yes sure", "for sure", "that works", "haan pakka", "ji haan kar dijiye",
    "जी हाँ कर दीजिए", "हाँ कर दीजिए", "ஆமாம் உறுதி செய்யுங்கள்", "aamam",
})
NO = {"no", "no thanks", "nahi", "nhi", "nahin", "नहीं", "வேண்டாம்", "இல்லை"}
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


def is_confirmation(text: str, *, booking: bool = False) -> bool:
    if "?" in text:
        return False
    words = command(text)
    # A trailing thumbs-up can decorate an affirmative. An emoji alone is ambiguous.
    words = words.removesuffix(" 👍").rstrip()
    words = re.sub(r"^(?:ji|jee) ha{2,}n?$", "ji haan", words)
    if words in YES or words in CHAT_YES or words in {
        "ji ha", "ji haan", "jee haan", "ji thik hai", "ji theek hai",
    }:
        return True
    booking_words = r"|book it|book kar (?:dijiye|do)" if booking else ""
    return re.fullmatch(
        r"(?:(?:yes|yeah|yep|yup|ok|okay|sure|ji|jee|haan|han|ha) )?"
        r"(?:(?:theek|thik|sahi) hai )?"
        rf"(?:confirm(?: it)?|go ahead|that works|(?:confirm )?kar (?:dijiye|do){booking_words})(?: please)?",
        words,
    ) is not None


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


def _tomorrow_spellings() -> frozenset[str]:
    word = "tomorrow"
    # Accept a dropped, repeated or swapped character after the recognisable prefix.
    variants = {"tmr", "tmrw", "tommorow", "tomoro"}
    for index in range(3, len(word)):
        variants.add(word[:index] + word[index + 1:])
        if index < len(word) - 1:
            variants.add(word[:index] + word[index + 1] + word[index] + word[index + 2:])
        variants.add(word[:index] + word[index:index + 1] + word[index:])
    return frozenset(variants)


TOMORROW_SPELLINGS = _tomorrow_spellings()


def canonical_day_words(text: str) -> str:
    return re.sub(
        r"(?<!\w)[a-z]+(?!\w)",
        lambda match: "tomorrow" if match[0] in TOMORROW_SPELLINGS else match[0],
        text,
    )


@dataclass(frozen=True)
class ScheduleDetails:
    day: date | None
    slot: str | None
    day_problem: bool = False
    time_question: str | None = None
    exact_time: bool = False
    pending_clock: time | None = None

    @property
    def mentioned(self) -> bool:
        return self.day is not None or self.slot is not None or self.day_problem or self.time_question is not None


ORDINAL = r"(?:st|nd|rd|th)"
MONTH_NAMES = (
    "january jan जनवरी ஜனவரி", "february feb फरवरी फ़रवरी பிப்ரவரி",
    "march mar मार्च மார்ச்", "april apr अप्रैल ஏப்ரல்", "may मई மே", "june jun जून ஜூன்",
    "july jul जुलाई ஜூலை", "august aug अगस्त ஆகஸ்ட்", "september sep sept सितंबर सितम्बर செப்டம்பர்",
    "october oct अक्टूबर அக்டோபர்", "november nov नवंबर नवम्बर நவம்பர்",
    "december dec दिसंबर दिसम्बर டிசம்பர்",
)
MONTHS = {name: index for index, names in enumerate(MONTH_NAMES, 1) for name in names.split()}
MONTH_PATTERN = "|".join(sorted(MONTHS, key=len, reverse=True))
TEXT_DATE = re.compile(
    rf"(?<!\w)(?:(?P<first_day>[0-9]{{1,2}})(?:\s*{ORDINAL})?"
    rf"(?:\s+(?:of|ko|को))?\s+(?P<last_month>{MONTH_PATTERN})\.?"
    rf"|(?P<first_month>{MONTH_PATTERN})\.?\s+(?P<last_day>[0-9]{{1,2}})(?:\s*{ORDINAL})?)"
    r"(?:[ ,]+(?P<year>[0-9]{4}))?(?!\w)"
)
NUMERIC_DATE = re.compile(r"(?<![\w/-])([0-9]{1,2})([-/])([0-9]{1,2})(?:\2([0-9]{4}|[0-9]{2}))?(?![\w/-])")
DOTTED_DATE = re.compile(r"(?<![\w.])([0-9]{1,2})\.([0-9]{1,2})\.([0-9]{4}|[0-9]{2})(?!\w)")
ISO_DATE = re.compile(r"(?<![\w-])([0-9]{4})-([0-9]{2})-([0-9]{2})(?![\w-])")
DATE_NUMBER = re.compile(
    rf"(?<![\w-])(?:on\s+(?:the\s+)?([0-9]{{1,2}}){ORDINAL}?"
    rf"|([0-9]{{1,2}})\s*(?:{ORDINAL}|ko|tareekh|tarikh|tarik|को|तारीख|ஆம் தேதி)"
    r"|([0-9]{1,2})(?=\s+(?:subah|dopahar|dupehar|shaam|sham)\s+ko\b))"
    r"(?![\w:])(?!\s*(?:a\.?m\.?|p\.?m\.?|baje)(?!\w))"
)
WEEKDAY_NAMES = (
    "monday mon somvaar somvar सोमवार திங்கள்",
    "tuesday tue mangalvaar mangalvar मंगलवार செவ்வாய்",
    "wednesday wed budhvaar budhvar बुधवार புதன்",
    "thursday thu guruvaar guruwar गुरुवार வியாழன்",
    "friday fri shukravaar shukravar शुक्रवार வெள்ளி",
    "saturday sat shanivaar shanivar शनिवार சனி",
    "sunday sun ravivaar ravivar रविवार ஞாயிறு",
)
WEEKDAYS = {name: index for index, names in enumerate(WEEKDAY_NAMES) for name in names.split()}
WEEKDAY = re.compile(rf"(?<!\w)(?:(next|this)\s+)?({'|'.join(WEEKDAYS)})(?!\w)")
CLOCK = re.compile(
    r"(?<![\w:-])(?:(at)\s+)?([0-9]{1,2})(?::([0-9]{2})(?![0-9]))?"
    r"\s*(?:(a\.?m\.?|p\.?m\.?)|(baje|बजे|மணி))?(?![\w:-])"
)
LOCAL_CLOCK_CUTOFF = (
    r"[0-9]{1,2}(?::[0-9]{2})?\s*(?:baje|बजे|மணி|[ap]\.?m\.?)"
    r"\s+(?:se|ke|से|के)\s+(?:pehle|baad|पहले|बाद)"
)
RESTRICTED_TIME = re.compile(
    r"\b(?:(?:only|strictly|exactly)\s+(?:after|before|at)|no (?:earlier|later) than)\b"
    r"|\b(?:after|before|at)\s+[0-9]{1,2}(?::[0-9]{2})?\s*(?:[ap]\.?m\.?)?\s+only\b"
    rf"|(?<!\w)(?:sirf|सिर्फ)\s+{LOCAL_CLOCK_CUTOFF}(?!\w)"
    rf"|\b{LOCAL_CLOCK_CUTOFF}\s+(?:hi|ही)(?!\w)"
)


def parse_slot(text: str, today: date, pending_clock: time | None = None) -> ScheduleDetails:
    text = canonical_day_words(text)
    text = "".join(str(unicodedata.decimal(char)) if char.isdecimal() else char for char in text)
    meridiem = re.fullmatch(r"([ap])\s*\.?\s*m\.?\s*(?:please)?[.!?]*", text)
    if meridiem and pending_clock is not None:
        slot, question = _clock_slot(
            str(pending_clock.hour), str(pending_clock.minute), meridiem[1] + "m", None
        )
        return ScheduleDetails(None, slot, time_question=question, exact_time=slot is not None)
    day, day_problem, time_text = _requested_day(text, today)
    slot, time_question, exact, pending = _requested_time(time_text)
    return ScheduleDetails(day, slot, day_problem, time_question, exact, pending)


def _requested_day(text: str, today: date) -> tuple[date | None, bool, str]:
    window = tuple(today + timedelta(days=offset) for offset in range(4))
    dates = set()
    rejected = False
    problem = False

    def collect(matches, matching_day):
        nonlocal text, rejected, problem
        for match in matches:
            if _negated(text, match) or re.search(r"\b(?:before|after)\s+$", text[:match.start()]):
                rejected = True
            else:
                candidate = matching_day(match)
                if candidate is None:
                    problem = True
                else:
                    dates.add(candidate)
        # Mask dates before looking for shorter date forms or clock times.
        for match in reversed(matches):
            text = text[:match.start()] + " " * len(match[0]) + text[match.end():]

    def match_date(day, month=None, year=None):
        return next((candidate for candidate in window
                     if candidate.day == int(day)
                     and (month is None or candidate.month == int(month))
                     and (year is None or candidate.year % (100 if len(year) == 2 else 10000) == int(year))), None)

    collect(list(ISO_DATE.finditer(text)), lambda match: match_date(match[3], match[2], match[1]))
    collect(list(NUMERIC_DATE.finditer(text)), lambda match: match_date(match[1], match[3], match[4]))
    collect(list(DOTTED_DATE.finditer(text)), lambda match: match_date(match[1], match[2], match[3]))
    collect(list(TEXT_DATE.finditer(text)), lambda match: match_date(
        match["first_day"] or match["last_day"], MONTHS[match["first_month"] or match["last_month"]], match["year"],
    ))
    collect(list(DATE_NUMBER.finditer(text)), lambda match: match_date(match[1] or match[2] or match[3]))
    collect(list(WEEKDAY.finditer(text)), lambda match: next(
        (candidate for candidate in window if match[1] != "next" and candidate.weekday() == WEEKDAYS[match[2]]), None
    ))
    for offset, words in DAY_WORDS.items():
        for word in words:
            matches = list(re.finditer(rf"(?<!\w){re.escape(word)}(?!\w)", text))
            collect(matches, lambda _match: window[offset])
    if problem or len(dates) > 1 or (rejected and not dates) or contains(text, ("next week", "next month")):
        return None, True, text
    return next(iter(dates), None), False, text


def _negated(text: str, match: re.Match) -> bool:
    before = text[:match.start()]
    after = text[match.end():]
    return bool(
        re.search(
            r"(?<!\w)(?:not|no|can't(?: do)?|cannot(?: do)?)\s+"
            r"(?:(?:in|on|at|before|after)\s+)?(?:the\s+)?$", before,
        )
        or re.match(
            r"\s+(?:nahi|nahin|nhi|नहीं|வேண்டாம்|won't work|will not work|doesn't work|does not work|"
            r"can't work|isn't possible|is not possible)(?!\w)", after,
        )
    )


def _requested_time(text: str) -> tuple[str | None, str | None, bool, time | None]:
    if RESTRICTED_TIME.search(text):
        return None, "time_unavailable", False, None
    slots = set()
    for slot, words in SLOT_WORDS.items():
        for word in words:
            for match in re.finditer(rf"(?<!\w){re.escape(word)}(?!\w)", text):
                if _negated(text, match):
                    return None, "time_unclear", False, None
                slots.add(slot)
    if len(slots) > 1:
        return None, "time_unclear", False, None

    clock_slots = set()
    pending = set()
    for match in CLOCK.finditer(text):
        at, hour, minute, meridiem, spoken = match.groups()
        if not (at or minute or meridiem or spoken):
            continue
        if _negated(text, match):
            return None, "time_unclear", False, None
        resolved, question = _clock_slot(hour, minute, meridiem, next(iter(slots), None))
        if question == "time_meridiem":
            pending.add(time(int(hour), int(minute or "0")))
            continue
        if question is not None:
            return None, question, False, None
        if (at or meridiem or minute) and slots and resolved not in slots:
            return None, "time_unclear", False, None
        clock_slots.add(resolved)

    if len(clock_slots) > 1 or len(pending) > 1 or (pending and clock_slots):
        return None, "time_unclear", False, None
    if pending:
        return None, "time_meridiem", False, next(iter(pending))
    if clock_slots:
        return next(iter(clock_slots)), None, True, None
    return next(iter(slots), None), None, False, None


def _clock_slot(hour: str, minute: str | None, meridiem: str | None, hint: str | None) -> tuple[str | None, str | None]:
    hours, minutes = int(hour), int(minute or "0")
    if hours > 23 or minutes > 59 or (meridiem and not 1 <= hours <= 12):
        return None, "time_unclear"
    if meridiem:
        pm = meridiem.startswith("p")
        if hint and ((hint == "morning") == pm):
            return None, "time_unclear"
        hours = hours % 12 + (12 if pm else 0)
    elif hours == 0 or hours > 12 or (minute and hour.startswith("0") and len(hour) == 2):
        if hint and ((hint == "morning") != (hours < 12)):
            return None, "time_unclear"
    elif hint and hours:
        hours = hours % 12 + (0 if hint == "morning" else 12)
    else:
        return None, "time_meridiem"

    if hours < 6 or hours >= 21:
        return None, "time_unavailable"
    clock = time(hours, minutes)
    return next(slot for slot, cutoff in SLOT_CLOSE.items() if clock < cutoff), None


def valid_slot(day: date, slot: str | None, now: datetime) -> bool:
    local = now.astimezone(IST)
    return (
        local.date() <= day <= local.date() + timedelta(days=3)
        and day.weekday() != 6
        and (day != local.date() or slot is None or local.time() < SLOT_CLOSE[slot])
    )
