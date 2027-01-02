"""Public dashboard, phase 1: P1-P9 (docs/superpowers/plans/2027-01-02-public-dashboard.md).

Written before the implementation, by an agent that does not implement it. No network: data managers
are mocked and every cache directory is temporary. Callbacks are found by output id, not by name,
except the four the plan names.

`READING:` marks a place where the plan leaves room and says which reading the test takes.
"""
import ast
import copy
import json
import logging
import re
import shutil
import subprocess
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import dash_bootstrap_components as dbc
import pandas as pd
import plotly.graph_objects as go
import pytest
from dash import no_update
from hypothesis import given, settings
from hypothesis import strategies as st
from plotly.io.json import to_json_plotly

from tests.flood_helpers import FETCHED, status_of
from tests.test_flood_app import _callback, _callbacks, _inputs, _map, _run, _shown, app_module
from tests.test_flood_levels_plot import lines as flood_lines, run_callback
from tests.test_layout_ids import _callback_ids, _find, _get_layout, _walk
from tests.test_performance import _make_discharge_df
from tests.test_plot_cache_render_time_forecasts import (
    _current_year, _ensemble_run, _graph_figure, _issue_days, _nwrfc_run, _resid_run, _stats,
    cache_dir,  # noqa: F401  (fixture)
)
from tests.test_png_all_forecasts import ALL, TODAY, _dm, _freeze, _publish, _recent
from tests.verification_ui_helpers import tree_text
from usgs_dashboard.components.viz_manager import VisualizationManager
from usgs_dashboard.data import plot_cache_manager, png_cache_manager
from usgs_dashboard.data import stats_cache_manager as scm
from usgs_dashboard.utils import config, flood_status, plot_theme

ROOT = Path(app_module.__file__).resolve().parent
APP_SOURCES = [ROOT / "app.py", ROOT / "manage_cache.py", *sorted((ROOT / "usgs_dashboard").rglob("*.py"))]
SITE = "14187500"
NOTICE = ("Not an official forecast. Data is provisional and forecasts can be wrong. "
          "For safety decisions use the National Weather Service.")
BOTH = "ResidCast and ECMWF-Mamba are experimental"
RESID = "ResidCast is experimental"
MAMBA = "ECMWF-Mamba is experimental"


# ------------------------------------------------------------------ helpers
@pytest.fixture(scope="module")
def layout():
    return _get_layout()


def squash(node):
    """Visible text without any whitespace, so that splitting a sentence around a link is fine."""
    return re.sub(r"\s+", "", node if isinstance(node, str) else tree_text(node))


def part(layout, cid):
    found = _find(layout, cid)
    assert found is not None, f"#{cid} is not in the layout"
    return found


def links(node):
    return [c for c in _walk(node) if isinstance(getattr(c, "href", None), str)]


def path_to(node, cid, path=()):
    """The component with this id, preceded by everything that contains it."""
    if isinstance(node, (list, tuple)):
        return next((p for p in (path_to(n, cid, path) for n in node) if p), None)
    if not hasattr(node, "to_plotly_json"):
        return None
    path += (node,)
    return path if getattr(node, "id", None) == cid else path_to(getattr(node, "children", None), cid, path)


def classes(node):
    return (getattr(node, "className", None) or "").split()


# ------------------------------------------------------------------ P1: no admin
def test_p1_no_admin_or_view_switch_component_is_left(layout):
    ids = {c.id for c in _walk(layout) if isinstance(getattr(c, "id", None), str)}
    assert not {i for i in ids if "admin" in i or i == "show-dashboard-btn"}


def test_p1_no_callback_uses_an_admin_or_view_switch_component():
    # No dead admin callback either; the full check is in test_layout_ids.py.
    assert not {i for i in _callback_ids() if "admin" in i or i == "show-dashboard-btn"}


def test_p1_nothing_imports_the_admin_module():
    importers = set()
    for path in APP_SOURCES:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = ([a.name for a in node.names] if isinstance(node, ast.Import)
                     else [node.module or ""] if isinstance(node, ast.ImportFrom) else [])
            if any("dashboard_admin" in n for n in names):
                importers.add(path.name)
    assert not importers


def test_p1_no_link_to_a_dataops_admin_address(layout):
    assert not [a.href for a in links(layout) if "/admin" in a.href or "streamflowops" in a.href]
    in_code = {(p.name, n.lineno) for p in APP_SOURCES
               for n in ast.walk(ast.parse(p.read_text(encoding="utf-8")))
               if isinstance(n, ast.Constant) and isinstance(n.value, str) and "/admin/" in n.value}
    assert not in_code, "addresses that a callback could still put on the page"


def test_p1_admin_address_shows_the_normal_map(layout):
    assert _shown(_map(**{"url.pathname": "/admin"})) == _shown(_map(**{"url.pathname": "/"})) != set()
    for node in path_to(layout, "gauge-map"):
        assert (getattr(node, "style", None) or {}).get("display") != "none"


# ------------------------------------------------------------------ P2: About
def test_p2_about_button_is_in_the_top_bar():
    assert _find(app_module.create_header(), "about-btn") is not None


def test_p2_dialog_is_one_modal_closed_at_first(layout):
    dialogs = [c for c in _walk(layout) if getattr(c, "id", None) == "about-dialog"]
    assert len(dialogs) == 1
    assert isinstance(dialogs[0], dbc.Modal) and not getattr(dialogs[0], "is_open", False)


def test_p2_dialog_says_what_the_site_and_the_models_are(layout):
    text = tree_text(part(layout, "about-dialog"))
    for wanted in (r"streamflow|river", r"ResidCast", r"ECMWF-Mamba", r"experimental"):
        assert re.search(wanted, text, re.I), wanted


def test_p2_dialog_links_to_the_issues_page(layout):
    assert config.ISSUES_URL == "https://github.com/geoskimoto/usgs-streamflow-dashboard/issues"
    assert config.ISSUES_URL in [a.href for a in links(part(layout, "about-dialog"))]


def test_p2_toggle_needs_no_server_request():
    assert any("about-btn.n_clicks" in _inputs(s) for _, s in _callbacks("about-dialog.is_open"))
    on_server = [k for k, s in _callbacks("about-dialog") if s.get("callback") is not None]
    assert not on_server


def _toggle(n_clicks, is_open):
    """Run the browser function with node; returns is_open, or 'NO_UPDATE'."""
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    app = app_module.app
    entry = next((c for c in app._callback_list
                  if c["output"].startswith("about-dialog.is_open") and c["clientside_function"]), None)
    assert entry, "no clientside callback writes about-dialog.is_open"
    function = entry["clientside_function"]
    script = "\n".join(s for s in app._inline_scripts if function["function_name"] in s)
    if not script:
        pytest.skip("the function lives in assets/: check it in a browser")
    values = {"about-btn.n_clicks": n_clicks, "about-dialog.is_open": is_open}
    args = [values.get(f"{i['id']}.{i['property']}") for i in entry["inputs"] + entry["state"]]
    triggered = [{"prop_id": "about-btn.n_clicks", "value": n_clicks}] if n_clicks else []
    context = {"triggered": triggered, "triggered_id": "about-btn" if n_clicks else None}
    code = f"""
        global.window = {{dash_clientside: {{no_update: 'NO_UPDATE', callback_context: {json.dumps(context)},
                                             PreventUpdate: 'NO_UPDATE'}}}};
        global.dash_clientside = window.dash_clientside;
        {script}
        var f = window.dash_clientside[{json.dumps(function["namespace"])}][{json.dumps(function["function_name"])}];
        var out; try {{ out = f.apply(null, {json.dumps(args)}); }} catch (e) {{
            if (e !== 'NO_UPDATE') throw e; out = e; }}
        console.log(JSON.stringify(out));"""
    done = subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=20)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_p2_button_opens_and_closes_the_dialog():
    assert _toggle(None, False) in (False, "NO_UPDATE"), "must not open by itself on page load"
    assert _toggle(1, False) is True
    assert _toggle(2, True) is False
    assert _toggle(2, False) is True, "opens again after it was closed with its own X"


def _hidden_on_station_pages():
    """'#id' and '.class' names that theme.css hides under body.station-page."""
    css = re.sub(r"/\*.*?\*/", "", (ROOT / "assets" / "theme.css").read_text(encoding="utf-8"), flags=re.S)
    return {s.split()[-1] for selectors, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css)
            if re.search(r"display\s*:\s*none", body)
            for s in selectors.split(",") if s.strip().startswith("body.station-page ")}


@pytest.mark.parametrize("cid", ["about-btn", "about-dialog", "site-notice"])
def test_p2_p3_present_in_every_view_and_width(layout, cid):
    path = path_to(layout, cid)
    assert path, f"#{cid} is not in the layout"
    hidden = _hidden_on_station_pages()
    assert "#sidebar-col" in hidden                 # the stylesheet was read
    for node in path:
        names = {f"#{getattr(node, 'id', None)}", *(f".{c}" for c in classes(node))}
        assert not names & hidden
        assert "d-none" not in classes(node)        # would hide it on a phone
        assert (getattr(node, "style", None) or {}).get("display") != "none"


# ------------------------------------------------------------------ P3: the notice
def test_p3_notice_text_and_address():
    assert config.PUBLIC_NOTICE == NOTICE
    assert config.OFFICIAL_FORECAST_URL == "https://water.noaa.gov"


@pytest.mark.parametrize("cid", ["site-notice", "about-dialog"])
def test_p3_notice_and_its_link_are_shown(layout, cid):
    shown = part(layout, cid)
    assert squash(NOTICE) in squash(shown)
    assert config.OFFICIAL_FORECAST_URL in [a.href for a in links(shown)]


def test_p3_notice_is_outside_the_dialog(layout):
    assert part(layout, "site-notice") and _find(part(layout, "about-dialog"), "site-notice") is None


def test_p3_the_text_is_written_once():
    holders = [p.name for p in APP_SOURCES if "Not an official forecast" in p.read_text(encoding="utf-8")]
    assert holders == ["config.py"]


# ------------------------------------------------------------------ P4: credits
@pytest.mark.parametrize("text,link", [
    (r"USGS|U\.?S\.?GeologicalSurvey", None),
    (r"ContainsinformationlicencedundertheDataServerEnd-useLicenceof"
     r"EnvironmentandClimateChangeCanada", r"eccc-msc\.github\.io/open-data/.*licen[cs]e"),
    (r"NationalWeatherService.*(NWRFC|NorthwestRiverForecastCenter)"
     r"|(NWRFC|NorthwestRiverForecastCenter).*NationalWeatherService", None),
    (r"ECMWF.*CC[- ]?BY[- ]?4\.0", r"ecmwf\.int|creativecommons\.org/licenses/by/4\.0"),
    (r"modified", None),
    (r"Caravan.*CC[- ]?BY[- ]?4\.0|CC[- ]?BY[- ]?4\.0.*Caravan",
     r"^https://doi\.org/10\.1038/s41597-023-01975-w$"),
], ids=["USGS", "Canada", "NWS and NWRFC", "ECMWF", "ECMWF data was modified", "Caravan"])
def test_p4_credit(layout, text, link):
    dialog = part(layout, "about-dialog")
    shown = squash(dialog).replace(squash(NOTICE), "")      # the notice names the NWS too
    assert re.search(text, shown)
    if link:
        assert [a for a in links(dialog) if re.search(link, a.href)]


@pytest.mark.parametrize("cid", ["site-notice", "about-dialog"])
def test_external_links_open_in_a_new_tab_safely(layout, cid):
    external = [a for a in links(part(layout, cid)) if a.href.startswith("http")]
    assert external
    for a in external:
        assert getattr(a, "target", None) == "_blank", a.href
        assert {"noopener", "noreferrer"} <= set((getattr(a, "rel", None) or "").split()), a.href


# ------------------------------------------------------------------ P5: label on the plot
def base():
    return VisualizationManager().create_water_year_base(
        site_id=SITE, current_year_data=_current_year(), statistics=_stats())


def draw(**layers):
    return VisualizationManager().add_forecast_layers(base(), **layers)


def notes(fig):
    return [a for a in fig.layout.annotations if a.name == "experimental-note"]


def note_texts(fig):
    return [a.text for a in notes(fig)]


NWRFC = dict(forecast_data=_nwrfc_run("2026-12-14", 1000.0))
RESID_RUN = dict(resid_cast_data=_resid_run("2026-12-14", 1001.0))
MAMBA_RUN = dict(ensemble_data=_ensemble_run("2026-12-14"))


@pytest.mark.parametrize("layers,expected", [
    ({**NWRFC, **RESID_RUN, **MAMBA_RUN}, [BOTH]), (RESID_RUN, [RESID]), (MAMBA_RUN, [MAMBA]),
    (NWRFC, []), ({}, [])], ids=["all", "ResidCast", "Mamba", "NWRFC only", "observations only"])
def test_p5_names_only_the_forecasts_shown(layers, expected):
    assert note_texts(draw(**layers)) == expected


@pytest.mark.parametrize("models,expected", [
    (ALL, [BOTH]), (("nwrfc", "resid_cast"), [RESID]), (("nwrfc",), [])],
    ids=["all", "ResidCast", "NWRFC only"])
def test_p5_names_only_the_recent_means_shown(models, expected):
    assert note_texts(draw(**NWRFC, recent_verification=_recent(models))) == expected


def test_p5_a_recent_band_alone_counts():
    recent = _recent(("nwrfc",))
    recent["summary"]["envelopes"] = _recent(("ecmwf_mamba",))["summary"]["envelopes"]
    assert note_texts(draw(recent_verification=recent)) == [MAMBA]


def test_p5_forecast_and_recent_mean_of_different_models_are_both_named():
    assert note_texts(draw(**RESID_RUN, recent_verification=_recent(("ecmwf_mamba",)))) == [BOTH]


def test_p5_every_residcast_variant_counts():
    # Only the composite's trace is tagged with its model; the others are ResidCast too.
    runs = copy.deepcopy(RESID_RUN["resid_cast_data"])
    runs[0].update(model_key="muthre/standalone", model_label="MuTHRE")
    assert note_texts(draw(resid_cast_data=runs)) == [RESID]


def test_p5_data_that_draws_nothing_gets_no_label():
    runs = copy.deepcopy(RESID_RUN["resid_cast_data"])
    runs[0]["data"] = runs[0]["data"].iloc[:0]
    fig = draw(**NWRFC, resid_cast_data=runs, recent_verification={"status": "no_observations"})
    assert not any("ResidCast" in (t.name or "") for t in fig.data)
    assert note_texts(fig) == []


def run_with_current_forecasts(mode="current", dm_changes=None):
    """run_callback with forecasts issued today: its own fixed dates have ended, so P13 drops them."""
    _, today = _issue_days()
    runs = {"get_nwrfc_forecasts": _nwrfc_run(today, 550.0), "get_resid_cast_forecasts": _resid_run(today, 551.0),
            "get_ensemble_forecasts": _ensemble_run(today)}
    return run_callback(mode=mode, dm_changes={**runs, **(dm_changes or {})})


@pytest.mark.parametrize("mode", ["current", "all"])
def test_p5_through_the_plot_callback(cache_dir, mode):  # noqa: F811
    # READING: "when a plot shows" covers the long-history plots, which are not drawn by
    # add_forecast_layers.
    fig = _graph_figure(run_with_current_forecasts(mode=mode)[0])
    assert note_texts(fig) == [BOTH]
    assert flood_lines(fig)                                  # the flood levels are still there


@pytest.mark.parametrize("mode", ["current", "all"])
def test_p5_callback_with_nwrfc_only_has_no_label(cache_dir, mode):  # noqa: F811
    changes = {"get_resid_cast_forecasts": [], "get_ensemble_forecasts": []}
    fig = _graph_figure(run_with_current_forecasts(mode=mode, dm_changes=changes)[0])
    assert any("NWRFC" in (t.name or "") for t in fig.data)
    assert "experimental" not in fig.to_json()


def test_p5_gauge_with_no_flow_this_water_year(cache_dir):  # noqa: F811
    children, _ = run_with_current_forecasts(dm_changes={"get_current_year_data": pd.DataFrame()})
    assert note_texts(_graph_figure(children)) == [BOTH]


def test_p5_never_in_the_plot_cache(cache_dir):  # noqa: F811
    for cached in (False, True):
        children, dm = run_with_current_forecasts()
        assert bool(dm.cache_meta["cached"]) is cached
        assert note_texts(_graph_figure(children)) == [BOTH]          # once, also on a cache hit
        assert not [f for f in cache_dir.rglob("*") if f.is_file() and b"experimental" in f.read_bytes()]


def _rgb(color):
    named = {"black": "#000000", "white": "#FFFFFF", "red": "#FF0000", "gray": "#808080", "grey": "#808080"}
    color = named.get(color.lower(), color)
    if color.startswith("#"):
        digits = color[1:] if len(color) == 7 else "".join(2 * c for c in color[1:])
        return [int(digits[i:i + 2], 16) for i in (0, 2, 4)]
    return [float(v) for v in re.findall(r"[\d.]+", color)[:3]]


def _contrast(a, b):
    def luminance(color):
        parts = [c / 255 for c in _rgb(color)]
        parts = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in parts]
        return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]
    low, high = sorted((luminance(a), luminance(b)))
    return (high + 0.05) / (low + 0.05)


@pytest.mark.parametrize("dark", [False, True], ids=["light", "dark"])
def test_p5_label_is_readable_in_both_themes(dark):
    fig = plot_theme.apply_theme(draw(**RESID_RUN, **MAMBA_RUN), dark=dark)
    (note,) = notes(fig)
    look = fig.layout.template.layout
    background = note.bgcolor or fig.layout.paper_bgcolor or look.paper_bgcolor
    # 4.5:1 is the usual minimum for small text (WCAG AA).
    assert _contrast(note.font.color or look.font.color, background) >= 4.5
    assert note.opacity in (None, 1) and note.visible is not False


def test_p5_label_is_clear_of_the_data_and_the_range_buttons():
    """Estimated boxes on a 700 x 600 plot; the real look needs a browser.

    READING: not covering the data (or the flood labels, which sit in the data area) means outside
    the plot area. Sizes in px from the plot area's lower left corner.
    """
    fig = draw(**RESID_RUN, **MAMBA_RUN)
    (note,) = notes(fig)
    assert note.xref == note.yref == "paper", "otherwise it moves when the range changes"
    margin = fig.layout.margin
    width, height = 700 - 56 - 16, 600 - margin.t - margin.b
    size = note.font.size or 12
    text_w, text_h = 0.55 * size * len(note.text), 1.4 * size

    def low_edge(value, anchor, length, extent, shift, names):
        if anchor in (None, "auto"):
            anchor = names[0] if value < 1 / 3 else names[2] if value > 2 / 3 else names[1]
        return value * length + (shift or 0) - extent * {names[0]: 0, names[1]: .5, names[2]: 1}[anchor]

    left = low_edge(note.x, note.xanchor, width, text_w, note.xshift, ("left", "center", "right"))
    bottom = low_edge(note.y, note.yanchor, height, text_h, note.yshift, ("bottom", "middle", "top"))
    assert bottom >= -1 + height or bottom + text_h <= 1, "over the data"
    assert -margin.b <= bottom and bottom + text_h <= height + margin.t + 1, "cut off"
    assert -56 <= left and left + text_w <= width + 16, "cut off at the side"
    (menu,) = fig.layout.updatemenus                         # four buttons, about 260 x 28 px
    top = menu.y * height
    assert left >= 260 or bottom >= top or bottom + text_h <= top - 28, "over the range buttons"


# ------------------------------------------------------------------ P6: hover card
def _hover(tmp_path, hover_data):
    png = tmp_path / "x.png"
    png.write_bytes(b"png")
    with patch.object(png_cache_manager, "exists", return_value=True), \
         patch.object(png_cache_manager, "get_path", return_value=png):
        return app_module.update_map_tooltip_store(hover_data)


def test_p6_hover_card_says_the_forecasts_are_experimental(tmp_path):
    # READING: asserted for a gauge with an image; the plan doesn't say about a card without one.
    assert config.EXPERIMENTAL_HOVER_NOTE == "ResidCast and Mamba forecasts are experimental"
    custom = [SITE, "OR", "100", "50", None, 44.9, -123.0, None, "SANTIAM", "Normal"]
    store, info = _hover(tmp_path, {"points": [{"customdata": custom}]})
    text = tree_text(info)
    assert config.EXPERIMENTAL_HOVER_NOTE in text and "SANTIAM" in text
    assert store["has_png"] and store["src"].startswith(f"/plot-png/{SITE}")


def test_p6_hover_images_are_unchanged(tmp_path, monkeypatch):
    monkeypatch.setattr(plot_cache_manager, "PLOT_CACHE_DIR", str(tmp_path / "plots"))
    monkeypatch.setattr(png_cache_manager, "PNG_CACHE_DIR", str(tmp_path / "pngs"))
    _freeze(monkeypatch, TODAY)
    fig, _ = _publish(monkeypatch, _dm(ALL, recent=_recent()))
    assert any("ResidCast" in (t.name or "") for t in fig.data)
    assert "experimental" not in fig.to_json()


# ------------------------------------------------------------------ P7: error messages
ADDRESS, TOKEN = "http://10.20.30.40:8001/internal", "Bearer fake-token-abc123"
FAILURE = RuntimeError(f"GET {ADDRESS} failed, Authorization: {TOKEN}")


def assert_safe(output):
    shown = to_json_plotly(output)
    for secret in ("10.20.30.40", "fake-token-abc123", "Authorization", "RuntimeError"):
        assert secret not in shown


def assert_logged(caplog):
    assert [r for r in caplog.records if r.levelno >= logging.WARNING
            and (str(FAILURE) in r.getMessage() or (r.exc_info and r.exc_info[1] is FAILURE))]


def test_p7_station_list_failure(caplog):
    with patch.object(app_module, "data_manager") as dm:
        dm.load_regional_gauges.side_effect = FAILURE
        gauges, alert, _ = app_module.load_gauge_data("/")
    assert gauges == []
    assert_safe(alert)
    assert re.search(r"gauge|station", tree_text(alert), re.I)
    assert re.search(r"try again", tree_text(alert), re.I)
    assert_logged(caplog)


@pytest.mark.parametrize("method,title", [("create_streamflow_plot", "Annual Summary"),
                                          ("create_flow_duration_curve", "Flow Duration Curve")])
def test_p7_period_of_record_plot_failure(caplog, method, title):
    with patch.object(app_module, "data_manager") as dm, \
         patch.object(app_module, "viz_manager") as viz:
        dm.get_streamflow_data.return_value = pd.DataFrame({"discharge_cfs": [1.0]})
        dm.get_data_source_info.return_value = {"source_name": "Test"}
        viz.create_streamflow_plot.return_value = viz.create_flow_duration_curve.return_value = go.Figure()
        getattr(viz, method).side_effect = FAILURE
        cards = app_module.render_annual_summary(True, "cfs", False, SITE, [], 600, [], 1200)
    assert len(cards) == 2, "the other plot still appears"
    assert_safe(cards)
    (alert,) = [c for c in cards if isinstance(c, dbc.Alert)]
    assert title.lower() in tree_text(alert).lower()
    assert re.search(r"try again", tree_text(alert), re.I)
    assert_logged(caplog)


def test_p7_flood_level_failure_on_the_plot(cache_dir, caplog):  # noqa: F811
    children, _ = run_callback(FAILURE)
    assert_safe(children)
    assert_logged(caplog)


def _exception_uses(path):
    """Lines that use a caught exception for anything but logging, its type, or raising."""
    def visit(node, name):
        if isinstance(node, ast.Call):
            func = node.func.value if isinstance(node.func, ast.Attribute) else node.func
            if isinstance(func, ast.Name) and func.id in ("logger", "logging", "print", "type", "isinstance"):
                return
        if isinstance(node, ast.Raise):
            return
        if isinstance(node, ast.Name) and node.id == name:
            yield node.lineno
        for child in ast.iter_child_nodes(node):
            yield from visit(child, name)

    for handler in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(handler, ast.ExceptHandler) and handler.name:
            for statement in handler.body:
                yield from visit(statement, handler.name)


def test_p7_no_other_message_is_built_from_an_exception():
    paths = [ROOT / "app.py", *sorted((ROOT / "usgs_dashboard" / "components").glob("*.py"))]
    found = {p.name: sorted(set(_exception_uses(p))) for p in paths}
    assert not {name: where for name, where in found.items() if where}
    assert not [p.name for p in paths if "format_exc" in p.read_text(encoding="utf-8")]


# ------------------------------------------------------------------ P8: several processes
OLD = status_of({"a": "none"})
NEW = status_of({"a": "minor"}, fetched_at=FETCHED + timedelta(minutes=15))
WAITING = status_of({"a": "no_data"}, "waiting", fetched_at=None)
REPLACE_CASES = {
    "nothing yet": (OLD, None, True),
    "later reading": (NEW, OLD, True),
    "same reading turned late": ({**OLD, "state": "late"}, OLD, True),
    "equal": (copy.deepcopy(OLD), OLD, False),
    "both waiting": (copy.deepcopy(WAITING), WAITING, False),     # READING: equal wins
    "earlier fresh reading against a late newer one": (OLD, {**NEW, "state": "late"}, False),
    "no data yet against a reading": (WAITING, OLD, False),
    "no data yet against an expired reading": (WAITING, {**OLD, "state": "expired"}, False),
}


@pytest.mark.parametrize("new,current,expected", REPLACE_CASES.values(), ids=REPLACE_CASES)
def test_p8_should_replace(new, current, expected):
    assert flood_status.should_replace(new, current) is expected


@settings(max_examples=100, deadline=None)
@given(st.lists(st.one_of(st.none(), st.integers(0, 10**9)), min_size=1, max_size=8))
def test_p8_property_the_browser_ends_with_the_newest_reading(readings):
    """Whatever order the processes answer in. Readings are microseconds apart to hours apart."""
    current, seen = None, []
    for r in readings:
        fetched = None if r is None else FETCHED + timedelta(microseconds=r)
        new = status_of({"a": "none"}, "waiting" if r is None else "fresh", fetched_at=fetched)
        if flood_status.should_replace(new, current):
            current = new
        seen.append(r)
        known = [s for s in seen if s is not None]
        newest = (FETCHED + timedelta(microseconds=max(known))).isoformat() if known else None
        assert current["fetched_at"] == newest


@pytest.mark.parametrize("new,current,replaced", [
    (OLD, NEW, False), (WAITING, OLD, False), ({**OLD, "state": "late"}, OLD, True)],
    ids=["older", "no data yet", "turned late"])
def test_p8_the_store_callback_uses_it(new, current, replaced):
    key, spec = _callback("flood-status-store.data", needs="map-color-mode.value")
    out = _run(key, spec, "percentile-refresh-interval.n_intervals",
               {"map-color-mode.value": "flood", "status": new, "flood-status-store.data": current})
    result = out["flood-status-store.data"]
    assert (result == new) if replaced else (result is no_update)


# ------------------------------------------------------------------ P9: statistics cache files
@pytest.fixture
def stats_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(scm, "STATS_CACHE_DIR", str(tmp_path))
    return tmp_path


@pytest.fixture(scope="module")
def record():
    return _make_discharge_df()


REAL_TO_PARQUET = pd.DataFrame.to_parquet


def _final(stats_dir):
    return stats_dir / f"{SITE}_WY{scm._current_water_year()}.parquet"


def _target(path):
    return Path(getattr(path, "name", path))


def _fail_midway(frame, path, *args, **kwargs):
    if hasattr(path, "write"):
        path.write(b"PAR1 half a file")
    else:
        Path(path).write_bytes(b"PAR1 half a file")
    raise OSError("No space left on device")


def test_p9_a_write_that_fails_midway_leaves_nothing_behind(stats_dir, record, monkeypatch):
    monkeypatch.setattr(pd.DataFrame, "to_parquet", _fail_midway)
    stats = scm.get_statistics(SITE, record)
    assert not stats.empty, "the visitor still gets the statistics"
    assert list(stats_dir.rglob("*")) == []


def test_p9_a_failed_write_never_leaves_a_half_written_replacement(stats_dir, record, monkeypatch):
    old = b"an unreadable older file"
    _final(stats_dir).write_bytes(old)
    monkeypatch.setattr(pd.DataFrame, "to_parquet", _fail_midway)
    scm.get_statistics(SITE, record)
    assert [(p, p.read_bytes()) for p in stats_dir.rglob("*")] in ([], [(_final(stats_dir), old)])


def test_p9_the_final_file_appears_only_when_complete(stats_dir, record, monkeypatch):
    targets, visible_during_write = [], []

    def spy(frame, path, *args, **kwargs):
        REAL_TO_PARQUET(frame, path, *args, **kwargs)
        targets.append(_target(path))
        visible_during_write.append(_final(stats_dir).exists())

    monkeypatch.setattr(pd.DataFrame, "to_parquet", spy)
    stats = scm.get_statistics(SITE, record)
    assert visible_during_write == [False], "the file was visible before the write had finished"
    # A move is only atomic within one file system.
    assert stats_dir in targets[0].parents
    assert [p for p in stats_dir.rglob("*") if p.is_file()] == [_final(stats_dir)]
    pd.testing.assert_frame_equal(pd.read_parquet(_final(stats_dir)), stats)


def test_p9_two_processes_do_not_share_a_temporary_file(stats_dir, record, monkeypatch):
    targets = []

    def spy(frame, path, *args, **kwargs):
        targets.append(_target(path))
        return REAL_TO_PARQUET(frame, path, *args, **kwargs)

    monkeypatch.setattr(pd.DataFrame, "to_parquet", spy)
    for pid in (1001, 1002):                # a name built from the process id is fine
        monkeypatch.setattr(scm.os, "getpid", lambda pid=pid: pid)
        scm.get_statistics(SITE, record)
        _final(stats_dir).unlink()
    assert len(targets) == 2 and targets[0] != targets[1]
