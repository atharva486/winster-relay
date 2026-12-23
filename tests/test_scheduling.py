from datetime import date, time

import pytest

from dellivery.scheduling import normalize, parse_slot

TODAY = date(2026, 12, 21)


@pytest.mark.parametrize(
    "text,day,slot",
    [
        ("3 baje shaam ke?", None, "afternoon"),
        ("nhi 9am ki kijiye", None, "morning"),
        ("parso 9am", date(2026, 12, 23), "morning"),
        ("23 ko", date(2026, 12, 23), None),
        ("on the 23 at 9am", date(2026, 12, 23), "morning"),
        ("23/12 at 9am", date(2026, 12, 23), "morning"),
        ("Dec. 23 at 9am", date(2026, 12, 23), "morning"),
        ("Wed at 9am", date(2026, 12, 23), "morning"),
        ("बुधवार सुबह ९ बजे", date(2026, 12, 23), "morning"),
        ("Tomorrow won't work, can you deliver Wednesday at 10am?", date(2026, 12, 23), "morning"),
        ("२३ को सुबह ९ बजे", date(2026, 12, 23), "morning"),
        ("tomorrow at 5:30 p.m.", date(2026, 12, 22), "evening"),
        ("நாளை காலை ௯ மணி", date(2026, 12, 22), "morning"),
    ],
)
def test_common_customer_date_and_clock_phrasing(text, day, slot):
    result = parse_slot(normalize(text), TODAY)
    assert (result.day, result.slot) == (day, slot)
    assert not result.day_problem and result.time_question is None


@pytest.mark.parametrize(
    "text,question",
    [
        ("at 9", "time_meridiem"),
        ("9am or 3pm", "time_unclear"),
        ("9am evening", "time_unclear"),
        ("tomorrow evening at 2pm", "time_unclear"),
        ("tomorrow morning at 17:30", "time_unclear"),
        ("tomorrow at 6pm only", "time_unavailable"),
        ("tomorrow strictly at 6pm", "time_unavailable"),
        ("tomorrow exactly at 6pm", "time_unavailable"),
        ("parso sirf 11 baje ke pehle", "time_unavailable"),
        ("parso 11baje se pehle hi", "time_unavailable"),
        ("parso sirf 11:30 baje ke pehle", "time_unavailable"),
        ("parso 11:30 baje se pehle hi", "time_unavailable"),
        ("कल सिर्फ ११:३० बजे से पहले", "time_unavailable"),
        ("not 9am", "time_unclear"),
        ("23:00", "time_unavailable"),
        ("3am", "time_unavailable"),
    ],
)
def test_unresolved_or_unavailable_clock_does_not_pick_a_slot(text, question):
    result = parse_slot(text, TODAY)
    assert result.slot is None
    assert result.time_question == question


def test_meridiem_continuation_and_day_number_across_month_end():
    assert parse_slot("pm", TODAY, time(3)).slot == "afternoon"
    assert parse_slot("1 ko", date(2026, 12, 30)).day == date(2027, 1, 1)
    assert parse_slot("23 ko", date(2026, 12, 24)).day_problem


@pytest.mark.parametrize("text", [
    "Deliver on 23rd December 2027 at 9am",
    "23rd Dec. 2027 at 9am",
    "23 rd December 2027 at 9am",
    "23.12.2027 at 9am",
    "January 23rd 9 am",
    "Tomorrow won't work, can you deliver Friday at 10am?",
    "Not on Wednesday at 9am",
    "Not on 23rd December 2026 at 9am",
    "Can't do Wednesday at 9am",
    "next wednesday at 9am",
])
def test_explicit_out_of_window_date_does_not_fall_back_to_a_date_fragment(text):
    result = parse_slot(normalize(text), TODAY)
    assert result.day is None and result.day_problem


def test_typo_repair_still_rejects_a_negated_relative_date():
    rejected = parse_slot("not day after tomorow at 9am", TODAY)
    assert rejected.day is None and rejected.day_problem
    boundary = parse_slot("send it after tomorow at 9am", TODAY)
    assert boundary.day is None and boundary.day_problem
    assert parse_slot("tomato", TODAY).day is None


@pytest.mark.parametrize("text,expected", [
    ("yes confirm", True),
    ("ji thik hai book kar dijiye", True),
    ("ji ha", True),
    ("hi ha", False),
    ("yes confirm?", False),
    ("Confirm? Please.", False),
    ("yes confirm but tomorrow", False),
    ("do not confirm", False),
    ("yep, that works 👍", True),
    ("👍", False),
    ("yep, that works if you come after 6", False),
    ("sure, go ahead?", False),
])
def test_consent_requires_a_complete_affirmative_utterance(text, expected):
    from dellivery.scheduling import is_confirmation

    assert is_confirmation(text, booking=True) is expected


def test_booking_words_do_not_approve_a_non_delivery_action():
    from dellivery.scheduling import is_confirmation

    assert not is_confirmation("book it")
    assert not is_confirmation("ji thik hai book kar dijiye")
