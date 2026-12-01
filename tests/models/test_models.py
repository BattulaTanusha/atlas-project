from dataclasses import FrozenInstanceError
from datetime import UTC, datetime
from unittest.mock import Mock

import pytest

from atlas.models import (
    Answer,
    AtlasError,
    Document,
    InvalidAnswer,
    InvalidDocument,
    InvalidTicket,
    MemoryStore,
    Ticket,
    TicketNotFound,
    close_ticket,
    domain,
    make_ticket,
)

FIXED = datetime(2026, 11, 20, 9, 0, tzinfo=UTC)


def test_ticket_defaults():
    t = Ticket(1, "VPN down")
    assert (t.priority, t.status, t.tags) == ("medium", "open", ())


def test_ticket_is_frozen():
    with pytest.raises(FrozenInstanceError):
        Ticket(1, "VPN down").title = "changed"  # type: ignore[misc]


def test_invalid_priority_raises():
    with pytest.raises(InvalidTicket, match="urgent"):
        Ticket(1, "VPN down", "urgent")  # type: ignore[arg-type]


def test_blank_title_raises():
    with pytest.raises(InvalidTicket):
        Ticket(1, "   ")


def test_from_row_strips_and_converts():
    t = Ticket.from_row({"id": "42", "title": "  SSO loop ", "priority": "high"})
    assert (t.id, t.title, t.priority) == (42, "SSO loop", "high")


def test_from_row_bad_id_raises_invalid_ticket():
    with pytest.raises(InvalidTicket) as exc:
        Ticket.from_row({"id": "forty-two", "title": "x"})
    assert isinstance(exc.value.__cause__, ValueError)


def test_close_returns_new_ticket():
    t = Ticket(1, "VPN down")
    closed = t.close()
    assert closed.status == "closed" and t.status == "open"


def test_document_requires_text():
    with pytest.raises(InvalidDocument):
        Document("d1", "Runbook", "  ", "wiki")


def test_answer_confidence_bounds():
    assert Answer("q?", "a", ("d1",), 0.9).citations == ("d1",)
    with pytest.raises(InvalidAnswer):
        Answer("q?", "a", confidence=1.5)


def test_store_missing_raises_ticket_not_found():
    with pytest.raises(TicketNotFound) as exc:
        MemoryStore().get(7)
    assert exc.value.ticket_id == 7
    assert isinstance(exc.value, AtlasError)


def test_close_ticket_notifies_once():
    store, notifier = MemoryStore(), Mock()
    store.add(Ticket(42, "VPN down"))
    close_ticket(store, 42, notifier=notifier)
    notifier.send.assert_called_once_with("Ticket 42 closed")
    assert store.get(42).status == "closed"


def test_make_ticket_uses_clock(monkeypatch):
    monkeypatch.setattr(domain, "now", lambda: FIXED)
    assert make_ticket("x").created_at == FIXED