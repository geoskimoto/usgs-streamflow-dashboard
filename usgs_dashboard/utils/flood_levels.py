"""National Weather Service flood levels as flows, for the hydrograph.

Pure functions: no network, no Plotly. NOAA sets most levels as a river stage in feet; the gauge's
current rating curve turns that into a flow. The curve is never extended past its ends, and a level
that can't be converted with confidence keeps its stage and says why it has no flow.
Plan: docs/superpowers/plans/2027-01-01-flood-levels-on-plots.md
"""

import bisect
import math

LEVELS = ('action', 'minor', 'moderate', 'major')   # least to most severe
LEVEL_LABELS = {
    'action': 'Near flood stage', 'minor': 'Minor flood',
    'moderate': 'Moderate flood', 'major': 'Major flood',
}

MAX_DISAGREEMENT = 2.0   # rating flow vs NOAA's published flow
HEADROOM = 1.5           # how far above the plotted data the next level may be and still be drawn
_MISSING_BELOW = -900    # NOAA writes -999 and -9999 for "no value"


def real_number(value):
    """The value as a float, or None for anything missing, NOAA's placeholders included."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) and value > _MISSING_BELOW else None


def _curve(rating) -> list:
    """Usable (stage, flow) points, sorted by stage."""
    points = []
    for row in rating or []:
        if isinstance(row, dict):
            stage, flow = real_number(row.get('stage')), real_number(row.get('flow'))
            if stage is not None and flow is not None and stage >= 0 and flow >= 0:
                points.append((stage, flow))
    return sorted(points)


def stage_to_flow(stage_ft, rating):
    """Flow in cfs at a stage, by straight-line interpolation. None outside the curve."""
    stage, points = real_number(stage_ft), _curve(rating)
    if stage is None or not points or not points[0][0] <= stage <= points[-1][0]:
        return None
    i = bisect.bisect_left(points, (stage, -1.0))
    s1, q1 = points[i]
    if s1 == stage:
        return q1
    s0, q0 = points[i - 1]
    return q0 + (q1 - q0) * (stage - s0) / (s1 - s0)


def build_levels(detail, rating) -> list:
    """The levels NOAA defines for a gauge, least severe first, each with its flow or the reason it has none."""
    flood = (detail or {}).get('flood') or {}
    categories = flood.get('categories') or {}
    levels = []
    for name in LEVELS:
        category = categories.get(name) or {}
        stage = real_number(category.get('stage')) if flood.get('stageUnits') == 'ft' else None
        published = real_number(category.get('flow')) if flood.get('flowUnits') == 'cfs' else None
        if published is not None and published <= 0:
            published = None
        if stage is None and published is None:
            continue

        note = None
        if stage is None:
            flow = published
        else:
            flow = stage_to_flow(stage, rating)
            if flow is None:
                note = 'outside_rating' if _curve(rating) else 'no_rating'
            elif published and not published / MAX_DISAGREEMENT <= flow <= published * MAX_DISAGREEMENT:
                flow, note = None, 'sources_disagree'
        levels.append({'level': name, 'stage_ft': stage, 'flow_cfs': flow, 'note': note})
    return levels


def _consistent(levels) -> list:
    """Levels with a flow, without any pair whose flows contradict their stages."""
    usable = [lv for lv in levels if lv['flow_cfs'] is not None]
    dropped = set()
    for i, low in enumerate(usable):
        for high in usable[i + 1:]:
            if None in (low['stage_ft'], high['stage_ft']):
                continue
            if high['stage_ft'] == low['stage_ft']:
                dropped.add(low['level'])   # one line, named for the more severe
            elif high['flow_cfs'] <= low['flow_cfs']:
                dropped.update((low['level'], high['level']))
    return [lv for lv in usable if lv['level'] not in dropped]


def levels_to_draw(levels, top_cfs) -> list:
    """Levels the plotted data reaches, plus the next one up if it is close.

    Drawing a level far above the data would squash the hydrograph to the bottom of the plot.
    """
    top = real_number(top_cfs)
    if top is None or top <= 0:
        return []
    usable = _consistent(levels)
    above = [lv['flow_cfs'] for lv in usable if lv['flow_cfs'] > top]
    limit = min(above) if above and min(above) <= HEADROOM * top else top
    return [lv for lv in usable if lv['flow_cfs'] <= limit]


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _published(detail) -> tuple:
    """NOAA's own (stages in ft, flows in cfs) for a gauge's levels, values above 0 only."""
    flood = _dict(_dict(detail).get('flood'))
    categories = [_dict(c) for c in _dict(flood.get('categories')).values()]

    def values(key, unit_key, unit):
        found = [real_number(c.get(key)) for c in categories] if flood.get(unit_key) == unit else []
        return [v for v in found if v is not None and v > 0]

    return values('stage', 'stageUnits', 'ft'), values('flow', 'flowUnits', 'cfs')


def impacts_with_units(detail) -> list:
    """NOAA's impact statements, with the ones listed by flow moved from 'stage' to 'flow' (cfs).

    Where NOAA sets floods by flow it still calls the value 'stage', and one gauge (MUDN2) mixes
    both. Each value takes the unit of the published level it is nearest to, by ratio.
    """
    stages, flows = _published(detail)

    def distance(value, levels):
        return min((abs(math.log(value / level)) for level in levels), default=math.inf)

    impacts = _dict(_dict(detail).get('flood')).get('impacts')
    items = []
    for item in impacts if isinstance(impacts, list) else []:
        value = real_number(item.get('stage')) if isinstance(item, dict) else None
        if value is not None and value > 0 and distance(value, flows) < distance(value, stages):
            item = {'flow': value, **{k: v for k, v in item.items() if k != 'stage'}}
        items.append(item)
    return items


def impact_to_show(impacts, stage_ft, flow_cfs):
    """The statement for the highest listed value reached, else the lowest one, by flow or by stage."""
    by_flow = [{**i, 'stage': i['flow']} for i in impacts or [] if isinstance(i, dict) and 'flow' in i]
    by_stage = [i for i in impacts or [] if isinstance(i, dict) and 'flow' not in i]
    flow_item, stage_item = impact_for(by_flow, flow_cfs), impact_for(by_stage, stage_ft)
    if flow_item and (real_number(flow_cfs) is not None or not stage_item):
        return {'flow_cfs': flow_item['stage_ft'], 'statement': flow_item['statement']}
    return stage_item


def impact_for(impacts, stage_ft):
    """NOAA's statement for the highest listed stage at or below `stage_ft`, else for the lowest one."""
    usable = []
    for item in impacts or []:
        if isinstance(item, dict) and isinstance(item.get('statement'), str) and item['statement'].strip():
            stage = real_number(item.get('stage'))
            if stage is not None:
                usable.append({'stage_ft': stage, 'statement': item['statement'].strip()})
    if not usable:
        return None
    stage = real_number(stage_ft)
    reached = [i for i in usable if stage is not None and i['stage_ft'] <= stage]
    return max(reached, key=lambda i: i['stage_ft']) if reached else min(usable, key=lambda i: i['stage_ft'])
