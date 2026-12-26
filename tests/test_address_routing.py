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


@pytest.mark.parametrize("reply", [
    "um its near the sainath hospital",
    "Um, it’s near the sainath hospital.",
    "Uh it is near the sainath hospital",
])
def test_conversational_landmark_reply_preserves_address(reply):
    draft = parse_address("hey the flat no 1 sai park sector 9 pune is the address", AddressDraft())
    updated = parse_address(reply, draft)
    assert updated == AddressDraft(draft.line1, "the sainath hospital")
    assert parse_address("411019", updated).complete


def test_embedded_or_negated_near_does_not_set_landmark():
    draft = AddressDraft("Flat 1, Sai Park")
    assert parse_address("it's not near the hospital", draft) == draft
    assert parse_address("Flat 2 near the hospital", draft) == AddressDraft("Flat 2 near the hospital")
