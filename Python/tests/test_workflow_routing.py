# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Connectors take short paths beside the cards; one heading names each stage."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import subprocess
import sys
import unittest
from unittest.mock import patch

from build_manager import Phase, Plan
from build_manager.workflow_graph import (connection_groups, layout_positions, rail_demand,
                                          route_connections, section_spans)


def step(key, parents=(), **options):
    return Phase(key, (sys.executable, '-V'), '.', dependencies=parents, **options)


def column_boxes(columns, *, width=100, height=60, gap=60, spacing=20, offsets=None):
    """Cards stacked in columns: {column: [keys]} -> key -> (left, top, right, bottom)."""
    boxes, levels = {}, {}
    for column, keys in columns.items():
        left = column * (width + gap)
        top = (offsets or {}).get(column, 0)
        for index, key in enumerate(keys):
            y = top + index * (height + spacing)
            boxes[key] = (left, y, left + width, y + height)
            levels[key] = column
    return boxes, levels


def crosses(y, box):
    _, top, _, bottom = box
    return top < y < bottom


class RoutingGeometryTests(unittest.TestCase):
    def test_skipping_connection_uses_nearest_free_track_not_the_canvas_bottom(self):
        # Source sits beside the middle of a tall column it must skip.
        boxes, levels = column_boxes({0: ['source'], 1: [f'test-{n}' for n in range(6)], 2: ['build']},
                                     offsets={0: 180, 2: 180})
        groups = [(('source',), ('build',), 'success')]
        route, = route_connections(groups, boxes, levels)
        lowest = max(bottom for _, _, _, bottom in boxes.values())
        self.assertIsNotNone(route['corridor'])
        self.assertLess(route['corridor'], lowest)
        for key in levels:
            if levels[key] == 1:
                self.assertFalse(crosses(route['corridor'], boxes[key]), key)
        # The track is one of the gaps beside the source, not a far detour.
        source_middle = (boxes['source'][1] + boxes['source'][3]) / 2
        self.assertLess(abs(route['corridor'] - source_middle), 60)
        # Rails stay inside their gaps, ahead of the arrowheads.
        self.assertTrue(boxes['source'][2] < route['rail'] < boxes['test-0'][0])
        self.assertTrue(boxes['test-0'][2] < route['entry'] < boxes['build'][0] - 8)

    def test_aligned_connection_runs_straight_through_open_space(self):
        boxes, levels = column_boxes({0: ['a'], 1: ['upper', 'lower'], 2: ['b']}, offsets={0: 200, 2: 200})
        route, = route_connections([(('a',), ('b',), 'success')], boxes, levels)
        self.assertEqual(route['corridor'], (boxes['a'][1] + boxes['a'][3]) / 2)

    def test_parallel_corridors_and_rails_never_share_a_track(self):
        columns = {0: ['s1', 's2', 's3'], 1: ['m1', 'm2', 'm3'], 2: ['t1', 't2', 't3']}
        boxes, levels = column_boxes(columns)
        groups = [((f's{n}',), (f't{n}',), 'success') for n in (1, 2, 3)]
        routes = route_connections(groups, boxes, levels)
        corridors = sorted(route['corridor'] for route in routes)
        self.assertTrue(all(later - earlier >= 8 for earlier, later in zip(corridors, corridors[1:])))
        for route in routes:
            self.assertFalse(any(crosses(route['corridor'], boxes[key]) for key in columns[1]))
        for name in ('rail', 'entry'):
            values = [route[name] for route in routes]
            self.assertEqual(len(set(values)), len(values))
        self.assertEqual(rail_demand(groups, levels), 3)

    def test_adjacent_connections_need_no_corridor(self):
        boxes, levels = column_boxes({0: ['a'], 1: ['b', 'c']})
        route, = route_connections([(('a',), ('b', 'c'), 'success')], boxes, levels)
        self.assertIsNone(route['corridor'])
        self.assertIsNone(route['entry'])
        self.assertTrue(boxes['a'][2] < route['rail'] < boxes['b'][0])

    def test_skipping_bundle_shares_one_corridor_and_fans_out_before_targets(self):
        positions = {'source': (0, 0), 'ios': (1, 0), 'debug': (2, 0), 'release': (2, 2)}
        edges = [('source', 'ios'), ('source', 'debug'), ('source', 'release')]
        groups = connection_groups(edges, positions)
        self.assertIn((('source',), ('debug', 'release'), 'success'), groups)
        self.assertEqual({(s, t) for sources, targets, _ in groups for s in sources for t in targets}, set(edges))

    def test_section_spans_merge_adjacent_stage_columns_in_column_order(self):
        # Insertion order follows the plan, not the columns.
        labels = {3: 'Testing', 0: 'Source', 2: 'Testing', 1: 'Testing', 5: 'Delivery', 4: 'Build & Package'}
        self.assertEqual(section_spans(labels), [('Source', 0, 1), ('Testing', 1, 3),
                                                 ('Build & Package', 4, 1), ('Delivery', 5, 1)])
        # A stage that genuinely recurs later keeps a separate heading there.
        self.assertEqual(section_spans({0: 'Testing', 1: 'Build & Package', 2: 'Testing'}),
                         [('Testing', 0, 1), ('Build & Package', 1, 1), ('Testing', 2, 1)])

    def test_competing_stage_floors_leave_no_empty_columns(self):
        # A build that needs a delivery step raises the delivery floor again on
        # every pass; the drawing must still use consecutive columns.
        phases = (step('check'), step('build', ('check',)), step('deliver', ('build',)),
                  step('repack', ('deliver',)), step('upload', ('repack',)))
        sections = {'check': 'platforms', 'build': 'build', 'deliver': 'delivery',
                    'repack': 'build', 'upload': 'delivery'}
        positions = layout_positions(phases, sections)
        self.assertEqual(sorted({level for level, _ in positions.values()}), list(range(5)))

    def test_routing_module_stays_headless(self):
        process = subprocess.run([sys.executable, '-c',
            'import sys; import build_manager.workflow_graph; '
            'assert not any(k.startswith(("PySide6", "PyQt")) for k in sys.modules)'],
            text=True, capture_output=True, timeout=30)
        self.assertEqual(process.returncode, 0, process.stderr)


class CanvasRoutingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def plan(self):
        # Several chained test columns, then builds that skip past most of them.
        phases = [step('source', section='source')]
        for platform in ('ios', 'android', 'macos', 'linux'):
            phases += [step(f'{platform}-structure', ('source',)),
                       step(f'{platform}-unit', (f'{platform}-structure',)),
                       step(f'{platform}-ui', (f'{platform}-unit',))]
        phases += [step('ios-build', ('source', 'ios-ui'), effect='build'),
                   step('android-build', ('source', 'android-ui'), effect='build'),
                   step('archive', ('source',), effect='build')]
        return Plan('Fixture', 'Test', {}, tuple(phases), '.')

    def canvas(self, vertical=False):
        from build_manager.workflow_cards_ui import FlowCanvas
        canvas = FlowCanvas()
        self.addCleanup(canvas.close)
        canvas.reset(self.plan())
        canvas.arrange(vertical)
        canvas.show()
        canvas.resize(canvas.sizeHint())
        for _ in range(3):
            self.app.processEvents()
        return canvas

    def test_adjacent_testing_columns_share_one_heading(self):
        canvas = self.canvas()
        headings = [header.text() for header in canvas.headers]
        self.assertEqual(headings.count('Testing'), 1, headings)
        testing = canvas.headers[headings.index('Testing')]
        columns = {level for key, (level, _) in canvas.positions.items() if '-' in key and 'build' not in key}
        self.assertGreater(len(columns), 1)
        self.assertEqual(testing.property('subColumns'), len(columns))
        band = canvas.section_rect(testing)
        for key in canvas.cards:
            if canvas.positions[key][0] in columns:
                self.assertTrue(band.contains(canvas.cards[key][0].geometry().center()), key)

    def test_painted_paths_stay_beside_cards_in_both_orientations(self):
        from PySide6.QtCore import QRectF
        from build_manager.workflow_cards_ui import connection_path
        for vertical in (False, True):
            canvas = self.canvas(vertical)
            with patch('build_manager.workflow_cards_ui.connection_path', wraps=connection_path) as draw:
                canvas.grab()
            boxes = canvas.flow_boxes()
            cards = [QRectF(left, top, right - left, bottom - top).adjusted(1, 1, -1, -1)
                     for left, top, right, bottom in boxes.values()]
            lowest = max(bottom for _, _, _, bottom in boxes.values())
            skipping = 0
            for call in draw.call_args_list:
                corridor = call.kwargs.get('corridor')
                if corridor is None:
                    continue
                skipping += 1
                # Short detours: the corridor stays within the card area.
                self.assertLessEqual(corridor, lowest + 24)
                path, _, _ = connection_path(*call.args, **call.kwargs)
                for index in range(1, path.elementCount()):
                    a, b = path.elementAt(index - 1), path.elementAt(index)
                    if not b.isLineTo():
                        continue
                    segment = QRectF(min(a.x, b.x), min(a.y, b.y), abs(a.x - b.x) or .1, abs(a.y - b.y) or .1)
                    self.assertFalse(any(card.intersects(segment) for card in cards),
                                     (vertical, (a.x, a.y), (b.x, b.y)))
            self.assertGreater(skipping, 0)


if __name__ == '__main__':
    unittest.main()
