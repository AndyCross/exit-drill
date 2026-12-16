import json
import pathlib

from exitdrill.__main__ import load_cases, render, verdict
from exitdrill.checks import Reply, grade

ROOT = pathlib.Path(__file__).parent.parent


def case(*checks, **extra):
    return {"id": "x", "kind": "k", "prompt": "p", "checks": list(checks), **extra}


def test_equals_is_exact():
    assert grade(case({"equals": "Go"}), Reply(text=" Go\n")) == []
    assert grade(case({"equals": "Go"}), Reply(text="Lane: Go"))


def test_json_refuses_a_code_fence_and_extra_fields():
    want = case({"json": {"a": 1}})
    assert grade(want, Reply(text='{"a": 1}')) == []
    assert "not JSON" in grade(want, Reply(text='```json\n{"a": 1}\n```'))[0]
    assert "nobody asked for" in grade(want, Reply(text='{"a": 1, "b": 2}'))[0]
    assert grade(case({"json": {"a": None}}), Reply(text='{"a": null}')) == []


def test_tool_call():
    want = case({"tool": {"name": "search_posts", "args": {"query": {"contains": ["fuzz"]}}, "may": ["limit"]}})
    call = lambda **args: Reply(tool_calls=[{"name": "search_posts", "args": args}])
    assert grade(want, call(query="Fuzz testing", limit=5)) == []
    assert grade(want, call(query="testing"))
    assert grade(want, call(query="fuzz", lane="go"))
    assert grade(want, Reply(text="I would search for fuzz."))
    assert grade(case({"tool": None}), Reply(text="Lisbon.")) == []
    assert grade(case({"tool": None}), call(query="Lisbon"))


def test_a_tool_call_nobody_offered_fails():
    assert grade(case({"equals": "Go"}), Reply(text="Go", tool_calls=[{"name": "x", "args": {}}]))


def test_an_error_is_the_failure():
    assert grade(case({"equals": "Go"}), Reply(text="Go", error="refused")) == ["refused"]


def test_the_eval_set_loads():
    cases, tools = load_cases(ROOT / "evals")
    assert len(cases) == 50
    assert all(name in tools for c in cases for name in c.get("tools", []))


def test_verdict_and_report():
    cases = [case({"equals": "a"}, id=i, must=(i == "c2")) for i in ("c1", "c2", "c3", "c4")]
    ok, bad = {"failures": [], "seconds": 1.0}, {"failures": ["equals: no"], "seconds": 2.0}
    run = {
        "when": "2026-12-16T10:00:00", "threshold": 0.5, "cases": cases,
        "targets": [{"name": "primary", "label": "p"}, {"name": "fallback", "label": "f"}],
        "results": {"primary": {"c1": ok, "c2": ok, "c3": bad, "c4": bad},
                    "fallback": {"c1": ok, "c2": bad, "c3": bad, "c4": ok}},
    }
    v = verdict(run)["fallback"]
    assert (v["broke"], v["both"], v["fixed"], v["must"]) == (["c2"], ["c3"], ["c4"], ["c2"])
    assert v["share"] == 0.5 and not v["ok"]
    assert "FAILED" in render(run) and "c2 [must]" in render(run)
    json.dumps(run)
