"""Choose a reply language from the customer's current message and prior preference."""

import re

from dellivery.scheduling import canonical_day_words

LANGUAGE_NAMES = {
    "english": "en", "अंग्रेज़ी": "en", "अंग्रेजी": "en", "ஆங்கிலம்": "en", "ஆங்கிலத்தில்": "en",
    "hinglish": "hinglish", "हिंग्लिश": "hinglish",
    "hindi": "hi", "हिंदी": "hi", "हिन्दी": "hi", "இந்தியில்": "hi",
    "tamil": "ta", "தமிழ்": "ta", "தமிழில்": "ta",
}
LANGUAGE_NAME = "|".join(LANGUAGE_NAMES)
LANGUAGE_REQUEST = re.compile(
    rf"(?:(?:please|कृपया|தயவுசெய்து) )?"
    rf"(?:(?:can you |could you |please )*(?:reply|respond|speak|talk|continue|switch) (?:to |in )?|in )?"
    rf"(?P<language>{LANGUAGE_NAME})"
    r"(?:\s+(?:(?:mein|me|la)\s+(?:bolo|boliye|baat karo|pesunga|reply karo)"
    r"|में\s+(?:जवाब दें|बोलिए|बात करें|लिखें)|(?:பதிலளிக்கவும்|பேசுங்கள்|எழுதுங்கள்)))?"
    r"(?:\s+please)?[.!?।]*"
)
HINGLISH = frozenset(
    "haan kal aaj parso parson subah dopahar dupehar shaam sham bhej bhejo bhejiye nahi nhi nahin baje "
    "kijiye dijiye galat paas karo chahiye kar theek thik mein mujhe sakte hain hai bolo".split()
)
ENGLISH = frozenset(
    "i you it my could can would send deliver delivery parcel receive said just would want need please "
    "tomorrow today instead after from in day days work which afternoon morning evening switch".split()
)
ENGLISH_DAY = frozenset({"tomorrow", "today"})
ROMAN_TAMIL = frozenset({"naalaiku", "naalaikku", "kaalai", "madhiyam", "maalai", "aamam"})


def explicit_language(text: str) -> str | None:
    request = LANGUAGE_REQUEST.fullmatch(text)
    return LANGUAGE_NAMES[request["language"]] if request else None


def reply_language(text: str, current: str) -> tuple[str, bool]:
    requested = explicit_language(text)
    if requested is not None:
        return requested, True
    words = set(re.findall(r"[a-z]+", canonical_day_words(text)))
    english = words & ENGLISH
    tamil = [word for word in re.findall(r"[\u0b80-\u0bff]+", text) if any(map(str.isalpha, word))]
    hindi = [word for word in re.findall(r"[\u0900-\u097f]+", text) if any(map(str.isalpha, word))]
    if tamil and (len(tamil) >= 2 or len(english) < 3):
        return "ta", False
    if hindi and (len(hindi) >= 2 or len(english) < 3):
        return "hi", False
    if re.fullmatch(r"(?:ji|jee) (?:ha|haan|han)[.!?]*", text):
        return "hinglish", False
    hinglish = words & HINGLISH
    if hinglish and len(english) < len(hinglish) + 3:
        return "hinglish", False
    roman_tamil = words & ROMAN_TAMIL
    if roman_tamil and len(english) < 3 and (current == "ta" or len(roman_tamil) >= 2):
        return "ta", False
    if words & ENGLISH_DAY or len(english) >= 2 or text.rstrip(".!?") == "yes please":
        return "en", False
    return current, False
