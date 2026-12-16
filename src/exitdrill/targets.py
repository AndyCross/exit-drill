"""The models a drill can ask: Claude through Anthropic's SDK, and anything
that speaks the OpenAI chat format, which is how open weights are served
(llama-server, vLLM, Ollama, LM Studio).

A case is the same for both. Each target turns it into its own request, and
that translation is part of what the drill tests.
"""
import json
import time
import urllib.error
import urllib.request

from .checks import Reply


class AnthropicTarget:
    def __init__(self, name: str, entry: dict):
        import anthropic

        self.anthropic = anthropic
        self.name = name
        self.model = entry["model"]
        self.label = entry["model"]
        self.effort = entry.get("effort")
        self.max_tokens = int(entry.get("max_tokens", 4096))
        self.concurrency = int(entry.get("concurrency", 4))
        # Credentials come from the environment (ANTHROPIC_API_KEY or an `ant auth login` profile).
        self.client = anthropic.Anthropic(timeout=float(entry.get("timeout", 300)))

    def reachable(self) -> str | None:
        try:
            self.client.models.retrieve(self.model)
        except self.anthropic.APIStatusError as e:
            return f"HTTP {e.status_code}: {e.message}"
        except self.anthropic.APIConnectionError as e:
            return f"no connection: {e}"
        return None

    def ask(self, case: dict, tools: list) -> Reply:
        # No sampling settings: the current models refuse them. No server-side
        # fallbacks either: a refusal answered by another model would be scored
        # under this one's name. A refusal is recorded as a failure.
        request = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "messages": [{"role": "user", "content": case["prompt"]}],
        }
        if case.get("system"):
            request["system"] = case["system"]
        if self.effort:
            request["output_config"] = {"effort": self.effort}
        if tools:
            request["tools"] = [
                {"name": t["name"], "description": t["description"], "input_schema": t["parameters"]} for t in tools
            ]
        start = time.monotonic()
        try:
            message = self.client.messages.create(**request)
        except self.anthropic.APITimeoutError:
            return Reply(error="timed out", seconds=time.monotonic() - start)
        except self.anthropic.RateLimitError as e:
            return Reply(error=f"rate limited: {e.message}", seconds=time.monotonic() - start)
        except self.anthropic.APIStatusError as e:
            return Reply(error=f"HTTP {e.status_code}: {e.message}", seconds=time.monotonic() - start)
        except self.anthropic.APIConnectionError as e:
            return Reply(error=f"no connection: {e}", seconds=time.monotonic() - start)
        reply = Reply(
            text="".join(b.text for b in message.content if b.type == "text"),
            tool_calls=[{"name": b.name, "args": dict(b.input)} for b in message.content if b.type == "tool_use"],
            seconds=time.monotonic() - start,
            input_tokens=message.usage.input_tokens,
            output_tokens=message.usage.output_tokens,
        )
        if message.stop_reason == "refusal":
            reply.error = "refused"
        elif message.stop_reason == "max_tokens":
            reply.error = f"cut off at max_tokens ({self.max_tokens})"
        return reply


class OpenAICompatibleTarget:
    def __init__(self, name: str, entry: dict):
        self.name = name
        self.model = entry["model"]
        self.label = entry.get("label", entry["model"])
        self.base_url = entry["base_url"].rstrip("/")
        self.api_key = entry.get("api_key")
        self.params = dict(entry.get("params", {}))
        self.max_tokens = int(entry.get("max_tokens", 4096))
        self.timeout = float(entry.get("timeout", 300))
        self.concurrency = int(entry.get("concurrency", 1))

    def _post(self, path: str, body: dict | None, timeout: float):
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(self.base_url + path, data=data, headers=headers)
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.load(response)

    def reachable(self) -> str | None:
        try:
            self._post("/models", None, 10)
        except (urllib.error.URLError, OSError, ValueError) as e:
            return f"nothing answering at {self.base_url}: {e}"
        return None

    def ask(self, case: dict, tools: list) -> Reply:
        messages = []
        if case.get("system"):
            messages.append({"role": "system", "content": case["system"]})
        messages.append({"role": "user", "content": case["prompt"]})
        body = {"model": self.model, "messages": messages, "max_tokens": self.max_tokens, **self.params}
        if tools:
            body["tools"] = [{"type": "function", "function": t} for t in tools]
        start = time.monotonic()
        try:
            data = self._post("/chat/completions", body, self.timeout)
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")[:200]
            return Reply(error=f"HTTP {e.code}: {detail}", seconds=time.monotonic() - start)
        except TimeoutError:
            return Reply(error=f"timed out after {self.timeout:.0f}s", seconds=time.monotonic() - start)
        except (urllib.error.URLError, OSError) as e:
            return Reply(error=f"no connection: {e}", seconds=time.monotonic() - start)
        choice = data["choices"][0]
        message = choice["message"]
        usage = data.get("usage", {})
        reply = Reply(
            text=message.get("content") or "",
            seconds=time.monotonic() - start,
            input_tokens=usage.get("prompt_tokens", 0),
            output_tokens=usage.get("completion_tokens", 0),
        )
        for call in message.get("tool_calls") or []:
            try:
                args = json.loads(call["function"]["arguments"] or "{}")
            except ValueError:
                reply.error = f"tool arguments are not JSON: {call['function']['arguments'][:80]!r}"
                args = {}
            reply.tool_calls.append({"name": call["function"]["name"], "args": args})
        if choice.get("finish_reason") == "length":
            reply.error = f"cut off at max_tokens ({self.max_tokens})"
        return reply


PROVIDERS = {"anthropic": AnthropicTarget, "openai-compatible": OpenAICompatibleTarget}


def load(config: dict) -> list:
    """The targets in the order the file gives them. The first is the primary."""
    targets = []
    for name, entry in config.items():
        if name == "drill":
            continue
        provider = entry.get("provider")
        if provider not in PROVIDERS:
            raise ValueError(f"[{name}] has provider {provider!r}; use one of {sorted(PROVIDERS)}")
        targets.append(PROVIDERS[provider](name, entry))
    if len(targets) < 2:
        raise ValueError("a drill needs a primary and at least one fallback")
    return targets
