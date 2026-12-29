# Legacy Elasticsearch writeback with multiple GLM processes

Legacy single-stage ES on Linux acknowledges each Worker independently.
Unrelated slow requests do not delay a row whose Queue receipts are all
settled. Row Merger still waits for the existing per-row ES bulk
acknowledgement before counting a completion. The Meter records the last
Worker ACK and the sink ACK for a row as `queue_worker_ack_at` and
`es_sink_ack_at`, respectively. These wall-clock fields are for inspection.
Published progress still uses the confirmed sink outcome.

Processes running the same legacy ES task can share document ownership when
they use the same local pending-running console path, host, and PID namespace.
The owner key is derived from the configured ES hosts, source and target
indices, key field and value, task, output fields and execution fingerprint.
Configure identical identities for cooperating processes. Different task or
output configurations have separate claims. These claims do not coordinate
across machines, PID namespaces, different path settings, ES aliases or
old GLM builds. Keep cooperating processes on the same build and local volume.

The claim is acquired atomically before checking the target again. If a peer
is active, other documents can still be dispatched. When the existing
all-deferred wait ends, any still-active documents remain pending and the
run reports incomplete. Recheck after a successful peer write needs no
forced ES refresh. Direct IDs use realtime mget. Business keys resolve the
concrete ID by search and verify the realtime document and business key.
When no key is visible, new target documents use the logical key as their
ID only after a complete search. A deadline or failed shard leaves the document
pending. The legacy best-effort recheck in other paths retains its fail-open
accounting.

A reservation from a verified dead local process can be replaced if it never
entered dispatch. Once dispatch starts, only verified release permits a new
owner. Producer drain and elapsed time do not clear it. A missing or partial
bulk ACK stays pending after bounded publication retries of the same result.
The local source and merged artifacts remain available for reconciliation.
Inspect the previous Meter, source and combined evidence and verify every
required ES target before attempting recovery. Do not clear an active or
uncertain ownership receipt or resubmit its input based on age alone.

## Offline and physical evidence

Use the [unified physical acceptance handbook](glm_physical_acceptance.md) for the shared setup and evidence record.

The Linux baseline reproduced two fast Worker responses while a third
request was blocked. Their writes were absent from an independent ES read
until the old whole-round acknowledgement could proceed. The offline E2E
now verifies fast-row writeback before the slow Worker returns, two
different CLI PIDs, one ES acknowledgement per successful row, same-key
deferral through owner writeback, realtime skip for both key types, and
retained coordination evidence after a deliberately lost bulk response.
Both external services are isolated HTTP fixtures.

In one Linux run, the two fast rows moved from Meter ACK to sink ACK in
82 ms and 157 ms. Both sink ACKs preceded the slow Worker's Meter ACK by
at least 911 ms. A separate run used the full 120-second peer wait. The
waiting process reported incomplete without model dispatch, and a new
process skipped the row only after the owner confirmed the write.

For the reported installation, capture the deployed SHA, OS, legacy or
stage-managed mode, effective workers and round size, lease and document
coordination scope, and timing across Worker, Meter, sink and recheck.
Use synthetic records and redact source content, endpoints and primary
keys from the shared receipt. The offline run does not establish a
production batch size or production performance.
