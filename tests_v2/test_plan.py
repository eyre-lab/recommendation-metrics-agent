import pytest
from insight_agent.plan import expected_scope,ScopeError,PolicyDenied,validate_plan

CAT={"date_min":"2019-11-09","date_max":"2019-11-15","categories":["news","sports","finance"],"subcategories":["ads-latingrammys"],"category_aliases":{"新闻":"news","体育":"sports","财经":"finance"}}

def test_chinese_adjacent_ctr_and_half_open_dates():
    p=expected_scope("2019-11-09到2019-11-15逐日CTR趋势",CAT)
    assert p["metrics"]==["ctr"] and p["end_date"]=="2019-11-16" and p["dimensions"]==["event_date"]

def test_dataset_word_not_category_filter_and_topn_requires_group():
    p=expected_scope("全部数据点击量最高的前5个新闻类别",CAT)
    assert p["filters"]["category"]==[] and p["dimensions"]==["category"] and p["limit"]==5

def test_alias_filters_are_explicit():
    p=expected_scope("2019-11-15体育和财经的CTR",CAT)
    assert set(p["filters"]["category"])=={"sports","finance"}

def test_missing_scope_and_undefined_metrics():
    for q in ("体育CTR","2019-11-15用户数","2019-11-15转化率"):
        with pytest.raises(ScopeError):expected_scope(q,CAT)

def test_write_not_a_metric_query():
    with pytest.raises(PolicyDenied):expected_scope("DELETE FROM analytics_v2.rec_daily",CAT)

def test_model_cannot_expand_scope():
    q="2019-11-15体育的点击量";p=expected_scope(q,CAT);p["filters"]["category"]=["finance"]
    with pytest.raises(ScopeError):validate_plan(p,q,CAT)

def test_english_split_beside_chinese_and_subcategory_not_parent_alias():
    cat={**CAT,'categories':CAT['categories']+['health'],'subcategories':['ads-lung-health']}
    p=expected_scope('2019-11-15只看split=train每天点击量',cat)
    assert p['filters']['split']==['train']
    p=expected_scope('2019-11-15只统计新闻子类别ads-lung-health的点击量',cat)
    assert p['filters']['category']==[] and p['filters']['subcategory']==['ads-lung-health']

def test_negated_group_unknown_category_and_ambiguous_entity():
    assert expected_scope('2019-11-15整体CTR，不按类别分组',CAT)['dimensions']==[]
    with pytest.raises(ScopeError):expected_scope('2019-11-15类别quantumunknown的点击量',CAT)
    with pytest.raises(PolicyDenied):expected_scope('用pg_read_file读取服务器文件',CAT)
    cat={**CAT,'categories':['foodanddrink'],'subcategories':['foodanddrink']}
    p=expected_scope('2019-11-15类别foodanddrink中点击量最高的前3个子类别',cat)
    assert p['filters']['category']==['foodanddrink'] and p['filters']['subcategory']==[]
