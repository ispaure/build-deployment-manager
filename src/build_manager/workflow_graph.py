# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Pure display-graph calculations; executable dependencies remain unchanged."""
from itertools import pairwise


def layout_positions(phases, sections=None):
    """Keep each column near its parents, preserving stable sibling order.

    With sections (phase id -> source/platforms/build/delivery), build cards
    start after the test cards that don't need them and delivery cards after
    the last build card, so each column header names a single stage.
    """
    visible = {phase.id for phase in phases}
    sections = sections or {}
    parents_of = {phase.id: [key for key in (*phase.dependencies, *getattr(phase, 'waits_for', ())) if key in visible]
                  for phase in phases}
    after_build = set()
    for phase in phases:
        if any(sections.get(key) == 'build' or key in after_build for key in parents_of[phase.id]):
            after_build.add(phase.id)

    def column_levels(floors):
        levels = {}
        for phase in phases:
            level = 1 + max((levels[key] for key in parents_of[phase.id]), default=-1)
            levels[phase.id] = max(level, floors.get(sections.get(phase.id), 0))
        return levels

    levels = column_levels({})
    for _ in phases:
        tests = max((level for key, level in levels.items()
                     if sections.get(key) == 'platforms' and key not in after_build), default=-1)
        builds = max((level for key, level in levels.items() if sections.get(key) == 'build'), default=tests)
        floors = {'build': tests + 1, 'delivery': builds + 1}
        if all(level >= floors.get(sections.get(key), 0) for key, level in levels.items()):
            break
        levels = column_levels(floors)
    # Floors can chase each other (a build that needs a delivery step raises
    # the delivery floor again), leaving runs of empty columns. Keep the order
    # but number only the occupied columns.
    compact = {level: index for index, level in enumerate(sorted(set(levels.values())))}
    levels = {key: compact[level] for key, level in levels.items()}
    rows = {}
    for phase in phases:
        rows.setdefault(levels[phase.id], []).append(phase)
    width = max((len(row) for row in rows.values()), default=1)
    positions = {}
    for level, row in sorted(rows.items()):
        def parent_center(phase):
            parents = [key for key in (*phase.dependencies, *getattr(phase, 'waits_for', ())) if key in visible]
            nearest = max((levels[key] for key in parents), default=-1)
            parents = [key for key in parents if levels[key] == nearest]
            return sum(positions[key][1] for key in parents) / len(parents) if parents else width - 1
        ordered = sorted(row, key=parent_center)
        start = round(sum(parent_center(phase) for phase in ordered) / len(ordered) - len(ordered) + 1)
        for index, phase in enumerate(ordered):
            positions[phase.id] = (level, start + 2 * index)
    offset = min((lane for _, lane in positions.values()), default=0)
    return {key: (level, lane - min(0, offset)) for key, (level, lane) in positions.items()}


def visible_dependencies(phases):
    """Omit success arrows already implied by a visible success-only path.

    Completion waits and always-run steps do not propagate success, so they
    must never be used to hide a success requirement. Always-run targets only
    require completion, so their incoming arrows can use completion paths.
    Reduce only the drawing;
    the original plan remains the source for scheduling and inspection.
    """
    phases = {phase.id: phase for phase in phases}
    ancestors, completed_ancestors = {}, {}
    for key in phases:
        seen, pending = set(), [key]
        while pending:
            phase = phases[pending.pop()]
            if phase.always:
                continue
            for parent in phase.dependencies:
                if parent in phases and parent not in seen:
                    seen.add(parent)
                    pending.append(parent)
        ancestors[key] = seen
        seen, pending = set(), [key]
        while pending:
            phase = phases[pending.pop()]
            for parent in (*phase.dependencies, *getattr(phase, 'waits_for', ())):
                if parent in phases and parent not in seen:
                    seen.add(parent)
                    pending.append(parent)
        completed_ancestors[key] = seen
    edges = []
    for phase in phases.values():
        parents = [key for key in phase.dependencies if key in phases]
        implied = completed_ancestors if phase.always else ancestors
        alternatives = parents + ([key for key in getattr(phase, 'waits_for', ()) if key in phases]
                                  if phase.always else [])
        for parent in parents:
            if not any(parent in implied[other] for other in alternatives if other != parent):
                edges.append((parent, phase.id))
        edges.extend((key, phase.id) for key in getattr(phase, 'waits_for', ()) if key in phases)
    return edges


def connection_groups(edges, positions, order_edges=(), states=None, completion_targets=()):
    """Bundle only identical prerequisites with matching meaning and line style.

    Expanding each group's sources × targets reconstructs exactly the drawn
    graph. Targets share a group only within one column, so a bundle that skips
    columns keeps one corridor and fans out just before its targets.
    """
    incoming = {}
    for source, target in edges:
        style = 'completion' if (source, target) in order_edges else (
            'blocked' if (states or {}).get(target, ('', ''))[0] in {'blocked', 'skipped'} else 'success')
        incoming.setdefault((target, positions[source][0], style), []).append(source)
    groups = {}
    for (target, _level, style), sources in incoming.items():
        sources = tuple(sorted(set(sources)))
        signature = (sources, positions[target][0], style, target in completion_targets)
        groups.setdefault(signature, []).append(target)
    return [(sources, tuple(targets), style)
            for (sources, _, style, _), targets in groups.items()]



def section_spans(column_labels):
    """Merge adjacent columns that name the same stage under one heading.

    column_labels maps column -> heading. Returns (heading, first column, span)
    in column order, so a stage with several sub-columns gets exactly one
    heading however its cards were declared.
    """
    spans = []
    for column in sorted(column_labels):
        heading = column_labels[column]
        if spans and spans[-1][0] == heading and spans[-1][1] + spans[-1][2] == column:
            spans[-1][2] += 1
        else:
            spans.append([heading, column, 1])
    return [tuple(span) for span in spans]


def _connection_columns(groups, levels):
    """(exit gap, entry gap or None) per group; a gap is named by its left column."""
    occupied = sorted(set(levels.values()))
    result = []
    for sources, targets, _ in groups:
        start, end = levels[sources[0]], levels[targets[0]]
        before = max((column for column in occupied if column < end), default=start)
        result.append((start, before if before > start else None))
    return result


def rail_demand(groups, levels):
    """Most vertical rails any single gap between columns must hold."""
    counts = {}
    for exit_gap, entry_gap in _connection_columns(groups, levels):
        counts[exit_gap] = counts.get(exit_gap, 0) + 1
        if entry_gap is not None:
            counts[entry_gap] = counts.get(entry_gap, 0) + 1
    return max(counts.values(), default=0)


def _free_intervals(blocked, low, high):
    free, cursor = [], low
    for top, bottom in sorted(blocked):
        if top > cursor:
            free.append((cursor, top))
        cursor = max(cursor, bottom)
    if cursor < high:
        free.append((cursor, high))
    return free


def _corridor_cost(y, source_ys, target_ys, stubs, ideal, track):
    """Score a corridor height: vertical travel first, then bends, crowding and drift.

    A corridor level with one of its own cards needs no turn on that side.
    """
    travel = sum(max(0, min(ys) - y, y - max(ys)) for ys in (source_ys, target_ys))
    bends = sum(not any(abs(y - value) < .5 for value in ys) for ys in (source_ys, target_ys))
    crowded = any(abs(y - stub) < track for stub in stubs)
    return travel + 2 * track * bends + 3 * track * crowded + .05 * abs(y - ideal)


def route_connections(groups, boxes, levels, *, approach=18, margin=8, track=8, clearance=6):
    """Route every connection group orthogonally through nearby free space.

    Coordinates run along the flow (x: column order) and across it (y), so
    the vertical orientation reuses the same routes transposed. boxes maps a
    card to (left, top, right, bottom). Each group gets an exit rail in the gap
    after its source column. A group that skips columns also gets a corridor:
    the free horizontal track through the skipped columns closest to its cards,
    and an entry rail in the gap before its target column. Corridors never cross
    a card, and parallel tracks keep at least `track` apart.

    Returns one dict per group: rail, entry (or None) and corridor (or None).
    """
    columns = {}
    for key, (left, top, right, bottom) in boxes.items():
        column = columns.setdefault(levels[key], dict(left=left, right=right, spans=[]))
        column['left'], column['right'] = min(column['left'], left), max(column['right'], right)
        column['spans'].append((top, bottom))
    ordered = sorted(columns)
    following = dict(pairwise(ordered))
    low = min((top for _, top, _, _ in boxes.values()), default=0) - 2 * track
    high = max((bottom for _, _, _, bottom in boxes.values()), default=0) + 2 * track

    def middle(key):
        _, top, _, bottom = boxes[key]
        return (top + bottom) / 2

    gaps = _connection_columns(groups, levels)
    routes = [dict(rail=None, entry=None, corridor=None) for _ in groups]
    used = []  # (y, x0, x1) of horizontal corridor tracks already placed
    # Place the longest corridors first: they have the fewest choices.
    order = sorted(range(len(groups)), key=lambda index: -(levels[groups[index][1][0]] - levels[groups[index][0][0]]))
    for index in order:
        sources, targets, _ = groups[index]
        start, end = levels[sources[0]], levels[targets[0]]
        if gaps[index][1] is None or not any(start < column < end for column in ordered):
            gaps[index] = (gaps[index][0], None)
            continue
        skipped = [column for column in ordered if start < column < end]
        blocked = [(top - clearance, bottom + clearance) for column in skipped
                   for top, bottom in columns[column]['spans']]
        # Card centres in the source and target columns carry other groups'
        # horizontal stubs; sharing their height would merge unrelated lines.
        own = set(sources) | set(targets)
        stubs = [middle(key) for key in boxes if levels[key] in {start, end} and key not in own]
        x0, x1 = columns[start]['right'], columns[end]['left']
        source_ys = [middle(key) for key in sources]
        target_ys = [middle(key) for key in targets]
        ideal = sorted(source_ys + target_ys)[len(source_ys + target_ys) // 2]

        best = None
        for top, bottom in _free_intervals(blocked, low - 40 * track, high + 40 * track):
            if bottom - top < track:
                continue
            first = max(top + track / 2, min(bottom - track / 2, ideal))
            candidates = {first, *(y for y in source_ys + target_ys if top + track / 2 <= y <= bottom - track / 2)}
            for step in range(1, 64):
                for y in (first - step * track / 2, first + step * track / 2):
                    if top + track / 2 <= y <= bottom - track / 2:
                        candidates.add(y)
            for y in candidates:
                if any(abs(y - other) < track and min(x1, right) > max(x0, left) for other, left, right in used):
                    continue
                score = _corridor_cost(y, source_ys, target_ys, stubs, ideal, track)
                if best is None or score < best[0] - 1e-6 or (abs(score - best[0]) <= 1e-6 and y < best[1]):
                    best = (score, y)
        corridor = best[1] if best else high + track * (1 + len(used))
        used.append((corridor, x0, x1))
        routes[index]['corridor'] = corridor
    # Spread the rails sharing each gap evenly, closest to the cards they serve.
    requests = {}
    for index, (exit_gap, entry_gap) in enumerate(gaps):
        sources, targets, _ = groups[index]
        span = [middle(key) for key in sources] + ([routes[index]['corridor']] if entry_gap is not None
                                                   else [middle(key) for key in targets])
        requests.setdefault(exit_gap, []).append((0, sum(span) / len(span), index, 'rail'))
        if entry_gap is not None:
            span = [routes[index]['corridor']] + [middle(key) for key in targets]
            requests.setdefault(entry_gap, []).append((1, sum(span) / len(span), index, 'entry'))
    for gap, rows in requests.items():
        left = columns[gap]['right'] + margin
        right = columns[following[gap]]['left'] - approach if gap in following else left + approach * 2
        rows.sort()
        spacing = min(14, max(1, right - left) / (len(rows) + 1))
        first = (left + right) / 2 - spacing * (len(rows) - 1) / 2
        for position, (_, _, index, name) in enumerate(rows):
            routes[index][name] = first + spacing * position
    return routes
