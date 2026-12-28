"""US grocery unit vocabulary and conversion.

Every spoken unit maps to a dimension and a factor relative to that
dimension's base unit:

* VOLUME  -> fluid ounces   (gallon = 128 fl oz)
* WEIGHT  -> ounces         (lb = 16 oz)
* COUNT   -> single pieces  (dozen = 12)
* PACKAGE -> one sellable unit (each, loaf, jar, carton, ...)

"oz" is ambiguous in American speech: "64 oz of milk" means fluid ounces.
`normalize_unit` returns it as WEIGHT; `resolve_quantity` reinterprets it as
VOLUME when the product is a liquid.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.models.schemas import Product


class Dimension(str, Enum):
    VOLUME = "volume"
    WEIGHT = "weight"
    COUNT = "count"
    PACKAGE = "package"


class UnitConversionError(ValueError):
    """The requested unit can't be applied to this product."""


class UnknownUnitError(UnitConversionError):
    """The unit isn't in the vocabulary at all."""


@dataclass(frozen=True)
class Unit:
    canonical: str
    dimension: Dimension
    factor: float  # multiples of the dimension's base unit


_ML_PER_FL_OZ = 29.5735

_UNITS: dict[str, Unit] = {}


def _reg(canonical: str, dimension: Dimension, factor: float, *aliases: str) -> None:
    unit = Unit(canonical, dimension, factor)
    for alias in (canonical, *aliases):
        _UNITS[alias] = unit


_reg("gal", Dimension.VOLUME, 128, "gallon", "gallons", "gals")
_reg("half_gal", Dimension.VOLUME, 64, "half gallon", "half gallons", "halfgallon", "1/2 gallon", "1/2 gal")
_reg("qt", Dimension.VOLUME, 32, "quart", "quarts", "qts")
_reg("pt", Dimension.VOLUME, 16, "pint", "pints", "pts")
_reg("cup", Dimension.VOLUME, 8, "cups")
_reg("fl_oz", Dimension.VOLUME, 1, "fl oz", "floz", "fluid ounce", "fluid ounces", "fl ounce", "fl ounces")
_reg("l", Dimension.VOLUME, 1000 / _ML_PER_FL_OZ, "liter", "liters", "litre", "litres")
_reg("ml", Dimension.VOLUME, 1 / _ML_PER_FL_OZ, "milliliter", "milliliters", "millilitre", "millilitres")

_reg("lb", Dimension.WEIGHT, 16, "lbs", "pound", "pounds", "#")
_reg("oz", Dimension.WEIGHT, 1, "ounce", "ounces", "ozs")
_reg("kg", Dimension.WEIGHT, 1000 / 28.3495, "kilo", "kilos", "kilogram", "kilograms")
_reg("g", Dimension.WEIGHT, 1 / 28.3495, "gram", "grams")

_reg("ct", Dimension.COUNT, 1, "count", "piece", "pieces", "pc", "pcs", "egg", "eggs", "apple", "apples")
_reg("dozen", Dimension.COUNT, 12, "dozens", "doz", "dz")
_reg("half_dozen", Dimension.COUNT, 6, "half dozen", "half a dozen")

_reg(
    "each",
    Dimension.PACKAGE,
    1,
    "ea", "item", "items", "unit", "units", "pack", "packs", "package", "packages", "pkg",
    "carton", "cartons", "jug", "jugs", "bottle", "bottles", "jar", "jars", "loaf", "loaves",
    "bag", "bags", "box", "boxes", "can", "cans", "container", "containers", "tub", "tubs",
    "bunch", "bunches", "head", "heads", "case", "cases",
)


def normalize_unit(spoken: str) -> Unit:
    key = re.sub(r"\s+", " ", spoken.strip().lower().replace("-", " ").replace(".", "")).strip()
    if key in _UNITS:
        return _UNITS[key]
    raise UnknownUnitError(f"Unknown unit: {spoken!r}")


@dataclass(frozen=True)
class QuantityResolution:
    """How a spoken request maps onto what is actually sold."""

    quantity: float  # packages (sold_by=package) or pounds (sold_by=weight)
    billed_unit: str  # "each" or "lb"
    estimated: bool = False
    rounded_up: bool = False


# Allow 1% slack so "64 oz" of a 0.5 gal carton isn't rounded to 2 by float noise.
_ROUND_TOLERANCE = 0.01


def _product_amount_in_base(product: Product) -> tuple[Dimension, float]:
    unit = normalize_unit(product.unit_of_measure)
    return unit.dimension, unit.factor * product.unit_size


def resolve_quantity(quantity: float, spoken_unit: str, product: Product) -> QuantityResolution:
    if quantity is None or not math.isfinite(quantity) or quantity <= 0:
        raise UnitConversionError("Quantity must be a positive number.")

    unit = normalize_unit(spoken_unit)
    product_dim, product_base = _product_amount_in_base(product)

    if product.sold_by == "weight":
        return _resolve_weight(quantity, unit, product)

    # Liquids: "oz" spoken by an American shopper means fluid ounces.
    if unit.dimension is Dimension.WEIGHT and product_dim is Dimension.VOLUME and unit.canonical == "oz":
        unit = _UNITS["fl_oz"]

    if unit.dimension is Dimension.PACKAGE:
        packages = quantity
    elif unit.dimension is product_dim:
        packages = quantity * unit.factor / product_base
    else:
        raise UnitConversionError(
            f"{product.name} is sold by {product.unit_size:g} {product.unit_of_measure}; "
            f"can't measure it in {spoken_unit}."
        )

    whole = math.ceil(packages - _ROUND_TOLERANCE)
    whole = max(whole, 1)
    rounded_up = not math.isclose(whole, packages, abs_tol=_ROUND_TOLERANCE)
    return QuantityResolution(quantity=float(whole), billed_unit="each", rounded_up=rounded_up)


def _resolve_weight(quantity: float, unit: Unit, product: Product) -> QuantityResolution:
    if unit.dimension is Dimension.WEIGHT:
        pounds = quantity * unit.factor / 16
        return QuantityResolution(quantity=round(pounds, 3), billed_unit="lb")
    if unit.dimension in (Dimension.COUNT, Dimension.PACKAGE):
        if not product.avg_weight_lb:
            raise UnitConversionError(f"{product.name} is sold by the pound; please say a weight.")
        count = quantity * (unit.factor if unit.dimension is Dimension.COUNT else 1)
        return QuantityResolution(
            quantity=round(count * product.avg_weight_lb, 3), billed_unit="lb", estimated=True
        )
    raise UnitConversionError(f"{product.name} is sold by the pound, not by volume.")
