"""Ollama JSON-schema client. No remote SDK or API key required."""
import json
import time
import urllib.request


class OllamaModel:
    mode = "real_ollama"

    def __init__(self, config):
        self.config = config

    def complete(self, system, prompt, schema, timeout=None):
        started = time.perf_counter()
        body = {
            "model": self.config["chat_model"], "stream": False,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": prompt}],
            "format": schema, "keep_alive": "30m",
            "options": {k: self.config[k] for k in
                        ("num_ctx", "num_predict", "temperature", "seed")},
        }
        request = urllib.request.Request(
            self.config["base_url"].rstrip("/") + "/api/chat",
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=timeout or self.config["request_timeout"]) as r:
            result = json.load(r)
        content = result["message"]["content"]
        value = json.loads(content)
        if not isinstance(value, dict):
            raise ValueError("Model output must be an object")
        return value, {"duration_ms": round((time.perf_counter()-started)*1000, 2),
                       "model": result.get("model"), "raw_content": content,
                       "prompt_eval_count": result.get("prompt_eval_count"),
                       "eval_count": result.get("eval_count"),
                       "done_reason": result.get("done_reason")}
