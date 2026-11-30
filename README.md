# Amber Computer: construction work that takes days

An agent that holds a procurement job open across simulated days. It plans the work, asks a
named person before anything with effect, checks what really happened, and keeps its own
record so that it can stop, restart and avoid doing the same thing twice.

| | |
|---|---|
| **Hackathon** | Kaya AI, "Dawn of Superintelligence" Grand Challenge |
| **Track and challenge** | Track 01, challenge 1.3 "Work that takes days, not minutes" |
| **Team** | Hemashree and Savitha, Chennai Institute of Technology |

> **Hackathon prototype. Not an official Kaya product.** The "Amber" in the chat page is a
> stand-in that calls this agent through MCP. It has not been connected to, or tested with,
> Kaya's real Amber. Every outside system is a mock, and every record is made up.

## The problem

A long-lead equipment order stays open for weeks. Replies arrive late, dates slip, approvers
go on leave, prices change, tools fail and software restarts. An agent that forgets, or
repeats an email or an order, cannot be trusted with such a job.

## What it produces

| The challenge asks for | Where to see it |
|---|---|
| The updated plan | Job overview, "Output 01"; `plan` in `get_report` |
| The actions taken at each point | "Output 02"; `get_audit_log`; `log JOB --readable FILE` |
| The agent's saved state | "Output 03"; job status and action list in `get_report`; SQLite database |

## How it works

**The AI proposes. Deterministic code decides. Tools act only when authorised.**

```
chat page ──> stand-in caller ──MCP──> MCP server ──> protected core ──> mock tools
    │                                                     ▲   │
    └── approve / reject (passphrase, not through MCP) ───┘   └── SQLite state + audit log
terminal ──── approve / reject / other human decisions ───────┘
```

- **The model** (a) turns a plain-English goal into a plan made from a fixed set of
  operations and (b) reads vendor messages. It cannot run a tool.
- **Code** checks the plan, compares dates, calculates delay and cost, checks quotes against
  the vendor list and specifications, applies approval rules, and decides the job status.
- **One advance step** is the only thing that processes events and runs approved actions,
  with a lock so that two copies cannot run at once.
- **Never twice:** each action has a key built from business facts, and the intent is saved
  before the tool is called. After an interruption the agent looks the action up first. Found:
  it is checked. Not found: it needs approval again. Cannot tell: a person decides. Sent
  actions are never resent automatically.
- **Verification:** after an action the agent reads the record back. A tool that reports
  success without changing anything is marked `verification_failed`.
- **Audit:** every change and its log entry are saved in one transaction. The log is
  append-only.

**Limit of "never twice":** it depends on the outside tool being able to look a request up.
The mock tools can. A real tool without that, or one that delivers a request late, would
need its own duplicate protection or a person's check.

| Folder | Contents |
|---|---|
| `core/` | Rules, saved state, planning, checks, reports |
| `adapters/` | Groq model, scripted test model, mock outside systems |
| `entry/` | MCP server and terminal commands |
| `web/` | Chat page and its local server |
| `data/`, `config/` | Sample project, people, approval policy, model name |
| `demo/`, `evals/`, `tests/` | Demonstrations, measurements, automated tests |

## Setup

Tested on Windows 11 with Python 3.13.1. Other systems and Python versions are untested.

```powershell
python -m pip install -r requirements.txt
```

Run every command below from the project folder.

### 1. Try it without an AI key

```powershell
python -m demo.crash_demo     # kill the agent just after an email is sent, then restart
python -m demo.full_demo      # one job through delays, failures and a restart
python -m pytest -q tests     # takes several minutes
```

Both demos use scripted or no model replies, a temporary folder and test-only passphrases.
`full_demo` compares its result with `demo/expected_end_state.json`, which was written before
the demo was built, and writes a readable log to `demo/output/job-log.md`.

### 2. Run the chat page with live AI

1. Copy `.env.example` to `.env` and add a Groq API key.
2. Create the sample data and set a passphrase (at least 8 characters, typed hidden):

```powershell
python -m entry.cli --data amber-run init
python -m entry.cli --data amber-run enrol priya.manager
python -m web.server --amber
```

3. Open http://127.0.0.1:8765 and choose a sample job, or type one.

| Person (fictional) | May approve |
|---|---|
| `priya.manager` | Emails, log updates, and orders up to USD 500,000 |
| `arun.engineer` | Emails and log updates |

Try: **Chase late submittals**, approve the two emails, press **Continue**, choose **Add
vendor reply** (`sales@volta.example`, "We have attached submittal S-12 today."), then
approve or reject the log update. A rejected request leaves the job **not fully carried
out**, never done.

Use a new `--data` folder to repeat a job. In the same folder, duplicate protection blocks
an action that an earlier job already carried out.

Some decisions are terminal only, for example accepting a new quote:

```powershell
python -m entry.cli --data amber-run pending
python -m entry.cli --data amber-run accept-quote 1 priya.manager
```

`python -m entry.cli --help` lists all commands.

## MCP server

Built with the official Python SDK (`mcp` 2.0.0, `MCPServer`), over stdio:

```powershell
python -m entry.cli --data run init
python -m entry.mcp_server --data run
```

| Tool | Purpose |
|---|---|
| `create_job` | A goal, with an optional budget and latest order date |
| `add_event` | Vendor reply, vendor quote, changed record or missing document |
| `advance_job` | Process events, replan, run approved actions, move 0 to 30 days |
| `get_job_status` | Current status |
| `list_pending_approvals` | What is waiting for a person |
| `get_audit_log` | What happened, in order |
| `get_report` | Plan, actions, findings, sources and saved state |

**There is no approval tool**, so a calling agent cannot approve its own work. Inputs are
checked strictly: unknown or wrongly typed fields are refused.

Every tool returns the same structure:
`{result, sources, confidence, needs_human, reason, error, meta}`.

Job statuses: `running`, `needs_approval`, `waiting`, `done`, `needs_human`, `failed`, and
`incomplete` (a person rejected a requested action that was not replaced).

## Trust

- **Sources:** each claim in `sources` names the record, its identifier and a fingerprint of
  the version that was read. Quotes that the model takes from a message are checked against
  the message text, and unsupported values are discarded.
- **Confidence** is the share of four checks that passed: every claim has an existing source,
  all records matched, sources agree, and no events are unprocessed. **It is not a
  probability.** Below 0.8, or when anything is waiting for a person, `needs_human` is true.
- **Not inventing:** what cannot be matched or calculated is listed under "could not
  determine". Dates and currencies are not assumed.
- **Untrusted messages:** vendor messages are data. They cannot approve, change policy or
  recipients, or mark a document as received. A vendor saying "sent" is recorded as the
  vendor's claim.
- **Human approval:** a named person with a role, a spending limit where relevant, and a
  passphrase. The approval is tied to the exact content shown; if it changes, the approval
  is void. Typing "approve" in the chat does nothing.
- **Passphrases** are stored as salted `scrypt` hashes. This is basic local authentication,
  not production security. Approving on the chat page sends the passphrase through the
  browser to the local server, which is less protected than the terminal. The server accepts
  only local requests, and the passphrase is not stored, logged or sent to the model.

## Model, cost and response time

| | |
|---|---|
| Model | `openai/gpt-oss-120b` on Groq, with strict structured output (`config/model.json`) |
| Used for | Planning and reading vendor messages. No specialist agents are used |
| Cost | Run on the free tier; no charge is expected. We have not checked billing records or estimated paid pricing |

Measured live runs on the sample data. People's decisions were scripted, so these times do
not include a person's waiting time. Figures vary between runs.

| Run | Model calls | Tokens | Time |
|---|---|---|---|
| Full disruption demo, 29 Nov | 6 | 8,117 to 8,350 | 18.1 to 48.5 s total |
| Chase late submittals, 29 Nov | 5 | 6,423 | 41.3 s total |
| Check purchase-order dates, 29 Nov | 1 | 2,822 | 15.6 s total |
| Chat flow with one vendor reply, 30 Nov | 3 | 4,622 | 7.3 s waiting for the model |

The full demo and job timings were measured before the 30 November chat and rejection
changes.

## Evaluation

Results are from small, made-up test sets and were judged by the builders. They show how
this prototype behaved, not how it would behave on real project data. Raw results are in
`evals/`.

| Check | Result |
|---|---|
| Automated tests, 30 Nov | 276 passed from a copy without a key or saved data. One earlier run had a single intermittent failure in a local-server security test; we could not reproduce it and do not know the cause |
| Restart demo | One email and verified, after the agent was killed just after sending |
| Full disruption demo | Matched the saved end state: 10 of 10 checks (scripted, 30 Nov). It also matched in 3 of 3 live runs on 29 Nov |
| Reading 10 vendor replies | 14 of 14 expected facts; also 4 wrong values (3 from a message with injected instructions). No quote-change warning was missed. These runs created no actions |
| New job wordings, first set | 1 of 2 passed. The failure drafted four emails when one was asked for. Drafts still needed approval |
| New job wordings, second set | 3 of 3 passed, after changes that followed the first set |
| Our acceptance list, 29 Nov | 20 passed, 5 partly, 0 failed of 25 (`evals/acceptance.md`). Not independently reviewed, and from before the later chat changes |

## Data

All project records, vendors, people, prices, dates and messages are **fictional and were
created with AI assistance** for this prototype. No real company or personal data is used.

## Known limits

- All outside systems (mail, orders, project records, submittal log, vendor directory) are
  mocks. Nothing is really sent or ordered.
- Not connected to Kaya's real Amber.
- Specialist agents, delegate approval, editing a request before approval, purchase-order
  updates, what-if analysis, a knowledge graph and SMS are not built.
- Chat follow-ups are rule-based. They answer about items and vendors in the job, status,
  plan, risks, approvals, emails, sources, activity and AI usage. Other questions get a list
  of supported topics. The chat does not ask clarifying questions.
- The chat does not yet show all of: the agent's restatement of the goal, expected outcome,
  affected activities, what approval will cause, expected and actual values after a check,
  or recommended next steps. Progress appears when a step finishes, not while it runs.
- Accepting or dismissing a quote, and settling an unknown outcome, are terminal only.
- Phone layout has had only limited checking.
- Free-tier rate limits can slow or pause a live run. The job waits and can be continued.
