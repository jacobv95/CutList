import pytest

from cutlist.units import (
    CM,
    IN_DEC,
    IN_FRAC,
    MM,
    format_length,
    format_size,
    parse_int,
    parse_length,
)


def test_parse_mm_bare_and_suffix():
    assert parse_length("600", MM) == 600
    assert parse_length("600mm", "in") == 600
    assert parse_length("60cm", MM) == 600
    assert parse_length("1.2m", MM) == 1200


def test_parse_inches_fractions_and_feet():
    assert parse_length("3/4\"", MM) == pytest.approx(19.05)
    assert parse_length("3/4", IN_FRAC) == pytest.approx(19.05)
    assert parse_length("12 3/4\"", MM) == pytest.approx(12.75 * 25.4)
    assert parse_length("12-3/4\"", MM) == pytest.approx(12.75 * 25.4)
    assert parse_length("6' 2 1/2\"", MM) == pytest.approx((74.5) * 25.4)
    assert parse_length("6'", MM) == pytest.approx(1828.8)
    assert parse_length('23.5"', MM) == pytest.approx(23.5 * 25.4)
    assert parse_length("½", IN_FRAC) == pytest.approx(12.7)


def test_parse_cm_and_in_dec():
    assert parse_length("2.5", CM) == 25.0
    assert parse_length("12.5", IN_DEC) == pytest.approx(12.5 * 25.4)


def test_format_lengths():
    assert format_length(600, MM) == "600"
    assert format_length(19.05, IN_FRAC) == "3/4"
    assert format_length(323.85, IN_FRAC) == "12 3/4"
    assert format_length(19.05, IN_FRAC, suffix=True) == '3/4"'
    assert format_length(12.7, IN_FRAC) == "1/2"
    assert format_length(317.5, IN_DEC) == "12.5"
    assert format_size(600, 450, MM) == "600×450"


def test_parse_int_validation():
    assert parse_int("12") == 12
    for bad in ("", "2.5", "-1", "abc"):
        with pytest.raises(ValueError):
            parse_int(bad)


def test_parse_invalid_lengths():
    for bad in ("", "abc", "1/0", "10//3"):
        with pytest.raises(ValueError):
            parse_length(bad, MM)
