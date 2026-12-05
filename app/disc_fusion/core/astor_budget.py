"""Conservative English budget-clause reader for the offline group-trip pilot."""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

from app.disc_fusion.models.fusion import HotelCenterBudgetException, Requirement

_NUMBER = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:\s+million)?"
_VND_AMOUNT = rf"(?:VND\s+{_NUMBER}|{_NUMBER}\s+VND)"
_AMOUNT = rf"(?P<amount>{_VND_AMOUNT})"
_TRIP_INTRO = r"(?:(?:i['’]m|we['’]re) (?:visiting|travel(?:l)?ing to) [\w '-]+ for (?:\d+|one|two|three|four|five|six|seven) days?,? and )?"
_CAP_CLAUSE = rf"{_TRIP_INTRO}(?:the )?total(?: (?:cost|budget))? (?:is at most|must not exceed|cannot exceed)"
_HOTEL_EXCEPTION = re.compile(
    rf"{_CAP_CLAUSE} {_AMOUNT},? but (?:(?:it|we) (?:may|can) go up to) (?P<higher>{_VND_AMOUNT})"
    r" (?:only )?if the hotel is within (?P<distance>\d+(?:\.\d+)?) km of (?:the )?city cent(?:er|re)",
    re.IGNORECASE,
)
_BUDGET_CUES = re.compile(
    r"\b(?:budget|VND|USD|EUR|GBP|dong)\b|[$€£₫]|\b\d+(?:\.\d+)?\s+million\b",
    re.IGNORECASE,
)
_QUALIFIER_START = re.compile(r"^(?:unless|except|only if|(?:that|the limit) (?:only )?applies)\b", re.IGNORECASE)
_RULES = tuple((role, op, re.compile(pattern, re.IGNORECASE)) for role, op, pattern in (
    ("budget_cap", "lte", rf"{_CAP_CLAUSE} {_AMOUNT}"),
    ("budget_cap", "lt", rf"(?:the )?total (?:cost|budget) (?:must be|is) under {_AMOUNT}"),
    ("budget_cap", "lte", rf"our group only has {_AMOUNT},? and we can['’]t put in any more"),
    ("budget_cap", "lte", rf"if the total comes to more than {_AMOUNT},? we['’]ll have to postpone the trip"),
    ("budget_cap", "lte", rf"the group has put together {_AMOUNT} and won['’]t contribute any more"),
    ("budget_target", "lte", rf"(?:(?:i['’]m thinking|we['’]re thinking|(?:the )?total budget is|my budget is) )?(?:around|about) {_AMOUNT}"),
    ("budget_target", "lte", rf"ideally,? (?:i['’]d keep it within|stay within|the total cost would be) {_AMOUNT}"),
    ("target_reference", "lte", rf"(?P<other_preference>[^,]+), but staying within {_AMOUNT} matters more"),
    ("target_reference", "lte", rf"i['’]d choose a plan within {_AMOUNT} even if it meant (?P<other_preference>.+)"),
))


@dataclass(frozen=True)
class EnglishBudgetEvidence:
    constraints: tuple[Requirement, ...]
    unresolved_clauses: tuple[str, ...]

    def confirmed_requirements(self) -> tuple[Requirement, ...]:
        if self.unresolved_clauses:
            raise ValueError("Unverified budget clause(s): " + " | ".join(self.unresolved_clauses))
        return self.constraints


def _vnd_amount(raw: str) -> int | None:
    amount = raw.lower().replace("vnd", "").replace(",", "").strip()
    number = Decimal(amount.removesuffix("million").strip())
    if amount.endswith("million"):
        number *= 1_000_000
    return int(number) if number == number.to_integral_value() else None


def _requirement(role: str, op: str, value: int, clause: str, **extra) -> Requirement:
    return Requirement(
        id=role, target="total_cost", operator=op, value=value, unit="VND",
        modality="must" if role == "budget_cap" else "prefer",
        measurement_scope="per_group", period="per_trip",
        evidence_references=[f"text:{clause}"], **extra,
    )


def _record(requirements: dict[str, Requirement], requirement: Requirement) -> bool:
    prior = requirements.get(requirement.id)
    if prior is None:
        requirements[requirement.id] = requirement
        return True
    if (prior.operator, prior.value, (prior.model_extra or {}).get("guard")) != (
        requirement.operator, requirement.value, (requirement.model_extra or {}).get("guard")
    ):
        return False
    prior.evidence_references.extend(requirement.evidence_references)
    return True


def read_group_trip_budget(text: str) -> EnglishBudgetEvidence:
    """Read supported VND clauses in a supplied whole-group, whole-trip context."""
    requirements: dict[str, Requirement] = {}
    unresolved: list[str] = []
    for clause in re.split(r"(?<=[.!?])\s+", text.strip()):
        if not _BUDGET_CUES.search(clause):
            if requirements and _QUALIFIER_START.match(clause):
                unresolved.append(clause)
            continue
        statement = clause.strip().rstrip(".!?").strip()
        conditional = _HOTEL_EXCEPTION.fullmatch(statement)
        if conditional is not None:
            base = _vnd_amount(conditional["amount"])
            higher = _vnd_amount(conditional["higher"])
            if base is None or higher is None or higher <= base:
                unresolved.append(clause)
            else:
                exception = HotelCenterBudgetException(
                    max_cost_vnd=higher, max_center_distance_km=Decimal(conditional["distance"]),
                )
                cap = _requirement("budget_cap", "lte", base, clause, guard=exception.model_dump(mode="json"))
                if not _record(requirements, cap):
                    unresolved.append(clause)
            continue
        for role, op, rule in _RULES:
            match = rule.fullmatch(statement)
            if match is None:
                continue
            number = _vnd_amount(match["amount"])
            if number is None:
                unresolved.append(clause)
                break
            if role == "target_reference":
                target = requirements.get("budget_target")
                if target is None or target.value != number or _BUDGET_CUES.search(match["other_preference"]):
                    unresolved.append(clause)
                else:
                    target.evidence_references.append(f"text:{clause}")
                break
            if not _record(requirements, _requirement(role, op, number, clause)):
                unresolved.append(clause)
            break
        else:
            unresolved.append(clause)
    return EnglishBudgetEvidence(tuple(requirements.values()), tuple(unresolved))
