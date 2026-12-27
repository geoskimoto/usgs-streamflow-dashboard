"""Detail-panel tabs, the lazy verification callback and the display-name constant
(docs/superpowers/plans/2026-12-24-recent-forecast-verification.md, section 4c
"app.py", requirements R18 and R23).

Written BEFORE the implementation: `app.analysis_section`,
`app.render_verification` and `config.VERIFICATION_MODEL_NAMES` do not exist
yet, so tests that touch them are expected to fail with AttributeError /
ImportError.

Offline: importing `app` only builds the Dash object, and every callback test
replaces `app.data_manager` with a mock, so nothing here calls an API.

`# SPEC QUESTION:` marks a place where the plan is ambiguous.
"""
from unittest.mock import MagicMock, patch

import dash_bootstrap_components as dbc
import plotly.graph_objects as go
import pytest
from dash import dcc, html
from dash.exceptions import PreventUpdate

import app as app_module
from tests import verification_ui_helpers as h
from tests.test_layout_ids import _get_layout, _split_output_key

# Ids of the period-of-record block as it stands today (app.py create_main_content:
# the prompt row, its loading container and the water-year-volume card).
POR_IDS = {
    "annual-summary-prompt-row", "load-annual-summary-btn",
    "loading-annual-summary", "annual-summary-container",
    "loading-wyv", "wyv-section", "wyv-title", "wyv-mode", "wyv-unit", "wyv-graph",
}
TAB_IDS = {"detail-analysis-tabs", "verification-container"}

NO_OBS_MESSAGE = ("Observed flows could not be loaded, so forecasts cannot be scored "
                  "right now. Please try again shortly.")
OPTION_VALUE = "recent_performance"
OPTION_LABEL = "Show recent forecast performance"


@pytest.fixture(scope="module")
def fv():
    from usgs_dashboard.utils import forecast_verification as fv
    return fv


@pytest.fixture(scope="module")
def off():
    return app_module.analysis_section(False)


@pytest.fixture(scope="module")
def on():
    return app_module.analysis_section(True)


@pytest.fixture(scope="module")
def tabs(on):
    found = h.of_type(on, dbc.Tabs)
    assert len(found) == 1, "analysis_section(True) must contain exactly one dbc.Tabs"
    return found[0]


def _tab(tabs, tab_id):
    hits = [t for t in h.of_type(tabs, dbc.Tab) if t.tab_id == tab_id]
    assert len(hits) == 1, f"expected exactly one tab with tab_id={tab_id!r}"
    return hits[0]


def _all_ids(node) -> list:
    return [c.id for c in h.walk(node) if isinstance(getattr(c, "id", None), str)]


def _option_values(checklist) -> list:
    return [o["value"] if isinstance(o, dict) else o for o in checklist.options]


# ===========================================================================
# VERIFICATION_MODEL_NAMES
# ===========================================================================

class TestDisplayNames:
    def test_constant_maps_the_three_model_keys_to_display_names(self):
        from usgs_dashboard.utils import config
        assert dict(config.VERIFICATION_MODEL_NAMES) == {
            "nwrfc": "NWRFC",
            "resid_cast": "ResidCast",
            "ecmwf_mamba": config.ENSEMBLE_MODEL_NAME,
        }

    def test_mamba_display_name_is_the_single_ensemble_name(self):
        from usgs_dashboard.utils import config
        assert config.VERIFICATION_MODEL_NAMES["ecmwf_mamba"] == config.ENSEMBLE_MODEL_NAME
        assert config.VERIFICATION_MODEL_NAMES["ecmwf_mamba"] == "ECMWF-Mamba Ensemble"

    def test_keys_are_in_the_documented_model_order(self):
        from usgs_dashboard.utils import config
        assert list(config.VERIFICATION_MODEL_NAMES) == ["nwrfc", "resid_cast", "ecmwf_mamba"]


# ===========================================================================
# analysis_section(False): today's components, no tabs
# ===========================================================================

class TestAnalysisSectionDisabled:
    def test_returns_a_list(self, off):
        assert isinstance(off, list) and off

    def test_r23_ids_are_exactly_todays(self, off):
        assert set(_all_ids(off)) == POR_IDS

    def test_no_id_is_duplicated(self, off):
        ids = _all_ids(off)
        assert len(ids) == len(set(ids))

    def test_no_tabs(self, off):
        assert h.of_type(off, dbc.Tabs) == []
        assert h.of_type(off, dbc.Tab) == []
        assert not (set(_all_ids(off)) & TAB_IDS)

    def test_component_types_are_unchanged(self, off):
        assert isinstance(h.find_by_id(off, "annual-summary-prompt-row"), html.Div)
        assert isinstance(h.find_by_id(off, "load-annual-summary-btn"), dbc.Button)
        assert isinstance(h.find_by_id(off, "loading-annual-summary"), dcc.Loading)
        assert isinstance(h.find_by_id(off, "annual-summary-container"), html.Div)
        assert isinstance(h.find_by_id(off, "loading-wyv"), dcc.Loading)
        assert isinstance(h.find_by_id(off, "wyv-section"), html.Div)
        assert isinstance(h.find_by_id(off, "wyv-mode"), dbc.RadioItems)
        assert isinstance(h.find_by_id(off, "wyv-unit"), dbc.RadioItems)
        assert isinstance(h.find_by_id(off, "wyv-graph"), dcc.Graph)

    def test_initial_state_is_unchanged(self, off):
        # As in app.py today: both blocks hidden until a station / the button.
        assert h.find_by_id(off, "annual-summary-prompt-row").style == {"display": "none"}
        assert h.find_by_id(off, "wyv-section").style == {"display": "none"}
        assert h.find_by_id(off, "load-annual-summary-btn").n_clicks == 0
        assert h.find_by_id(off, "wyv-mode").value == "cumulative"
        assert h.find_by_id(off, "wyv-unit").value == "kaf"
        assert _option_values(h.find_by_id(off, "wyv-mode")) == ["cumulative", "daily"]
        assert _option_values(h.find_by_id(off, "wyv-unit")) == ["kaf", "cfs-days"]

    def test_containers_keep_their_loading_wrappers(self, off):
        assert "annual-summary-container" in _all_ids(h.find_by_id(off, "loading-annual-summary"))
        assert "wyv-section" in _all_ids(h.find_by_id(off, "loading-wyv"))
        assert "wyv-graph" in _all_ids(h.find_by_id(off, "wyv-section"))

    def test_text_is_unchanged(self, off):
        text = h.tree_text(off)
        assert "Load period-of-record analysis" in text
        assert "Water Year Volume" in text
        assert "Forecast verification" not in text

    def test_each_call_builds_fresh_components(self):
        first, second = app_module.analysis_section(False), app_module.analysis_section(False)
        assert set(_all_ids(first)) == set(_all_ids(second))
        assert h.find_by_id(first, "wyv-graph") is not h.find_by_id(second, "wyv-graph")


# ===========================================================================
# analysis_section(True): two tabs
# ===========================================================================

class TestAnalysisSectionEnabled:
    def test_tabs_id_and_default_active_tab(self, tabs):
        assert tabs.id == "detail-analysis-tabs"
        assert tabs.active_tab == "tab-por"

    def test_r23_two_tabs_in_order_with_ids_and_labels(self, tabs):
        found = h.of_type(tabs, dbc.Tab)
        assert [(t.tab_id, t.label) for t in found] == [
            ("tab-por", "Period of record"),
            ("tab-verification", "Forecast verification"),
        ]

    def test_r23_first_tab_holds_the_same_period_of_record_components(self, tabs, off):
        por = _tab(tabs, "tab-por")
        assert set(_all_ids(por)) == POR_IDS
        assert set(_all_ids(por)) == set(_all_ids(off))

    def test_r23_period_of_record_components_keep_their_types_and_state(self, tabs):
        por = _tab(tabs, "tab-por")
        assert isinstance(h.find_by_id(por, "load-annual-summary-btn"), dbc.Button)
        assert isinstance(h.find_by_id(por, "wyv-graph"), dcc.Graph)
        assert h.find_by_id(por, "annual-summary-prompt-row").style == {"display": "none"}
        assert h.find_by_id(por, "wyv-section").style == {"display": "none"}
        assert "annual-summary-container" in _all_ids(h.find_by_id(por, "loading-annual-summary"))

    def test_second_tab_holds_only_the_verification_container(self, tabs):
        second = _tab(tabs, "tab-verification")
        ids = set(_all_ids(second))
        assert "verification-container" in ids
        assert not (ids & POR_IDS)
        assert isinstance(h.find_by_id(second, "verification-container"), html.Div)

    def test_verification_container_is_not_in_the_first_tab(self, tabs):
        assert "verification-container" not in _all_ids(_tab(tabs, "tab-por"))

    def test_verification_container_is_inside_a_loading(self, tabs):
        second = _tab(tabs, "tab-verification")
        loadings = [l for l in h.of_type(second, dcc.Loading)
                    if "verification-container" in _all_ids(l)]
        assert loadings, "verification-container must sit inside a dcc.Loading"

    def test_r23_verification_container_starts_empty(self, tabs):
        # Nothing for the tab exists until it is opened.
        container = h.find_by_id(tabs, "verification-container")
        assert not getattr(container, "children", None)
        assert h.of_type(container, dcc.Graph) == []

    def test_nothing_sits_outside_the_tabs(self, on, tabs):
        assert set(_all_ids(on)) == POR_IDS | TAB_IDS
        assert set(_all_ids(tabs)) == POR_IDS | TAB_IDS

    def test_no_id_is_duplicated(self, on):
        ids = _all_ids(on)
        assert len(ids) == len(set(ids))

    def test_enabled_adds_only_the_two_new_ids(self, on, off):
        assert set(_all_ids(on)) - set(_all_ids(off)) == TAB_IDS


# ===========================================================================
# the served layout
# ===========================================================================

class TestServedLayout:
    @pytest.fixture(scope="class")
    def layout(self):
        return _get_layout()

    @pytest.mark.parametrize("cid", sorted(POR_IDS))
    def test_r23_existing_id_still_present_exactly_once(self, layout, cid):
        # Holds today and must keep holding whichever way the flag is set.
        assert _all_ids(layout).count(cid) == 1

    def test_tabs_and_container_come_and_go_together(self, layout):
        ids = set(_all_ids(layout))
        assert ("detail-analysis-tabs" in ids) == ("verification-container" in ids)

    def test_layout_uses_analysis_section(self, layout):
        # The served block is one of the two documented shapes, nothing else.
        assert callable(app_module.analysis_section)
        ids = set(_all_ids(layout))
        if "detail-analysis-tabs" in ids:
            served = h.find_by_id(layout, "detail-analysis-tabs")
            assert set(_all_ids(served)) == POR_IDS | TAB_IDS
            assert served.active_tab == "tab-por"

    # SPEC QUESTION: 4c says `plot-options-checklist` gains "recent_performance"
    # "only when verification is enabled" but names no function that builds the
    # options and no switch a test can flip (the sidebar builders take no
    # argument). So, as elsewhere in this file, "verification is enabled" is
    # read off the served layout: it is enabled exactly when the tabs are
    # served. The flag-on tests skip when the tabs are absent and the flag-off
    # tests skip when they are present; run the file both ways.
    #
    # AMENDED R18 2026-12-26: the option was "offered but never preselected".
    # R18 / 4c now say it is selected by default whenever verification is
    # enabled, in both sidebars (default value
    # ["enable_zoom", "show_toolbar", "recent_performance"]), and that with
    # verification disabled it is not offered and the default stays
    # ["enable_zoom", "show_toolbar"]. This replaces
    # test_r18_recent_performance_is_never_selected_by_default and the
    # "not in value" half of test_r18_option_is_offered_exactly_when_the_tabs_are_shown.
    CHECKLIST_SOURCES = ["create_public_sidebar", "create_sidebar", "served_layout"]

    @staticmethod
    def _verification_enabled(layout) -> bool:
        return "detail-analysis-tabs" in set(_all_ids(layout))

    @staticmethod
    def _checklists(source, layout) -> list:
        """Every `plot-options-checklist` in a sidebar builder's output or the served layout."""
        tree = layout if source == "served_layout" else getattr(app_module, source)()
        found = [c for c in h.walk(tree) if getattr(c, "id", None) == "plot-options-checklist"]
        assert found, f"{source} must contain a plot-options-checklist"
        return found

    # AMENDED R18 2026-12-26
    @pytest.mark.parametrize("source", CHECKLIST_SOURCES)
    def test_r18_flag_on_recent_performance_is_selected_by_default(self, layout, source):
        if not self._verification_enabled(layout):
            pytest.skip("verification tabs are not in the served layout (feature disabled)")
        for checklist in self._checklists(source, layout):
            value = list(checklist.value or [])
            assert OPTION_VALUE in value
            assert "enable_zoom" in value and "show_toolbar" in value

    # AMENDED R18 2026-12-26
    @pytest.mark.parametrize("source", CHECKLIST_SOURCES)
    def test_r18_flag_on_default_value_is_exactly_the_documented_list(self, layout, source):
        if not self._verification_enabled(layout):
            pytest.skip("verification tabs are not in the served layout (feature disabled)")
        for checklist in self._checklists(source, layout):
            assert list(checklist.value) == ["enable_zoom", "show_toolbar", OPTION_VALUE]

    # AMENDED R18 2026-12-26
    @pytest.mark.parametrize("source", CHECKLIST_SOURCES)
    def test_r18_flag_on_option_is_offered(self, layout, source):
        if not self._verification_enabled(layout):
            pytest.skip("verification tabs are not in the served layout (feature disabled)")
        for checklist in self._checklists(source, layout):
            assert _option_values(checklist).count(OPTION_VALUE) == 1

    # AMENDED R18 2026-12-26
    @pytest.mark.parametrize("source", CHECKLIST_SOURCES)
    def test_r18_flag_off_option_is_neither_offered_nor_selected(self, layout, source):
        if self._verification_enabled(layout):
            pytest.skip("verification tabs are in the served layout (feature enabled)")
        for checklist in self._checklists(source, layout):
            assert OPTION_VALUE not in _option_values(checklist)
            assert OPTION_VALUE not in (checklist.value or [])

    # AMENDED R18 2026-12-26
    @pytest.mark.parametrize("source", CHECKLIST_SOURCES)
    def test_r18_flag_off_default_value_is_exactly_zoom_and_toolbar(self, layout, source):
        if self._verification_enabled(layout):
            pytest.skip("verification tabs are in the served layout (feature enabled)")
        for checklist in self._checklists(source, layout):
            assert list(checklist.value) == ["enable_zoom", "show_toolbar"]

    # AMENDED R18 2026-12-26: holds whichever way the flag is set.
    @pytest.mark.parametrize("source", CHECKLIST_SOURCES)
    def test_r18_default_value_only_contains_offered_options(self, layout, source):
        for checklist in self._checklists(source, layout):
            value = list(checklist.value or [])
            assert set(value) <= set(_option_values(checklist))
            assert len(value) == len(set(value)), "no option is selected twice"

    # AMENDED R18 2026-12-26: selection and offering go together, either way.
    @pytest.mark.parametrize("source", CHECKLIST_SOURCES)
    def test_r18_option_is_selected_exactly_when_verification_is_enabled(self, layout, source):
        enabled = self._verification_enabled(layout)
        for checklist in self._checklists(source, layout):
            assert (OPTION_VALUE in (checklist.value or [])) == enabled

    # Kept from the pre-amendment test: the three long-standing options stay offered.
    @pytest.mark.parametrize("builder", ["create_public_sidebar", "create_sidebar"])
    def test_r18_existing_plot_options_are_still_offered(self, builder):
        checklist = h.find_by_id(getattr(app_module, builder)(), "plot-options-checklist")
        assert checklist is not None
        assert {"enable_zoom", "responsive", "show_toolbar"} <= set(_option_values(checklist))

    @pytest.mark.parametrize("builder", ["create_public_sidebar", "create_sidebar"])
    def test_r18_option_label_when_present(self, builder):
        checklist = h.find_by_id(getattr(app_module, builder)(), "plot-options-checklist")
        labels = {o["value"]: o["label"] for o in checklist.options if isinstance(o, dict)}
        if OPTION_VALUE in labels:
            assert labels[OPTION_VALUE] == OPTION_LABEL

    # AMENDED R18 2026-12-26: the "never in the default value" assertion is gone
    # (see the flag-on / flag-off tests above); the offering rule is unchanged
    # and now covers both sidebars as well as the served layout.
    @pytest.mark.parametrize("source", CHECKLIST_SOURCES)
    def test_r18_option_is_offered_exactly_when_the_tabs_are_shown(self, layout, source):
        enabled = self._verification_enabled(layout)
        for checklist in self._checklists(source, layout):
            assert (OPTION_VALUE in _option_values(checklist)) == enabled


# ===========================================================================
# render_verification callback
# ===========================================================================

def _mock_dm(result=None):
    dm = MagicMock()
    dm.get_recent_verification.return_value = (
        {"status": "no_observations"} if result is None else result)
    return dm


def _called_site(dm):
    call = dm.get_recent_verification.call_args
    return call.args[0] if call.args else call.kwargs.get("site_id")


class TestRenderVerificationRegistration:
    # SPEC QUESTION: 4c does not say whether the callback is registered when
    # verification is disabled. Its ids (`detail-analysis-tabs`,
    # `verification-container`) are absent from the layout then, and the
    # existing guard tests/test_layout_ids.py::
    # test_no_new_callback_ids_missing_from_layout fails for any registered
    # callback whose ids are not in the layout. So registration is only
    # asserted when the served layout has the tabs; with the flag off these
    # four tests skip rather than contradict that guard. How "enabled" is
    # decided at import time (USE_RECENT_VERIFICATION?) is also unspecified.
    @pytest.fixture(autouse=True)
    def _only_when_tabs_are_served(self):
        if "detail-analysis-tabs" not in set(_all_ids(_get_layout())):
            pytest.skip("verification tabs are not in the served layout (feature disabled)")

    def _spec(self):
        hits = [(key, spec) for key, spec in app_module.app.callback_map.items()
                if "verification-container" in _split_output_key(key)]
        assert len(hits) == 1, "exactly one callback writes verification-container"
        return hits[0]

    def test_callback_writes_verification_container_children(self):
        key, _ = self._spec()
        assert key.strip(".") == "verification-container.children"

    def test_r23_the_tab_selection_drives_the_callback(self):
        _, spec = self._spec()
        inputs = {(i["id"], i["property"]) for i in spec.get("inputs", [])}
        assert ("detail-analysis-tabs", "active_tab") in inputs

    def test_callback_reads_gauge_unit_and_theme(self):
        _, spec = self._spec()
        used = {i["id"] for i in spec.get("inputs", [])} | {i["id"] for i in spec.get("state", [])}
        assert {"detail-analysis-tabs", "selected-gauge-store",
                "flow-unit-store", "dark-mode-store"} <= used

    def test_callback_takes_the_four_documented_arguments(self):
        _, spec = self._spec()
        assert len(spec.get("inputs", [])) + len(spec.get("state", [])) == 4


class TestRenderVerificationLazy:
    @pytest.mark.parametrize("active_tab", ["tab-por", None, "", "tab-other"])
    def test_r23_prevent_update_and_no_fetch_unless_the_tab_is_active(self, active_tab):
        dm = _mock_dm()
        with patch("app.data_manager", dm):
            with pytest.raises(PreventUpdate):
                app_module.render_verification(active_tab, "12108500", "cfs", False)
        dm.get_recent_verification.assert_not_called()

    @pytest.mark.parametrize("gauge", [None, ""])
    def test_r23_prevent_update_and_no_fetch_without_a_gauge(self, gauge):
        dm = _mock_dm()
        with patch("app.data_manager", dm):
            with pytest.raises(PreventUpdate):
                app_module.render_verification("tab-verification", gauge, "cfs", False)
        dm.get_recent_verification.assert_not_called()

    def test_r23_nothing_at_all_is_fetched_before_the_tab_is_opened(self):
        dm = _mock_dm()
        with patch("app.data_manager", dm):
            with pytest.raises(PreventUpdate):
                app_module.render_verification("tab-por", "12108500", "cfs", False)
        assert dm.method_calls == [], "no data_manager method may run for a closed tab"

    def test_r23_no_fetch_when_neither_condition_holds(self):
        dm = _mock_dm()
        with patch("app.data_manager", dm):
            with pytest.raises(PreventUpdate):
                app_module.render_verification(None, None, None, None)
        dm.get_recent_verification.assert_not_called()


class TestRenderVerificationActive:
    def test_fetches_once_for_the_selected_gauge(self):
        dm = _mock_dm()
        with patch("app.data_manager", dm):
            app_module.render_verification("tab-verification", "12108500", "cfs", False)
        assert dm.get_recent_verification.call_count == 1
        assert _called_site(dm) == "12108500"

    def test_r25_returns_the_panel_for_a_no_observations_result(self):
        dm = _mock_dm({"status": "no_observations"})
        with patch("app.data_manager", dm):
            out = app_module.render_verification("tab-verification", "12108500", "cfs", False)
        assert h.tree_text(out) == NO_OBS_MESSAGE
        assert len(h.of_type(out, dbc.Alert)) == 1

    def test_disabled_result_renders_nothing(self):
        dm = _mock_dm({"status": "disabled"})
        with patch("app.data_manager", dm):
            out = app_module.render_verification("tab-verification", "12108500", "cfs", False)
        assert out == []
        assert dm.get_recent_verification.call_count == 1

    def test_returns_the_full_panel_for_an_ok_result(self, fv):
        result = h.make_result(fv, h.three_model_pairs())
        dm = _mock_dm(result)
        with patch("app.data_manager", dm):
            out = app_module.render_verification("tab-verification", "12027500", "cfs", False)
        assert dm.get_recent_verification.call_count == 1
        assert _called_site(dm) == "12027500"
        ids = h.tree_ids(out)
        # AMENDED 4e 2026-12-27: the lead-bars id is a dict (B6).
        for cid in ("verification-scorecard", h.id_key(h.LEAD_BARS_ID),
                    "verification-error-grid", "verification-coverage"):
            assert cid in ids
        assert "Observations are provisional" in h.tree_text(out)

    @pytest.mark.parametrize("flow_unit,title", [("cfs", "MAE (cfs)"), ("cms", "MAE (m³/s)")])
    @pytest.mark.parametrize("dark_mode", [False, True])
    def test_flow_unit_reaches_the_panel(self, fv, flow_unit, title, dark_mode):
        dm = _mock_dm(h.make_result(fv, h.three_model_pairs()))
        with patch("app.data_manager", dm):
            out = app_module.render_verification("tab-verification", "12027500",
                                                 flow_unit, dark_mode)
        # AMENDED 4e 2026-12-27: dict id (B6).
        fig = go.Figure(h.find_by_id(out, h.LEAD_BARS_ID).figure)
        titles = {(fig.layout[k].title.text or "") for k in fig.layout
                  if k.startswith("yaxis") and fig.layout[k].title}
        assert title in titles

    def test_missing_flow_unit_falls_back_to_cfs(self, fv):
        # The unit store can be None before the first toggle; the other
        # callbacks in app.py treat that as cfs (`flow_unit or 'cfs'`).
        dm = _mock_dm(h.make_result(fv, h.three_model_pairs()))
        with patch("app.data_manager", dm):
            out = app_module.render_verification("tab-verification", "12027500", None, None)
        # AMENDED 4e 2026-12-27: dict id (B6).
        fig = go.Figure(h.find_by_id(out, h.LEAD_BARS_ID).figure)
        titles = {(fig.layout[k].title.text or "") for k in fig.layout
                  if k.startswith("yaxis") and fig.layout[k].title}
        assert "MAE (cfs)" in titles

    def test_each_render_asks_the_data_layer_again(self):
        # Caching is the data layer's job (R26); the callback holds no state.
        dm = _mock_dm()
        with patch("app.data_manager", dm):
            app_module.render_verification("tab-verification", "12108500", "cfs", False)
            app_module.render_verification("tab-verification", "12113150", "cfs", False)
        assert dm.get_recent_verification.call_count == 2
        assert _called_site(dm) == "12113150"

    def test_fetches_nothing_but_the_verification_result(self):
        dm = _mock_dm()
        with patch("app.data_manager", dm):
            app_module.render_verification("tab-verification", "12108500", "cfs", False)
        assert {call[0] for call in dm.method_calls} == {"get_recent_verification"}
