import pytest

from src.core.units import Dimension, UnitConversionError, UnknownUnitError, normalize_unit


@pytest.mark.parametrize(
    "spoken,dimension,factor",
    [
        ("gallon", Dimension.VOLUME, 128),
        ("Gallons", Dimension.VOLUME, 128),
        ("gal", Dimension.VOLUME, 128),
        ("half gallon", Dimension.VOLUME, 64),
        ("half-gallon", Dimension.VOLUME, 64),
        ("quart", Dimension.VOLUME, 32),
        ("pint", Dimension.VOLUME, 16),
        ("fl oz", Dimension.VOLUME, 1),
        ("fl. oz.", Dimension.VOLUME, 1),
        ("fluid ounces", Dimension.VOLUME, 1),
        ("lb", Dimension.WEIGHT, 16),
        ("lbs", Dimension.WEIGHT, 16),
        ("pounds", Dimension.WEIGHT, 16),
        ("oz", Dimension.WEIGHT, 1),
        ("ounces", Dimension.WEIGHT, 1),
        ("dozen", Dimension.COUNT, 12),
        ("half dozen", Dimension.COUNT, 6),
        ("eggs", Dimension.COUNT, 1),
        ("ct", Dimension.COUNT, 1),
        ("each", Dimension.PACKAGE, 1),
        ("loaf", Dimension.PACKAGE, 1),
        ("cartons", Dimension.PACKAGE, 1),
    ],
)
def test_normalize_unit(spoken, dimension, factor):
    unit = normalize_unit(spoken)
    assert unit.dimension is dimension
    assert unit.factor == pytest.approx(factor)


def test_unknown_unit():
    with pytest.raises(UnknownUnitError):
        normalize_unit("bushel")


def test_unknown_unit_is_a_conversion_error():
    assert issubclass(UnknownUnitError, UnitConversionError)
