from datetime import date

import pytest

from dellivery.outcomes import AddressDraft, parse_address
from dellivery.scheduling import normalize, parse_slot


@pytest.mark.parametrize(("text", "day", "slot"), [
    ("26 shaam ko", date(2026, 12, 26), "evening"),
    ("2026-12-25 subah", date(2026, 12, 25), "morning"),
])
def test_date_and_slot_are_not_parsed_as_a_house_address(text, day, slot):
    draft = AddressDraft()
    assert parse_address(text, draft) == draft
    parsed = parse_slot(normalize(text), date(2026, 12, 23))
    assert (parsed.day, parsed.slot) == (day, slot)


@pytest.mark.parametrize(("text", "landmark"), [
    ("spine mall ke samne", "spine mall"),
    ("mall ke smane", "mall"),
    ("मॉल के सामने।", "मॉल"),
])
def test_front_of_landmark_preserves_existing_address(text, landmark):
    draft = parse_address(text, AddressDraft(line1="Flat 12, Lake Road"))
    assert (draft.line1, draft.landmark, draft.pincode) == ("Flat 12, Lake Road", landmark, None)
