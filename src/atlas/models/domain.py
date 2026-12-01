"""Domain models and operations for tickets and knowledge answers."""

from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from itertools import count
from typing import Literal, Protocol

type Priority = Literal["low", "medium", "high"]
type Status = Literal["open", "closed"]


# ---------- errors ----------
class AtlasError(Exception):
    """Base for everything Atlas raises on purpose."""


class TicketError(AtlasError): ...


class InvalidTicket(TicketError): ...


class TicketNotFound(TicketError):
    def __init__(self, ticket_id: int) -> None:
        super().__init__(f"ticket {ticket_id} not found")
        self.ticket_id = ticket_id


class InvalidDocument(AtlasError): ...


class InvalidAnswer(AtlasError): ...


# ---------- helpers ----------
def now() -> datetime:
    return datetime.now(UTC)


def parse_priority(value: str) -> Priority:
    match value:
        case "low" | "medium" | "high":
            return value
        case _:
            raise InvalidTicket(f"bad priority: {value!r}")


# ---------- models ----------
@dataclass(frozen=True, slots=True)
class Ticket:
    id: int
    title: str
    priority: Priority = "medium"
    status: Status = "open"
    tags: tuple[str, ...] = ()
    created_at: datetime = field(default_factory=now)

    def __post_init__(self) -> None:
        if self.id <= 0:
            raise InvalidTicket(f"id must be positive: {self.id}")
        if not self.title.strip():
            raise InvalidTicket("title must not be blank")
        parse_priority(self.priority)  # hints are not enforced at runtime

    @classmethod
    def from_row(cls, row: dict[str, str]) -> "Ticket":
        try:
            ticket_id = int(row["id"])
            title = row["title"].strip()
        except (KeyError, ValueError) as e:
            raise InvalidTicket(f"bad row: {row!r}") from e
        return cls(ticket_id, title, parse_priority(row.get("priority", "medium")))

    def close(self) -> "Ticket":
        return replace(self, status="closed")


@dataclass(frozen=True, slots=True)
class Document:
    id: str
    title: str
    text: str
    source: str

    def __post_init__(self) -> None:
        if not self.text.strip():
            raise InvalidDocument(f"document {self.id} has no text")


@dataclass(frozen=True, slots=True)
class Answer:
    question: str
    text: str
    citations: tuple[str, ...] = ()
    confidence: float = 0.0

    def __post_init__(self) -> None:
        if not 0.0 <= self.confidence <= 1.0:
            raise InvalidAnswer(f"confidence out of range: {self.confidence}")


# ---------- storage ----------
class TicketStore(Protocol):
    def get(self, ticket_id: int) -> Ticket: ...
    def add(self, ticket: Ticket) -> None: ...


class Notifier(Protocol):
    def send(self, msg: str) -> None: ...


class MemoryStore:
    def __init__(self) -> None:
        self._data: dict[int, Ticket] = {}

    def get(self, ticket_id: int) -> Ticket:
        try:
            return self._data[ticket_id]
        except KeyError:
            raise TicketNotFound(ticket_id) from None

    def add(self, ticket: Ticket) -> None:
        self._data[ticket.id] = ticket


def close_ticket(
    store: TicketStore, ticket_id: int, notifier: Notifier | None = None
) -> Ticket:
    closed = store.get(ticket_id).close()
    store.add(closed)
    if notifier is not None:
        notifier.send(f"Ticket {ticket_id} closed")
    return closed


_ids = count(1)


def make_ticket(title: str, priority: Priority = "medium") -> Ticket:
    return Ticket(next(_ids), title, priority, created_at=now())