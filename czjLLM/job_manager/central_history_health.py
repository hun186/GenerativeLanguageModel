"""Managed history health: fixed, bounded, RAM-only observations."""
from .central_history_fixture import DisposableHistorySession


class HistoryHealth:
    """One service generation; separate receipt snapshots, no disk probe.

    Requested startup result is immutable. Writer counts are batch outcomes,
    not all-time database rows or independent persistence/readback evidence.
    """
    def __init__(self, provision, session=None):
        if provision not in ("created", "existing_v2", "unsupported_version", "unavailable"):
            raise ValueError("invalid history startup result")
        if session is not None and type(session) is not DisposableHistorySession:
            raise ValueError("invalid history session")
        self._provision = provision
        self._session = session

    def snapshot(self):
        receipt = None if self._session is None else self._session.receipt()
        admission = None if receipt is None else receipt["admission"]
        writer = None if receipt is None else receipt["writer"]
        status = "unavailable"
        if self._provision == "unsupported_version":
            status = "unsupported_version"
        elif self._provision in ("created", "existing_v2"):
            if receipt is None or receipt["status"] != "active" or writer is None:
                status = "session_unavailable"
            elif writer["halted"]:
                status = "halted_uncertain"
            elif writer["closing"]:
                status = "closing"
            elif (any(writer["results"][k] for k in ("storage_budget_exceeded",
                     "capacity_exceeded", "identity_conflict", "invalid_request",
                     "unsupported_version", "discarded"))
                  or (admission is not None and any(v for k,v in admission["admission"].items()
                                                   if k != "queued"))):
                status = "refusals_observed"
            else:
                status = "accepting"
        return {"schema": 1, "scope": "current_service_generation",
                "status": status, "provision": self._provision,
                "admission": admission, "writer": writer,
                "independent_readback_verified": False}
