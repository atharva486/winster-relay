"""Server-computed reply menus for the pilot chat.

Options are derived from the current proposal, the IST clock and brand policy.
Every option is a canonical text reply that the deterministic local rules already
understand, so menu selection calls no model and shares the same validation,
consent and TMS write path as typed text. Address data stays free text: menus
only offer eligible dates/slots and route or confirmation choices.
"""

from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, time, timedelta

from dellivery.brands import DEFAULT, BrandPolicy
from dellivery.desk_requests import SLOTS
from dellivery.replies import MENU_COPY, REPLIES
from dellivery.scheduling import IST, valid_slot

MAX_OPTIONS = 5


@dataclass(frozen=True)
class MenuState:
    language: str
    reason_code: str | None
    kind: str
    day: date | None
    slot: str | None
    revision: int
    awaiting: bool
    action_status: str | None
    pending_clock: time | None
    handoff: bool
    opted_out: bool
    owner_name: str | None
    active: bool
    evaluation: bool
    policy: BrandPolicy = DEFAULT
    now: datetime | None = None


@dataclass(frozen=True)
class MenuOption:
    label: str
    text: str
    intent: str
    revision: int


def as_option_dicts(options: list[MenuOption]) -> list[dict]:
    return [asdict(option) for option in options]


def _eligible_dates(now: datetime, *, slot: str | None = None) -> list[date]:
    today = now.astimezone(IST).date()
    slots = (slot,) if slot is not None else SLOTS
    return [
        candidate
        for offset in range(4)
        if valid_slot(candidate := today + timedelta(days=offset), None, now)
        and any(valid_slot(candidate, option, now) for option in slots)
    ]


def _date_label(language: str, day: date) -> str:
    if language == "en":
        return f"{day:%a %d %b}"
    return day.strftime("%d-%m-%Y")


def _slot_label(language: str, slot: str) -> str:
    return REPLIES[language][slot]


def menu_options(state: MenuState) -> list[MenuOption]:
    """Return the options eligible for the current conversation state."""
    if (
        state.opted_out or state.handoff or state.owner_name or not state.active
        or state.evaluation or state.action_status is not None
        or state.language not in MENU_COPY or state.language not in state.policy.languages
    ):
        return []
    now = state.now or datetime.now(UTC)
    copy = MENU_COPY[state.language]
    revision = state.revision

    def option(label: str, text: str, intent: str) -> MenuOption:
        return MenuOption(label, text, intent, revision)

    desk = option(copy["desk"], copy["desk"], "desk")
    confirm = option(copy["confirm"], copy["confirm"], "confirm")

    if state.awaiting:
        if state.kind == "reattempt" and state.day is not None and state.slot is not None:
            alternatives: list[MenuOption] = []
            for slot in SLOTS:
                if slot == state.slot or not valid_slot(state.day, slot, now):
                    continue
                label = f"{_date_label(state.language, state.day)} · {_slot_label(state.language, slot)}"
                alternatives.append(option(
                    label, f"{state.day.isoformat()} {_slot_label(state.language, slot)}", "slot",
                ))
            for day in _eligible_dates(now):
                if day == state.day or not valid_slot(day, state.slot, now):
                    continue
                label = f"{_date_label(state.language, day)} · {_slot_label(state.language, state.slot)}"
                alternatives.append(option(
                    label, f"{day.isoformat()} {_slot_label(state.language, state.slot)}", "date",
                ))
            confirmation = [confirm] if valid_slot(state.day, state.slot, now) else []
            return [*confirmation, *alternatives[:2], desk]
        return [confirm, desk]

    # Address data is collected as free text; only route to the desk by button.
    if state.kind != "reattempt" or "reattempt" not in state.policy.actions:
        return [desk]

    if state.pending_clock is not None:
        meridiem = [option("AM", "am", "meridiem"), option("PM", "pm", "meridiem")]
        if state.day is not None:
            slots = [_slot_label(state.language, slot) for slot in SLOTS
                     if valid_slot(state.day, slot, now)]
            meridiem.extend(option(label, label, "slot") for label in slots)
        return [*meridiem[:MAX_OPTIONS - 1], desk]

    if state.day is not None and state.slot is None:
        labels = [_slot_label(state.language, slot) for slot in SLOTS
                  if valid_slot(state.day, slot, now)]
        return [option(label, label, "slot") for label in labels[:MAX_OPTIONS - 1]] + [desk]

    if state.day is not None and state.slot is not None:
        return [confirm, desk]

    if state.day is None and state.slot is not None:
        dates = _eligible_dates(now, slot=state.slot)
        return [option(_date_label(state.language, day), day.isoformat(), "date")
                for day in dates[:MAX_OPTIONS - 1]] + [desk]

    extra: list[MenuOption] = []
    if state.reason_code == "COD_NOT_READY" and "prepaid" in state.policy.actions:
        extra.append(option(copy["prepaid"], copy["prepaid"], "action"))
    if state.reason_code == "CUSTOMER_REFUSED" and "rto" in state.policy.actions:
        extra.append(option(copy["rto"], copy["rto"], "action"))
    dates = _eligible_dates(now)
    limit = MAX_OPTIONS - 1 - len(extra)
    return [option(_date_label(state.language, day), day.isoformat(), "date")
            for day in dates[:limit]] + extra + [desk]
