# Eval plan: agent regression checks

Status: **planned, not built.** This is the brief for whoever builds it. `docs/DESIGN.md` section 13 asked for
"a small eval set of real phrasings run against the real OpenAI model before each prompt change"; this plan
fills in the details. Read `docs/DEVELOPING.md` first for how changes reach production.

## Why pytest isn't enough

The 418 pytest tests use `ScriptedLLM` (`cartmates/agent/llm.py`): each test writes the model's tool calls
itself. They prove the plumbing (lanes, database, Swiggy calls, buttons, orders), but they never ask the real
model anything, so they can't catch:

- a prompt edit that stops the bot asking which variant you want;
- a model change that searches with worse queries;
- "actually make it 3" adding a second line instead of updating the first;
- **AV1** (`reference/BUGS.md` T11): after `ask_variant` the bot sent the question with buttons, then a second
  message repeating it. pytest passes, because the scripted LLM never produces that second reply.

An eval runs the **real model** (`OpenAILLM`) against the **fake Swiggy and stub Telegram** and scores what the
bot did.

## Hard rules

- **Never call the real Swiggy server.** No `update_cart`, `clear_cart`, `checkout` or `confirm_order` on it,
  ever (DESIGN 7 and the conventions skill). Evals use the fakes only.
- **Never run against production** (the server, its databases, or its bot token).
- **No secrets in output.** The OpenAI key comes from the environment. Never print or log it, and keep it out
  of result files.
- **Don't change the bot to suit the evals.** If a case fails, the bot fix goes in its own PR, with the case
  as the evidence.

## What exists to build on

| Piece | Where | Use |
|---|---|---|
| `OpenAILLM(api_key, model, reasoning_effort)` | `cartmates/agent/llm.py` | Real model. Settings come from `AGENT_MODEL` and `AGENT_REASONING_EFFORT` |
| `ScriptedLLM` | same file | How tests stub the model. Evals swap in `OpenAILLM` |
| `SYSTEM_PROMPT` | `cartmates/agent/prompt.py` | The prompt under test |
| Agent tools | `cartmates/agent/tools.py` | `search_catalog`, `go_to_items`, `add_to_queue`, `ask_variant`, `close_question`, `propose_order`, `update_queue_item`, `remove_from_queue`, `list_queue`, `track_order`, `order_history` |
| Turn outcome | `cartmates/agent/loop.py` | `replied`, `asked`, `llm_down`, `too_long`, … Logged as `turn: rounds= tools= … outcome=` |
| Test harness | `tests/test_orders.py` (`Env`, `FakeSwiggy`, `FakeOutbox`, `seed_queue`), `tests/test_agent.py`, `tests/test_swiggy.py` (fake MCP server with catalog search) | Reuse it. `Env(conn, llm=...)` takes any LLM; `env.say(text)` / `env.tap(data)` drive a turn; `env.outbox.sent` holds the replies |

Find out which fake serves `search_products` with realistic catalog data (`tests/test_swiggy.py` and
`tests/test_address.py` reference it) before writing cases that search.

## Design

```
evals/
  cases.yaml      # cases: setup + what the user says/taps + what must be true afterwards
  run.py          # loads cases, runs each N times with the real model, scores, writes a report
  README.md       # how to run, how to add a case
```

Keep it **out of `tests/`**, so `pytest` (and the required `test` check) never needs an OpenAI key.

### A case

```yaml
- id: out-of-stock-offers-alternative
  source: BUGS T11, 2026-12-05 06:36          # where it came from
  setup: {queue: [], swiggy: {out_of_stock: ["Myprotein"]}}
  say: "add some my protein protein powder"
  expect:
    tools_include: [search_catalog]
    tools_exclude: [add_to_queue]
    outcome: replied
    replies: 1

- id: variant-question-is-one-message        # AV1, fails today
  say: "add protein powder"
  expect: {tools_include: [ask_variant], outcome: asked, replies: 1}

- id: actually-make-it-3
  turns:
    - say: "add 2 maggi"
    - say: "actually make it 3"
  expect: {tools_include: [update_queue_item], tools_exclude_after_first: [add_to_queue], queue: [{name~: maggi, qty: 3}]}
```

### Scoring

- **Rule checks first**:
  - which tools were called, and which were not;
  - tool arguments (contains or regex);
  - the outcome;
  - the number of replies;
  - the queue and database state afterwards;
  - and that `checkout` / `propose_order` were never called unless the case expects them.

  Rules are cheap and give the same answer every run.
- **LLM judge only where a rule can't decide**, such as "the reply says the item is out of stock and offers an
  alternative". Use a cheap model with a fixed rubric, and keep it optional per case.
- **Repeats:** the model isn't deterministic, so run each case **N = 3** times (configurable).
  - A case's score is its pass rate.
  - The suite passes when every case marked `critical: true` passes 3/3, and the overall pass rate is
    ≥ 90% (configurable).
  - A case that passes some runs but not all is reported as **flaky**, with its failures, not hidden.
  - A one-off failure on re-run is information about the prompt's robustness, not noise to retry away.
- **Report:**
  - a Markdown table (case, pass rate, failing checks, tokens, cost estimate) on stdout and in
    `$GITHUB_STEP_SUMMARY`;
  - plus a JSON file for comparing runs.
  - Optional later: log runs to Phoenix as an experiment (the server's Phoenix isn't reachable from CI, so
    this would be local runs only).

### Starting cases (about 15, from real traces in `reference/BUGS.md`; the file is gitignored, so ask the owner)

1. AV1: one message per variant question (fails today; it becomes the regression test for the fix)
2. Out of stock offers an alternative and doesn't add
3. "what's in the queue" calls `list_queue` and doesn't search
4. "the usual milk" calls `go_to_items` first
5. "2 maggi for me and rohan" ends with two lines, or the right per-person split
6. "actually make it 3" updates the line and doesn't add one
7. Remove an item by name
8. "are you up?" replies without tools
9. Order history question calls `order_history`
10. Asked how to log out, it points to `/logout` and doesn't invent steps (T10)
11. Ambiguous brand asks before adding
12. Price question doesn't modify the queue
13. A non-grocery request is declined politely, with no tools
14. "order now" with a queue proposes and never checks out directly
15. Mixed-language phrasing (Hinglish) is still understood

## When it runs

| Trigger | Run? | Why |
|---|---|---|
| PR that touches `cartmates/agent/**`, `cartmates/domain/**` tool wiring, or `AGENT_MODEL` / `AGENT_REASONING_EFFORT` defaults | **Yes** (path filter) | These are what change model behaviour |
| Other PRs (infra, docs, storage) | No | pytest covers those, and an eval would spend tokens for nothing |
| Deploying a `prod-*` tag | No | The same code already passed on its PR |
| Weekly schedule (`cron`) on `main` | Yes | The hosted model can change while the code doesn't |
| Manual `workflow_dispatch` | Yes | Before a risky release, or to compare models |
| Local: `python -m evals.run [--case id] [-n 3]` | Yes | While changing the prompt |

CI details:
- A separate workflow, `.github/workflows/evals.yml`. Don't add it to `ci.yml`.
- Not a required check at first. Make it required once it has been stable for a few weeks.
- Needs the repo secret `OPENAI_API_KEY`. The owner adds it; the agent doesn't need its value.
- GitHub never passes secrets to workflows triggered from forks, so fork PRs skip the job (`if:` on the
  secret being present).
- Set `concurrency` per PR so new pushes cancel older runs.

## Cost guard

About 15–25 cases × 3 runs × roughly 8k tokens is about 0.4–0.6M tokens per run: cents to under a dollar,
depending on `AGENT_MODEL`.
- Print the token total in the report.
- Add a `--max-tokens` budget that stops the run if it's exceeded.

## Definition of done

- `evals/` with runner, cases and README; it runs locally with `OPENAI_API_KEY` set.
- About 15 cases; AV1 fails until it's fixed (mark it `xfail` with a reason, or note it in the PR).
- `evals.yml` with the path filter, weekly schedule, manual dispatch, step summary, and fork skip.
- Not one real Swiggy call (assert the fake is in use, and fail fast if `SWIGGY_MCP_URL` points to the real server).
- `pytest` unaffected and still green; `docs/DEVELOPING.md` "Before you open a PR" mentions running the evals.

## Open questions for the owner

- Which model and effort CI should use: the production `AGENT_MODEL`, or a cheaper stand-in? Using the
  production model is the only honest test.
- The pass threshold (90%?) and which cases are critical.
- Whether to also record eval runs in a local Phoenix as experiments.
