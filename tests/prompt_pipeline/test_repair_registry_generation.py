"""Opt-in Registry generation fence; no production dispatch authorization."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier
from uuid import uuid4

import pytest

from czjLLM.prompt_pipeline.runtime_support.load_meter import (
    ItemsRegistry, MAX_REPAIR_REGISTRY_SLOTS,
)
from czjLLM.prompt_pipeline.runtime_support.prompt_queue import pick_and_claim_next_prompts
from czjLLM.prompt_pipeline.runtime_support.queue_observation import verified_claim_observation


def add(reg, item="item", receipts=None):
    reg.add(item, "pk", "tmp", "out", repair_handoffs=receipts)


def test_default_and_legacy_source_behavior_unchanged():
    reg = ItemsRegistry()
    reg.add("item", "pk", "tmp", "out", source_handoffs={"1.txt": "legacy"})
    assert reg.reserve_repair_handoff("item", "1.txt") is None
    value = reg.take_source_handoff("item", "1.txt")
    reg.bind_source_claim("item", "1.txt", "legacy-id", value)
    assert reg.take_claimed_source_handoff("item", "1.txt", "legacy-id") == "legacy"
    assert reg.list_items() == {"item": {"pk":"pk", "temp_txt":"tmp", "CombBackFN":"out"}}


@pytest.mark.parametrize("remove", [False, True])
def test_old_reservation_cannot_bind_across_registration(remove):
    reg = ItemsRegistry()
    add(reg, receipts={"1.txt":"A"})
    old = reg.reserve_repair_handoff("item", "1.txt")
    if remove:
        reg.remove("item")
    add(reg, receipts={"1.txt":"B"})
    assert not reg.bind_repair_claim(old, uuid4().hex)
    new = reg.reserve_repair_handoff("item", "1.txt")
    claim = uuid4().hex
    assert reg.bind_repair_claim(new, claim)
    assert reg.take_claimed_repair_handoff("item", "1.txt", claim).receipt == "B"


def test_registration_retires_bound_and_default_add_clears_opt_in():
    reg = ItemsRegistry()
    add(reg, receipts={"1.txt":"A"})
    ticket = reg.reserve_repair_handoff("item", "1.txt")
    claim = uuid4().hex
    assert reg.bind_repair_claim(ticket, claim)
    add(reg)
    assert reg.take_claimed_repair_handoff("item", "1.txt", claim) is None
    assert reg.reserve_repair_handoff("item", "1.txt") is None


def test_exact_ticket_and_claim_one_shot_and_no_replay():
    reg = ItemsRegistry()
    add(reg, receipts={"1.txt":"A","2.txt":"B"})
    a = reg.reserve_repair_handoff("item","1.txt")
    claim = uuid4().hex
    assert not reg.bind_repair_claim(replace(a), claim)
    assert not reg.bind_repair_claim(a, str(uuid4()))
    assert reg.bind_repair_claim(a, claim)
    assert reg.take_claimed_repair_handoff("item","1.txt",uuid4().hex) is None
    assert reg.take_claimed_repair_handoff("item","1.txt",claim) is a
    assert reg.take_claimed_repair_handoff("item","1.txt",claim) is None
    b = reg.reserve_repair_handoff("item","2.txt")
    assert not reg.bind_repair_claim(b, claim)
    assert reg.bind_repair_claim(b, uuid4().hex)


def test_new_attempt_retires_old_reserved_and_bound():
    reg = ItemsRegistry()
    add(reg, receipts={"1.txt":"A","2.txt":"B"})
    a = reg.reserve_repair_handoff("item","1.txt")
    assert reg.reserve_repair_handoff("item","1.txt") is None
    assert not reg.bind_repair_claim(a, uuid4().hex)
    b = reg.reserve_repair_handoff("item","2.txt")
    claim = uuid4().hex
    assert reg.bind_repair_claim(b, claim)
    assert reg.reserve_repair_handoff("item","2.txt") is None
    assert reg.take_claimed_repair_handoff("item","2.txt",claim) is None


def test_retired_ticket_never_binds():
    reg = ItemsRegistry()
    add(reg, receipts={"1.txt":"A"})
    ticket = reg.reserve_repair_handoff("item","1.txt")
    assert reg.retire_repair_handoff(ticket)
    assert not reg.retire_repair_handoff(ticket)
    assert not reg.bind_repair_claim(ticket, uuid4().hex)
    assert reg.reserve_repair_handoff("item","1.txt") is None


def test_bound_concurrent_attempts_have_one_winner():
    reg = ItemsRegistry()
    for _ in range(25):
        add(reg, receipts={"1.txt":"A"})
        ticket = reg.reserve_repair_handoff("item","1.txt")
        claims = (uuid4().hex, uuid4().hex)
        barrier = Barrier(2)
        def bind(claim):
            barrier.wait(timeout=5)
            return reg.bind_repair_claim(ticket, claim)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = tuple(pool.map(bind, claims))
        assert sum(results) == 1
        winner = claims[results.index(True)]
        assert reg.take_claimed_repair_handoff("item","1.txt",winner) is ticket


@pytest.mark.parametrize("invalid", [{}, {"../x.txt":"A"}, {"x.txt":None},
    {f"{i}.txt":"A" for i in range(MAX_REPAIR_REGISTRY_SLOTS+1)}])
def test_bad_registration_does_not_replace_existing(invalid):
    reg = ItemsRegistry()
    add(reg, receipts={"1.txt":"A"})
    with pytest.raises(ValueError, match="invalid repair registration"):
        add(reg, receipts=invalid)
    assert reg.reserve_repair_handoff("item","1.txt").receipt == "A"


def test_real_queue_handoff_with_explicit_fixture_adapter(tmp_path):
    """Use actual Queue functions, but no production caller or trusted issuance."""
    item = str(tmp_path / "item")
    todo = tmp_path / "item" / "TODO"
    todo.mkdir(parents=True)
    (todo / "1.txt").write_bytes(b"fixture prompt\r\n")
    reg = ItemsRegistry()
    add(reg, item, {"1.txt":"fixture-only"})
    class Adapter:
        def __init__(self):
            self.tickets = []
        def take_source_handoff(self, item_dir, name):
            ticket = reg.reserve_repair_handoff(item_dir,name)
            if ticket is not None:
                self.tickets.append(ticket)
            return ticket
        def bind_source_claim(self, item_dir, name, claim, ticket):
            assert (ticket.item_dir,ticket.basename) == (item_dir,name)
            assert verified_claim_observation(tmp_path/"item"/"RUNNING"/name,claim) == claim
            assert reg.bind_repair_claim(ticket,claim)
    adapter = Adapter()
    ids = {}
    try:
        jobs = pick_and_claim_next_prompts([item],claim_ids_out=ids,source_receipt_registry=adapter)
    finally:
        for ticket in adapter.tickets:
            reg.retire_repair_handoff(ticket)
    assert len(jobs) == 1
    path,root = jobs[0]
    assert root == item
    ticket = reg.take_claimed_repair_handoff(item,"1.txt",ids[path])
    assert ticket is adapter.tickets[0] and ticket.receipt == "fixture-only"
    assert reg.take_claimed_repair_handoff(item,"1.txt",ids[path]) is None
