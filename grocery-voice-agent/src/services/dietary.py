"""Allergen and diet screening.

Missing data is treated conservatively: a product that isn't *labelled*
vegan is flagged for a vegan shopper rather than silently passed.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from src.models.schemas import Product, UserProfile

# Spoken/profile allergy names -> canonical allergen codes (FDA "major 9").
_ALLERGY_ALIASES: dict[str, set[str]] = {
    "peanut": {"peanut"},
    "groundnut": {"peanut"},
    "tree_nut": {"tree_nut"},
    "treenut": {"tree_nut"},
    "almond": {"tree_nut"},
    "cashew": {"tree_nut"},
    "walnut": {"tree_nut"},
    "pecan": {"tree_nut"},
    "nut": {"peanut", "tree_nut"},  # "nut allergy" -> be safe on both
    "dairy": {"dairy"},
    "milk": {"dairy"},
    "lactose": {"dairy"},
    "egg": {"egg"},
    "wheat": {"wheat"},
    "gluten": {"wheat"},
    "celiac": {"wheat"},
    "soy": {"soy"},
    "fish": {"fish"},
    "shellfish": {"shellfish"},
    "sesame": {"sesame"},
}

_ALLERGEN_LABELS = {"tree_nut": "tree nuts", "wheat": "wheat/gluten"}

_DIET_FLAGS = {
    "vegan", "vegetarian", "gluten_free", "dairy_free", "lactose_free",
    "nut_free", "peanut_free", "kosher", "halal",
}


def _norm(value: str) -> str:
    key = value.strip().lower().replace("-", "_").replace(" ", "_")
    for suffix in ("_allergy", "_allergies"):
        key = key.removesuffix(suffix)
    if key.endswith("s") and key not in {"halal"} and not key.endswith("ss"):
        key = key[:-1]
    return key


def canonical_allergens(allergies: list[str]) -> set[str]:
    codes: set[str] = set()
    for allergy in allergies:
        key = _norm(allergy)
        codes |= _ALLERGY_ALIASES.get(key, {key})
    return codes


def _label(code: str) -> str:
    return _ALLERGEN_LABELS.get(code, code.replace("_", " "))


@dataclass
class SafetyAssessment:
    allergen_conflict: bool = False
    diet_conflict: bool = False
    warnings: list[str] = field(default_factory=list)

    @property
    def safe(self) -> bool:
        return not (self.allergen_conflict or self.diet_conflict)


def assess(product: Product, profile: UserProfile) -> SafetyAssessment:
    result = SafetyAssessment()
    allergies = canonical_allergens(profile.allergies)

    for code in sorted(allergies & set(product.allergens)):
        result.allergen_conflict = True
        result.warnings.append(f"Contains {_label(code)}: conflicts with your {_label(code)} allergy.")
    for code in sorted((allergies & set(product.may_contain)) - set(product.allergens)):
        result.allergen_conflict = True
        result.warnings.append(f"May contain {_label(code)} (shared equipment): you have a {_label(code)} allergy.")

    for flag in profile.dietary_flags:
        key = flag.strip().lower().replace("-", "_").replace(" ", "_")
        if key in _DIET_FLAGS and key not in product.dietary_tags:
            result.diet_conflict = True
            result.warnings.append(f"Not labeled {key.replace('_', '-')}.")
    return result
