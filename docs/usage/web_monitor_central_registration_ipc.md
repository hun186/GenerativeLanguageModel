# CENTRAL-02C1 bounded registration packet handler

Internal protocol slice, not a running production daemon. A Linux connected
AF_UNIX SOCK_SEQPACKET socket is checked for same effective UID using kernel
SO_PEERCRED; one 2048-byte maximum UTF-8 JSON packet, one fixed JSON reply,
0.5s socket I/O timeout. Reject wrong socket type, truncation, unknown or
duplicate fields, wrong schema, invalid numeric/state values and identity
format. No pickle, arbitrary paths, labels, raw prompt or model content.
Unauthorized peers receive no reply. Caller owns and closes connection.
Schema 1 fields: op register/update, run_id, generation, sequence, total,
scheduled, completed, state. All snapshots passed through RunRegistry's
generation/sequence and explicit terminal contract. Reply only schema and
fixed status. Same-UID trust does not protect against malicious same-UID
processes. No durable replay protection across service generations.
Actual AF_UNIX socketpair tests exercise valid/truncated packets, conflicting
generation and terminal reporting. Pure tests validate malformed packets.
Next: connect handler to the singleton service loop with serialized
registration vs idle closure, then producer retry/reconnect, independently
bounded event projection, actual scheduler UAT. No HTTP/ENV/runtime change.
