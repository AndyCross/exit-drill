# exit-drill

Rehearse leaving a closed model API. `exitdrill` runs one set of eval cases against the API you use today and against an open-weight model you could switch to, and reports what broke: which cases the API passes and the fallback fails, and why.

It is the practical half of [When the API Gets Switched Off](https://stepinto.dev/sovereignty/when-the-api-gets-switched-off/). A fallback nobody has run is in the same state as a backup nobody has restored. The write-up, with the results of the runs saved here, is [I Rehearsed Losing Claude and a Local Model Passed 96% of Tasks](https://stepinto.dev/sovereignty/i-rehearsed-losing-claude-and-a-local-model-passed-96-of-tasks/).

## What it does

- **One eval set, owned by you.** Cases live in `evals/*.jsonl`, one JSON object a line: a system prompt, a user prompt, and checks the reply must pass. The cases here are fifty jobs this blog gives a model, made from its own posts: filing a post in a lane, pulling facts out of a paragraph as JSON, answering from a document, choosing a tool call, and sub-editing to a house style.
- **No model marks the answers.** Every check is code: `equals`, `one_of`, `contains`, `not_contains`, `regex`, `max_words`, `max_chars`, `json` (the whole reply parses and the named fields match) and `tool` (one call, by name, with these arguments). They are strict because the code that reads the reply in production is.
- **The same case goes to every target.** `targets.toml` lists the primary first and any number of fallbacks after it. Claude is called through Anthropic's SDK. Anything that speaks the OpenAI chat format is a fallback: llama-server, vLLM, Ollama, LM Studio.
- **The report sorts cases by what the switch does to them.** "Broke on the switch" passes on the primary and fails on the fallback. "Failed on both" is usually a bad case. Each line carries the check that failed and what the model said instead.
- **It fails like a test.** Exit status 0 means every fallback held: it kept at least `threshold` of the cases the primary passes (0.9 by default) and broke none marked `"must": true`. Status 1 means one did not. Status 2 means a target was not answering, and if that target is the fallback, you have your result.
- **Runs are kept.** Each run is saved under `runs/` with every reply, so `exitdrill history` shows whether the fallback is getting closer or further away as weights and prompts change.

## Run it

Needs Python 3.11 or later and [uv](https://docs.astral.sh/uv/).

```sh
uv venv && uv pip install -e '.[dev]'
cp targets.example.toml targets.toml
```

Serve the fallback. With llama.cpp and a GGUF file of the weights:

```sh
llama-server -m Qwen3.8-27B-UD-Q4_K_M.gguf --alias qwen3.8-27b --jinja -c 16384 --port 8080
```

Sign in for the primary (`ant auth login`, or set `ANTHROPIC_API_KEY`), then:

```sh
.venv/bin/exitdrill run        # runs the drill, prints the report, saves the run
.venv/bin/exitdrill report     # prints the latest run again
.venv/bin/exitdrill history    # one line per saved run
.venv/bin/exitdrill run --kind tools --kind extract
```

Tests need no model and no key: `.venv/bin/pytest`.

## A case

```json
{"id": "extract-02", "kind": "extract",
 "system": "You pull facts out of text for a database. Reply with one JSON object and nothing else...",
 "prompt": "Fields: company, contract_gbp_millions (number)...\n\nText: ...",
 "checks": [{"json": {"company": "Doubleword", "contract_gbp_millions": 2, "programme_gbp_millions": 180}}]}
```

A case that offers tools names them in `"tools"`, and `evals/tools.json` holds the definitions once, in the OpenAI function shape. Each target turns them into its own request. The four here are the real tools of [stepinto-mcp](https://github.com/AndyCross/stepinto-mcp).

Write your own cases from your own logs. Take real requests, write down what your code needs from the reply, and mark the handful the product cannot work without as `"must": true`.

## On a schedule

The drill is only worth having if it keeps running. From cron, on the first of the month:

```
0 7 1 * * cd /srv/exit-drill && .venv/bin/exitdrill run >> drill.log 2>&1 || mail -s "exit drill failed" you@example.com < drill.log
```

Run it as well whenever the prompts change, the primary's model changes, or new weights come out.

## What it does not do

It does not measure throughput under load, price the hardware, or switch your application over. It tells you whether the replies your code depends on still arrive in the form your code expects.
