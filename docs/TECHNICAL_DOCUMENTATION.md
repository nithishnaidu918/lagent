# Langent — Technical documentation

## 1. Problem and approach

Conversational assistants must obey the latest user intent, not simply display whichever asynchronous response completes last. A model request can continue after its caller cancels, and a tool callback might arrive after the user has changed the action. Retrying a timed-out action without a stable operation identity can also execute it twice.

Langent separates a probabilistic **text generator** from a deterministic **orchestration and action layer**. The latter is responsible for concurrency, state, retries and side effects. It uses Python 3.11, asyncio, FastAPI, HTTPX, SQLite, a lightweight HTML/CSS/JavaScript interface, and adapters for Ollama and an OpenAI-compatible API. The database is the durable authority, not the browser or the LLM.

![Architecture](architecture.png)

## 2. Data and contracts

| Entity | Purpose and invariant |
|---|---|
| conversations | UUID, browser profile, revision, highest accepted browser sequence; one revision counter per conversation |
| turns | User text, partial/final response, route, status, revision, timestamps, latency; unique conversation/request ID and conversation/revision |
| actions | Stable operation ID = turn ID, target reminder ID, JSON validated payload, pending/executed/invalidated/failed status; unique turn ID |
| reminders | Stable logical resource ID, profile, conversation, task, UTC due time, display in IST, scheduled/held/cancelled/fired state, last action ID |
| facts | One current value per profile/key; revisioned via version integer |
| fact_history | Immutable prior values per profile/key/version, for audit only; not retrieved for answers |
| memory_intents | Most recently accepted write per profile/key, even across conversations |

Every DB operation opens its own SQLite connection. Write transactions use `BEGIN IMMEDIATE`, preventing concurrent writers from passing the same revision check. Foreign keys and a busy timeout are enabled. Model/network calls and processing delay happen **outside** transactions; no lock is held while awaiting the provider. The app deploys as one async server process and uses one coroutine per active conversation. SQLite serializes writes; independent conversations can generate concurrently.

### API

Run at localhost:8765; Swagger UI is available at `/docs`.

| HTTP method and route | Request / response |
|---|---|
| GET /api/config | Simulation flag, local/cloud model names, cloud availability, timezone; never returns secrets |
| POST /api/conversations | JSON profile UUID → conversation UUID |
| GET /api/conversations/{id}?profile=UUID | Authoritative snapshot: revision, browser sequence, turns, actions, reminders, facts |
| POST /api/conversations/{id}/messages | profile, request_id, text, allow_cloud (optional), client_seq (optional); 202 with turn and replay flag |
| POST /api/conversations/{id}/stop | profile, expected revision; stopped boolean |

Invalid IDs/body are rejected by validation; unknown/mismatched profile returns 404; an idempotency key reused for different text or stale browser sequence returns 409. A retried exact request returns its existing turn and never starts another coroutine.

Example message body:

```json
{
  "profile": "c55ef6ac-8390-41fb-a30a-5fe7b6c57bef",
  "request_id": "77450bb3-ce2c-413e-8aed-eada85f994b1",
  "client_seq": 1,
  "text": "Remind me to call Rahul at 6 PM",
  "allow_cloud": false
}
```

## 3. Task 1 — conversation and interruption

The web client accepts messages even when a response is generating. An accepted message returns immediately (202); a background coroutine streams response chunks from the selected provider. It throttles partial database writes to at most about ten per second; browser polling is every 300 ms. This is incremental text delivery via short polling, not a WebSocket. The client ignores responses from outdated local polling epochs and lower revisions; the authoritative snapshot marks superseded turns, with their partial assistant contents cleared.

For normal chat, the context builder reads at most 12 earlier *completed* turns, ordered chronologically. The system prompt includes relevant current persistent facts and temporary chat-only overrides. The latest user message is appended last. The LLM can use that history to respond to follow-ups. Superseded or failed generations are not model context. The browser still displays their user text with an interrupted/failed status for transparency.

On a new turn, the server first invalidates old work in a DB transaction, then requests cancellation of the old asyncio task. An HTTP stream closes as the coroutine unwinds; a provider may continue computing remotely, so cancellation alone is insufficient. Late partial and final writes call the same revision guard. Stop is scoped to an expected revision, so a delayed stop cannot cancel a newer turn.

### State transitions

```text
Turn:     generating → completed | failed | superseded | interrupted
Action:   pending → executed | failed | invalidated
Reminder: scheduled → fired | held
          held → scheduled (replacement) | cancelled
```

A new message supersedes a generating turn, not a completed one. Completed replies remain historical context. Explicit corrections can update a previously scheduled reminder; already fired events are not retroactively undone.

## 4. Task 2 — action and concurrency

The deterministic intent allowlist recognizes reminders with task + exact 12-hour AM/PM or 24-hour time, a short correction referring to the most recent reminder in that conversation, and cancellation. It resolves time to the next occurrence in Asia/Kolkata (unless today/tomorrow supplied). Invalid or ambiguous times produce clarification. The app does not parse arbitrary model tool instructions. Its only effect is a transactional scheduled reminder stored in SQLite and displayed in the UI.

### Acceptance and commitment pseudocode

```text
accept(conversation, request_id, text, client_seq):
  BEGIN IMMEDIATE
  verify conversation belongs to profile
  if request_id exists: return existing turn (reject different text)
  if client_seq <= last_sequence: reject late instruction
  read prior reminder identity for correction
  increment revision and update highest client sequence
  supersede prior generating turns; invalidate pending actions
  insert new generating turn and optional pending action
  if correcting existing scheduled reminder: hold it immediately
  record latest accepted memory write for its profile/key
  COMMIT
  cancel old worker; start new worker

commit(turn_id, response, optional effect):
  BEGIN IMMEDIATE
  if turn.status != generating OR turn.revision != conversation.revision:
      ROLLBACK / return false
  if pending reminder: insert/update the stable resource; mark action executed
  if memory write: verify latest accepted memory intent; upsert current fact
  finalize response and turn status
  COMMIT
```

For the Rahul case, revision 1 creates action A for 6 PM; revision 2 marks A invalidated and creates action B with the same intended reminder ID for 7 PM. The 6 PM worker is cancelled. Even if A's late callback attempts to commit, revision/status checks fail. B alone inserts the reminder. If A had already committed, correction places the existing reminder into held state immediately, preventing the scheduler from firing the old time while B is pending. B replaces the same resource; if B is interrupted the held reminder remains suppressed until explicitly corrected/cancelled.

### Concurrent requests and race ordering

- Same conversation: SQLite serializes acceptance, assigning distinct revisions. The last accepted revision wins. Browser sequence provides extra protection against delayed old submissions that never reached the server.
- Different conversations: independent turn revisions; both can commit reminders independently. Shared profile memory additionally uses the most recently accepted write for that key, preventing an older cross-chat write from overwriting a newer correction.
- Same request ID: unique constraint plus replay check inside the transaction; no duplicate action even on lost acknowledgements. Client retry reuses the exact ID and sequence.
- Competing checkpoints: if the old commit wins the DB lock *before* acceptance of a correction, it legitimately commits at that time. A correction holds/replaces a scheduled reminder. If it loses, stale commit is rejected. The acceptance/commit transactions are the linearization points.
- Action execution and response commit are atomic because both live in one database. A crash before commit rolls back both; after commit a replay returns the committed turn. Startup invalidates stranded generating turns and pending actions rather than retrying them blindly.
- Model transport failure: no pending reminder uses model inference, and local failure returns a clear failed turn. Cloud-to-local fallback is limited to one read-only text-generation attempt; it clears partial cloud text and checks the revision again. There is no automatic external side-effect retry.

The scheduler changes only rows in scheduled state whose UTC due time has passed, in one transaction. An in-app fired status remains visible and cannot be marked fired a second time by another scheduler call. The scheduler must be running; a missed due time is picked up on next startup. This is not a push notification or phone alarm.

For production remote actions, persist an outbox, send a stable provider-supported idempotency key, reconcile unknown outcomes by querying provider state, use explicit user confirmation for irreversible effects, and design compensation where available. Pure DB exactly-once state changes do **not** guarantee exactly-once remote side effects.

## 5. Task 3 — context and memory

Temporary conversation context = completed transcript of one conversation plus its most recent temporary overrides (bounded to 12 earlier completed turns). Persistent memory = current named facts (name, city, preference, occupation) stored by profile, available in new conversations. Only explicit declarative phrases match the write allowlist; questions and “for this chat” do not persist. The model cannot directly edit memory. Existing values are versioned, and retrieval selects only the current value, not historical rows. For direct memory questions, the application answers deterministically from the retrieved facts; for normal generation, relevant facts are included in the system prompt using alias matching.

### Three verified scenarios

| Scenario | Steps | Expected/observed application result |
|---|---|---|
| Cross-conversation identity | Remember my name is Nithish → create new conversation → What is my name? | Name: Nithish; one persistent fact |
| Correction | I live in Hyderabad → Actually, I live in Bengaluru → create new conversation → Where do I live? | City: Bengaluru; version 2, obsolete Hyderabad excluded from current fact retrieval |
| Temporary context | I prefer tea → For this chat, I prefer coffee → What is my preference? → new conversation → same question | Coffee in first conversation; tea in new one; persistent preference remains tea |

Conflict policy: latest accepted explicit persistent write per profile/key wins if still current at commit; an earlier cross-conversation write that finishes later is suppressed. Temporary values win within the same completed-chat context until an explicit persistent write in that same chat clears the temporary override. Historical transcript may still contain old statements, so model prompts mark them as history; deterministic profile queries never rely on model judgment. The alias matcher is deliberately transparent but not general semantic retrieval; extensibility includes embeddings, relevance scoring, source references, fact deletion/consent, TTL, and summarization for long chat histories.

## 6. Task 4 — hybrid inference

Actual text inference is implemented through two stream adapters: Ollama's newline-delimited JSON `/api/chat`, and OpenAI-compatible server-sent events `/chat/completions`. Both cap generated tokens to 400; local model name is configurable. Cloud is disabled by default and requires explicit server enablement and per-turn consent. Complexity is a rule-based proxy, not a trained classifier.

```text
if user instruction is supported reminder / memory:
  deterministic local handler; no model request
else:
  private := matches sensitive-keyword heuristic
  complex := >=35 words OR matches reasoning/design/analysis terms
  if complex AND cloud configured AND turn cloud consent AND NOT private:
      route cloud
  else:
      route local
  stream current response; check revision on each partial write
  if cloud fails and turn still current: clear partial, try local once
  if local fails: record visible failure; no automatic retry
```

| Dimension | Local | Cloud | Decision |
|---|---|---|---|
| Latency | No WAN, but CPU-only generation can be slow and cold starts costly | WAN overhead, provider compute often faster for complex work; variable congestion | Prefer local for simple or sensitive tasks; benchmark real hardware before setting thresholds |
| Cost | Hardware, electricity, disk/RAM; no per-token provider bill | Usage-based billing; request and output tokens | Default local; opt-in cloud, 400-token completion cap |
| Reliability | Works without internet after model install; can fail due to RAM/service | Requires internet/credentials/quota; provider downtime | Bounded cloud-to-local fallback; errors surfaced |
| Privacy | Context remains on the machine when using localhost | Context goes to provider under its terms | Explicit consent and conservative keyword routing; no guarantee of sensitive-data detection |

Privacy details: browser profile UUID keeps conversations separated in this local demo, but is not a security credential. History may include sensitive material even if the latest message has none; the cloud checkbox explains that context is sent, and cloud should be left disabled for confidential chats. Production improvements: stronger DLP including history, minimization, per-tenant auth, encryption, redaction and deletion. Never store API keys in repository or client JavaScript. HTTP service binds only to localhost.

## 7. Testing, limitations, and follow-up

See [Testing report](TESTING_REPORT.md) and the actual [test output](test-output.txt). Controlled transport tests validate orchestration behavior, not the reasoning quality of a real LLM. The restricted environment blocked loopback TCP calls; an Uvicorn process started, but direct network calls timed out. A model service must be started and a live inference test must be run on an unrestricted machine before claiming end-to-end LLM verification.

Choices intentionally made for this prototype: text-only input, SQLite rather than distributed infrastructure, revision-based last-write-wins, simple fixed fact schema, exact-time reminder allowlist, one process, short-polling instead of SSE to browser, configurable 2.5s processing window and in-app reminder status. At higher scale use Postgres transactions/row locks, distributed queue/outbox, rate limits, SSE or WebSocket (with revision tags), and restart-safe worker lease/reconciliation.

### Technical discussion checklist

1. Why is asyncio task cancellation insufficient? Explain late provider callbacks and the DB check.
2. Where is the commitment point? The transaction atomically checks revision/status and writes action/reminder/response.
3. How does a replay differ from a new instruction? Same request ID replays; a new instruction has a new ID and increments revision.
4. What if an old action already committed? Correct the same reminder, hold prior schedule, never promise reversal of a fired effect.
5. Why not let the LLM produce arbitrary executable code? Probabilistic output is not an authorization boundary.
6. What is personal memory versus chat context? Explicit persistent key/value/version vs bounded conversation history.
7. What is the latest-wins policy across independent conversations? Separate current revisions, shared profile facts protected by keyed latest acceptance.
8. How is the model selected? Rule-based complexity, cloud configuration, consent, privacy heuristic.
9. What wasn't tested? Real provider quality/latency, production authentication, remote exactly-once effects, load beyond the six-thread race.
10. How would you improve it? Distributed leases, durable outbox, effect reconciliation, better intent parsing, context retrieval and security.
