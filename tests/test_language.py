import pytest

from dellivery.language import reply_language
from dellivery.scheduling import normalize


@pytest.mark.parametrize(("message", "current", "expected"), [
    ("hey could just send it day after tomorow..", "hinglish", ("en", False)),
    ("i said day after tomorow", "hinglish", ("en", False)),
    ("can you send it in two days", "hi", ("en", False)),
    ("Can you send it tomorrow? धन्यवाद", "hinglish", ("en", False)),
    ("kal afternoon works", "en", ("hinglish", False)),
    ("Could you send it the day after tomorrow, haan?", "hinglish", ("en", False)),
    ("9am", "hinglish", ("hinglish", False)),
    ("ok", "ta", ("ta", False)),
    ("Yes please", "ta", ("en", False)),
    ("Could you please reply in English?", "hi", ("en", True)),
    ("speak Tamil", "en", ("ta", True)),
    ("Hindi mein boliye", "en", ("hi", True)),
    ("English mein baat karo", "hinglish", ("en", True)),
    ("कृपया हिंदी में जवाब दें।", "en", ("hi", True)),
    ("தமிழில் பதிலளிக்கவும்", "en", ("ta", True)),
    ("९am", "en", ("en", False)),
    ("२३/१२", "en", ("en", False)),
    ("௨௩", "hinglish", ("hinglish", False)),
])
def test_reply_language_uses_clear_current_evidence(message, current, expected):
    assert reply_language(normalize(message), current) == expected
