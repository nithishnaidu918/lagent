# Langent — Reliability and evaluation report

**Environment:** Windows, Python 3.11.9; FastAPI, HTTPX, SQLite, asyncio.  
**Command:** `python -m unittest discover -v`  
**Evidence:** [Raw execution log](test-output.txt), [test source](../tests/test_reliability.py).

## Results

The suite ran **20/20 passing automated tests** in the local build environment. Tests use real SQLite transactions (including concurrent writes from six threads), FastAPI's in-process HTTP client, and a deterministic fault-injection model transport. The measured suite runtime is in the raw log; it is not model latency or a load-test benchmark.

| Case | Trigger | Observed behavior | Result |
|---|---|---|---|
| 01: Response interruption | Wait for first partial chunk; submit replacement | Old turn superseded, partial erased, late partial and final calls rejected; replacement completed | PASS |
| 02: Instruction change during action | 6 PM reminder, then 7 PM while pending | One 7 PM reminder; earlier action invalidated, late commit returned false | PASS |
| 03: Simultaneous requests | Six threads accepted messages, then raced commits | Six unique revisions, one current commit, five invalidated actions, one reminder | PASS |
| 04: Network unavailable | Inject connection error before local tokens | Failed turn with clear message, one attempt, zero actions | PASS |
| 05: Network drops mid-stream | Inject cloud read error after a token | Partial cloud text cleared, one fallback, final local text without duplicate tokens or action | PASS |
| 06: Duplicate execution | Duplicate request ID before/after commit; retry finish | Same turn replayed, mismatched text rejected, repeat finish false, one reminder and one action | PASS |
| 07: Cross-conversation memory | Save name; ask in a fresh conversation | Name: Nithish | PASS |
| 08: Conflicting memory | Hyderabad → Bengaluru; ask in new conversation | Current value Bengaluru, version 2; old value excluded | PASS |
| 09: Temporary memory | Persistent tea, temporary coffee; ask across chats | Coffee only in first chat; tea persists | PASS |
| 10: Concurrent fact corrections | Accept old name, then new name in separate chats; finish in reverse order | New name retained; stale write suppressed | PASS |
| 11: Stale Stop & profile isolation | Stop old revision; try wrong profile | Old Stop rejected; current revision safe; unknown profile denied | PASS |
| 12: Correct already committed schedule | Execute 6 PM, then correct to 7 PM | Existing reminder held immediately; same reminder ID updated to 7 PM | PASS |
| 13: Restart recovery | Leave pending turn, invoke recovery | Interrupted turn, invalidated action, no retry or reminder | PASS |
| 14: Due reminder duplicate | Mark reminder due, invoke scheduler twice | Fired once, original fired timestamp unchanged | PASS |
| 15: Context retrieval | Store two facts, ask about name-related topic | Relevant name included in system context; earlier completed transcript provided | PASS |
| 16: Invalid time | 28 PM | Clarification; no action | PASS |
| 17: Local/cloud policy | Simple, complex, private, no consent/configuration | Expected local/cloud decisions | PASS |
| 18: Independent conversations | Two simultaneous reminder turns across chats | Both complete and two independent reminders exist | PASS |
| 19: HTTP contract | Create conversation, send, repeat, conflicting replay, fetch, static files | 202, replay=true, 409, one reminder; wrong profile 404; static content 200 | PASS |
| 20: Delayed older browser submission | Receive sequence 2 before sequence 1 | Sequence 1 rejected, only 7 PM reminder created | PASS |

## Fault injection and actual observation

The first suite run had a flaky response-interruption test: it assumed a 40 ms sleep was sufficient for the first model chunk and SQLite commit. On this host the row was still empty. The test was corrected to poll for the first actual partial response with a two-second deadline and confirm that the turn is still generating before interruption. This is an important testing improvement: synchronize on a state transition, not arbitrary timing.

Fault injection tests explicitly raise HTTPX ConnectError and ReadError. Both expected warnings in the raw log indicate exercised failures, not unhandled errors. Test 03 uses actual concurrent SQLite connections, not an artificial sequential simulation; it asserts database-defined order instead of assuming a specific thread wins.

**Live runtime check:** Uvicorn started and completed application startup. Direct TCP requests from the restricted execution environment to the Ollama and Uvicorn localhost ports timed out. The in-process API calls all passed. No live cloud API call was made, and no live local model response was obtained. Thus real model reasoning quality, real-world inference latency/cost, and browser-to-server network integration require a smoke test on the reviewer's unrestricted host.

## Manual acceptance checklist (run on local machine)

- Install Ollama, pull model, start Langent in actual mode and send a normal question. Confirm route local and nonempty contextual response. Ask follow-up referring to earlier answer.
- Send a long request; interrupt after the first text appears. Confirm previous reply is discarded and replacement completes. Click Stop on a fresh request.
- Use the Rahul scenario within the processing window, inspect action audit, confirm one 7 PM reminder.
- Execute 6 PM then correct; confirm old reminder marked held during processing and replaced. Try cancellation and invalid time.
- Use all three memory scenarios in README; reload page and verify persistent memory remains.
- Configure cloud only if authorized, ask a complex request with consent. Disconnect its network, verify one local fallback or visible failed state if local unavailable.
- Inspect developer tools/network or simulated replay via test suite to confirm request IDs are reused on retry.
- Check phone-size layout (Activity is accessible via the Action audit tab when side panel is hidden).

## Residual risks and improvements

| Risk/limit | Current behavior | Next improvement |
|---|---|---|
| External side effects | No remote side-effect execution; exactly-once local DB effect only | Durable outbox, provider-side idempotency, confirmation, reconciliation |
| Privacy heuristic false negatives | Consent required, keyword-only check on latest prompt | Context-wide DLP, redaction and minimal context selection |
| Large histories | Last 12 completed turns only, no token-precise context packing | Token budget, summarization, vector retrieval, explicit fact provenance |
| Stale completed transcript | Old user utterances remain history; deterministic current-memory answer excludes old fact | Context-aware semantic conflict filtering |
| Multiple server processes | Recovery intentionally assumes one process; local SQLite writer contention | Postgres, leases, distributed cancellation, worker IDs |
| Browser connectivity | A 300 ms poll; lost acknowledgement requires retry with same ID | SSE/WebSocket + reconciliation of durable client pending queue |
| Retry late old browser request | Sequence rejects never-accepted lower sequence; a different client without sequence uses server acceptance order | Authenticated device sequence/causal ordering |
| Notifications | In-app fired status; server must run, no OS push or phone calls | System notification channel and durable acknowledgement |
| Security | UUID profile is local isolation, not authentication | Auth, authorization, encryption, quotas, consent/retention/deletion |
| Actual provider inference | Adapters implemented; network-restricted verification incomplete | Run live smoke test; measure TTFT, total latency, answer quality and fallback rates |
