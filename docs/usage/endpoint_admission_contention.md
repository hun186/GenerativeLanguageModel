# Shared endpoint capacity in legacy streaming

Two GLM CLI processes can share an endpoint lease ledger when their effective
configuration points to the same project load file. The ledger shares the
configured capacity for the endpoint. It coordinates applications using that
file on the same supported filesystem. Separate load files have separate
capacity accounting.

When admission reaches its existing deadline, capacity saturation and lease
lock contention have separate reason codes. A capped legacy Worker can defer
a claim if it had not entered the HTTP client and can verify the exact
RUNNING source. The Consumer checks that evidence again before returning the
source to TODO with a short bounded backoff. Other eligible work can continue.
A defer moves one unit from RUNNING to pending and produces no completion,
Quality failure or SDK retry. Already admitted requests drain on cancellation.
Verified pending work remains recoverable, and confirmed rows can still be
written. Restarting a data-mode job follows its existing source/readback
rules. Invalid ledger/configuration, conflicting receipts and uncertain HTTP
outcomes retain the existing failure or manual-review behavior.

## Regression evidence

The [Windows red run](https://github.com/hun186/GenerativeLanguageModel/actions/runs/52250287982/job/161579747376)
ran the test harness against main `1ff7b0c` before the implementation. With
two separate CLI processes and one lease slot, the waiting process reached
its admission deadline before sending HTTP, then reported
`Worker returned with unacknowledged RUNNING` and confirmed zero rows.
Linux reproduced the retained unacknowledged RUNNING and the process stalled
after the other process released its lease.

The E2E suite launches two production CLI entry points using isolated YAML,
CSV files, Queue paths and a loopback model. A short fixture deadline makes
contention reproducible. It asserts recovery on release, cancellation and
restart, independence of two lease scopes, and retained RUNNING after a real
SDK inactivity timeout. Each completed result is independently read from
CSV. The Linux and native Windows CI jobs run the same suite.

## Physical acceptance

Use the [unified physical acceptance handbook](glm_physical_acceptance.md) for the shared setup and evidence record.

On the approved Windows host, capture the deployed SHA, effective worker and
endpoint caps, shared load-file identifier, and Queue/Meter baseline. Run
two approved synthetic inputs against the same isolated lease scope with
the configured cap and deadline. Record the typed reason, zero second
request count while saturated, resumed request after release, absence of
orphaned RUNNING, and independent confirmed result reads. For a real HTTP
timeout use the existing recovery inventory and reconcile provider and sink
evidence before any replay. Keep the #562 physical PoC acceptance distinct.
