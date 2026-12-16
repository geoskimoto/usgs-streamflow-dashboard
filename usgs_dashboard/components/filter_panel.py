"""
Simplified Filter Panel for USGS Dashboard

Provides clean, reliable filtering based on available data fields.
"""

import dash_bootstrap_components as dbc
from dash import html, dcc

from ..utils.config import ENSEMBLE_MODEL_NAME


class SimplifiedFilterPanel:
    """Simplified, reliable filtering component for USGS dashboard."""
    
    def __init__(self):
        pass
    
    @staticmethod
    def _section(title: str, *children) -> html.Section:
        """One flat rail section: small uppercase heading, then its controls."""
        return html.Section(
            [html.H3(title, className="rail-heading"), *children],
            className="rail-section",
        )

    @staticmethod
    def _model_note(name: str, *body) -> html.Details:
        """A collapsed description of one forecast source.

        ``Details``/``Summary`` is the collapsible the detail panel already uses
        for "Station information", so this introduces no second pattern and no
        callback: the browser does the toggling.

        Collapsed by default. The rail is navigation; three paragraphs of prose
        expanded would push the filters below the fold.
        """
        return html.Details(
            [html.Summary(f"About {name}", className="rail-note-summary"), *body],
            className="rail-note",
        )

    def create_filter_panel(self, legend=None) -> html.Div:
        """Create the filter rail: flat sections, no card stack. All control ids are unchanged.

        `legend` is an optional section placed directly under Results (the map legend).
        """

        results = self._section(
            "Results",
            html.Strong(id="results-count", children="Loading...", className="rail-results"),
            html.Div(id="filter-summary", className="rail-hint"),
            html.Small(id="filter-summary-text", className="rail-hint d-block"),
        )

        search = self._section(
            "Find a gauge",
            dbc.InputGroup([
                dcc.Input(
                    id="search-input",
                    type="text",
                    placeholder="Site ID or station name",
                    className="form-control",
                ),
                dbc.Button("\u00d7", id="clear-search", color="outline-secondary", size="sm",
                           title="Clear search", className="rail-clear"),
            ]),
        )

        # Real-time Data Filter - TEMPORARILY HIDDEN
        # Real-time data ingestion is not yet wired up. The toggle and its info
        # element stay in the tree (hidden) so the Dash callbacks wired to
        # `realtime-filter` / `realtime-filter-info` keep resolving. Remove the
        # display:none wrapper to re-enable the UI.
        realtime = html.Div([
            html.Label("Real-time data", className="rail-label"),
            dbc.Switch(
                id="realtime-filter",
                label="Show only stations with real-time data",
                value=False,
            ),
            html.Small(
                id="realtime-filter-info",
                className="rail-hint d-block",
                children="Stations with enhanced visualizations (15-min data overlays)",
            ),
        ], style={'display': 'none'})

        forecasts = self._section(
            "Forecasts",
            dbc.Switch(
                id="forecast-filter",
                label="NWRFC forecast stations",
                value=False,
            ),
            html.Small(
                id="forecast-filter-info",
                className="rail-hint d-block",
                children="Stations with NWRFC river forecast model assignments (~292)",
            ),
            self._model_note(
                "NWRFC",
                html.P(
                    "The official river forecast for this gauge from NOAA's "
                    "Northwest River Forecast Center, read from StreamFlow "
                    "DataOps: 6-hourly discharge out to about eight days.",
                    className="rail-note-body",
                ),
                html.P(
                    "It is a single deterministic CHPS run, so it carries no "
                    "uncertainty band — one line, not a range.",
                    className="rail-note-body",
                ),
                html.P(
                    "Careful: one upstream pull a day refreshes it, at 02:30 "
                    "PST, which runs before that morning's NWRFC issuance — "
                    "so the newest run here is normally the previous Pacific "
                    "day's. Every trace is labelled with its issue date; read it.",
                    className="rail-note-body rail-note-caveat",
                ),
            ),
            dbc.Switch(
                id="resid-cast-filter",
                label="ResidCast-corrected stations",
                value=False,
            ),
            html.Small(
                className="rail-hint d-block",
                children="Served a bias-corrected ResidCast forecast (~215)",
            ),
            self._model_note(
                "ResidCast",
                html.P(
                    "A machine-learning correction of the NWRFC/CHPS forecast "
                    "for lead days 0–8, served for roughly 250 gauges in "
                    "Washington, Oregon, Idaho, Montana, Wyoming and Nevada.",
                    className="rail-note-body",
                ),
                html.P(
                    "For each gauge and lead group it learns that forecast's "
                    "systematic error, then applies whichever correction a "
                    "walk-forward cross-validation picked — damped toward "
                    "CHPS, or keeping CHPS where no correction earned its place.",
                    className="rail-note-body",
                ),
                html.P(
                    "Careful: it corrects the NWRFC run rather than replacing "
                    "it, so it inherits that run's weather and its issue time. "
                    "Its measured skill is a median improvement across gauges, "
                    "not a guarantee at any one of them.",
                    className="rail-note-body rail-note-caveat",
                ),
            ),
            # Replaces the EA-LSTM toggle (37 CAMELS-overlap stations read from
            # config/resid_cast_stations.json, which in production has zero
            # ealstm_available entries and so emptied the map). This layer's
            # available set comes from the API.
            dbc.Switch(
                id="product-a-filter",
                label=f"{ENSEMBLE_MODEL_NAME} stations",
                value=False,
            ),
            html.Small(
                className="rail-hint d-block",
                children=(
                    f"Basins with a current 14-day {ENSEMBLE_MODEL_NAME} "
                    "forecast (512 basins, 69 of them in BC)"
                ),
            ),
            self._model_note(
                ENSEMBLE_MODEL_NAME,
                html.P(
                    "Daily mean flow for the next 14 days across 512 basins, "
                    "69 of them in British Columbia, published as five "
                    "quantiles (5th, 25th, 50th, 75th, 95th) alongside the mean.",
                    className="rail-note-body",
                ),
                html.P(
                    "It is driven by ECMWF's 00Z open-data ensemble weather "
                    "forcing through a Mamba sequence model trained on the "
                    "Caravan dataset. It is a complete model: it does not "
                    "correct another forecast.",
                    className="rail-note-body",
                ),
                html.P(
                    "Careful: the fan is a quantile band, not a spread of "
                    "ensemble members. Any member count you see describes the "
                    "weather forcing, not the forecast.",
                    className="rail-note-body rail-note-caveat",
                ),
                # Filled by app.update_ensemble_model_caveat from the read API's
                # own self-describing fields, so the rail cannot say something
                # the service does not. Empty until that callback runs, and
                # explicit about it when the service reports nothing.
                html.Div(id="ensemble-model-caveat", className="rail-note-source"),
            ),
        )

        status = self._section(
            "Station status",
            dbc.RadioItems(
                id="station-status-filter",
                options=[
                    {"label": "All", "value": "all"},
                    {"label": "Active", "value": "active"},
                    {"label": "Inactive", "value": "inactive"},
                ],
                value="active",
                className="btn-group rail-segmented",
                inputClassName="btn-check",
                labelClassName="btn btn-outline-secondary btn-sm",
                labelCheckedClassName="active",
            ),
            html.Small(
                id="station-status-info",
                className="rail-hint d-block",
                children="Active = has discharge data in the last 6 months",
            ),
        )

        units = self._section(
            "Flow units",
            dbc.RadioItems(
                id="flow-unit-toggle",
                options=[
                    {"label": "cfs", "value": "cfs"},
                    {"label": "m³/s (cms)", "value": "cms"},
                ],
                value="cfs",
                className="btn-group rail-segmented",
                inputClassName="btn-check",
                labelClassName="btn btn-outline-secondary btn-sm",
                labelCheckedClassName="active",
            ),
            html.Small(
                className="rail-hint d-block",
                children="Applies to all plots. Canadian (BC) stations report m³/s natively.",
            ),
        )

        region = self._section(
            "States and provinces",
            dbc.Checklist(
                id="state-filter",
                options=[],  # Populated dynamically
                value=["OR", "WA", "ID", "MT", "NV", "BC"],
                className="rail-checklist",
            ),
        )

        drainage = self._section(
            "Drainage area (sq mi)",
            html.Div(id="drainage-area-display", className="rail-hint mb-2"),
            dcc.RangeSlider(
                id="drainage-area-filter",
                min=0, max=90000, step=1000,
                value=[0, 90000],
                marks={
                    0: {'label': '0', 'style': {'fontSize': '10px'}},
                    10000: {'label': '10K', 'style': {'fontSize': '10px'}},
                    25000: {'label': '25K', 'style': {'fontSize': '10px'}},
                    50000: {'label': '50K', 'style': {'fontSize': '10px'}},
                    90000: {'label': '90K', 'style': {'fontSize': '10px'}},
                },
                tooltip={"placement": "bottom", "always_visible": True},
            ),
        )

        watershed = self._section(
            "Watershed",
            html.Label("River basin", className="rail-label"),
            dcc.Dropdown(
                id="basin-filter",
                options=[],  # Populated from data
                value=[],
                multi=True,
                placeholder="Select basins (optional)",
                className="mb-3",
            ),
            html.Label("HUC code", className="rail-label"),
            dcc.Dropdown(
                id="huc-filter",
                options=[],  # Populated from data
                value=[],
                multi=True,
                placeholder="Select HUC codes (optional)",
            ),
        )

        return html.Div(
            [results, *([legend] if legend is not None else []), search, realtime, forecasts, status, units, region, drainage, watershed],
            className="filter-rail",
        )

    def create_filter_status_bar(self) -> html.Div:
        """Create a compact status bar showing current filters."""
        return html.Div([
            html.Strong(id="results-count", children="Loading..."),
            html.Span(" | ", className="mx-2 text-muted"),
            html.Span(id="filter-status-text", className="small text-muted")
        ], className="mb-2")


# Create global instance
filter_component = SimplifiedFilterPanel()
