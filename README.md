# text-to-sql-agent

**Ask your database questions in plain English. Get back safe, correct SQL — with guardrails, self-correction, and plain-language answers.**

![License](https://img.shields.io/badge/license-MIT-blue)
![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![SQLite | Postgres](https://img.shields.io/badge/db-SQLite%20%7C%20Postgres-44883e)
![NVIDIA NIM](https://img.shields.io/badge/LLM-NVIDIA%20NIM%20%7C%20free%20tier-76b900)

Most "text-to-SQL" demos happily hand an LLM a raw database connection and hope for the best. That is how you end up with a `DROP TABLE` in production. This one is built the other way around: **the model can only ever produce a single read-only `SELECT`**, every query is parsed and dry-run before it touches real data, and when it gets something wrong it reads the database's own error message and fixes itself. When the question is genuinely ambiguous, it asks you instead of guessing.

It works against SQLite and PostgreSQL through SQLAlchemy, runs on the free [NVIDIA NIM](https://build.nvidia.com) tier, and ships with a seeded demo database so you can try it in one minute.

---

## Why this exists

Text-to-SQL is a great interface and a terrible security surface. The three things that actually make it usable in real life — and that most examples skip — are:

1. **It must not be able to write.** Not with `INSERT`, not with a stacked `;DROP`, not with a `DELETE` smuggled inside a CTE. Word-blocklists don't cut it; you have to parse.
2. **Wrong answers must be rare and visible.** The failure mode people hate is a confident, plausible number that's quietly computed from the wrong column. Business-meaning annotations and self-correction attack exactly that.
3. **It should get better as you use it.** Thumbs-up answers become few-shot examples for the next question, so the agent learns your schema's idioms without any fine-tuning.

This repo implements all three, in about 1,000 lines of readable Python you can lift into your own project.

---

## How it works

```mermaid
flowchart TD
    Q[Natural language question] --> P[Build prompt with schema and notes and few-shot examples]
    P --> G[LLM generates SQL at temperature 0]
    G --> C{Ambiguous or missing info}
    C -->|yes| ASK[Ask a clarifying question instead of guessing]
    C -->|no| GUARD[Guards: SELECT-only, no stacked statements, LIMIT cap]
    GUARD -->|blocked| FB[Feed the exact error back to the model]
    GUARD -->|ok| EXP[EXPLAIN dry-run]
    EXP -->|planning error| FB
    EXP -->|ok| RUN[Execute with a statement timeout]
    RUN -->|db error or empty when it should not be| FB
    RUN -->|rows| SUM[Summarize results in plain language]
    FB --> G
    SUM --> CHART[Optional chart to results/chart.png]
```

The correction loop runs up to **3 times** before giving up. Every attempt — what it tried and why it failed — is recorded and shown to you, so nothing is a black box.

The self-improving side:

```mermaid
flowchart LR
    A[Answer] --> R{Thumbs up or down}
    R -->|up| S[Store question and SQL as a good pair]
    R -->|down| X[Never reuse this pair]
    S --> F[Inject top pairs as few-shot examples]
    F --> A
```

---

## Quickstart

```bash
# 1. Clone and install
git clone https://github.com/AleBrito124356/text-to-sql-agent.git
cd text-to-sql-agent
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt

# 2. Configure your free NIM key
cp .env.example .env
#   Then edit .env and set NVIDIA_API_KEY.
#   Get one at https://build.nvidia.com -> sign in -> "Get API Key".
#   New accounts get free credits; the key starts with "nvapi-".

# 3. Build the seeded demo database (~600 rows, deterministic)
python data/build_demo_db.py --out demo.db

# 4. Ask questions
python main.py --db demo.db --notes data/schema_notes.yaml
```

No NVIDIA key yet? The agent prints a short signup walkthrough and exits — it never runs without one.

---

## Usage

### The REPL

```
$ python main.py --db demo.db --notes data/schema_notes.yaml
Connected to sqlite. Tables: customers, order_items, orders, products, reviews

ask> what were the top 3 product categories by revenue?

| category        |   revenue |
|-----------------|-----------|
| Electronics     |  21241.38 |
| Home & Kitchen  |   8349.52 |
| Clothing        |   6660.30 |

Electronics is by far the biggest category at about $21,241, more than
twice Home & Kitchen at $8,350, with Clothing third at $6,660.

Was this correct? [y/n/Enter to skip] y
Saved as a good example. It will help future questions.
```

(The demo database is seeded, so those numbers are the same on your machine.) Note it excluded cancelled and refunded orders from "revenue" — because `data/schema_notes.yaml` told it that's what revenue means. That single annotation is worth more than a bigger model.

**Ambiguity → a question, not a guess:**

```
ask> who are our best customers?

[?] I need a bit more detail: Do you mean "best" by total amount spent,
    by number of orders, or by most recent activity?
```

**Slash commands:**

| Command   | Does                                                        |
|-----------|------------------------------------------------------------|
| `/sql`    | Show the SQL behind the last answer                        |
| `/chart`  | Render a chart for the last result to `results/chart.png`  |
| `/schema` | Print the exact schema text the model sees                 |
| `/export` | Export your thumbs-up pairs to `good_examples.json`        |
| `/stats`  | Show feedback counts                                       |
| `/quit`   | Exit                                                       |

### The API

```bash
uvicorn api:app --reload
```

```bash
curl -s localhost:8000/ask -H 'content-type: application/json' \
  -d '{"question": "how many delivered orders came from mobile?", "chart": false}'
```

```json
{
  "success": true,
  "sql": "SELECT COUNT(*) AS delivered_mobile\nFROM orders\nWHERE status = 'delivered' AND channel = 'mobile'\nLIMIT 500",
  "columns": ["delivered_mobile"],
  "rows": [[23]],
  "summary": "23 delivered orders were placed through the mobile channel.",
  "attempts": [],
  "needs_clarification": false
}
```

### Point it at PostgreSQL

```bash
python main.py --url "postgresql+psycopg2://user:pass@localhost:5432/mydb" --notes my_notes.yaml
```

On Postgres the agent also sets a per-statement `statement_timeout`, so a runaway JOIN is cut off instead of hanging your database.

---

## Accuracy, ranked by impact

You will get far more from the first item here than the last. Spend your effort accordingly.

1. **Schema notes (`data/schema_notes.yaml`) — by far the biggest lever.** Telling the model that `orders.status` is one of `pending|paid|shipped|delivered|cancelled|refunded`, and that "revenue" excludes the last two, eliminates a whole category of wrong-but-plausible answers. One good annotation beats a model twice the size.
2. **Few-shot examples from feedback.** Thumbs-up a few answers and the agent starts imitating your preferred JOINs and phrasing. Zero training, compounding returns.
3. **A capable model.** `meta/llama-3.3-70b-instruct` (the default) handles multi-table JOINs and window functions well. Smaller models are faster but need more schema hand-holding. Set `NIM_MODEL` to switch.
4. **Naming.** The clearer your table and column names, the less any of the above matters. `total_amount` beats `ta`.

---

## Safety model

The guard layer (`src/guards.py`) parses SQL with `sqlparse` and inspects **token types**, not substrings. That distinction matters: `WHERE name = 'DROP TABLE users'` is a perfectly safe query with a scary string literal, and it passes; a real `DROP` keyword does not.

What gets blocked, and why word-lists aren't enough:

| Attack                                             | Result   | How it's caught                              |
|----------------------------------------------------|----------|----------------------------------------------|
| `DELETE FROM customers`                            | blocked  | non-SELECT DML token                         |
| `SELECT 1; DROP TABLE customers`                   | blocked  | more than one statement                      |
| `WITH c AS (SELECT 1) DELETE FROM orders`          | blocked  | DELETE token found even though it starts SELECT-ish |
| `SELECT * INTO backup FROM customers`              | blocked  | `INTO` keyword creates a table               |
| `SELECT * FROM orders FOR UPDATE`                  | blocked  | `UPDATE` is write-intent locking             |
| `PRAGMA table_info(x)` / `ATTACH DATABASE ...`     | blocked  | denied keyword                               |
| `SELECT * FROM products WHERE name = 'DROP TABLE'` | allowed  | the word is a string literal, not a keyword  |

Then, on every query that passes: a **`LIMIT` is injected** (or clamped down to the cap, default 500), an **`EXPLAIN` dry-run** checks it plans cleanly, and a **statement timeout** bounds execution.

**A deliberate decision:** `UNION` and reads of system catalogs (`pg_catalog`, `information_schema`, `sqlite_master`) are *allowed*. They are still read-only and cannot change data; the right place to hide sensitive metadata is database privileges — run the agent as a role that can only `SELECT` the tables you want exposed. If you want a belt-and-suspenders block, `GuardConfig(block_identifiers={...})` rejects any query mentioning specific names.

The full guard battery lives in `tests/test_guards.py` and runs with no LLM and no database:

```bash
pytest -q
```

---

## Limits and honest caveats

- **JOIN explosion.** Ask something that fans out across five tables and the model can produce a correct-but-huge cross product. The `LIMIT` cap and timeout keep it from taking your database down, but the *number* may still be wrong. Add schema notes describing the grain of each table.
- **Ambiguity is handled by asking, not guessing** — but the model only asks when it *notices* the ambiguity. "Best", "recent", "active" without a definition usually trigger a clarifying question; subtler gaps may not.
- **Empty results get one gentle retry.** If a query returns zero rows and the question doesn't look like a "does any exist" question, the agent re-checks its filters once. It won't manufacture rows that aren't there.
- **The summary is generated, not computed.** It restates the returned rows in words; the numbers come from your database, but treat the prose as a convenience, not a source of truth. The SQL is always shown so you can verify.
- **SQLite has no real statement timeout.** We approximate it with an interrupt timer; Postgres uses the real `statement_timeout`.

---

## Project structure

```
text-to-sql-agent/
├── main.py                  # REPL: python main.py --db demo.db
├── api.py                   # FastAPI POST /ask, /schema, /feedback
├── src/
│   ├── schema.py            # introspect tables/cols/PK/FK/samples; render prompt; merge notes
│   ├── guards.py            # sqlparse token-level SELECT-only guard + LIMIT enforcement
│   ├── executor.py          # EXPLAIN dry-run + statement timeout + execution
│   ├── agent.py             # the loop: generate -> guard -> explain -> run -> correct -> summarize
│   ├── feedback.py          # query log + thumbs up/down + few-shot export (self-improving)
│   ├── charts.py            # matplotlib chart rendering (headless)
│   └── llm.py               # NVIDIA NIM client (OpenAI-compatible)
├── data/
│   ├── build_demo_db.py     # seeded ~600-row e-commerce SQLite generator
│   └── schema_notes.yaml    # business meaning per column (the biggest accuracy lever)
├── tests/
│   └── test_guards.py       # the guard battery, no LLM needed
├── requirements.txt
├── .env.example
└── README.md
```

---

## Related projects

Part of a set of small, focused, free-tier AI building blocks:

- **[nim-agent-lab](https://github.com/AleBrito124356/nim-agent-lab)** — 12 production-grade agent patterns in pure Python on free NVIDIA NIM. The patterns behind this agent's loop, generalized.
- **[structured-extraction-agents](https://github.com/AleBrito124356/structured-extraction-agents)** — Messy documents to validated JSON with Pydantic schemas and the same self-repair idea applied to extraction.
- **[agent-tools-library](https://github.com/AleBrito124356/agent-tools-library)** — 25+ tested, schema-defined tools for LLM agents. Drop a SQL tool like this one into a larger agent.
- **[rag-blueprints](https://github.com/AleBrito124356/rag-blueprints)** — 8 RAG architectures on free NIM embeddings and LLMs, for when the answer lives in documents instead of tables.

---

## License

MIT © 2026 Alejandro Brito. See [LICENSE](LICENSE).
