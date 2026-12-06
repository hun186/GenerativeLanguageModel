# CENTRAL-02C2 local registry service loop

Internal standalone Linux process, not production-enabled. Acquires the
existing singleton lease and serves one private owner-only central-service.sock
(AF_UNIX SOCK_SEQPACKET). Reuses same-UID bounded registration handler and
service-specific ping. Only owner stale socket with explicit ECONNREFUSED
may be removed under lease; non-socket, live or uncertain socket refused.
Single thread owns registry and serializes admitted registration/update with
idle shutdown. Queued connections not accepted at shutdown may lose reply;
producer must reconnect and resubmit full snapshot. No false ACK. Default
idle 7200s, 0 disables; lost contact is nonterminal and holds service.
Readiness does not reset idle. Process exit after all runs confirmed terminal.
No HTTP, automatic runtime invocation, durable history or cancellation yet.

Operator UAT Nov 30, supplied Dec 2: manually interrupted existing GLM;
progress displayed 80 scheduled, 71 completed / 20128 after 1:24:54.
Traceback contains KeyboardInterrupt in orchestrator and Worker waiting
HTTP response headers. Subsequent local 9010 refused; consistent with
old per-run monitor lifetime, not proof of autonomous timeout or durable
sink acknowledgement. New explicit interrupted terminal state is accepted
only from a producer reporting it; lost contact never implies interruption,
completion or GPU cancellation. Runtime Ctrl+C adapter remains pending.
No sensitive log contents retained. Process-level tests simulate two runs,
first terminal, second lost-contact hold then explicit interruption, idle
cleanup, lock contention and unsafe path refusal. Scheduler/container
survival and live production UAT are still required.
