import pytest

from app.number_consistency import find_mismatches


@pytest.mark.parametrize(
    "text,values",
    [
        pytest.param(
            "The mean was M = 3.42 (SD = 1.10).", {"M": 3.4166, "SD": 1.1}, id="table-value-rounds-to-the-reported-number"
        ),
        pytest.param("SD = 1.10", {"SD": 1.1}, id="trailing-zeros-count-as-reported-precision"),
    ],
)
def test_a_number_that_matches_the_table_at_the_reported_precision_passes(text, values):
    assert find_mismatches(text, values) == {"mismatches": [], "unverified": []}


def test_a_number_that_differs_from_the_table_is_flagged_with_both_values():
    result = find_mismatches("The mean was M = 3.52.", {"M": 3.4166})
    assert result["mismatches"] == [{"label": "M", "text": "3.52", "table": 3.4166}]


def test_negative_values_are_compared_too():
    assert find_mismatches("r = -0.31", {"r": -0.3128})["mismatches"] == []
    assert find_mismatches("r = 0.31", {"r": -0.3128})["mismatches"] != []


def test_a_label_with_no_table_value_is_unverified_not_passed():
    result = find_mismatches("Scores were t = 2.10.", {"M": 3.4})
    assert result == {"mismatches": [], "unverified": ["t"]}


def test_a_half_way_value_is_rounded_half_up_as_apa_prints_it():
    assert find_mismatches("r = 0.13", {"r": 0.125})["mismatches"] == []
    assert find_mismatches("r = 0.12", {"r": 0.125})["mismatches"] != []


@pytest.mark.parametrize(
    "text,values",
    [
        pytest.param("d = -0.13", {"d": -0.125}, id="a-negative-half-way-value-rounds-away-from-zero"),
        pytest.param("b = 0.00", {"b": -0.001}, id="a-tiny-negative-value-is-not-printed-with-a-minus-sign"),
    ],
)
def test_negative_value_rounding_edge_cases_are_not_mismatches(text, values):
    assert find_mismatches(text, values)["mismatches"] == []
