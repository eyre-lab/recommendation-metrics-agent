"""HTTP boundary tests use an injected agent; they do not measure model quality."""
import http.client
import json
import threading

import pytest

from app.server import create_server


class FakeAgent:
    def __init__(self):
        self.calls = []

    def ask(self, question, repair=True):
        self.calls.append((question, repair))
        return {"status": "answered", "message": "完成", "rows": [{"ctr": 0.095}], "columns": ["ctr"]}


@pytest.fixture
def server():
    agent = FakeAgent()
    server = create_server(port=0, agent=agent)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server, agent
    server.shutdown()
    server.server_close()
    thread.join(timeout=2)


def request(server, method, path, payload=None, headers=None):
    connection = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=3)
    body = json.dumps(payload).encode() if payload is not None else None
    request_headers = {"Content-Type": "application/json", **(headers or {})}
    connection.request(method, path, body=body, headers=request_headers)
    response = connection.getresponse()
    status, body, response_headers = response.status, response.read(), dict(response.getheaders())
    connection.close()
    return status, body, response_headers


def test_static_routes_cannot_read_other_files(server):
    instance, _ = server
    status, body, headers = request(instance, "GET", "/")
    assert status == 200 and "推荐指标分析 Agent" in body.decode()
    assert "frame-ancestors 'none'" in headers["Content-Security-Policy"]
    assert request(instance, "GET", "/../../config.json")[0] == 404
    assert request(instance, "GET", "/app.js")[0] == 200
    assert request(instance, "GET", "/style.css")[0] == 200


def test_valid_question_and_repair_pass_to_agent(server):
    instance, agent = server
    status, body, _ = request(instance, "POST", "/api/ask", {"question": "  查看 CTR  ", "repair": False})
    assert status == 200 and json.loads(body)["status"] == "answered"
    assert agent.calls == [("查看 CTR", False)]


@pytest.mark.parametrize("payload", [{"question": ""}, {"question": "x" * 1501}, {"question": 1}, ["wrong"], {"question": "ok", "repair": "yes"}])
def test_bad_payload_does_not_call_agent(server, payload):
    instance, agent = server
    assert request(instance, "POST", "/api/ask", payload)[0] == 400
    assert not agent.calls


def test_cross_origin_and_untrusted_host_are_rejected(server):
    instance, agent = server
    assert request(instance, "POST", "/api/ask", {"question": "CTR"}, {"Origin": "https://example.com"})[0] == 403
    assert request(instance, "POST", "/api/ask", {"question": "CTR"}, {"Host": "attacker.example"})[0] == 403
    assert not agent.calls


def test_large_request_and_wrong_content_type_rejected(server):
    instance, agent = server
    assert request(instance, "POST", "/api/ask", {"question": "x" * 17000})[0] == 413
    assert request(instance, "POST", "/api/ask", {"question": "CTR"}, {"Content-Type": "text/plain"})[0] == 415
    assert not agent.calls


def test_non_loopback_bind_rejected():
    with pytest.raises(ValueError):
        create_server(host="0.0.0.0", agent=FakeAgent())


def test_server_does_not_expose_internal_exceptions(server):
    instance, agent = server
    def crash(*args, **kwargs):
        raise RuntimeError("secret_database_password")
    agent.ask = crash
    status, body, _ = request(instance, "POST", "/api/ask", {"question": "CTR"})
    assert status == 503
    assert b"secret_database_password" not in body
    assert json.loads(body)["status"] == "unavailable"


def test_concurrent_request_does_not_start_second_model_call(server):
    instance, agent = server
    started, release = threading.Event(), threading.Event()
    original_ask = agent.ask

    def blocking_ask(question, repair=True):
        started.set()
        assert release.wait(timeout=3)
        return original_ask(question, repair)

    agent.ask = blocking_ask
    responses = []
    first = threading.Thread(target=lambda: responses.append(request(instance, "POST", "/api/ask", {"question": "first"})))
    first.start()
    assert started.wait(timeout=2)
    try:
        assert request(instance, "POST", "/api/ask", {"question": "second"})[0] == 429
    finally:
        release.set()
        first.join(timeout=3)
    assert responses[0][0] == 200
    assert agent.calls == [("first", True)]
