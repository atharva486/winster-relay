"""Local extraction of structured address and delivery outcome requests."""

import json
import re
import unicodedata
from dataclasses import asdict, dataclass, replace

from dellivery.scheduling import SLOT_WORDS, contains

PREPAID = (
    "pay online", "online pay", "payment link", "upi link", "online payment",
    "ऑनलाइन भुगतान", "भुगतान लिंक", "ஆன்லைனில் செலுத்தலாமா", "பணம் செலுத்தும் இணைப்பு",
)
RETURN = (
    "return it", "return the parcel", "cancel it", "cancel karo", "never ordered",
    "didn't order", "did not order", "haven't ordered", "have not ordered", "not my order",
    "order hi nahi kiya", "wapas le jao", "वापस ले", "रद्द कीजिए", "ऑर्डर नहीं किया",
    "ரத்து செய்யுங்கள்", "திருப்பி அனுப்புங்கள்", "ஆர்டர் செய்யவில்லை",
)
ADDRESS = (
    "address", "house no", "house number", "ghar ka number", "पता", "मकान नंबर",
    "முகவரி", "வீட்டு எண்", "pincode", "pin code", "landmark", "पिनकोड", "பின்கோடு",
)
WITHDRAWALS = (
    "don't deliver", "do not deliver", "don't come", "do not come", "don't return", "do not return",
    "don't cancel", "do not cancel",
    "don't want to return", "do not want to return", "don't want a payment link", "do not want a payment link",
    "don't pay online", "do not pay online", "don't send a payment link", "do not send a payment link",
    "don't send the payment link", "do not send the payment link", "don't go ahead", "do not go ahead",
    "don't update the address", "do not update the address", "wapas mat bhejo", "link mat bhejo",
    "वापस मत भेजो", "लिंक मत भेजो", "திருப்பி அனுப்ப வேண்டாம்", "இணைப்பு அனுப்ப வேண்டாம்",
)
SENSITIVE_LABELS = (
    "otp", "one-time password", "verification code", "cvv", "cvc", "upi pin", "atm pin",
    "card number", "credit card number", "debit card number", "ओटीपी", "कार्ड नंबर",
    "यूपीआई पिन", "ஓடிபி", "கார்டு எண்", "யுபிஐ பின்",
)
PIN_NAME = r"(?:pincode|pin\s+code|postal\s+code|pin|पिनकोड|பின்கோடு)"
ADDRESS_LABEL = r"(?:full\s+address|corrected\s+address|new\s+address|address|पता|முகவரி)"
LANDMARK_START = (
    r"(?:um+\s+|uh+\s+)?(?:it(?:['’]?s|\s+is)\s+)?"
    r"(?:near|landmark|लैंडमार्क)\s*[:\-]?\s+"
)
LANDMARK_END = r"\s+(?:ke\s+(?:paas|samne|saamne|samane|smane)|के\s+(?:पास|सामने)|அருகில்)[.!।]*$"
HOUSE_PREFIX = r"^(?:it\s+is\s+|(?:my\s+)?(?:full\s+|new\s+)?address\s*(?:is|:)|पता\s*[:\-]|முகவரி\s*[:\-])\s*"
SLOT_NAMES = "|".join(re.escape(word) for words in SLOT_WORDS.values() for word in words)
DATE_AND_WINDOW = re.compile(
    rf"(?:\d{{4}}-\d{{2}}-\d{{2}}|\d{{1,2}}(?:st|nd|rd|th)?(?:\s+ko)?) "
    rf"(?:{SLOT_NAMES})(?: ko)?[.!?।]*",
    re.I,
)


@dataclass(frozen=True, repr=False)
class AddressDraft:
    line1: str | None = None
    landmark: str | None = None
    pincode: str | None = None

    def encode(self) -> bytes:
        return json.dumps(asdict(self), ensure_ascii=False).encode()

    @classmethod
    def decode(cls, payload: bytes) -> "AddressDraft":
        return cls(**json.loads(payload))

    @property
    def complete(self) -> bool:
        return bool(self.line1 and self.landmark and valid_pincode(self.pincode))


def valid_pincode(value: str | None) -> bool:
    return value is not None and re.fullmatch(r"[1-9][0-9]{5}", value) is not None


def contains_payment_credentials(text: str) -> bool:
    return contains(text, SENSITIVE_LABELS) or bool(re.search(r"(?<!\d)\d(?:[ -]?\d){12,}(?!\d)", text))


def parse_address(text: str, draft: AddressDraft) -> AddressDraft:
    normalized = unicodedata.normalize("NFKC", text).strip()
    if DATE_AND_WINDOW.fullmatch(" ".join(normalized.split())):
        return draft
    pin_matches = list(re.finditer(rf"{PIN_NAME}\s*[:\-]?\s*(\d+)", normalized, flags=re.I))
    bare = re.findall(r"(?<![\w-])\d{5,6}(?![\w-])", normalized)
    pincode = draft.pincode
    if pin_matches or bare:
        matches = [m.group(1) for m in pin_matches] + bare
        pins = {
            "".join(str(unicodedata.decimal(digit)) for digit in entry) for entry in matches
        }
        pincode = next(iter(pins)) if len(pins) == 1 else ""

    line1, landmark = _address_parts(normalized, draft)
    return replace(draft, line1=line1, landmark=landmark, pincode=pincode)


def _address_parts(text: str, draft: AddressDraft) -> tuple[str | None, str | None]:
    label = re.search(rf"{ADDRESS_LABEL}\s*[:\-]\s*", text, flags=re.I)
    if label:
        text = text[label.end():]
    else:
        text = re.split(r"[.!?।]\s+", text)[-1]
    text = re.sub(HOUSE_PREFIX, "", text, flags=re.I)
    parts = [part.strip() for part in text.split(",")]
    lines = []
    landmark = draft.landmark
    for part in parts:
        if re.fullmatch(rf"(?:{PIN_NAME}\s*[:\-]?\s*)?\d{{5,}}(?:\s+\w+)?", part, flags=re.I):
            continue
        start = re.match(LANDMARK_START, part, flags=re.I)
        end = re.search(LANDMARK_END, part, flags=re.I)
        if start or end:
            landmark = part[start.end() if start else 0:end.start() if end else len(part)].strip(" .")
        elif part:
            lines.append(part)
    candidate = ", ".join(lines).strip(" .")
    # Retain the line on landmark/PIN-only turns. A line requires a house/flat identifier.
    if re.search(r"(?<!\d)\d{1,4}(?!\d)", candidate) and re.search(r"[^\W\d_]", candidate):
        if not re.match(rf"^{PIN_NAME}\b", candidate, flags=re.I):
            return candidate, landmark
    return draft.line1, landmark


def requested_outcomes(text: str) -> set[str]:
    actions = set()
    for kind, words in (("address_update", ADDRESS), ("prepaid", PREPAID), ("rto", RETURN)):
        if contains(text, words):
            actions.add(kind)
    return actions
