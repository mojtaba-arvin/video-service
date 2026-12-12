"""Provider-neutral, bounded pagination for normalized CDN delivery events.

Provider-specific clients must discard raw request data and normalize records
into DeliveryEvent before returning a page. This module owns only pagination,
at-least-once replay, and safe retry outcomes; it never stores provider cursors.
"""

from dataclasses import dataclass
from typing import Optional, Protocol, Tuple

from .delivery import DeliveryEvent
from .delivery_repository import ProviderNeutralCDNAdapter


MAX_DELIVERY_CURSOR_LENGTH = 512
MAX_DELIVERY_PAGE_SIZE = 500
MAX_DELIVERY_PAGES_PER_RUN = 100
MAX_SOURCE_RETRY_AFTER_SECONDS = 3600


class DeliveryIngestionContractError(ValueError):
    """A provider client violated the normalized pagination contract."""


class DeliverySourceUnavailable(Exception):
    """A provider source is temporarily unavailable; details stay redacted."""


class DeliverySourceRateLimited(Exception):
    """A provider source asked the caller to retry after a bounded delay."""

    def __init__(self, retry_after_seconds):
        if (
                isinstance(retry_after_seconds, bool)
                or not isinstance(retry_after_seconds, int)
                or not 1 <= retry_after_seconds <= MAX_SOURCE_RETRY_AFTER_SECONDS):
            raise ValueError("retry_after_seconds must be between 1 and 3600")
        self.retry_after_seconds = retry_after_seconds
        super().__init__("delivery source rate limited")


def _validate_cursor(cursor):
    if cursor is None:
        return
    if (
            not isinstance(cursor, str)
            or not cursor.strip()
            or len(cursor) > MAX_DELIVERY_CURSOR_LENGTH
            or any(ord(char) < 32 or ord(char) == 127 for char in cursor)):
        raise DeliveryIngestionContractError("provider cursor is invalid")


@dataclass(frozen=True)
class DeliverySourcePage:
    """One bounded page of already-normalized events and its checkpoint."""

    events: Tuple[DeliveryEvent, ...]
    next_cursor: Optional[str]
    has_more: bool

    def __post_init__(self):
        if not isinstance(self.events, (tuple, list)):
            raise DeliveryIngestionContractError("page events must be a sequence")
        object.__setattr__(self, "events", tuple(self.events))
        if not isinstance(self.has_more, bool):
            raise DeliveryIngestionContractError("page has_more must be boolean")
        _validate_cursor(self.next_cursor)
        if self.has_more and self.next_cursor is None:
            raise DeliveryIngestionContractError(
                "a paginated source must provide a next cursor"
            )


class DeliverySourceClient(Protocol):
    """Provider-specific client contract; returned records must be normalized."""

    def fetch_page(self, cursor, page_size):
        """Return DeliverySourcePage or raise a typed source failure."""
        ...


class DeliveryEventIngestionRunner:
    """Consume bounded pages through the allow-listed, idempotent adapter."""

    def __init__(
            self, source_client, normalized_adapter, page_size=100, max_pages=10):
        if not callable(getattr(source_client, "fetch_page", None)):
            raise TypeError("source_client must implement fetch_page")
        if not isinstance(normalized_adapter, ProviderNeutralCDNAdapter):
            raise TypeError("normalized_adapter must be a ProviderNeutralCDNAdapter")
        if (
                isinstance(page_size, bool)
                or not isinstance(page_size, int)
                or not 1 <= page_size <= MAX_DELIVERY_PAGE_SIZE):
            raise ValueError("page_size must be between 1 and 500")
        if (
                isinstance(max_pages, bool)
                or not isinstance(max_pages, int)
                or not 1 <= max_pages <= MAX_DELIVERY_PAGES_PER_RUN):
            raise ValueError("max_pages must be between 1 and 100")
        self.source_client = source_client
        self.normalized_adapter = normalized_adapter
        self.page_size = page_size
        self.max_pages = max_pages

    def run(self, cursor=None):
        """Process up to max_pages; return a safe checkpoint for the caller.

        A page is checkpointed only after all of its normalized events have
        been ingested. If processing fails midway, replay is safe because the
        durable repository deduplicates source/source-event identity.
        """
        _validate_cursor(cursor)
        current_cursor = cursor
        seen_cursors = set([cursor]) if cursor is not None else set()
        pages = 0
        accepted = 0
        duplicates = 0

        while pages < self.max_pages:
            try:
                page = self.source_client.fetch_page(
                    current_cursor, self.page_size
                )
            except DeliverySourceRateLimited as exc:
                return {
                    "status": "rate_limited",
                    "cursor": current_cursor,
                    "pages": pages,
                    "accepted": accepted,
                    "duplicates": duplicates,
                    "retry_after_seconds": exc.retry_after_seconds,
                }
            except DeliverySourceUnavailable:
                return {
                    "status": "unavailable",
                    "cursor": current_cursor,
                    "pages": pages,
                    "accepted": accepted,
                    "duplicates": duplicates,
                }

            if not isinstance(page, DeliverySourcePage):
                raise DeliveryIngestionContractError(
                    "source client returned a malformed page"
                )
            if len(page.events) > self.page_size:
                raise DeliveryIngestionContractError(
                    "source page exceeds configured page size"
                )
            next_cursor = page.next_cursor
            if page.events and next_cursor is None:
                raise DeliveryIngestionContractError(
                    "a non-empty page must provide a checkpoint cursor"
                )
            if next_cursor is not None:
                _validate_cursor(next_cursor)
                if next_cursor == current_cursor and (page.has_more or page.events):
                    raise DeliveryIngestionContractError(
                        "provider pagination cursor repeated or did not advance after a non-empty page"
                    )
                if next_cursor != current_cursor and next_cursor in seen_cursors:
                    raise DeliveryIngestionContractError(
                        "provider pagination cursor repeated"
                    )
            elif page.has_more:
                raise DeliveryIngestionContractError(
                    "a paginated source must provide a next cursor"
                )

            # Validate the page/checkpoint before committing any event from it.
            # The cursor itself advances only after every event has been accepted.
            for event in page.events:
                if not isinstance(event, DeliveryEvent):
                    raise DeliveryIngestionContractError(
                        "source page contains a non-normalized event"
                    )
                if event.source != self.normalized_adapter.source:
                    raise DeliveryIngestionContractError(
                        "normalized event source does not match adapter"
                    )
                result = self.normalized_adapter.ingest(event)
                if (
                        not isinstance(result, dict)
                        or result.get("accepted") is not True
                        or not isinstance(result.get("duplicate"), bool)):
                    raise DeliveryIngestionContractError(
                        "normalized event repository returned an invalid result"
                    )
                if result["duplicate"]:
                    duplicates += 1
                else:
                    accepted += 1

            pages += 1
            if next_cursor is not None and next_cursor != current_cursor:
                seen_cursors.add(next_cursor)
                current_cursor = next_cursor

            if not page.has_more:
                return {
                    "status": "complete",
                    "cursor": current_cursor,
                    "pages": pages,
                    "accepted": accepted,
                    "duplicates": duplicates,
                }

        return {
            "status": "page_limit_reached",
            "cursor": current_cursor,
            "pages": pages,
            "accepted": accepted,
            "duplicates": duplicates,
        }
