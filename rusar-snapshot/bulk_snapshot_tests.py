# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 RU-SAR contributors
"""Protocol-only checks for the request-local Avalonia AT-SPI snapshot client.

These checks use D-Bus doubles.  They do not start a GUI, connect to a bus, or
exercise a real worker.
"""

from __future__ import annotations

import ast
from bulk_snapshot import (
    AT_SPI_STATE_LAST_DEFINED,
    BulkSnapshotError,
    CACHE_PATH,
    NULL_PATH,
    RequestSnapshotCache,
    Snapshot,
    SnapshotFetcher,
    VENDOR_INTERFACE,
    VENDOR_METHOD,
    VENDOR_REPLY_SIGNATURE,
    state_ids_from_words,
)
from rusar_scope import PrivateScope, ScopeError, validated_implicit_timeout
from snapshot_xml import build_snapshot_xml
from pathlib import Path
from types import SimpleNamespace
from xml.etree.ElementTree import Element


SENDER = ':1.42'
APPLICATION_PATH = '/org/example/app'
ROOT_PATH = '/org/example/app/window'
ROOT_ID = 'root-id'
APP = (SENDER, APPLICATION_PATH)
ROOT = (SENDER, ROOT_PATH)
NULL = ('', NULL_PATH)


def row(reference, application, parent, index, child_count, name, role, automation_id, *, state_words=(0, 0)):
    return (reference, application, parent, index, child_count, ['Accessible'], name, role,
            '', list(state_words), automation_id)


VALID_ROWS = [
    row(APP, APP, NULL, -1, 1, 'application', 75, ''),
    row(ROOT, APP, APP, 0, 2, 'window', 68, ROOT_ID),
    row((SENDER, '/org/example/app/window/label'), APP, ROOT, 0, 0, 'label', 29, 'label-id'),
    row((SENDER, '/org/example/app/window/button'), APP, ROOT, 1, 0, 'button', 42, 'button-id',
        state_words=((1 << 8) | (1 << 24) | (1 << 25) | (1 << 30), 1 << (43 - 32))),
]


def parse(rows=VALID_ROWS, *, deadline=10.0, now=lambda: 0.0):
    return Snapshot.parse(rows, sender=SENDER, application_path=APPLICATION_PATH,
                          root_path=ROOT_PATH, root_automation_id=ROOT_ID,
                          deadline=deadline, now=now)


def expect_error(name, callback):
    try:
        callback()
    except BulkSnapshotError:
        return name
    raise AssertionError(f'{name}: expected BulkSnapshotError')


def expect_invalid_timeout(value):
    try:
        validated_implicit_timeout({'ms': value})
    except ScopeError as error:
        assert error.code == 'invalid argument'
        return
    raise AssertionError(f'invalid implicit timeout accepted: {value!r}')


class FakeMessage:
    def __init__(self, sender, path, interface, method):
        self.sender, self.path, self.interface, self.method = sender, path, interface, method
        self.flags = None

    def set_flags(self, flags):
        self.flags = flags


class FakeMessageFactory:
    @staticmethod
    def new_method_call(sender, path, interface, method):
        return FakeMessage(sender, path, interface, method)


class FakeGio:
    class DBusMessageFlags:
        NO_AUTO_START = 'no-auto-start'

    class DBusSendMessageFlags:
        NONE = 'none'

    class DBusMessageType:
        METHOD_RETURN = 'method-return'
        ERROR = 'error'

    DBusMessage = FakeMessageFactory


class FakeBody:
    def __init__(self, rows, signature=VENDOR_REPLY_SIGNATURE):
        self.rows, self.signature = rows, signature

    def get_type_string(self):
        return self.signature

    def unpack(self):
        return (self.rows,)


class FakeReply:
    def __init__(self, rows, *, sender=SENDER, signature=VENDOR_REPLY_SIGNATURE):
        self.rows, self.sender, self.signature = rows, sender, signature

    def get_message_type(self):
        return FakeGio.DBusMessageType.METHOD_RETURN

    def get_sender(self):
        return self.sender

    def get_body(self):
        return FakeBody(self.rows, self.signature)


class FakeErrorReply:
    def __init__(self, error_name, *, sender=SENDER):
        self.error_name, self.sender = error_name, sender

    def get_message_type(self):
        return FakeGio.DBusMessageType.ERROR

    def get_sender(self):
        return self.sender

    def get_error_name(self):
        return self.error_name


class FakeConnection:
    def __init__(self, reply):
        self.reply = reply
        self.calls = []

    def send_message_with_reply_sync(self, message, flags, timeout_ms, cancellable):
        self.calls.append((message, flags, timeout_ms, cancellable))
        return self.reply, 1


class CountingFetcher:
    def __init__(self):
        self.count = 0

    def fetch(self):
        self.count += 1
        return parse()


class PageChangingFetcher:
    def __init__(self, replies):
        self.replies, self.count = replies, 0

    def fetch(self):
        reply = self.replies[min(self.count, len(self.replies) - 1)]
        self.count += 1
        return parse(reply)


def main():
    snapshot = parse()
    subtree = list(snapshot.descendants(snapshot.root))
    assert [item.automation_id for item in subtree] == [ROOT_ID, 'label-id', 'button-id']
    assert snapshot.relative_indexes(snapshot.root, subtree[-1].ref) == (1,)
    bootstrap = Snapshot.parse(VALID_ROWS, sender=SENDER, application_path=APPLICATION_PATH)
    assert bootstrap.unique_item_with_automation_id(ROOT_ID).ref.path == ROOT_PATH
    assert bootstrap.relative_indexes(bootstrap.application, bootstrap.unique_item_with_automation_id(ROOT_ID).ref) == (0,)

    duplicate = VALID_ROWS + [VALID_ROWS[-1]]
    partial = list(VALID_ROWS)
    partial[1] = row(ROOT, APP, APP, 0, 3, 'window', 68, ROOT_ID)
    cyclic_or_disconnected = list(VALID_ROWS)
    cyclic_or_disconnected.append(row((SENDER, '/org/example/app/loop-a'), APP,
                                      (SENDER, '/org/example/app/loop-b'), 0, 1, 'a', 1, ''))
    cyclic_or_disconnected.append(row((SENDER, '/org/example/app/loop-b'), APP,
                                      (SENDER, '/org/example/app/loop-a'), 0, 1, 'b', 1, ''))
    foreign = list(VALID_ROWS)
    foreign[-1] = row((':1.99', '/other'), APP, ROOT, 1, 0, 'button', 42, 'button-id')
    invalid_high_state = list(VALID_ROWS)
    invalid_high_state[-1] = row((SENDER, '/org/example/app/window/button'), APP, ROOT, 1, 0,
                                 'button', 42, 'button-id', state_words=(0, 1 << 12))

    failures = [
        expect_error('duplicate-reference', lambda: parse(duplicate)),
        expect_error('partial-children', lambda: parse(partial)),
        expect_error('cycle-or-disconnected', lambda: parse(cyclic_or_disconnected)),
        expect_error('out-of-scope-peer', lambda: parse(foreign)),
        expect_error('invalid-state-high-bit', lambda: parse(invalid_high_state)),
        expect_error('three-second-budget', lambda: parse(deadline=3.0, now=lambda: 3.0)),
    ]
    clock = [0.0]
    post_local_snapshot = Snapshot.parse(VALID_ROWS, sender=SENDER, application_path=APPLICATION_PATH,
                                         root_path=ROOT_PATH, root_automation_id=ROOT_ID,
                                         deadline=3.0, now=lambda: clock[0])
    clock[0] = 3.0
    failures.append(expect_error('post-local-deadline', post_local_snapshot.ensure_within_deadline))
    assert state_ids_from_words(subtree[-1].state_words) == (8, 24, 25, 30, 43)
    assert AT_SPI_STATE_LAST_DEFINED == 44

    # This models the exact live pyatspi shape: getState().getStates() yields
    # state IDs, while Cache carries their two 32-bit words.  XML names must
    # match those live IDs in the same ascending order.
    class LiveState:
        def getStates(self):
            return (8, 24, 25, 30, 43)

    class LiveNode:
        def getState(self):
            return LiveState()

    state_name = lambda state: f'STATE_{state}'
    xml, _paths = build_snapshot_xml(snapshot, snapshot.root, element_factory=Element,
                                     role_name=lambda role: 'button' if role == 42 else 'accessible',
                                     state_name=state_name)
    button_xml = list(xml)[1]
    live_names = ', '.join(state_name(state) for state in LiveNode().getState().getStates())
    assert button_xml.get('states') == live_names
    assert button_xml.get('accessibility-id') == 'button-id'

    connection = FakeConnection(FakeReply(VALID_ROWS))
    fetched = SnapshotFetcher(connection, FakeGio, sender=SENDER,
                              application_path=APPLICATION_PATH, root_path=ROOT_PATH,
                              root_automation_id=ROOT_ID).fetch()
    assert fetched.root.path == ROOT_PATH
    message, flags, timeout_ms, cancellable = connection.calls[0]
    assert (message.sender, message.path, message.interface, message.method) == (
        SENDER, CACHE_PATH, VENDOR_INTERFACE, VENDOR_METHOD)
    assert message.flags == FakeGio.DBusMessageFlags.NO_AUTO_START
    assert flags == FakeGio.DBusSendMessageFlags.NONE and 0 < timeout_ms <= 3000 and cancellable is None
    failures.append(expect_error('wrong-reply-sender', lambda: SnapshotFetcher(
        FakeConnection(FakeReply(VALID_ROWS, sender=':1.99')), FakeGio, sender=SENDER,
        application_path=APPLICATION_PATH, root_path=ROOT_PATH,
        root_automation_id=ROOT_ID).fetch()))
    try:
        SnapshotFetcher(FakeConnection(FakeErrorReply('org.a11y.atspi.Error.NotReady')), FakeGio,
                        sender=SENDER, application_path=APPLICATION_PATH, root_path=ROOT_PATH,
                        root_automation_id=ROOT_ID).fetch()
    except BulkSnapshotError as error:
        assert error.diagnostic == {'reason': 'method-error',
                                    'dbusErrorName': 'org.a11y.atspi.Error.NotReady'}
        failures.append('method-error-name')
    else:
        raise AssertionError('method-error-name: expected BulkSnapshotError')

    counting = CountingFetcher()
    cache = RequestSnapshotCache(counting)
    cache.begin_request()
    cache.current()
    cache.current()
    assert counting.count == 1
    cache.begin_find_attempt()  # Each implicit-wait retry must replace the snapshot.
    assert counting.count == 2
    cache.invalidate()  # Actions and any failure leave no reusable snapshot.
    cache.current()
    assert counting.count == 3
    cache.begin_request()  # A new HTTP request never reuses the old tree.
    cache.current()
    assert counting.count == 4

    changed_rows = list(VALID_ROWS)
    changed_rows[-1] = row((SENDER, '/org/example/app/window/button'), APP, ROOT, 1, 0,
                           'after-page-change', 42, 'button-id',
                           state_words=((1 << 8) | (1 << 24) | (1 << 25) | (1 << 30),
                                        1 << (43 - 32)))
    changing_cache = RequestSnapshotCache(PageChangingFetcher([VALID_ROWS, changed_rows]))
    before = changing_cache.current().item_for(subtree[-1].ref)
    after = changing_cache.begin_find_attempt().item_for(subtree[-1].ref)
    assert (before.name, after.name) == ('button', 'after-page-change')

    marker_reads = []
    direct_scope = SimpleNamespace(
        identity_check=lambda: marker_reads.append('identity'),
        markers={'marker': 'pinned-marker'},
        atomic=SimpleNamespace(read=lambda pin: marker_reads.append(pin) or 'ready'),
        _snapshot_cache=SimpleNamespace(current=lambda: (_ for _ in ()).throw(AssertionError('snapshot read'))),
    )
    assert PrivateScope.marker_name(direct_scope, 'marker') == 'ready'
    assert marker_reads == ['identity', 'pinned-marker', 'identity']

    assert validated_implicit_timeout({'ms': 0}) == 0
    assert validated_implicit_timeout({'ms': 300000}) == 300000
    for invalid_timeout in (-1, 300001, True, '1', None):
        expect_invalid_timeout(invalid_timeout)
    try:
        validated_implicit_timeout({})
    except ScopeError as error:
        assert error.code == 'invalid argument'
    else:
        raise AssertionError('missing implicit timeout accepted')
    for invalid_body in (None, [], True, '3000'):
        try:
            validated_implicit_timeout(invalid_body)
        except ScopeError as error:
            assert error.code == 'invalid argument'
        else:
            raise AssertionError(f'non-dict implicit timeout accepted: {invalid_body!r}')

    driver_source = (Path(__file__).with_name('selenium-webdriver-at-spi.py')).read_text(encoding='utf-8')
    driver_tree = ast.parse(driver_source)
    inspected = {'_snapshot_xml', '_source_xml', 'locator'}
    for function in (node for node in ast.walk(driver_tree) if isinstance(node, ast.FunctionDef)
                     and node.name in inspected):
        forbidden = {node.attr for node in ast.walk(function) if isinstance(node, ast.Attribute)}
        assert 'walk' not in forbidden and 'getChildAtIndex' not in forbidden
    driver_functions = {node.name: node for node in ast.walk(driver_tree)
                        if isinstance(node, ast.FunctionDef)}
    teardown = driver_functions['discard_request_snapshot']
    assert any(isinstance(node, ast.Attribute) and node.attr == 'invalidate_snapshot'
               for node in ast.walk(teardown))
    locator_source = ast.get_source_segment(driver_source, driver_functions['locator'])
    xpath_index = locator_source.index('selected = doc.xpath(selector)')
    assert locator_source.index('private_scope.check_snapshot_deadline(snapshot)', xpath_index) > xpath_index
    resolve_index = locator_source.index('results = [private_scope.resolve_snapshot_item')
    assert locator_source.rfind('private_scope.check_snapshot_deadline(snapshot)', 0, resolve_index) >= xpath_index
    implicit_source = ast.get_source_segment(driver_source, driver_functions['session_implicit_wait'])
    assert 'validated_implicit_timeout(blob)' in implicit_source and "blob['ms']" not in implicit_source
    scope_tree = ast.parse((Path(__file__).with_name('rusar_scope.py')).read_text(encoding='utf-8'))
    scope_functions = {node.name for node in ast.walk(scope_tree) if isinstance(node, ast.FunctionDef)}
    assert 'walk' not in scope_functions
    checked_scope = {'_resolve_bootstrap_root', 'assert_live', 'assert_member', '_within',
                     '_contains_child', 'resolve_snapshot_item'}
    for function in (node for node in ast.walk(scope_tree) if isinstance(node, ast.FunctionDef)
                     and node.name in checked_scope):
        assert not any(isinstance(node, ast.Attribute) and node.attr == 'walk'
                       for node in ast.walk(function))
    scope_source = (Path(__file__).with_name('rusar_scope.py')).read_text(encoding='utf-8')
    resolve_source = ast.get_source_segment(scope_source, next(node for node in ast.walk(scope_tree)
                                                                if isinstance(node, ast.FunctionDef)
                                                                and node.name == 'resolve_snapshot_item'))
    assert resolve_source.index('self.assert_member(node)') < resolve_source.index('snapshot.ensure_within_deadline()')
    runtime_source = Path(__file__).with_name('run_private.py').read_text(encoding='utf-8')
    assert "make_server('127.0.0.1', 0, module.app, threaded=False)" in runtime_source

    print({'status': 'PASS', 'validNodes': len(VALID_ROWS), 'negativeCases': failures,
           'requestScopedFetches': counting.count, 'markerPollingUntouched': True,
           'stateXmlParity': True})


if __name__ == '__main__':
    main()
