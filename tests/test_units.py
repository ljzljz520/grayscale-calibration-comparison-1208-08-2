import pytest

from graycard.core.units import (Calibration, DENSITY, RAW_DN,
                                 UnitError, density_to_reflect_pct,
                                 reflect_pct_to_density, from_density, to_density)


def test_density_reflectance_roundtrip():
    for d in [0.0, 0.3, 1.05, 2.7]:
        r = density_to_reflect_pct(d)
        assert r == pytest.approx(100 * 10 ** -d)
        assert reflect_pct_to_density(r) == pytest.approx(d)


def test_reflectance_nonlinear():
    # Equal tone steps in density are unequal steps in reflectance percent.
    step_a = density_to_reflect_pct(0.3) - density_to_reflect_pct(0.45)
    step_b = density_to_reflect_pct(1.2) - density_to_reflect_pct(1.35)
    assert step_a != pytest.approx(step_b)
    assert step_a > step_b


def test_raw_requires_calibration():
    with pytest.raises(UnitError):
        to_density(1000.0, RAW_DN)
    cal = Calibration("c1", gain=0.001, offset=-0.02, saturated_dn=4000)
    assert to_density(1000.0, RAW_DN, cal) == pytest.approx(0.98)
    assert from_density(0.98, RAW_DN, cal) == pytest.approx(1000.0)


def test_unknown_unit():
    with pytest.raises(UnitError):
        to_density(1.0, "furlongs")
    with pytest.raises(UnitError):
        from_density(1.0, "furlongs")


def test_density_passthrough():
    assert to_density(1.2, DENSITY) == 1.2
    assert from_density(1.2, DENSITY) == 1.2


def test_nonpositive_reflectance_rejected():
    with pytest.raises(UnitError):
        reflect_pct_to_density(0.0)
