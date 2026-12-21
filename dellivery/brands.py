"""Validated, deployment-owned brand policy."""

import json
from dataclasses import dataclass
from typing import Literal

ACTIONS = frozenset({"reattempt", "address_update", "prepaid", "rto"})
LANGUAGES = ("en", "hinglish", "hi", "ta")


@dataclass(frozen=True)
class BrandPolicy:
    tone: Literal["standard", "concise"] = "standard"
    actions: frozenset[str] = ACTIONS
    languages: frozenset[str] = frozenset(LANGUAGES)

    def opener_language(self, preferred: str | None) -> str:
        if preferred in LANGUAGES:
            return preferred
        return next(language for language in LANGUAGES if language in self.languages)


DEFAULT = BrandPolicy()


def _values(raw, supported, name, *, allow_empty=False) -> frozenset[str]:
    if not isinstance(raw, list) or any(not isinstance(value, str) for value in raw):
        raise ValueError(f"Brand {name} must be a list")
    values = frozenset(raw)
    if (not allow_empty and not values) or not values.issubset(supported):
        raise ValueError(f"Brand {name} contains unsupported values")
    return values


def parse_brand_policies(raw: str | None) -> dict[str, BrandPolicy]:
    if not raw:
        return {}
    try:
        content = json.loads(raw)
    except json.JSONDecodeError:
        raise ValueError("Invalid brand policy JSON") from None
    if not isinstance(content, dict):
        raise ValueError("Brand policies must be keyed by brand name")

    policies = {}
    for name, settings in content.items():
        key = name.strip().casefold()
        if not key or key in policies or not isinstance(settings, dict):
            raise ValueError("Invalid or duplicate brand policy")
        if set(settings) - {"tone", "actions", "languages"}:
            raise ValueError("Brand policy contains unknown fields")
        tone = settings.get("tone", "standard")
        if tone not in ("standard", "concise"):
            raise ValueError("Unsupported brand tone")
        policies[key] = BrandPolicy(
            tone,
            _values(settings.get("actions", list(ACTIONS)), ACTIONS, "actions", allow_empty=True),
            _values(settings.get("languages", list(LANGUAGES)), LANGUAGES, "languages"),
        )
    return policies
