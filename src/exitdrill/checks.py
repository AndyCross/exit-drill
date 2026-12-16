"""Checks a reply either passes or fails, with no model as the judge.

A case lists checks as one-key objects, e.g. {"equals": "Go"}. Every check is
strict on purpose: the code that reads a model's reply in production does not
forgive a code fence round the JSON or a sentence before the label, so the
drill does not either.
"""
import json
import re
from dataclasses import dataclass, field


@dataclass
class Reply:
    text: str = ""
    tool_calls: list = field(default_factory=list)  # [{"name": str, "args": dict}]
    error: str | None = None  # why there is no usable reply: refused, cut off, timed out, HTTP error
    seconds: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0


def _equals(reply, want):
    got = reply.text.strip()
    return None if got == want else f"wanted exactly {want!r}, got {_short(got)}"


def _one_of(reply, want):
    got = reply.text.strip()
    return None if got in want else f"wanted one of {want}, got {_short(got)}"


def _contains(reply, want):
    missing = [w for w in _list(want) if w.lower() not in reply.text.lower()]
    return f"missing {missing}" if missing else None


def _not_contains(reply, want):
    found = [w for w in _list(want) if w.lower() in reply.text.lower()]
    return f"contains {found}" if found else None


def _regex(reply, want):
    return None if re.search(want, reply.text.strip(), re.S) else f"no match for /{want}/ in {_short(reply.text)}"


def _max_words(reply, want):
    n = len(reply.text.split())
    return None if n <= want else f"{n} words, limit {want}"


def _max_chars(reply, want):
    n = len(reply.text.strip())
    return None if n <= want else f"{n} characters, limit {want}"


def _json(reply, want):
    """The whole reply must parse as JSON, and each field named must equal the value given."""
    try:
        got = json.loads(reply.text)
    except ValueError:
        return f"reply is not JSON, it starts {_short(reply.text, 40)}"
    if not isinstance(got, dict):
        return f"JSON is a {type(got).__name__}, wanted an object"
    wrong = [f"{k}: wanted {v!r}, got {got.get(k, '<missing>')!r}" for k, v in want.items() if got.get(k) != v]
    extra = sorted(set(got) - set(want))
    if extra:
        wrong.append(f"fields nobody asked for: {extra}")
    return "; ".join(wrong) or None


def _tool(reply, want):
    """Exactly one tool call, by name, whose arguments include the ones given.

    A string argument given as {"contains": [...]} passes when every word is in it.
    """
    calls = reply.tool_calls
    if want is None:
        return None if not calls else f"called {calls[0]['name']} when no tool was wanted"
    if len(calls) != 1:
        return f"wanted one call to {want['name']}, got {len(calls)}" + (f", and text {_short(reply.text)}" if not calls else "")
    call = calls[0]
    if call["name"] != want["name"]:
        return f"called {call['name']}, wanted {want['name']}"
    wrong = []
    for key, value in want.get("args", {}).items():
        got = call["args"].get(key)
        if isinstance(value, dict) and "contains" in value:
            if not isinstance(got, str) or any(w.lower() not in got.lower() for w in value["contains"]):
                wrong.append(f"{key}: wanted the words {value['contains']}, got {got!r}")
        elif got != value:
            wrong.append(f"{key}: wanted {value!r}, got {got!r}")
    extra = sorted(set(call["args"]) - set(want.get("args", {})) - set(want.get("may", [])))
    if extra:
        wrong.append(f"arguments nobody asked for: {extra}")
    return "; ".join(wrong) or None


CHECKS = {
    "equals": _equals,
    "one_of": _one_of,
    "contains": _contains,
    "not_contains": _not_contains,
    "regex": _regex,
    "max_words": _max_words,
    "max_chars": _max_chars,
    "json": _json,
    "tool": _tool,
}


def grade(case: dict, reply: Reply) -> list[str]:
    """Why the reply fails the case. An empty list is a pass."""
    if reply.error:
        return [reply.error]
    failures = []
    for check in case["checks"]:
        (name, want), = check.items()
        why = CHECKS[name](reply, want)
        if why:
            failures.append(f"{name}: {why}")
    if reply.tool_calls and not any("tool" in c for c in case["checks"]):
        failures.append(f"tool: called {reply.tool_calls[0]['name']} when the case offers no tools")
    return failures


def validate(case: dict) -> None:
    for key in ("id", "kind", "prompt", "checks"):
        if key not in case:
            raise ValueError(f"case {case.get('id', '?')} has no {key!r}")
    for check in case["checks"]:
        if len(check) != 1 or next(iter(check)) not in CHECKS:
            raise ValueError(f"case {case['id']}: unknown check {check}")


def _list(want):
    return want if isinstance(want, list) else [want]


def _short(text, n=60):
    text = " ".join(text.split())
    return repr(text if len(text) <= n else text[:n] + "...")
