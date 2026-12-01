# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 RU-SAR contributors
"""Request-local AT-SPI bulk snapshot validation and transport.

The standard AT-SPI Cache.GetItems reply deliberately has no AutomationId.
The private Avalonia extension adds it as the final field, so this module only
accepts the vendor snapshot for identity-based WebDriver discovery.  It never
keeps a snapshot across HTTP requests and never treats the cache as authority
for a later action; the caller must narrowly revalidate a selected element.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re
import time
from typing import Callable, Iterable, Mapping


CACHE_PATH = '/org/a11y/atspi/cache'
VENDOR_INTERFACE = 'org.a11y.atspi.Cache.Avalonia'
VENDOR_METHOD = 'GetSnapshot'
VENDOR_REPLY_SIGNATURE = '(a((so)(so)(so)iiassusaus))'
NULL_PATH = '/org/a11y/atspi/null'
MAX_NODES = 512
MAX_DEPTH = 64
SNAPSHOT_SECONDS = 3
# pyatspi 2.46 and the Avalonia provider both expose AT-SPI states 0..43;
# 44 is the STATE_LAST_DEFINED sentinel, not a valid state bit.  Cache `au`
# carries 32 state bits per word, rather than an array of state IDs.
AT_SPI_STATE_LAST_DEFINED = 44
STATE_WORD_BITS = 32
STATE_WORD_COUNT = (AT_SPI_STATE_LAST_DEFINED + STATE_WORD_BITS - 1) // STATE_WORD_BITS

_UNIQUE_NAME = re.compile(r':[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)+\Z')
_OBJECT_PATH = re.compile(r'/(?:[A-Za-z0-9_]+(?:/[A-Za-z0-9_]+)*)?\Z')
_DBUS_ERROR_NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+\Z')


class BulkSnapshotError(Exception):
    """A closed failure: callers must discard the current request snapshot."""

    def __init__(self, code: str, message: str, diagnostic: dict[str, str] | None = None):
        super().__init__(message)
        self.code = code
        self.diagnostic = diagnostic or {'reason': 'snapshot-rejected'}


def _require(condition: bool, code: str, message: str) -> None:
    if not condition:
        raise BulkSnapshotError(code, message)


@dataclass(frozen=True, order=True)
class ObjectRef:
    sender: str
    path: str


NULL_REF = ObjectRef('', NULL_PATH)


@dataclass(frozen=True)
class SnapshotItem:
    ref: ObjectRef
    application: ObjectRef
    parent: ObjectRef
    index: int
    child_count: int
    interfaces: tuple[str, ...]
    name: str
    role: int
    description: str
    state_words: tuple[int, ...]
    automation_id: str
    children: tuple[ObjectRef, ...] = field(default_factory=tuple)


class Snapshot:
    """A validated, closed tree for one response to GetSnapshot."""

    def __init__(self, items: Mapping[ObjectRef, SnapshotItem], application: ObjectRef,
                 root: ObjectRef | None, now: Callable[[], float], deadline: float):
        self.items = dict(items)
        self.application = application
        self.root = root
        self._now = now
        self._deadline = deadline

    def _check_time(self) -> None:
        _require(self._now() < self._deadline, 'unknown error',
                 'Превышен трёхсекундный бюджет bulk snapshot.')

    def ensure_within_deadline(self) -> None:
        """Check the shared bulk deadline after local XML/XPath work.

        Live AT-SPI revalidation is deliberately outside a hard transport cap:
        a native getter may block, but callers must reject its result if it
        returns after the snapshot's three-second acquisition/selection budget.
        """
        self._check_time()

    @classmethod
    def parse(cls, raw_items: object, *, sender: str, application_path: str,
              root_path: str | None = None, root_automation_id: str | None = None,
              now: Callable[[], float] = time.monotonic, deadline: float | None = None) -> 'Snapshot':
        start = now()
        deadline = start + SNAPSHOT_SECONDS if deadline is None else deadline
        application = ObjectRef(sender, application_path)
        _require((root_path is None) == (root_automation_id is None), 'unknown error',
                 'Неполная привязка root bulk snapshot.')
        root = ObjectRef(sender, root_path) if root_path is not None else None
        _validate_ref(application, sender, allow_null=False)
        if root is not None:
            _validate_ref(root, sender, allow_null=False)
        _require(type(raw_items) in (list, tuple), 'unknown error',
                 'Неверный массив bulk snapshot.')
        _require(len(raw_items) <= MAX_NODES, 'unknown error',
                 'Bulk snapshot превысил предел узлов.')

        rows: dict[ObjectRef, SnapshotItem] = {}
        for raw in raw_items:
            _check_deadline(now, deadline)
            item = _parse_item(raw, sender)
            _require(item.ref not in rows, 'unknown error',
                     'Bulk snapshot содержит дублирующийся object reference.')
            rows[item.ref] = item

        _require(application in rows, 'stale element reference',
                 'Bulk snapshot не содержит закреплённый application.')
        if root is not None:
            _require(root in rows, 'stale element reference',
                     'Bulk snapshot не содержит закреплённый root.')
            _require(rows[root].automation_id == root_automation_id, 'stale element reference',
                     'AutomationId root не совпал с private target.')
        _validate_tree(rows, application, root, now, deadline)
        return cls(rows, application, root, now, deadline)

    def unique_item_with_automation_id(self, automation_id: str) -> SnapshotItem:
        """Select the configured root locally from one validated bootstrap reply."""
        self._check_time()
        _require(type(automation_id) is str and 0 < len(automation_id) <= 512,
                 'invalid argument', 'Нужен точный AutomationId root.')
        matches = [item for item in self.items.values() if item.automation_id == automation_id]
        _require(len(matches) == 1, 'no such window',
                 'Нет одного точного root окна в bulk snapshot.')
        self._check_time()
        return matches[0]

    def item_for(self, reference: ObjectRef) -> SnapshotItem:
        self._check_time()
        try:
            return self.items[reference]
        except KeyError as error:
            raise BulkSnapshotError('stale element reference',
                                    'Элемент отсутствует в свежем bulk snapshot.') from error

    def descendants(self, start: ObjectRef, *, include_start: bool = True) -> Iterable[SnapshotItem]:
        """Yield one snapshot subtree in deterministic pre-order, with no RPC."""
        self.item_for(start)
        pending = [start] if include_start else list(reversed(self.item_for(start).children))
        while pending:
            self._check_time()
            reference = pending.pop()
            item = self.item_for(reference)
            yield item
            pending.extend(reversed(item.children))

    def relative_indexes(self, start: ObjectRef, target: ObjectRef) -> tuple[int, ...]:
        """Return the narrow live revalidation path from start to target."""
        self.item_for(start)
        current = self.item_for(target)
        indexes: list[int] = []
        while current.ref != start:
            self._check_time()
            _require(current.parent != NULL_REF, 'stale element reference',
                     'Элемент bulk snapshot вышел за исходное поддерево.')
            indexes.append(current.index)
            current = self.item_for(current.parent)
        indexes.reverse()
        return tuple(indexes)


def _check_deadline(now: Callable[[], float], deadline: float) -> None:
    _require(now() < deadline, 'unknown error', 'Превышен трёхсекундный бюджет bulk snapshot.')


def _as_struct(value: object, fields: int, message: str) -> tuple[object, ...]:
    _require(type(value) in (tuple, list) and len(value) == fields, 'unknown error', message)
    return tuple(value)


def _validate_ref(reference: ObjectRef, sender: str, *, allow_null: bool) -> None:
    if allow_null and reference == NULL_REF:
        return
    _require(reference.sender == sender and _UNIQUE_NAME.fullmatch(reference.sender) is not None
             and _OBJECT_PATH.fullmatch(reference.path) is not None,
             'stale element reference', 'Bulk snapshot содержит чужой или неверный object reference.')


def _parse_ref(raw: object, sender: str, *, allow_null: bool) -> ObjectRef:
    peer, path = _as_struct(raw, 2, 'Неверная ссылка bulk snapshot.')
    _require(type(peer) is str and type(path) is str, 'unknown error',
             'Неверная строковая ссылка bulk snapshot.')
    reference = ObjectRef(peer, path)
    _validate_ref(reference, sender, allow_null=allow_null)
    return reference


def _normalise_state_words(raw: object) -> tuple[int, ...]:
    """Validate the AT-SPI `au` bitset and pad its omitted zero words.

    Cache replies may omit trailing zero words.  They must not claim a state
    above STATE_LAST_DEFINED, because the matching pyatspi runtime cannot name
    such a bit without changing the XML selector semantics.
    """
    _require(type(raw) in (list, tuple) and len(raw) <= STATE_WORD_COUNT,
             'unknown error', 'Неверный AT-SPI state bitset bulk snapshot.')
    words = []
    for index, word in enumerate(raw):
        _require(type(word) is int and 0 <= word <= 0xffffffff,
                 'unknown error', 'Неверное слово AT-SPI state bitset.')
        first_state = index * STATE_WORD_BITS
        valid_bits = min(STATE_WORD_BITS, AT_SPI_STATE_LAST_DEFINED - first_state)
        valid_mask = (1 << valid_bits) - 1
        _require(word & ~valid_mask == 0, 'unknown error',
                 'AT-SPI state bitset содержит недопустимый старший бит.')
        words.append(word)
    words.extend(0 for _ in range(STATE_WORD_COUNT - len(words)))
    return tuple(words)


def state_ids_from_words(words: object) -> tuple[int, ...]:
    """Decode an already bounded AT-SPI state bitset in ascending state order."""
    decoded = []
    for word_index, word in enumerate(_normalise_state_words(words)):
        state_base = word_index * STATE_WORD_BITS
        while word:
            lowest_bit = word & -word
            decoded.append(state_base + lowest_bit.bit_length() - 1)
            word ^= lowest_bit
    return tuple(decoded)


def _parse_item(raw: object, sender: str) -> SnapshotItem:
    fields = _as_struct(raw, 11, 'Неверная структура bulk snapshot.')
    reference = _parse_ref(fields[0], sender, allow_null=False)
    application = _parse_ref(fields[1], sender, allow_null=True)
    parent = _parse_ref(fields[2], sender, allow_null=True)
    index, child_count, interfaces, name, role, description, state_words, automation_id = fields[3:]
    _require(type(index) is int and type(child_count) is int and -1 <= index
             and 0 <= child_count <= MAX_NODES,
             'unknown error', 'Неверные index или childCount bulk snapshot.')
    _require(type(interfaces) in (list, tuple) and all(type(value) is str for value in interfaces),
             'unknown error', 'Неверные interfaces bulk snapshot.')
    _require(type(name) is str and type(role) is int and type(description) is str
             and type(automation_id) is str and len(automation_id) <= 512,
             'unknown error', 'Неверные свойства bulk snapshot.')
    state_words = _normalise_state_words(state_words)
    return SnapshotItem(reference, application, parent, index, child_count, tuple(interfaces),
                        name, role, description, state_words, automation_id)


def _validate_tree(rows: dict[ObjectRef, SnapshotItem], application: ObjectRef, root: ObjectRef | None,
                   now: Callable[[], float], deadline: float) -> None:
    app = rows[application]
    # Existing AT-SPI providers differ on Application for the application
    # object itself: GTK often uses null, while Avalonia's reference server
    # uses a self-reference.  Both describe the same root; all other rows
    # must unambiguously name this application.
    _require(app.application in (NULL_REF, application) and app.parent == NULL_REF
             and app.index == -1,
             'stale element reference', 'Application bulk snapshot не является корнем.')

    child_slots: dict[ObjectRef, dict[int, ObjectRef]] = {reference: {} for reference in rows}
    for item in rows.values():
        _check_deadline(now, deadline)
        if item.ref == application:
            continue
        _require(item.application == application and item.parent in rows,
                 'stale element reference', 'Bulk snapshot содержит чужого или бесхозного потомка.')
        parent = rows[item.parent]
        _require(0 <= item.index < parent.child_count and item.index not in child_slots[item.parent],
                 'unknown error', 'Bulk snapshot содержит неверный index потомка.')
        child_slots[item.parent][item.index] = item.ref

    for reference, item in tuple(rows.items()):
        _check_deadline(now, deadline)
        slots = child_slots[reference]
        _require(len(slots) == item.child_count and set(slots) == set(range(item.child_count)),
                 'unknown error', 'Bulk snapshot содержит неполную children последовательность.')
        rows[reference] = SnapshotItem(item.ref, item.application, item.parent, item.index,
                                       item.child_count, item.interfaces, item.name, item.role,
                                       item.description, item.state_words, item.automation_id,
                                       tuple(slots[index] for index in range(item.child_count)))

    visited: set[ObjectRef] = set()
    pending: list[tuple[ObjectRef, int]] = [(application, 0)]
    while pending:
        _check_deadline(now, deadline)
        reference, depth = pending.pop()
        _require(depth <= MAX_DEPTH and reference not in visited,
                 'unknown error', 'Цикл или превышение предела bulk snapshot.')
        visited.add(reference)
        pending.extend((child, depth + 1) for child in reversed(rows[reference].children))
    _require(len(visited) <= MAX_NODES and visited == set(rows)
             and (root is None or root in visited),
             'unknown error', 'Bulk snapshot не является замкнутым деревом target application.')


class SnapshotFetcher:
    """One direct, NO_AUTO_START D-Bus request with end-to-end 3 s budget."""

    def __init__(self, connection: object, gio: object, *, sender: str, application_path: str,
                 root_path: str | None = None, root_automation_id: str | None = None,
                 now: Callable[[], float] = time.monotonic):
        self._connection, self._gio, self._now = connection, gio, now
        self._sender = sender
        self._application_path = application_path
        _require((root_path is None) == (root_automation_id is None), 'unknown error',
                 'Неполная привязка root bulk snapshot.')
        self._root_path, self._root_automation_id = root_path, root_automation_id

    def fetch(self) -> Snapshot:
        started = self._now()
        deadline = started + SNAPSHOT_SECONDS
        message = self._gio.DBusMessage.new_method_call(self._sender, CACHE_PATH,
                                                        VENDOR_INTERFACE, VENDOR_METHOD)
        message.set_flags(self._gio.DBusMessageFlags.NO_AUTO_START)
        remaining_ms = max(1, int((deadline - self._now()) * 1000))
        try:
            reply, _serial = self._connection.send_message_with_reply_sync(
                message, self._gio.DBusSendMessageFlags.NONE, remaining_ms, None)
        except Exception as error:
            raise BulkSnapshotError('unknown error', 'Не получен bulk snapshot закреплённого peer.',
                                    {'reason': 'transport-error'}) from error
        _check_deadline(self._now, deadline)
        _require(reply is not None, 'unknown error', 'Пустой D-Bus reply bulk snapshot.')
        reply_type = reply.get_message_type()
        if reply_type != self._gio.DBusMessageType.METHOD_RETURN:
            error_type = getattr(self._gio.DBusMessageType, 'ERROR', None)
            if reply_type == error_type and reply.get_sender() == self._sender:
                error_name = getattr(reply, 'get_error_name', lambda: None)()
                safe_name = error_name if type(error_name) is str and _DBUS_ERROR_NAME.fullmatch(error_name) else None
                raise BulkSnapshotError('unknown error', 'Закреплённый peer отверг bulk snapshot.',
                                        {'reason': 'method-error', 'dbusErrorName': safe_name or ''})
            raise BulkSnapshotError('stale element reference',
                                    'Bulk snapshot reply не принадлежит закреплённому peer.',
                                    {'reason': 'foreign-or-invalid-reply'})
        _require(reply.get_sender() == self._sender, 'stale element reference',
                 'Bulk snapshot reply не принадлежит закреплённому peer.')
        body = reply.get_body()
        _require(body is not None and body.get_type_string() == VENDOR_REPLY_SIGNATURE,
                 'unknown error', 'Неверная D-Bus сигнатура bulk snapshot.')
        unpacked = body.unpack()
        body_fields = _as_struct(unpacked, 1, 'Неверное тело bulk snapshot.')
        return Snapshot.parse(body_fields[0], sender=self._sender,
                              application_path=self._application_path,
                              root_path=self._root_path,
                              root_automation_id=self._root_automation_id,
                              now=self._now, deadline=deadline)


class RequestSnapshotCache:
    """A snapshot may exist only for the current HTTP request/attempt."""

    def __init__(self, fetcher: SnapshotFetcher):
        self._fetcher = fetcher
        self._snapshot: Snapshot | None = None

    def begin_request(self) -> None:
        self.invalidate()

    def begin_find_attempt(self) -> Snapshot:
        self.invalidate()
        return self.current()

    def current(self) -> Snapshot:
        if self._snapshot is None:
            try:
                self._snapshot = self._fetcher.fetch()
            except BaseException:
                self.invalidate()
                raise
        return self._snapshot

    def invalidate(self) -> None:
        self._snapshot = None
