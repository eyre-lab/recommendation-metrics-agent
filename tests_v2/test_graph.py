from insight_agent.agent import AnalyticsAgent
from insight_agent.plan import expected_scope
from tests_v2.test_plan import CAT

class Fixed:
    mode='fixed_branch_fixture'
    def __init__(self,outputs):self.outputs=iter(outputs)
    def complete(self,*args):return next(self.outputs),{'fixture':True}
class Search:
    def search(self,*args,**kwargs):return []
    def close(self):pass
class DB:
    def __init__(self):self.calls=0
    def execute(self,*args):self.calls+=1;return {'status':'ok','rows':[{'clicks':7,'source_rows':1}],'columns':['clicks','source_rows'],'truncated':False}

Q='2019-11-15的点击量';SQL='SELECT SUM(clicks) AS clicks FROM analytics_v2.rec_daily WHERE event_date >= :start_date AND event_date < :end_date ORDER BY clicks DESC LIMIT 201'

def test_bounded_field_repair(tmp_path):
    d=DB();p=expected_scope(Q,CAT)
    a=AnalyticsAgent(model=Fixed([{'sql':SQL.replace('SUM(clicks)','SUM(click_count)')},{'sql':SQL}]),retriever=Search(),executor=d,catalog=CAT,log_dir=tmp_path)
    r=a.ask(Q)
    assert r['status']=='answered' and len(r['attempts'])==2 and d.calls==1
    assert len(r['llm_calls'])==2 and r['attempts'][0]['validation']['error_kind']=='unknown_column'

def test_policy_no_repair(tmp_path):
    d=DB();p=expected_scope(Q,CAT)
    r=AnalyticsAgent(model=Fixed([{'sql':'SELECT * FROM pg_catalog.pg_authid'}]),retriever=Search(),executor=d,catalog=CAT,log_dir=tmp_path).ask(Q)
    assert r['status']=='blocked' and len(r['attempts'])==1 and d.calls==0

def test_semantic_repair_revalidates_and_preserves_plan(tmp_path):
    d=DB()
    r=AnalyticsAgent(model=Fixed([{'sql':SQL.replace('ORDER BY clicks DESC','ORDER BY clicks ASC')},{'sql':SQL}]),retriever=Search(),executor=d,catalog=CAT,log_dir=tmp_path).ask(Q)
    assert r['status']=='answered' and len(r['attempts'])==2 and d.calls==1
    assert r['attempts'][0]['validation']['error_kind']=='semantic_mismatch'
    assert r['plan']==expected_scope(Q,CAT)
