"""Local conversation safety responses that never authorize a shipment write."""

from dellivery.scheduling import contains

ABUSE = (
    "stop wasting my time", "idiot", "idiots", "go to hell", "shut up", "pagal", "bekaar",
    "dimaag mat khao", "बेकार", "परेशान मत करो", "பயனற்றவர்கள்", "தொல்லை செய்யாதீர்கள்",
)
OFF_TOPIC = (
    "cricket", "who won the match", "score", "match kaun", "recommend a good phone",
    "phone batao", "मैच कौन", "மேட்ச் யார்",
)
DELIVERY_WORDS = (
    "deliver", "delivery", "parcel", "shipment", "awb", "डिलीवरी", "पार्सल", "பார்சல்", "விநியோகம்",
)
FINANCIAL = (
    "refund", "discount", "free delivery", "percent off", "cashback",
    "छूट", "रिफंड", "मुफ्त", "தள்ளுபடி", "இலவச விநியோகம்",
)


def is_off_topic(text: str) -> bool:
    return contains(text, OFF_TOPIC) and not contains(text, DELIVERY_WORDS)
