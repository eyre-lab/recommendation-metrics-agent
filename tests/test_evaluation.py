"""Checks that the evaluation cannot award correctness to duplicate/intent errors."""
from scripts.evaluate import rows_match, spec_match, first_output, summarize


def test_unordered_comparison_consumes_duplicate_rows():
    actual = [{"n": 1}, {"n": 1}]
    gold = [{"n": 1}, {"n": 2}]
    assert not rows_match(actual, gold, ordered=False)
    assert rows_match(actual, [{"n": 1}, {"n": 1}], ordered=False)


def test_order_is_part_of_correctness_when_requested():
    left = [{"surface": "前排", "ctr": "1.0"}, {"surface": "后排", "ctr": "0.1"}]
    assert not rows_match(left, list(reversed(left)), ordered=True)
    assert rows_match(left, list(reversed(left)), ordered=False)


def test_decimal_tolerance_does_not_equate_null_with_zero():
    assert rows_match([{"ctr": "0.11011011011"}], [{"ctr": 0.1101101101101101}])
    assert not rows_match([{"ctr": None}], [{"ctr": 0}])
    assert not rows_match([{"ctr": "0.110111"}], [{"ctr": 0.1101101101101101}])


def test_wrong_date_scope_fails_even_when_rows_happen_to_match():
    gold = {"metric":"ctr", "start_date":"2021-06-25", "end_date":"2021-07-07",
            "dimensions":[], "grain":"total", "surfaces":[], "order":"desc"}
    actual = {**gold, "timezone":"Asia/Shanghai", "limit":200, "end_date":"2021-07-08"}
    assert not spec_match(actual, gold)


def test_counterfactual_a_stops_at_first_unknown_field_failure():
    result = {"status":"answered", "attempts":[
        {"validation":{"ok":False, "repairable":True}},
        {"validation":{"ok":True}, "execution":{"status":"ok", "rows":[{"clicks":1,"source_rows":1}]}}
    ]}
    assert first_output(result) == ("stopped", [])


def test_empty_aggregate_row_becomes_no_data_for_first_candidate():
    result = {"attempts":[{"validation":{"ok":True},
                "execution":{"status":"ok", "rows":[{"ctr":None,"source_rows":0}]}}]}
    assert first_output(result) == ("no_data", [])
