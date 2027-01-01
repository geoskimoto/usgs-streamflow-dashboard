"""Flood level panel shown under the hydrograph. Display only: no network calls."""

from datetime import datetime
from zoneinfo import ZoneInfo

from dash import html

from ..utils.config import FLOOD_DISCLAIMER
from ..utils.flood_levels import LEVEL_LABELS, impact_to_show
from ..utils.units import convert_flow, unit_label
from .map_component import flood_class_label

_PACIFIC = ZoneInfo('America/Los_Angeles')
_NOTES = {
    'outside_rating': "outside NOAA's rating curve",
    'no_rating': "no rating curve",
    'sources_disagree': "NOAA's stage and flow values disagree",
}
_MESSAGES = {
    'no_level': "No flood level known for this gauge.",
    'unavailable': "NOAA's flood levels couldn't be loaded. Try again in a few minutes.",
}
PEAK_FLOW_MISSING = ("NOAA gives a stage but no flow for this peak, so the NWRFC line on the plot can miss it. "
                     "Go by the stage.")
PEAK_CAVEAT = "Flood levels apply to peak flow. Daily-average lines can sit below a flood peak."


def _stage(stage_ft) -> str:
    return f"{stage_ft:g} ft"


def _level_flow(level, unit) -> str:
    if level['flow_cfs'] is None:
        return _NOTES.get(level['note'], "no flow value")
    return _flow(level['flow_cfs'], unit)


def _flow(flow_cfs, unit) -> str:
    flow = convert_flow(flow_cfs, 'cfs', unit)
    return f"{flow:,.0f} {unit_label(unit)}" if flow >= 10 else f"{flow:,.1f} {unit_label(unit)}"


def _reading(title, reading, view, unit):
    """One line such as 'Forecast peak: 16.9 ft, 9,200 cfs, Minor flooding, Jan 2, 4:00 AM Pacific'."""
    parts = []
    if reading['class'] != 'no_data' and reading['stage_ft'] is not None:
        parts.append(_stage(reading['stage_ft']))
    if reading['class'] != 'no_data' and reading.get('flow_cfs') is not None:
        parts.append(_flow(reading['flow_cfs'], unit))
    parts.append(flood_class_label(reading['class'], view))
    if reading['class'] != 'no_data' and reading['time']:
        t = datetime.fromisoformat(reading['time']).astimezone(_PACIFIC)
        parts.append(f"{t:%b} {t.day}, {t.hour % 12 or 12}:{t:%M %p} Pacific")
    return html.Div([html.Span(f"{title}: ", className="flood-panel-key"), ", ".join(parts)])


def _impact(info, unit):
    readings = [r for r in (info['now'], info['forecast']) if r['class'] != 'no_data']

    def highest(key):
        return max((r[key] for r in readings if r.get(key) is not None), default=None)

    impact = impact_to_show(info['impacts'], highest('stage_ft'), highest('flow_cfs'))
    if impact is None:
        return None
    key = 'flow_cfs' if 'flow_cfs' in impact else 'stage_ft'
    top = highest(key)
    reached = top is not None and top >= impact[key]
    value = _flow(impact[key], unit) if key == 'flow_cfs' else _stage(impact[key])
    lead = "At" if reached else "If the river reaches"
    return html.P([html.Strong(f"{lead} {value}: "), impact['statement']],
                  className="flood-panel-impact")


def build_flood_panel(info, unit='cfs', peak_flow_missing=False):
    """Levels, current and forecast stage, and NOAA's impact statement for the selected gauge."""
    info = info if isinstance(info, dict) else {}
    lid = info.get('lid')
    link = html.A("NOAA gauge page", href=f"https://water.noaa.gov/gauges/{lid}", target="_blank",
                  rel="noopener noreferrer") if lid else None

    if info.get('state') != 'ok':
        body = [html.P(_MESSAGES.get(info.get('state'), _MESSAGES['unavailable']), className="flood-note"), link]
    else:
        rows = [
            html.Tr([
                html.Td(LEVEL_LABELS[level['level']]),
                html.Td(_stage(level['stage_ft']) if level['stage_ft'] is not None else "no stage"),
                html.Td(_level_flow(level, unit)),
            ])
            for level in info['levels']
        ]
        body = [
            _reading("Now", info['now'], 'now', unit),
            _reading("Forecast peak", info['forecast'], 'forecast', unit),
            html.P(PEAK_FLOW_MISSING, className="flood-panel-warning") if peak_flow_missing is True else None,
            html.Table([
                html.Thead(html.Tr([html.Th("Level"), html.Th("Stage"), html.Th("Flow")])),
                html.Tbody(rows),
            ], className="flood-panel-table"),
            _impact(info, unit),
            link,
            html.P(PEAK_CAVEAT, className="flood-note"),
            html.P(FLOOD_DISCLAIMER, className="flood-note"),
        ]
    return html.Section([html.H3("Flood levels", className="rail-heading"), *[b for b in body if b is not None]],
                        id="flood-levels-panel", className="flood-panel")
