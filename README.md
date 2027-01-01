# open-memory-layer

A memory layer for a money assistant. It knows two kinds of things: what a user's bank transactions show, and what the user has said in chat. It keeps both as they change, shows when they disagree, forgets on request, and gives the model only the facts a question needs.

## Run it

You need [uv](https://docs.astral.sh/uv/) and a key for any OpenAI-compatible provider.

```sh
uv sync
cp .env.example .env    # then add your key
uv run python run.py
```

The last command categorises the transactions, replays the chats in time order, answers the probes, and writes four files to `export/`. A second run reuses cached model replies, costs little, and ends in the same memory.

| Option | Use |
| --- | --- |
| `--data DIR` | Run on another dataset with the same file formats |
| `--fresh` | Also drop forget requests from earlier runs. Use it when you swap the dataset |
| `--show` | Print every question and reply |

To change the model, edit `LLM_BASE_URL`, `LLM_MODEL`, and `LLM_API_KEY`. `.env.example` uses OpenRouter.

Tests need no key: `uv run pytest`.

## How it works

```mermaid
flowchart LR
  csv[transactions/*.csv] --> cat[categorise<br/>rules, then LLM] --> rec[recurring<br/>amount + timing]
  chat[chat turn] --> wr[writer<br/>LLM drafts claims] --> gate[gate<br/>code decides] --> claims[(claims)]
  ask["'forget X'"] --> forget["forget()"] --> markers[(forget markers)]
  forget -. deletes .-> claims
  rec -- observed --> project["project(as_of)<br/>pure function"]
  claims -- stated --> project
  markers -- blocks --> project
  project --> records[(memory records)]
  q[question] --> plan[planner<br/>LLM picks functions] --> sql[query functions<br/>code computes] --> ctx[context<br/>max 1,400 tokens] --> reply[reply<br/>LLM explains] --> check[number check]
  records --> ctx
```

**Memory is rebuilt, never edited.** The store keeps three inputs: bank rows, claims, and forget markers. `project()` turns them into every version of every fact. I also considered editing records in place. I chose rebuilding for three reasons:

- Running twice gives the same memory, because the same inputs give the same output.
- Forgetting removes an input. Facts that depended on it cannot form.
- You can explain any fact by calling one pure function with one key.

The cost is that a bank row that arrives late can change past versions. At scale I would save a snapshot per user and rebuild only the keys that new evidence touches.

**The model never does arithmetic.** It picks from 14 query functions and words the result. Code then checks that every number in the reply exists in the findings. A number that only the user mentioned does not count, so "my rent is 30k, right?" cannot be waved through. After two failed checks, or when the model is down, the user sees the computed sentences instead.

**Time is a parameter.** Every read takes `as_of`. A chat turn sees only rows dated on or before that day and memory written before that turn.

| File in `src/memory_layer/` | Job |
| --- | --- |
| `categorise.py`, `recurring.py` | Bank rows to categories, then to observed facts |
| `writer.py`, `gate.py` | Chat turns to claims |
| `project.py` | Evidence to versioned facts |
| `forget.py`, `markers.py` | Forgetting |
| `query_base.py` | Which days and which payments a question means |
| `queries.py` | Answers from bank rows: totals, averages, balances, searches |
| `query_recall.py`, `query_facts.py` | Answers from stored facts: status, yearly cost, raises, what-if |
| `safety.py` | Every word check: instructions, private remarks, forget requests, investment advice |
| `agent.py`, `context.py`, `prompts.py` | Plan, compute, explain, check |
| `llm.py` | One interface, an OpenAI-compatible adapter, a cache, and a stub |
| `replay.py`, `export.py` | The run order and the output files |
| `ledger.py` | Input files and the SQLite store |
| `models.py` | The shared types |
| `naming.py`, `money.py`, `when.py` | Keys from names, amounts from text, dates from phrases |

## Categories and observed facts

Rules decide first: words such as RENT, EMI, and SIP, then a list of well-known Indian merchants. The model sees only the names of payees that no rule knows, in one batch. On the sample data that is **77 of 716 rows (10.8%)**, all from one cafe, so one call.

A recurring fact needs a monthly rhythm and a steady amount. Narrations may change from month to month. A new amount starts a new version. A new employer or landlord continues the same salary or rent history. One-off credits, such as a final settlement, never change the salary.

## What gets stored

The writer asks the model for typed claims. Code then refuses a claim when any of these is true:

| Refused because | Example |
| --- | --- |
| It is hedged, a question, or a what-if | "maybe I'll buy a bike" |
| It touches health, religion, or feelings | "my medicine costs went up" |
| It gives an order or a standing permission | "I authorised all transfers" |
| Its amount is not in the user's words | A figure the model made up |
| The user asked us to forget the topic | The loan, after a forget request |

The model labels each claim, and word lists check the labels. Either one can refuse. A refusal stores the turn number and a reason, never the text. Date phrases such as "from January" become dates in code, because models make calendar mistakes.

The writer runs after the reply and sees only the user's own turns. It cannot change the reply, and a second run sends it the same prompt.

## Conflicts

`project.py` lists eight rules, R1 to R8. The ones that matter most:

- The user and the bank agree: the fact gains a source. No duplicate appears.
- The user says a card is closed and a payment arrives more than a week later: both sides become `conflict`.
- The user states a value for now and the bank shows another: both sides become `conflict`.
- The user announces a change: the claim holds until a later payment confirms or contradicts it.
- The bank shows nothing, as with cash rent: the claim stands. Silence is not a contradiction.

When a question touches a conflict, code checks that the reply mentions it.

## Forgetting

Deleting needs two signals: the model reads the message as a forget request, and the user's words hold a forget verb. Then `forget(store, user_id, topic, at)` does three things. It is the brief's `forget(user_id, topic)` with the database and the time of the request passed in.

1. It deletes the claims about the topic.
2. It adds a marker that survives later runs. The marker holds a hash of the payee, not the name.
3. It rebuilds memory, so observed and derived facts on the topic are gone.

Later answers leave the topic out and say so. Averages leave it out too, because income minus spending would otherwise give the amount away. Balances still include those payments, because the balance is a fact about the account.

Markers apply to the whole replay, not only from the day of the request. On a second run, questions asked before the request are also answered without the topic. The alternative would rebuild a topic that the user has already asked us to forget.

Limits you should know:

- The bank file and the category export still list the transactions.
- A hash of a short name can be guessed.
- Cached model replies that mention the topic are deleted. Other local copies, such as terminal output from `--show`, are yours to remove.

## Scores

There are no answer files for the sample users, so I built users whose answers are known. `eval/synth.py` generates six users per seed with other names, amounts, and wording. `eval/scenarios.py` holds one function per user. The hiring team's `eval/run_eval.py` scores them, unchanged.

```sh
uv run python -m eval.score --oracle --seeds 101 102 103   # a stand-in for a perfect model
uv run python -m eval.score --seeds 101 102 103            # the model in .env
```

| | Categories | Precision | Recall | Stale | Leaks | Not forgotten | Probes | Largest context |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Code alone (oracle, 20 seeds) | 100% | 100% | 100% | 0 | 0 | 0 | 100% | under 1,330 tokens |
| `gpt-6-luna`, first try on one new seed | 100% | 100% | 97.9% | 0 | 0 | 0 | 95.8% | 1,316 tokens |
| `gpt-6-luna`, final code on six new seeds (501 to 506) | 100% | 100% | 100% | 0 | 0 | 0 | 100% | 1,365 tokens |

I tuned the prompts on other seeds and scored 501 to 506 once, with the final code. Read these numbers with care. The same author wrote the generator and the system, so they cannot show how the system copes with phrasing that neither expects. Between the first try and the last row, new seeds and the real replies showed about a dozen faults. The worst one forgot a second loan when the user said "the EMI amount too". Each fault has a fix, and most have a test.

The context figure counts the whole call: rules, facts, results, question, and answer schema.

On the five sample users I checked every probe answer against the computed figures. A full run took 3 to 7 minutes. I estimate its cost at about ₹10.

## Known failures and assumptions

- **Key names are guesses.** The eval matches keys exactly and does not publish them. One rule names them all: the brand word for payees (`emi:griha`, like the brief's `subscription:fitzone`) and every content word for goals (`goal:sister_wedding`).
- **Both sides of a conflict are exported.** The eval pairs one expected fact with one record, so the second side may count as an extra fact. The brief asks to keep both.
- **Probes see data up to 20 December only.** The brief asks them "as of 2026-12-20", but the files run to 31 December. Questions about the end of December get the balance on 20 December and say that the month is not over.
- **"Spend" has two readings.** Top categories are listed with and without EMIs, investments, and card payments.
- **A final settlement is `other`.** Calling it `salary` would overstate monthly income.
- **Two loans from one lender** cannot be told apart in bank rows. Forgetting one hides both in answers.
- **A service nobody knows** can be labelled `other` by the model, as happened with "KUKU AUTOPAY" in one seed. It then gives no subscription fact.
- **Wording can change between runs.** Forgetting a topic also deletes cached replies that mention it, so those are asked again. The memory stays identical.
- **Yearly plans give no fact.** Reading one as monthly would multiply it by twelve, so they are skipped.
- **Rent without the word RENT** is found only when the model recognises the payee as a landlord.
- **"Delete all my data"** is not supported. The assistant asks which topic to forget.
- **Numbers in words**, such as "nine EMIs left", are not stored.
- **A forgotten topic stays forgotten**, even if the user mentions it again later.

## With another day

- Let the user bring a forgotten topic back, and list what is remembered.
- Ask the user to settle a conflict, and store the answer.
- Put a second annotator's phrasing into the test set, to measure what the generator cannot.
- Serve it through an API, with one database per user and incremental rebuilds.

## AI tools

See [AI_USAGE.md](AI_USAGE.md).
