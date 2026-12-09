import pytest
from app.spec import Clarification, date_window, preflight, bind_intent


@pytest.mark.parametrize("question,expected", [
    ("2026-10-01到2026-10-02", ("2026-10-01", "2026-10-03")),
    ("2024年2月28日到2024年2月29日", ("2024-02-28", "2024-03-01")),
    ("2026-12-31", ("2026-12-31", "2027-01-01")),
])
def test_half_open_date_windows(question, expected):
    assert date_window(question) == expected


@pytest.mark.parametrize("question", ["上周", "2026-02-29", "2026-10-02到2026-10-01", "2026-10-02之前", "2020-01-01到2026-01-01"])
def test_ambiguous_invalid_or_unbounded_date(question):
    with pytest.raises(Clarification): date_window(question)


@pytest.mark.parametrize("question", ["2026-10-01转化率", "2026-10-01平均日点击率", "2026-10-01首页CTR", "2026-10-01按月曝光", "2026-10-01曝光最高的渠道"])
def test_undefined_metrics_and_scope(question):
    with pytest.raises(Clarification): preflight(question)


def test_model_cannot_switch_metric():
    with pytest.raises(Clarification):
        bind_intent("2026-10-01点击量", {"metric": "impressions"}, ("2026-10-01", "2026-10-02"))
