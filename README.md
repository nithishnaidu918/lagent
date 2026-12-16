# Langent — Real-Time Conversational AI

**An interruption-safe conversational AI prototype with transactional action execution, versioned memory, and hybrid local/cloud inference.**

Langent addresses a common reliability problem in AI assistants: a user may change their mind while a response or action is processing. The application must respect the newest instruction without allowing stale responses, duplicate actions, unsafe retries, or outdated memory to interfere.

The system separates probabilistic LLM text generation from deterministic application operations. Models generate conversational responses; application code validates and executes supported reminders and memory updates.

> **Verification status:** 20/20 automated application, concurrency, memory, routing and in-process HTTP tests passed. Real Ollama/OpenAI-compatible adapters are implemented, but actual provider inference could not be verified in the network-restricted development environment. The offline demonstration uses a clearly labelled scripted streaming transport, not actual model generation.

## Contents

- [Technology stack](#technology-stack)
- [Architecture](#architecture)
- [Task 1 — Real-time conversational AI](#task-1--real-time-conversational-ai)
- [Task 2 — Intelligent action and interruption management](#task-2--intelligent-action-and-interruption-management)
- [Task 3 — Context and memory management](#task-3--context-and-memory-management)
- [Task 4 — Local vs cloud AI architecture](#task-4--local-vs-cloud-ai-architecture)
- [Task 5 — System reliability and evaluation](#task-5--system-reliability-and-evaluation)
- [How to run](#how-to-run)
- [API and database design](#api-and-database-design)
- [Source structure and deliverables](#source-structure-and-deliverables)
- [Limitations and technical discussion](#limitations-and-technical-discussion)

## Technology stack

| Technology | Purpose | Why it was selected |
|---|---|---|
| Python 3.11+ | Core application logic | Async execution, portable development and testing |
| FastAPI / Pydantic | HTTP endpoints and request validation | Typed, asynchronous API with automatic Swagger documentation |
| Uvicorn | ASGI server | Runs the application and background scheduler |
| asyncio | Response streaming, task cancellation and coordination | Processes model streams without blocking acceptance of new instructions |
| HTTPX | Local and cloud LLM clients | Asynchronous streaming, error handling and configurable timeouts |
| SQLite | Conversation history, reminders, actions and memory | Persistent local data with atomic transactions and unique constraints |
| Python regular expressions | Intent and time parsing, memory retrieval and routing heuristics | Deterministic, inspectable behavior for supported operations |
| Ollama / Qwen2 7B | Default local LLM | Local inference without a provider token charge; smaller models are configurable |
| OpenAI-compatible API / GPT-4o-mini | Optional cloud LLM | More capable hosted inference for selected complex requests |
| HTML, CSS, JavaScript | Responsive web interface | Simple browser frontend without extra build tooling |
| unittest / FastAPI TestClient | Reliability evaluation | Reproducible tests using real application state and controlled model faults |
| Graphviz / Pillow / FFmpeg | Architecture diagram and demo video | Editable diagram source and reproducible recorded API-state walkthrough |

The prototype intentionally avoids unnecessary infrastructure such as LangChain, vector databases, message brokers, and distributed workers. Direct implementation makes the concurrency, validation and transaction rules easier to inspect and explain.

## Architecture

![Langent system architecture](docs/architecture.png)

[Editable Graphviz source](docs/architecture.dot) · [Scalable SVG diagram](docs/architecture.svg) · [Detailed technical documentation](docs/TECHNICAL_DOCUMENTATION.md)

### End-to-end workflow

1. The browser sends user text, profile and conversation UUIDs, a unique request UUID, an increasing client sequence, and optional cloud consent.
2. FastAPI validates the request. The SQLite acceptance transaction allocates a new conversation revision, supersedes unfinished turns and invalidates pending actions. A duplicate request is replayed rather than executed again.
3. The async coordinator cancels the previous worker and starts processing the current turn.
4. The deterministic intent layer identifies a validated reminder, persistent memory update, temporary fact or memory query. Other text is sent to the model gateway.
5. For conversational text, completed history and relevant current facts are retrieved. The inference router chooses local or cloud, and the gateway streams response chunks.
6. All partial writes and final response/action/memory commits check the current conversation revision inside the database transaction.
7. The browser retrieves authoritative state every 300 ms and renders conversation, memory, reminders and action audit. The background scheduler checks due reminders once per second.

The key invariant is that **only a generating turn whose revision matches the current conversation revision may publish a response or commit a supported effect.**

## Task 1 — Real-time conversational AI

**Requirement:** Accept text or voice input, generate contextual LLM responses, support conversation history, interrupt ongoing generation, allow instruction correction and prevent outdated responses.

| Feature | Implementation | Source |
|---|---|---|
| User input | Text composer, Enter to send, new conversation and Stop control | [index.html](langent/static/index.html), [app.js](langent/static/app.js) |
| LLM responses | Streaming Ollama NDJSON and OpenAI-compatible streaming-event adapters | [models.py](langent/models.py) |
| Conversation history | Latest 12 completed turn pairs stored in SQLite and included chronologically | [store.py](langent/store.py) |
| Context assembly | Current persistent facts, chat-only overrides, completed history, newest user instruction | [service.py](langent/service.py) |
| Real-time delivery | Backend partial-state updates approximately every 100 ms; browser poll every 300 ms | [service.py](langent/service.py), [app.js](langent/static/app.js) |
| Interruption | Cancel prior asyncio task after atomically invalidating its revision | [service.py](langent/service.py), [store.py](langent/store.py) |
| Prevent stale output | Check generating status/current revision on every partial write and final commit; browser rejects outdated polling epochs | [store.py](langent/store.py), [app.js](langent/static/app.js) |
| Modify instructions | New accepted input supersedes unfinished output and becomes the current instruction | [service.py](langent/service.py) |

### How contextual responses work

The coordinator assembles the following model messages:

1. System instructions stating that the latest user instruction takes priority and generated text is not permission to execute external actions.
2. Relevant persistent facts and current conversation-only overrides in the system context.
3. The last 12 completed user/assistant turn pairs in chronological order.
4. The newest user message.

Superseded, failed and interrupted turns are excluded from completed model history. The actual local adapter sends the messages to Ollama's `/api/chat`; the optional cloud adapter sends them to `/chat/completions`. The gateway streams response pieces and caps model output to 400 tokens.

The message endpoint returns HTTP 202 before generation completes, allowing the browser to accept another instruction while the assistant is responding. Stop includes the expected revision, so a delayed Stop cannot cancel a newer turn.

**Example:** Send “Explain how an AI agent works”, then while the response is generating send “Actually, explain it in one sentence”. The old turn becomes superseded and its incomplete response is discarded. The newest turn can complete. In real inference mode the model generates the replacement answer; offline simulation verifies this control flow without claiming a real model response.

**Evidence:** Tests 01, 11, 15 and 19 verify interruption, stale Stop, context construction and the API. Text is used because the assignment requires text **or** voice; speech recognition/synthesis is not required or implemented.

## Task 2 — Intelligent action and interruption management

**Requirement:** Invalidate an earlier instruction when a user changes an action, prevent stale and duplicate execution, manage simultaneous requests and retry safely.

### Validated action execution

The deterministic [intents.py](langent/intents.py) module recognizes explicit reminders with a task and validated time, corrections and cancellation referring to the most recent reminder in that conversation. The recognized time is interpreted in Asia/Kolkata and stored as UTC. Invalid or ambiguous times prompt clarification instead of creating an invalid action.

The LLM never executes arbitrary generated commands. The [service.py](langent/service.py) coordinator stages a supported reminder and the [store.py](langent/store.py) transaction commits the reminder, action ledger and response atomically if the turn is still current.

### Rahul reminder scenario

| Step | Input | Revision | Action status | Observable effect |
|---|---|---:|---|---|
| 1 | Remind me to call Rahul at 6 PM | 1 | 6 PM pending | No reminder committed yet |
| 2 | Actually, make that 7 PM | 2 | 6 PM invalidated; 7 PM pending | Old worker is cancelled |
| 3 | Latest worker commits | 2 | 7 PM executed | Exactly one reminder at 7 PM IST |
| 4 | Old worker attempts late completion | 1 | 6 PM remains invalidated | Stale commit rejected |

The default configurable 2.5-second action validation window makes this interruption demonstrable. It creates real persistent local reminder state on successful commit; it does not call Rahul or send a message.

If the 6 PM reminder was already committed but has not fired, accepting the correction immediately places it in the `held` state and reuses its stable reminder ID when the 7 PM action commits. If the replacement fails or is stopped, the old schedule is not silently restored. An already fired notification cannot be reversed retroactively.

### Revision-based safety mechanism

The backend assigns a monotonically increasing integer revision per conversation. Each turn and pending action carries its revision. The critical guard in `Store._current` is:

```sql
WHERE t.id = ?
  AND t.status = 'generating'
  AND t.revision = c.revision
```

The transaction pattern in [store.py](langent/store.py) is:

```text
ACCEPT NEW REQUEST:
  BEGIN IMMEDIATE
  verify profile and check whether request_id was previously accepted
  reject an older browser client_seq
  increment conversation revision
  supersede old generating turns and invalidate pending actions
  insert new generating turn and stage any validated effect
  COMMIT
  cancel old coroutine; start new one

COMMIT WORKER RESULT:
  BEGIN IMMEDIATE
  if turn is no longer generating or revision is not current:
      reject stale result, without performing the effect
  else:
      commit response plus reminder or memory effect atomically
  COMMIT
```

Cancellation reduces wasted work; the transactional check is the correctness boundary even if a cancelled worker finishes late.

### Concurrency, duplicate prevention and retry handling

| Risk | Protection implemented |
|---|---|
| Concurrent requests for same conversation | SQLite `BEGIN IMMEDIATE` serializes writes; revisions are unique and latest accepted request wins |
| Concurrent requests for different conversations | Per-conversation revision and active coroutine; independent processing |
| Same request submitted repeatedly | Unique `(conversation, request_id)`; return existing turn without starting another worker |
| Duplicate request key with different text | HTTP 409 rejection |
| Older, never-accepted browser instruction arrives late | Monotonic client sequence rejects it |
| Worker attempts to commit action twice | Status/revision guard rejects subsequent commits after completion |
| Browser loses acknowledgement | Retry button resends the exact same request ID, sequence and body |
| Model network request fails | No model action execution; visible failure or bounded text-only fallback |
| Server restarts mid-action | Pending actions invalidated, generating turns interrupted; no automatic unsafe retry |
| Reminder scheduler repeats due check | Only scheduled reminder rows transition to fired, with one recorded firing timestamp |

Six-thread contention testing confirmed that six accepted revisions produced only one successful current commit. Completed local side effects are transactional. Exactly-once **external** execution is not claimed; real remote actions would require provider idempotency, an outbox, reconciliation and explicit authorization.

**Evidence:** Tests 02, 03, 06, 11–14, 16, 18–20.

## Task 3 — Context and memory management

**Requirement:** Retain previous conversation information, retrieve relevant facts, distinguish temporary and persistent memory, handle corrections, and demonstrate at least three scenarios.

### Memory architecture

| Layer | Scope and storage | Retrieval |
|---|---|---|
| Conversation history | SQLite completed turns for one conversation | Last 12 completed turns in chronological order |
| Temporary context | Chat-only statements in the completed history | Recognized temporary overrides within the same conversation |
| Persistent memory | Current facts keyed by profile UUID and fact key | Relevant current values matched against fact-key aliases |
| Version history | Prior values stored by profile, key and version | Audit only, not authoritative retrieval |
| Latest write intent | Newest accepted fact-write turn per profile/key | Protects against older cross-conversation writes |

[intents.py](langent/intents.py) recognizes the explicit fact types **name, city, preference and occupation**. Questions and temporary statements cannot directly mutate persistent memory. The current fact is upserted with a version number, provenance turn and timestamp; previous versions remain in `fact_history`.

Ordinary model prompts receive relevant current facts and bounded completed history. Direct supported memory questions are answered deterministically from the retrieved current values, rather than asking the LLM to guess. This is transparent rule-based extraction and retrieval, not unrestricted semantic memory or vector search.

### Three demonstrated conversation scenarios

#### Scenario 1: Persistent identity across conversations

| Conversation | Message | Verified outcome |
|---|---|---|
| A | Remember my name is Nithish | Persistent name stored, version 1 |
| B (new conversation) | What is my name? | `Name: Nithish` |

The same profile remembers a fact across different conversations. **Test 07.**

#### Scenario 2: Correct outdated information

| Conversation | Message | Verified outcome |
|---|---|---|
| A | I live in Hyderabad | Current city Hyderabad, version 1 |
| A | Actually, I live in Bengaluru | Current city Bengaluru, version 2 |
| B (new conversation) | Where do I live? | `City: Bengaluru` |

The latest value is returned; the prior Hyderabad value is retained only as a historical version in the fact audit table. **Test 08.**

#### Scenario 3: Temporary context vs persistent preference

| Conversation | Message | Verified outcome |
|---|---|---|
| A | I prefer tea | Persistent preference tea |
| A | For this chat, I prefer coffee | Chat-only override coffee |
| A | What is my preference? | `Preference: coffee` |
| B (new conversation) | What is my preference? | `Preference: tea` |

The temporary fact does not replace the persistent one and does not transfer to a new conversation. **Test 09.**

### Handling outdated/conflicting concurrent memory

At acceptance time, the system records the newest explicit write intent for each fact key and profile. During commit, the worker must still own that newest intent. If a user changes a name in another conversation, an earlier worker finishing later cannot overwrite the correction. Test 10 commits two conflicting writes in reverse completion order and confirms that the latest accepted name survives.

**Evidence:** Tests 07–10 and 15 cover the scenarios, conflicting writes, and verified context retrieval for model prompts.

## Task 4 — Local vs cloud AI architecture

**Requirement:** A lightweight configurable local model for simple interactions, a capable cloud model for complex reasoning, a routing decision, and discussion of latency, cost, reliability and privacy.

### Model integration

| Local | Cloud |
|---|---|
| Ollama, Qwen2 7B default | OpenAI-compatible provider, GPT-4o-mini default |
| Smaller Qwen2.5 1.5B or another installed compatible model configurable | API endpoint/model configurable |
| Streams NDJSON from `/api/chat` | Streams events from `/chat/completions` |
| Default route, runs offline after installation | Requires explicit server enablement, API key and per-turn consent |

The [Router](langent/models.py) selects cloud only when the user consents, cloud is configured, text has at least 35 words or a complexity keyword (analysis, comparison, design, architecture, reasoning, debugging, etc.), and the newest input does not trigger a sensitive-keyword rule.

```text
if request is supported reminder/memory operation:
    use deterministic handler; no model call
else if cloud is configured and user consents
        and request is complex and not flagged private:
    try cloud streaming
    if cloud fails and turn still current:
        clear partial cloud output; try local once
else:
    use local streaming
if local attempt fails:
    mark turn failed; no automatic action retry
```

| Example | Route |
|---|---|
| Hello | Local |
| Compare local and cloud model architecture (cloud available and consented) | Cloud |
| Compare confidential documents | Local (privacy heuristic) |
| Complex request with cloud disabled/unconfigured | Local |
| Cloud stream fails mid-request | Local fallback once, if still current |
| Reminder or supported memory request | Deterministic handler |

### Trade-offs

| Dimension | Local inference | Cloud inference | Implementation decision |
|---|---|---|---|
| Latency | No WAN round trip; CPU-only inference/model loading may be slow | WAN and provider scheduling overhead; accelerated hosted inference may be faster for complex requests | Choose local by default, configurable complexity routing |
| Cost | Local hardware, storage, RAM and electricity; no local per-token API bill | API usage charges and quotas | Cloud opt-in and 400-token output limit |
| Reliability | Local model/service may fail or run out of memory; offline after installation | Connectivity, provider outage, quota and credential risk | Bounded cloud-to-local text fallback and explicit error |
| Privacy | Requests sent to local service on own machine | The newest message and bounded prior history/relevant facts may be sent to provider | Explicit consent and local default; keyword check is not complete redaction |
| Capability | Depends on model and available hardware | Depends on chosen cloud model | Configurable providers/models, no unsupported quality claims |

**Evidence:** Tests 05 and 17 verify controlled cloud failure fallback and routing decisions. Actual provider quality, latency and billing measurements have not been verified in this environment.

## Task 5 — System reliability and evaluation

**Requirement:** Evaluate interruption, change during execution, parallel requests, network loss, duplicate action execution and conflicting memory. Document results and improvements.

Tests use real SQLite transactions and FastAPI application endpoints with controlled model test transports. This isolates application correctness from variable model quality and avoids depending on internet/API credentials.

| Task 5 situation | Observed result | Test |
|---|---|---|
| Interrupt ongoing response | Old turn superseded, partial content removed, late writes rejected | 01 |
| Change instruction during execution | Only one 7 PM reminder; 6 PM action invalidated | 02 |
| Multiple simultaneous requests | Six revisions; one valid commit and reminder, five invalidated actions | 03 |
| Network lost before tokens | Failed turn and visible error; no action | 04 |
| Cloud network lost mid-stream | Partial content reset, one local fallback, no action duplication | 05 |
| Execute same action more than once | Replay same turn and reject repeat final commit; exactly one reminder | 06 |
| Retrieve outdated/conflicting memory | Latest fact returned; older write suppressed | 08, 10 |

### All automated test cases

| ID | Case | Result |
|---:|---|---|
| 01 | Interrupt streaming and reject late output | PASS |
| 02 | Interrupt pending Rahul reminder with time correction | PASS |
| 03 | Concurrent same-conversation acceptance and commits | PASS |
| 04 | Inject local connection failure | PASS |
| 05 | Midstream cloud failure and local fallback | PASS |
| 06 | Duplicate request and duplicate commit | PASS |
| 07 | Persistent memory across conversations | PASS |
| 08 | Correct conflicting city and increment version | PASS |
| 09 | Temporary context separate from persistent memory | PASS |
| 10 | Concurrent memory writes with reverse completion order | PASS |
| 11 | Reject stale Stop; isolate profiles | PASS |
| 12 | Correct already committed reminder using same ID | PASS |
| 13 | Restart recovery without unsafe retry | PASS |
| 14 | Reminder fires only once | PASS |
| 15 | Completed history and relevant fact injection | PASS |
| 16 | Invalid time clarification, no action | PASS |
| 17 | Routing matrix for local, cloud, consent and privacy | PASS |
| 18 | Independent concurrent conversations | PASS |
| 19 | In-process HTTP API, static assets, replay, ownership | PASS |
| 20 | Reject late older browser request | PASS |

**20 passed, 0 failed — 100% of these automated test cases.** This is not a claim of model accuracy, comprehensive input coverage, or production reliability.

### Failures observed and engineering improvements

- An initial streaming interruption test assumed a fixed 40 ms sleep guaranteed a partial response. That was flaky. It was improved to wait for the actual partial-response state with a bounded deadline before interrupting.
- Cancellation alone cannot prevent a late callback. Pairing cancellation with a transactional revision check gives an independently testable safety boundary.
- Request idempotency handles repeated accepted requests; browser sequencing additionally rejects delayed older requests that were never accepted.
- Latest accepted intent per fact key prevents stale memory writes even when workers complete in reverse order.
- Cloud stream failure clears incomplete text and permits one text-only local fallback. Actions do not automatically retry on model exceptions.
- **Live LLM check:** The Uvicorn service started, but network-restricted TCP requests to localhost/Ollama timed out. In-process tests passed; real local and cloud model generation remains unverified until the smoke test is run on an unrestricted host.

Full evidence: [Testing report](docs/TESTING_REPORT.md), [raw automated test log](docs/test-output.txt), [live smoke output](docs/live-smoke-output.txt), [test code](tests/test_reliability.py), and [captured demo trace](docs/demo-trace.json).

## How to run

### 1. Prepare the environment (Windows / Python 3.11+)

From the project root:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 2. Install or start Ollama and select a real model

Install [Ollama](https://ollama.com/download). Run `ollama serve` in a separate terminal if the service is not already running. Check the models already downloaded:

```powershell
ollama list
ollama pull qwen2:7b
```

The pull is unnecessary if the model is already installed. For lower RAM/CPU requirements, select a smaller model:

```powershell
ollama pull qwen2.5:1.5b
$env:LANGENT_LOCAL_MODEL = 'qwen2.5:1.5b'
```

### 3. Start actual conversational AI

```powershell
$env:LANGENT_DEMO = '0'
.\.venv\Scripts\python.exe -m uvicorn langent.api:app --host 127.0.0.1 --port 8765
```

Open **http://127.0.0.1:8765**. Open **http://127.0.0.1:8765/docs** for interactive API documentation. Use a single Uvicorn worker, and keep the server running for reminders to become due.

Linux/macOS: use `python3 -m venv .venv`, `source .venv/bin/activate`, `pip install -r requirements.txt`, then the same Uvicorn module command. A Windows shortcut launcher is available in `run.ps1`.

### 4. Optional cloud inference

```powershell
$env:LANGENT_ALLOW_CLOUD = '1'
$env:LANGENT_CLOUD_MODEL = 'gpt-4o-mini'
# Set LANGENT_CLOUD_API_KEY securely in your own environment,
# or use an existing OPENAI_API_KEY. Never commit the key.
.\.venv\Scripts\python.exe -m uvicorn langent.api:app --host 127.0.0.1 --port 8765
```

Also enable cloud consent in the browser for the intended message. Provider charges may apply and conversation context may be transmitted. Keep cloud off for confidential conversations.

### 5. Reproduce the offline demonstration

```powershell
$env:LANGENT_DEMO = '1'
.\.venv\Scripts\python.exe -m uvicorn langent.api:app --host 127.0.0.1 --port 8765
```

The interface explicitly shows Simulation mode. All state handling, reminders, memory and transactions remain real; ordinary responses come from a scripted streaming transport. Set the variable to `0` for actual inference.

### 6. Verify behavior

```powershell
.\.venv\Scripts\python.exe -m unittest discover -v
```

The suite does not require a model or network. For real model inference verification, first run Ollama, then:

```powershell
$env:LANGENT_DEMO = '0'
.\.venv\Scripts\python.exe -m scripts.live_smoke
```

This script sends prior messages to the actual provider and checks recall of a fictional project name. Use `--cloud` only after explicitly enabling and configuring cloud.

Manual demonstration sequence:

1. Ask a normal question and ask a contextual follow-up.
2. Interrupt during a streamed response; observe the superseded old turn.
3. Request Rahul's 6 PM reminder, then correct to 7 PM within the validation window. Verify one reminder and the action audit.
4. Try all three Task 3 memory scenarios, using New conversation where required.
5. If cloud is configured and consented, compare local/cloud routing and observe route labels.
6. Run the automated suite to verify controlled concurrency, retry and fault scenarios.

### Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `LANGENT_LOCAL_URL` | `http://127.0.0.1:11434` | Ollama endpoint |
| `LANGENT_LOCAL_MODEL` | `qwen2:7b` | Installed local model |
| `LANGENT_ALLOW_CLOUD` | `0` | Server cloud enablement |
| `LANGENT_CLOUD_API_KEY` | Unset | API key, optional fallback to existing OPENAI_API_KEY |
| `LANGENT_CLOUD_BASE_URL` | `https://api.openai.com/v1` | OpenAI-compatible API endpoint |
| `LANGENT_CLOUD_MODEL` | `gpt-4o-mini` | Cloud model |
| `LANGENT_MODEL_TIMEOUT` | 90 seconds | Per-operation/read inactivity timeout; connection timeout 5 seconds |
| `LANGENT_ACTION_DELAY` | 2.5 seconds | Reminder validation window |
| `LANGENT_DB` | `data/langent.sqlite3` | Persistent SQLite file |
| `LANGENT_DEMO` | `0` | Actual providers; 1 enables labelled simulated streaming |

## API and database design

### API

| Method and endpoint | Behavior |
|---|---|
| GET `/` | Browser interface |
| GET `/api/config` | Model availability/configuration and simulation indicator; no secrets |
| POST `/api/conversations` | Create conversation under profile UUID |
| GET `/api/conversations/{id}?profile={uuid}` | Authoritative revision, turns, actions, reminders and facts |
| POST `/api/conversations/{id}/messages` | Validate, accept (202), replay a duplicate, reject stale/conflicting input (409) |
| POST `/api/conversations/{id}/stop` | Interrupt only intended current revision |

Example message payload:

```json
{
  "profile": "c55ef6ac-8390-41fb-a30a-5fe7b6c57bef",
  "request_id": "77450bb3-ce2c-413e-8aed-eada85f994b1",
  "client_seq": 1,
  "text": "Remind me to call Rahul at 6 PM",
  "allow_cloud": false
}
```

Use the same ID and client sequence when retrying the same request; a new instruction receives a new ID and increasing client sequence.

### Data model

| SQLite table | Purpose |
|---|---|
| `conversations` | Current conversation revision, profile, accepted browser sequence |
| `turns` | Turn/request IDs, revision, user text, partial/final reply, status, route, timing |
| `actions` | Validated action payload, pending/executed/invalidated status and stable reminder ID |
| `reminders` | Persistent task, UTC due time, display time, scheduled/fired status |
| `facts` | Current persistent profile/key value and version |
| `fact_history` | Previous versioned fact values and provenance |
| `memory_intents` | Latest accepted fact write per profile/key |

SQLite foreign keys, unique constraints, busy timeout and short write transactions enforce the relevant invariants. Model calls and awaits happen outside write transactions. Profile UUIDs provide local demonstration isolation, **not production authentication**.

## Source structure and deliverables

```text
Langent/
|-- README.md                       Project and assignment implementation guide
|-- requirements.txt                Runtime dependencies
|-- run.ps1                         Windows launcher
|-- .gitignore                       Excludes data, secrets, environment, build output
|-- langent/
|   |-- api.py                       FastAPI routes, validation, startup, scheduler
|   |-- service.py                   Async coordination, memory and model streaming
|   |-- store.py                     Transactions, revisions, idempotency and persistence
|   |-- intents.py                   Deterministic reminder/fact parser
|   |-- models.py                    Routing policy and real LLM adapters
|   |-- static/                      HTML, CSS, JavaScript frontend
|-- tests/test_reliability.py        All 20 automated tests
|-- scripts/live_smoke.py            Actual-provider contextual recall test
|-- scripts/create_demo.py          Reproducible API-state demonstration video
|-- docs/
    |-- architecture.png/.svg/.dot   Rendered and editable architecture
    |-- TECHNICAL_DOCUMENTATION.md    Detailed engineering documentation
    |-- TESTING_REPORT.md             Reliability evaluation and observations
    |-- test-output.txt               Actual automated test log
    |-- live-smoke-output.txt         Actual model connection failure log
    |-- Langent_Demo.mp4              Annotated demo video
    |-- demo-trace.json               Captured backend state
    |-- SUBMISSION.md                 Publishing instructions and email draft
```

| Required assignment deliverable | Location |
|---|---|
| Working prototype | Application and run instructions above |
| Source code | Complete repository |
| Architecture diagram | [architecture.png](docs/architecture.png) |
| Technical documentation | [TECHNICAL_DOCUMENTATION.md](docs/TECHNICAL_DOCUMENTATION.md) |
| Testing report | [TESTING_REPORT.md](docs/TESTING_REPORT.md), [test-output.txt](docs/test-output.txt) |
| Demo video | [Langent_Demo.mp4](docs/Langent_Demo.mp4) |
| Supporting material | [demo-trace.json](docs/demo-trace.json), [SUBMISSION.md](docs/SUBMISSION.md) |

The demo is a 77-second annotated walkthrough created from actual in-process API state using the labelled offline simulator. It is not a live-browser or actual-provider recording. To regenerate, install Pillow and FFmpeg (on PATH), then run `python -m scripts.create_demo`.

The assignment deadline is **18 December 2026, 2:00 PM IST**. The source is intended for [nithishnaidu918/lagent](https://github.com/nithishnaidu918/lagent). Confirm that the source is actually present and accessible on GitHub before sending the submission email; repository publication and email delivery are separate from the implementation.

## Limitations and technical discussion

| Current prototype boundary | Improvement for production |
|---|---|
| Actual local/cloud inference verification pending | Run live smoke test and measure genuine model quality and latency |
| Text-only interface | Optional speech recognition and synthesis |
| Limited explicit reminder formats, four memory keys | Structured intent schema, confirmation and richer retrieval |
| Bounded context and alias-based fact retrieval | Semantic retrieval, token-aware history packing, provenance and retention |
| SQLite, single server process, polling | PostgreSQL/distributed workers, durable leases, SSE or WebSocket state updates |
| In-app reminder state, no OS notification/remote action | Durable outbox, provider idempotency, outcome reconciliation, authorization |
| Local profile UUID isolation | Production authentication, authorization, TLS, quotas and deletion controls |
| Privacy rule based on newest-message keywords | Context-wide data minimization and sensitive-information detection |

Do not expose the unauthenticated prototype publicly. Twenty passing tests do not establish comprehensive production reliability or real-model reasoning quality. A committed/fired external effect cannot be retroactively undone.

### Key questions for technical discussion

- **Why use both cancellation and revisions?** A cancelled worker may finish late. The transactional current-revision check independently prevents its updates.
- **What is the linearization point?** The SQLite transaction that accepts the new turn or commits a still-current result.
- **How are duplicate actions prevented?** A stable request ID and unique constraints prevent replay from creating another turn; completing a turn makes further commits fail the current-status check.
- **How does latest-wins work?** Revisions sequence accepted conversation instructions, and client sequences reject older delayed browser messages. Persistent memory has independent latest-write protection per profile/fact key.
- **Why keep actions separate from the LLM?** Model-generated text is probabilistic. Only deterministic validated operations can mutate application state.
- **How does a reminder correction work?** Invalidate an unfinished action, or hold and replace an already scheduled reminder using its stable ID.
- **How does memory differ from history?** Persistent current facts survive conversations; completed history and temporary overrides are conversation-scoped.
- **Why hybrid inference?** Combine local privacy/cost control with opt-in capability escalation, without allowing model availability to compromise transactional safety.
- **What has been verified?** Application logic, fault handling and persistence passed all 20 controlled tests; real provider responses and live browser-to-server integration on an unrestricted host still require verification.
