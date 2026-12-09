from fastapi.testclient import TestClient
from insight_agent.api import create_app

class Fake:
    def ask(self,q):return {"status":"answered","question":q,"mode":"fixed_branch_fixture","rows":[]}
    def close(self):pass

def test_query_contract_and_length():
    with TestClient(create_app(Fake())) as client:
        assert client.post('/api/v2/query',json={'question':'query'}).json()['mode']=='fixed_branch_fixture'
        assert client.post('/api/v2/query',json={'question':''}).status_code==422
        assert client.post('/api/v2/query',json={'question':'x'*2001}).status_code==422

def test_host_origin_and_trace_boundaries():
    with TestClient(create_app(Fake())) as c:
        assert c.get('/api/v2/health',headers={'Host':'evil.test'}).status_code==403
        assert c.post('/api/v2/query',json={'question':'q'},headers={'Origin':'https://evil.test'}).status_code==403
        assert c.get('/api/v2/traces/not-a-trace').status_code==400
        assert c.get('/api/v2/traces/aaaaaaaaaaaaaaaa').status_code==404
        assert c.get('/db_v2.local.json').status_code==404

def test_static_and_schema():
    with TestClient(create_app(Fake())) as c:
        assert 'RecScope' in c.get('/').text
        assert '/api/v2/query' in c.get('/openapi.json').json()['paths']
