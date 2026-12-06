# CENTRAL-02B1 detached readiness candidate

Internal Linux-only lifecycle test slice. The fixed Python module starts in
a separate session, acquires the singleton lease inside the child, and
publishes a readiness-only Unix SOCK_SEQPACKET socket under a trusted
owner-only runtime directory. Same effective UID checked on both sides.
No external listener, job registration, HTTP, TLS or production invocation.
Readiness probe does not reset the short candidate lifetime. Candidate idle
time here means process lifetime, NOT future RunRegistry idle semantics.
Production idle/registration shutdown serialization, registration IPC,
producer backoff and recovery will follow. Never use this module as a
production monitor or expose its socket to untrusted users.
Do not replace unrelated file/symlink, do not kill processes on timeout,
no shell, no inherited arbitrary file descriptors. Only owner socket under
held lease may be removed if not answering readiness. Trusted same-UID
runtime boundary, no cross-user or Windows support. Detached session does
not escape container/cgroup/job manager lifecycle; real scheduler UAT
needed. Test launches real Python parent which exits, confirms child still
answers and a second launcher reuses the same socket inode, then verifies
automatic cleanup. No mandatory systemd. No new ENV keys until real service
and runtime parser exist. Context sync before ready.
