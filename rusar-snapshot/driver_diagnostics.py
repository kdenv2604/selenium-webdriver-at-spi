# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 RU-SAR contributors
"""Два уровня безопасной диагностики; результаты команд и guards не меняются."""
import json
from pathlib import Path
import sys
import traceback

LEVELS = ('minimum', 'maximum')
_level = 'minimum'
_TREE_CONDITIONS = {1: 'null-node', 2: 'depth-limit', 3: 'node-limit',
                    4: 'deadline', 5: 'duplicate-node'}
_FILES = frozenset(('bulk_snapshot.py', 'rusar_scope.py', 'run_private.py', 'source_offer.py',
                    'selenium-webdriver-at-spi.py', 'driver_diagnostics.py'))
_FUNCTIONS = frozenset(['__init__', '_a11y_event_listener', '_assert_snapshot_node', '_child_count', '_contains_child', '_resolve_bootstrap_root', '_role_name', '_snapshot_xml', '_source_xml', '_within', 'assert_connection', 'assert_live', 'assert_member', 'build_snapshot_xml', 'calculate_matched_rect', 'char_to_keyval', 'check_requires_button_compat', 'check_snapshot_deadline', 'children', 'claim', 'close', 'configure_private', 'descriptor', 'discard_request_snapshot', 'download', 'ensure_within_deadline', 'errorFromException', 'errorFromMessage', 'fail_snapshot', 'fresh', 'generate_keyboard_event_text', 'get_clipboard', 'guard', 'guard_private_request', 'identity_check', 'index', 'is_marker', 'keyval_to_keycode', 'listing', 'locator', 'main', 'marker_name', 'maybe_special_key_error', 'pin', 'private_config', 'process_identity', 'read', 'release', 'remember', 'replace_definition', 'replace_once', 'require', 'require_interactable', 'scope_error', 'session', 'session_actions', 'session_appium_compare_images', 'session_appium_device_app_state', 'session_appium_device_get_clipboard', 'session_appium_device_press_keycode', 'session_appium_device_set_clipboard', 'session_appium_device_terminate_app', 'session_appium_element_value', 'session_appium_screenshot', 'session_capabilities', 'session_delete', 'session_element', 'session_element2', 'session_element_attribute', 'session_element_clear', 'session_element_click', 'session_element_displayed', 'session_element_element', 'session_element_elements', 'session_element_enabled', 'session_element_rect', 'session_element_selected', 'session_element_text', 'session_element_value', 'session_execute', 'session_implicit_wait', 'session_source', 'session_source_raw', 'session_timeouts', 'set_clipboard', 'source_download', 'source_offer', 'spin_glib_main_context', 'status', 'unique_json', 'unknown_error', 'validated_implicit_timeout', 'write_new'])
_ERRORS = frozenset(('invalid session id', 'no such window', 'no such element',
                     'unknown command', 'stale element reference', 'unknown error',
                     'session not created', 'unsupported operation', 'invalid argument',
                     'invalid element state'))
_EXCEPTIONS = frozenset(('ScopeError', 'ValueError', 'TypeError', 'RuntimeError',
                         'KeyError', 'AttributeError', 'OSError', 'TimeoutError',
                         'JSONDecodeError', 'HTTPException', 'Exception'))


def configure(level):
    global _level
    if type(level) is not str or level not in LEVELS:
        raise ValueError('Diagnostics must be minimum or maximum.')
    _level = level


def level():
    return _level


def _write(prefix, record):
    try:
        print(prefix + json.dumps(record, separators=(',', ':'), ensure_ascii=False),
              file=sys.stderr, flush=True)
    except (OSError, ValueError):
        pass  # Отказ stderr не заменяет исходный результат команды или guard.


def report_condition(condition):
    if condition not in ('unexpected-session-get', 'legacy-script-command', 'bulk-snapshot-failure'):
        condition = 'driver-condition'
    _write('RUSAR_DRIVER_DIAGNOSTIC ',
           {'schema': 'ru-sar.driver-diagnostic/1', 'level': _level,
            'event': 'condition', 'condition': condition})


def report_tree_budget(diagnostic):
    if _level == 'maximum':
        _write('RUSAR_TREE_BUDGET_FAILURE ', diagnostic)
    else:
        _write('RUSAR_DRIVER_DIAGNOSTIC ',
               {'schema': 'ru-sar.driver-diagnostic/1', 'level': _level,
                'event': 'tree-budget-failure',
                'condition': _TREE_CONDITIONS.get(diagnostic['reason'], 'tree-guard')})


def report_bulk_snapshot(diagnostic):
    """Report only a safe protocol category by default.

    A D-Bus error name has no request/UI payload, but it is still useful only
    to an operator who deliberately selected maximum diagnostics.
    """
    try:
        reason = diagnostic.get('reason') if isinstance(diagnostic, dict) else None
        if _level != 'maximum':
            report_condition('bulk-snapshot-failure')
            return
        record = {'schema': 'ru-sar.bulk-snapshot-failure/1', 'level': _level,
                  'reason': reason if reason in ('method-error', 'foreign-or-invalid-reply',
                                                  'snapshot-rejected') else 'snapshot-rejected'}
        error_name = diagnostic.get('dbusErrorName') if isinstance(diagnostic, dict) else None
        if isinstance(error_name, str) and 0 < len(error_name) <= 256:
            record['dbusErrorName'] = error_name
        _write('RUSAR_BULK_SNAPSHOT_FAILURE ', record)
    except Exception:
        pass  # Diagnostics must never replace the WebDriver result.


def report_error(error, code):
    try:
        # Не выводим str(error), HTTP-запрос, source line, locals, абсолютные
        # пути и произвольные имена классов/функций: они могут содержать секрет.
        name = type(error).__name__
        record = {'schema': 'ru-sar.driver-diagnostic/1', 'level': _level,
                  'event': 'command-error',
                  'error': code if type(code) is str and code in _ERRORS else 'unknown error',
                  'exception': name if name in _EXCEPTIONS else 'Exception'}
        if _level == 'maximum':
            frames, omitted = [], 0
            for frame, line in traceback.walk_tb(error.__traceback__):
                file = Path(frame.f_code.co_filename).name
                function = frame.f_code.co_name
                if file in _FILES:
                    frames.append({'file': file,
                                   'function': function if function in _FUNCTIONS else '<unlisted>',
                                   'line': line})
                else:
                    omitted += 1
            record.update(stack=frames, redactedForeignFrames=omitted)
        _write('RUSAR_DRIVER_DIAGNOSTIC ', record)
    except Exception:
        pass  # Только необязательная диагностика; сам исходный отказ не ловим.
