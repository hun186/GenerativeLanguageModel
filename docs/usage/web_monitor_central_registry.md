# CENTRAL-01 on-demand monitor registry (core only)

The intended Linux default after integration is one per-user/per-host
on-demand daemon, started automatically by the existing GLM invocation.
No mandatory systemd service. A future supervisor must use a private
runtime directory, cross-process singleton lock, independent lifetime,
authenticated local IPC and atomic registration-vs-idle-shutdown handling.
Default intended idle timeout 7200s; 0 disables. Heartbeat timeout 20s;
client cadence intended 5s. These are core defaults, not active ENV keys.
Registry accepts full numeric run observations, explicit registration,
unique 32-hex run ID and separate generation token, monotonic sequence,
non-regressing scheduled/completed counts. Terminal status is explicit,
never inferred from counters, process disappearance or lost heartbeat.
Lost contact prevents idle shutdown until a valid terminal report/recovery;
operator reconciliation and durable tombstones are future work. Duplicate
messages cannot extend heartbeat or regress counters. A restarted empty
registry can accept full current observation from a reconnecting producer,
but is not durable replay protection. Capacity 256 entries per generation,
no automatic eviction; explicit refusal even if terminal entries fill it.
Generation token not returned in public projection. No raw labels, paths
or contents. No API/IPC/auth/daemon or actual runtime mode change yet.
Next: Linux singleton launcher and authenticated Unix socket transport,
producer reconnect, persisted history with retention, persistent local TLS
and ENV samples. Test simultaneous subprocesses and actual scheduler
environment before switching Linux auto mode. Keep systemd optional.
