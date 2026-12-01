# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 RU-SAR contributors
"""Pure XML projection of one validated AT-SPI vendor snapshot.

The projection deliberately receives factories instead of importing pyatspi or
lxml.  That keeps the wire-state decoding testable without starting AT-SPI,
and guarantees that source/XML discovery cannot accidentally issue node RPCs.
"""

from bulk_snapshot import state_ids_from_words


def build_snapshot_xml(snapshot, start_reference, *, element_factory, role_name, state_name):
    """Build the historical source XML and map its local paths to snapshot rows."""
    path_items = {}

    def build(item, index_path):
        name = role_name(item.role) or 'accessible'
        try:
            element = element_factory(name.replace(' ', '_'))
        except ValueError:
            element = element_factory('accessible')
        element.set('name', item.name)
        element.set('role', str(item.role))
        element.set('description', item.description)
        # pyatspi's old XML emitted an empty attribute for an empty AccessibleId;
        # the vendor protocol normalises every AutomationId to a string.
        element.set('accessibility-id', item.automation_id)
        path = ' '.join(str(index) for index in index_path)
        element.set('path', path)
        element.set('states', ', '.join(
            state_name(state) for state in state_ids_from_words(item.state_words)))
        path_items[path] = item
        for child_reference in item.children:
            child = snapshot.item_for(child_reference)
            element.append(build(child, index_path + (child.index,)))
        return element

    return build(snapshot.item_for(start_reference), ()), path_items
