"""
USGS Streamflow Dashboard

Interactive web dashboard for exploring USGS streamflow gauges 
in the Pacific Northwest (Oregon, Washington, Idaho).
"""

import dash
from dash import dcc, html, Input, Output, State, callback_context, no_update, ALL, MATCH
import dash_bootstrap_components as dbc
import plotly.graph_objects as go
import pandas as pd
import numpy as np
from datetime import date, datetime, timedelta
import warnings
warnings.filterwarnings('ignore')

import flask
import logging
import os
import threading

logger = logging.getLogger(__name__)

# Import dashboard components
from usgs_dashboard.data.data_manager import get_data_manager
from usgs_dashboard.data import plot_cache_manager
from usgs_dashboard.components.map_component import get_map_component
from usgs_dashboard.components.viz_manager import get_visualization_manager
from usgs_dashboard.components.filter_panel import SimplifiedFilterPanel
from usgs_dashboard.components.flood_panel import build_flood_panel
from usgs_dashboard.utils.station_url import station_path, parse_station_site_id, is_station_page
from usgs_dashboard.utils.flood_status import display_class, is_flooding, status_note
from usgs_dashboard.utils.config import (
    APP_TITLE, FLOOD_DISCLAIMER, APP_DESCRIPTION, GAUGE_COLORS,
    TARGET_STATES, DEFAULT_ZOOM_LEVEL, SUBSET_CONFIG, ENSEMBLE_MODEL_NAME
)

# Initialize components
data_manager = get_data_manager()
# Recent forecast verification (experimental): decided once, at import.
VERIFICATION_ENABLED = data_manager.recent_verification_enabled()
map_component = get_map_component()
viz_manager = get_visualization_manager()
filter_panel = SimplifiedFilterPanel()
from usgs_dashboard.utils import plot_theme

# Start percentile background refresh thread (fetches from StreamflowOps every 30 min)
data_manager.start_percentile_background_refresh(interval_seconds=1800)

# NOAA flood categories for the map's flood mode (one request every 15 min)
data_manager.start_flood_background_refresh(interval_seconds=900)

# Pre-warm station cache in background so first user request hits cache, not cold API
def _prefetch_stations():
    try:
        data_manager.load_regional_gauges()
    except Exception as e:
        logger.error(f"Station prefetch failed: {e}", exc_info=True)

threading.Thread(target=_prefetch_stations, daemon=True, name="station-prefetch").start()

# Initialize Dash app
app = dash.Dash(
    __name__,
    external_stylesheets=[dbc.themes.BOOTSTRAP],
    title=APP_TITLE,
    update_title='Loading...',
    suppress_callback_exceptions=True,
    meta_tags=[
        {"name": "viewport", "content": "width=device-width, initial-scale=1, shrink-to-fit=no"}
    ]
)

# Serve pre-generated hover PNG thumbnails
import re as _re
from usgs_dashboard.data import png_cache_manager as _png_cache_mgr

@app.server.route("/plot-png/<site_id>")
def serve_plot_png(site_id):
    """Serve a pre-generated hover PNG for the given site."""
    if not _re.match(r'^[A-Za-z0-9_\-]+$', site_id):
        return flask.abort(400)
    png_path = _png_cache_mgr.get_path(site_id)
    if not png_path.is_file():
        return flask.abort(404)
    return flask.send_file(str(png_path), mimetype="image/png")

# Page template. All styling lives in assets/theme.css (tokens, light/dark) and assets/spinner.css.
app.index_string = '''
<!DOCTYPE html>
<html>
    <head>
        {%metas%}
        <title>{%title%}</title>
        {%favicon%}
        {%css%}
        <link rel="preconnect" href="https://fonts.googleapis.com">
        <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
        <link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Fira+Code:wght@400;500&family=Fira+Sans:wght@400;500;600&display=swap">
    </head>
    <body>
        {%app_entry%}
        <footer>
            {%config%}
            {%scripts%}
            {%renderer%}
        </footer>
    </body>
</html>
'''

# Expose the server for gunicorn
server = app.server

server.secret_key = os.environ.get('SECRET_KEY', 'dev-secret-change-in-production')
from streamflows_auth import protect_app
protect_app(server, "streamflow")

# Global variables
gauges_df = pd.DataFrame()
selected_gauge_id = None


def _icon(name: str) -> html.Span:
    """CSS-mask icon (see .ui-icon-* in assets/theme.css); inherits the text color."""
    return html.Span(className=f"ui-icon ui-icon-{name}", **{"aria-hidden": "true"})


def _period_of_record_block():
    """The period-of-record prompt, its lazy container and the water-year-volume card."""
    return [
        # Period-of-record prompt (hidden until a station is selected)
        html.Div(
            id="annual-summary-prompt-row",
            style={"display": "none"},
            children=[
                html.Div([
                    html.P(
                        "Annual Summary and Flow Duration Curve use the full "
                        "period of record and may take a moment to load.",
                        className="rail-hint mb-2",
                    ),
                    dbc.Button(
                        "Load period-of-record analysis",
                        id="load-annual-summary-btn",
                        color="primary",
                        outline=True,
                        size="sm",
                        n_clicks=0,
                    ),
                ], className="detail-prompt"),
            ],
        ),
        dcc.Loading(
            id="loading-annual-summary",
            type="default",
            custom_spinner=html.Div(
                className="hydro-loading-wrapper",
                children=[
                    html.Div(
                        className="hydro-wave-container",
                        children=[html.Div(className="hydro-wave-bar") for _ in range(7)],
                    ),
                    html.Div("Loading period-of-record analysis…", className="hydro-loading-label"),
                ],
            ),
            children=[
                html.Div(id="annual-summary-container")
            ]
        ),
        # Water Year Volume (observed): shown with the other period-of-record cards
        dcc.Loading(
            id="loading-wyv",
            type="default",
            custom_spinner=html.Div(
                className="hydro-loading-wrapper",
                children=[
                    html.Div(
                        className="hydro-wave-container",
                        children=[html.Div(className="hydro-wave-bar") for _ in range(7)],
                    ),
                    html.Div("Loading water year volume…", className="hydro-loading-label"),
                ],
            ),
            children=[
                html.Div(
                    id="wyv-section",
                    style={"display": "none"},
                    children=[
                        dbc.Card([
                            dbc.CardHeader(html.Div(
                                "Water Year Volume", id="wyv-title",
                                style={'fontWeight': 'bold'})),
                            dbc.CardBody([
                                html.Div([
                                    dbc.RadioItems(
                                        id="wyv-mode",
                                        options=[
                                            {"label": "Cumulative", "value": "cumulative"},
                                            {"label": "Daily", "value": "daily"},
                                        ],
                                        value="cumulative",
                                        className="btn-group rail-segmented",
                                        inputClassName="btn-check",
                                        labelClassName="btn btn-outline-secondary btn-sm",
                                        labelCheckedClassName="active",
                                    ),
                                    dbc.RadioItems(
                                        id="wyv-unit",
                                        options=[
                                            {"label": "kaf", "value": "kaf"},
                                            {"label": "cfs-days", "value": "cfs-days"},
                                        ],
                                        value="kaf",
                                        className="btn-group rail-segmented",
                                        inputClassName="btn-check",
                                        labelClassName="btn btn-outline-secondary btn-sm",
                                        labelCheckedClassName="active",
                                    ),
                                ], className="d-flex gap-2 mb-2"),
                                dcc.Graph(id="wyv-graph", config={"displaylogo": False}),
                            ]),
                        ], className="mb-3"),
                    ],
                ),
            ],
        ),
    ]


def analysis_section(verification_enabled: bool):
    """The detail-panel analysis block below the water-year plot.

    Disabled: exactly the period-of-record components, as before. Enabled: the
    same components inside a "Period of record" tab, beside a lazily filled
    "Forecast verification" tab (nothing is fetched until it is opened).
    """
    if not verification_enabled:
        return _period_of_record_block()
    return [dbc.Tabs(
        id="detail-analysis-tabs",
        active_tab="tab-por",
        className="detail-analysis-tabs",
        children=[
            dbc.Tab(_period_of_record_block(), tab_id="tab-por", label="Period of record"),
            dbc.Tab(
                dcc.Loading(   # no id: the tab adds exactly two ids to the layout
                    type="default",
                    custom_spinner=html.Div(
                        className="hydro-loading-wrapper",
                        children=[
                            html.Div(
                                className="hydro-wave-container",
                                children=[html.Div(className="hydro-wave-bar") for _ in range(7)],
                            ),
                            html.Div("Scoring recent forecasts…", className="hydro-loading-label"),
                        ],
                    ),
                    children=[html.Div(id="verification-container")],
                ),
                tab_id="tab-verification", label="Forecast verification",
            ),
        ],
    )]


def _plot_option_items(labels):
    """Plot-option checklist entries; the recent-performance overlay only when enabled."""
    options = [
        {"label": labels[0], "value": "enable_zoom"},
        {"label": labels[1], "value": "responsive"},
        {"label": labels[2], "value": "show_toolbar"},
    ]
    if VERIFICATION_ENABLED:
        options.append({"label": "Show recent forecast performance", "value": "recent_performance"})
    return options


def _plot_option_defaults():
    """Default checklist selection; the recent-performance overlay is on when enabled (R18)."""
    defaults = ["enable_zoom", "show_toolbar"]
    if VERIFICATION_ENABLED:
        defaults.append("recent_performance")
    return defaults


def _flood_levels_option(label_class=""):
    """Switch for the flood level lines. Apart from the plot options, whose default list is fixed."""
    return dbc.Checklist(
        id="flood-levels-option",
        options=[{"label": "Show flood levels", "value": "show"}],
        value=["show"],
        className=label_class,
    )


def create_header():
    """Slim sticky top bar: brand, view switch, flow-date picker, filter and theme toggles.

    Every control keeps the id it had before the redesign; callbacks are unchanged.
    """
    title, _, region = APP_TITLE.partition(" - ")
    return html.Header(id="site-header", className="topbar", children=[
        html.Div(className="topbar-brand", children=[
            _icon("waves"),
            html.Span(title, className="topbar-title"),
            html.Span(region, className="topbar-sub d-none d-xl-inline"),
        ]),
        dbc.Button("Hide filters", id="sidebar-toggle-btn", color="outline-secondary", size="sm",
                   className="d-none d-lg-inline-block topbar-filters-btn"),
        dbc.ButtonGroup([
            dbc.Button("Dashboard", id="show-dashboard-btn", color="outline-secondary", size="sm"),
            dbc.Button("Admin", id="show-admin-btn", color="outline-secondary", size="sm"),
        ], className="topbar-nav"),
        html.Div(className="topbar-spacer"),
        html.Div(className="topbar-date", children=[
            html.Small("Flow conditions for", className="topbar-date-label d-none d-lg-inline"),
            dbc.Button("\u2212", id="prev-date-btn", color="outline-secondary", size="sm",
                       title="Previous day", className="topbar-step"),
            dbc.Input(type="date", id="percentile-date-picker", size="sm", className="topbar-date-input"),
            dbc.Button("+", id="next-date-btn", color="outline-secondary", size="sm",
                       title="Next day", className="topbar-step"),
            html.Small(id="percentile-source-label", children="Observed conditions",
                       className="topbar-date-source d-none d-xl-inline"),
        ]),
        dbc.Button("Filters", id="mobile-sidebar-btn", color="outline-primary", size="sm",
                   className="d-lg-none", n_clicks=0),
        dbc.Button("Dark Mode", id="dark-mode-btn", color="outline-secondary", size="sm"),
    ])


def create_sidebar():
    """Create the sidebar with simplified filtering and controls."""
    return dbc.Col([
        # Simplified Filter Panel
        filter_panel.create_filter_panel(),
        
        html.Br(),
        
        # Dashboard Controls
        dbc.Card([
            dbc.CardHeader(html.H5("⚙️ Dashboard Controls", className="mb-0")),
            dbc.CardBody([
                # Map controls
                html.H6("Map Settings", className="text-muted mb-2"),
                
                dbc.Label("Map Style:"),
                dcc.Dropdown(
                    id="map-style-dropdown",
                    options=[
                        {"label": "🏞️ USGS National Map", "value": "usgs-national"},
                        {"label": "🏔️ Stamen Terrain", "value": "stamen-terrain"},
                        {"label": "🌍 National Geographic", "value": "natgeo"},
                        {"label": "🛰️ Satellite", "value": "esri-satellite"},
                    ],
                    value="usgs-national",  # Set USGS National Map as default
                    className="mb-3"
                ),
                
                dbc.Label("Watershed Boundaries:"),
                dbc.Checklist(
                    id="basin-boundaries-checklist",
                    options=[
                        {"label": " Major Basins (HUC2)", "value": "huc2"},
                        {"label": " Sub-Regions (HUC4)", "value": "huc4"},
                        {"label": " Accounting Units (HUC6)", "value": "huc6"},
                        {"label": " Sub-Basins (HUC8)", "value": "huc8"}
                    ],
                    value=["huc2", "huc4"],  # Show HUC2 and HUC4 by default
                    inline=False,
                    className="mb-2"
                ),
                html.P("Display watershed boundaries on the map", 
                      className="small text-muted mb-3"),
                
                html.Hr(),
                
                # Visualization controls
                html.H6("Visualization Controls", className="text-muted mb-2"),
                
                dbc.Label("Years to Highlight:"),
                dbc.Input(
                    id="highlight-years-input",
                    type="text",
                    placeholder="e.g., 2025, 2024, 2023",
                    className="mb-2"
                ),
                html.P("Highlight specific years in charts (comma-separated)", 
                      className="small text-muted mb-3"),
                
                html.Hr(),
                
                # Plot size controls
                html.H6("Plot Size Controls", className="text-muted mb-2"),
                
                dbc.Label("Map Height:"),
                dcc.Dropdown(
                    id="map-height-dropdown",
                    options=[
                        {"label": "📱 Compact (500px)", "value": 500},
                        {"label": "📊 Standard (700px)", "value": 700},
                        {"label": "🖥️ Large (900px)", "value": 900},
                        {"label": "📺 Extra Large (1200px)", "value": 1200},
                    ],
                    value=700,  # Default current size
                    className="mb-3"
                ),
                
                dbc.Label("Chart Height:"),
                dcc.Dropdown(
                    id="chart-height-dropdown",
                    options=[
                        {"label": "📱 Compact (400px)", "value": 400},
                        {"label": "📊 Standard (500px)", "value": 500},
                        {"label": "🖥️ Large (600px)", "value": 600},
                        {"label": "📺 Extra Large (800px)", "value": 800},
                    ],
                    value=600,
                    className="mb-3"
                ),

                dbc.Label("Additional Options:"),
                dbc.Checklist(
                    id="plot-options-checklist",
                    options=_plot_option_items(
                        ["🔍 Enable plot zoom & pan", "📱 Responsive sizing", "🖼️ Show plot toolbar"]),
                    value=_plot_option_defaults(),
                ),
                _flood_levels_option("mb-3"),
            ])
        ], className="mb-3"),

        # Gauge information card
        dbc.Card([
            dbc.CardHeader(html.H5("📍 Selected Gauge", className="mb-0")),
            dbc.CardBody([
                html.Div(id="gauge-info-content", children=[
                    html.P("Select a gauge on the map to view details.",
                          className="text-muted")
                ])
            ])
        ], className="mb-3"),

    ])  # Removed fixed width - now controlled by parent column


def _segmented(component_id, options, value):
    """Two-way switch in the filter rail's style."""
    return dbc.RadioItems(
        id=component_id,
        options=[{"label": label, "value": key} for key, label in options],
        value=value,
        className="btn-group rail-segmented",
        inputClassName="btn-check",
        labelClassName="btn btn-outline-secondary btn-sm",
        labelCheckedClassName="active",
    )


def _map_color_controls():
    """Switch between flow-vs-normal and NOAA flood colors, with the flood-only options."""
    return [
        html.Label("Color gauges by", className="rail-label"),
        _segmented("map-color-mode", [("percentile", "Flow vs normal"), ("flood", "Flood status")],
                   "percentile"),
        html.Div(id="flood-controls", className="flood-controls", style={"display": "none"}, children=[
            _segmented("flood-view", [("forecast", "Forecast peak"), ("now", "Now")], "forecast"),
            dbc.Checklist(
                id="flood-hide-no-level",
                options=[{"label": "Hide gauges with no flood level", "value": "hide"}],
                value=[],
                className="flood-hide",
            ),
            html.P(id="flood-status-note", className="flood-note", role="status"),
            html.P(FLOOD_DISCLAIMER, className="flood-note"),
        ]),
    ]


def create_public_sidebar():
    """Create the public sidebar (filter rail) without admin controls.

    Every control id and default value is unchanged from the card-based layout.
    """
    legend = html.Section([
        html.H3("Map legend", className="rail-heading"),
        *_map_color_controls(),
        html.Div(id="map-legend", className="legend-list"),
    ], className="rail-section")
    return [
        filter_panel.create_filter_panel(legend=legend),

        # Map display settings (view-only)
        html.Section([
            html.H3("Map", className="rail-heading"),
            html.Label("Map style", className="rail-label"),
            dcc.Dropdown(
                id="map-style-dropdown",
                options=[
                    {"label": "USGS National Map", "value": "usgs-national"},
                    {"label": "Stamen Terrain", "value": "stamen-terrain"},
                    {"label": "National Geographic", "value": "natgeo"},
                    {"label": "Satellite", "value": "esri-satellite"},
                ],
                value="usgs-national",
                className="mb-3",
            ),
            html.Label("Watershed boundaries", className="rail-label"),
            dbc.Checklist(
                id="basin-boundaries-checklist",
                options=[
                    {"label": "Major basins (HUC2)", "value": "huc2"},
                    {"label": "Sub-regions (HUC4)", "value": "huc4"},
                    {"label": "Accounting units (HUC6)", "value": "huc6"},
                    {"label": "Sub-basins (HUC8)", "value": "huc8"},
                ],
                value=["huc2", "huc4"],  # Show HUC2 and HUC4 by default
                inline=False,
                className="rail-checklist",
            ),
            html.Label("Map height", className="rail-label mt-3"),
            dcc.Dropdown(
                id="map-height-dropdown",
                options=[
                    {"label": "Fit to window", "value": "fit"},
                    {"label": "Compact (500px)", "value": 500},
                    {"label": "Standard (700px)", "value": 700},
                    {"label": "Large (900px)", "value": 900},
                    {"label": "Extra large (1200px)", "value": 1200},
                ],
                value="fit",
            ),
        ], className="rail-section"),

        # Plot display settings (view-only)
        html.Section([
            html.H3("Plots", className="rail-heading"),
            html.Label("Years to highlight", className="rail-label"),
            dbc.Input(
                id="highlight-years-input",
                type="text",
                placeholder="e.g., 2025, 2024, 2023",
            ),
            html.Small("Highlight specific years in charts (comma-separated)", className="rail-hint d-block mt-1 mb-3"),
            html.Label("Chart height", className="rail-label"),
            dcc.Dropdown(
                id="chart-height-dropdown",
                options=[
                    {"label": "Compact (400px)", "value": 400},
                    {"label": "Standard (500px)", "value": 500},
                    {"label": "Large (600px)", "value": 600},
                    {"label": "Extra large (800px)", "value": 800},
                ],
                value=600,
                className="mb-3",
            ),
            html.Label("Additional options", className="rail-label"),
            dbc.Checklist(
                id="plot-options-checklist",
                options=_plot_option_items(
                    ["Enable plot zoom & pan", "Responsive sizing", "Show plot toolbar"]),
                value=_plot_option_defaults(),
                className="rail-checklist",
            ),
            _flood_levels_option("rail-checklist"),
        ], className="rail-section"),

    ]


def create_admin_content():
    """Create the admin panel content."""
    from dashboard_admin import create_enhanced_admin_content
    
    return dbc.Row([
        dbc.Col([
            dbc.Card([
                dbc.CardHeader([
                    html.H4("🔧 Admin Dashboard", className="mb-0"),
                    html.A("🚪 Sign out", href="https://apps.streamflows.org/logout", className="btn btn-outline-danger btn-sm float-end")
                ]),
                dbc.CardBody([
                    # Enhanced Station Configuration Management
                    create_enhanced_admin_content(),
                    
                    html.Hr(),
                    
                    # System Information Section
                    html.H5("ℹ️ System Information", className="text-primary mb-3"),
                    html.Div(id="admin-system-info"),
                    
                    # Logs Section
                    html.H5("📝 Recent Activity", className="text-primary mb-3"),
                    html.Div(id="admin-activity-log"),
                    
                ])
            ])
        ], width=12)
    ])


def create_main_content():
    """Create the main content area."""
    return [
        # Status alerts
        html.Div(id="status-alerts"),
        
        html.Div([
            # Map stage: flush to the content area; the count chip floats over the map
            html.Div([
                html.Div(
                    dbc.Badge(id="gauge-count-badge", color="info"),
                    className="map-chip",
                ),
                html.Div("Flood colors are more than 3 hours old. Reload the page to update them.",
                         id="flood-expired-banner", className="flood-expired-banner",
                         role="alert", style={"display": "none"}),
                dcc.Loading(
                    id="loading-map",
                    type="default",
                    custom_spinner=html.Div(
                        className="hydro-loading-wrapper",
                        children=[
                            html.Div(
                                className="hydro-wave-container",
                                children=[html.Div(className="hydro-wave-bar") for _ in range(7)],
                            ),
                            html.Div("Loading map data…", className="hydro-loading-label"),
                        ],
                    ),
                    children=[
                        dcc.Graph(
                            id="gauge-map",
                            style={"height": "calc(100vh - 140px)", "minHeight": "420px"},  # updated by the map-height callback
                            config={"displayModeBar": "hover", "displaylogo": False},
                            clear_on_unhover=True,  # reset hoverData on mouse-out so the hover panel hides
                        )
                    ]
                ),
            ], className="map-stage"),

            # Detail panel: selected-gauge info + water-year plot + period-of-record analysis.
            # Sits beside the map on wide screens (>= 1200px) and stacks below it on narrower ones.
            html.Aside([
                html.Div([
                    html.H2("Gauge detail", className="detail-title"),
                    dbc.Badge(id="selected-gauge-badge", color="success", style={"display": "none"}),
                    dbc.Badge(
                        id="cache-age-badge",
                        color="secondary",
                        style={"display": "none", "cursor": "default", "fontSize": "11px"},
                    ),
                    html.Div(className="detail-spacer"),
                    html.A("\u2190 Back to map", id="station-back-link", href="/", className="station-back-link"),
                    dbc.Button(
                        "Copy link",
                        id="copy-station-link-btn",
                        color="outline-secondary",
                        size="sm",
                        n_clicks=0,
                        title="Copy a link to this station's page",
                    ),
                    dbc.Button(
                        "Refresh",
                        id="refresh-live-plot-btn",
                        color="outline-secondary",
                        size="sm",
                        n_clicks=0,
                        style={"display": "none"},
                    ),
                    dbc.Button(
                        "Collapse",
                        id="detail-collapse-btn",
                        color="outline-secondary",
                        size="sm",
                        n_clicks=0,
                        title="Collapse or expand the detail panel",
                        className="d-none d-xl-inline-block",
                    ),
                ], className="detail-head"),
                html.Div([
                    html.Details([
                        html.Summary("Station information"),
                        html.Div(id="gauge-info-content", children=[
                            html.P("Select a gauge on the map to view its water-year plot.",
                                   className="detail-empty")
                        ]),
                    ], open=True, className="detail-info"),

                    # History-load buttons (hidden until a station is selected)
                    html.Div(
                        id="history-buttons-row",
                        style={"display": "none"},
                        children=[
                            html.Small(
                                "Showing the current water year with historical statistics. "
                                "Load more history on demand:",
                                className="rail-hint d-block mb-2",
                            ),
                            dbc.ButtonGroup([
                                dbc.Button("30 years", id="show-30yr-history-btn",
                                           color="outline-primary", size="sm", n_clicks=0),
                                dbc.Button("Full record", id="show-full-history-btn",
                                           color="outline-primary", size="sm", n_clicks=0),
                                dbc.Button("Current year", id="show-fast-plot-btn",
                                           color="outline-primary", size="sm", n_clicks=0),
                            ], className="detail-range mb-3"),
                        ],
                    ),
                    dcc.Loading(
                        id="loading-multiplot",
                        type="default",
                        custom_spinner=html.Div(
                            className="hydro-loading-wrapper",
                            children=[
                                html.Div(
                                    className="hydro-wave-container",
                                    children=[html.Div(className="hydro-wave-bar") for _ in range(7)],
                                ),
                                html.Div("Loading streamflow data…", className="hydro-loading-label"),
                            ],
                        ),
                        children=[
                            html.Div(id="multi-plot-container")
                        ]
                    ),

                    *analysis_section(VERIFICATION_ENABLED),
                ], className="detail-scroll"),
            ], id="detail-panel", className="detail-panel"),
        ], id="workspace", className="workspace")

    ]


# Simplified layout without complex tabs - everything always exists
app.layout = html.Div([
    create_header(),
    dbc.Container([
    
    # Dashboard content (always exists, just hidden/shown)
    html.Div([
        dbc.Row([
            # Sidebar - hidden on mobile by default, visible on lg+
            dbc.Col(
                create_public_sidebar(),
                xs=12, lg=3,
                className="sidebar-col d-none d-lg-block",
                id="sidebar-col",
            ),
            # Main content - takes remaining space
            dbc.Col(
                create_main_content(),
                xs=12, lg=True,
                id="main-content-wrapper",
                className="main-content-col flex-grow-1",
                style={"minWidth": "0"}  # Allow shrinking
            )
        ], className="layout-row g-0", style={"minHeight": "100vh"})
    ], id="dashboard-content", style={"display": "block"}),
    
    # Admin content (always exists, just hidden/shown) 
    html.Div([
        create_admin_content()
    ], id="admin-content", style={"display": "none"}),
    
    # Location component for URL tracking
    dcc.Location(id='url', refresh=False),
    
    # Store components for data persistence and authentication
    dcc.Store(id='dark-mode-store', data=False),  # True = dark mode (default off; light mode)
    dcc.Store(id='flow-unit-store', data='cfs'),  # display unit; no storage_type -> resets to cfs on every load
    dcc.Store(id='annual-summary-requested', data=False),
    dcc.Store(id='gauges-store'),
    dcc.Store(id='selected-gauge-store'),
    dcc.Store(id='url-sync-dummy'),
    dcc.Store(id='station-page-dummy'),
    dcc.Store(id='deep-link-zoom-dummy'),
    dcc.Store(id='history-mode-store', data=None),
    dcc.Store(id='streamflow-data-store'),
    dcc.Store(id='site-limit-store', data=300),
    dcc.Store(id='percentile-bands-store', data={}),
    dcc.Store(id='flood-status-store', data=None),
    dcc.Store(id='percentile-date-range-store', data={}),
    dcc.Store(id='forecast-date-range-store', storage_type='memory'),
    dcc.Store(id='forecast-run-date-store', storage_type='memory'),
    dcc.Store(id='selected-percentile-date-store', data=None),
    dcc.Store(id='window-width-store', data=1200),   # populated by clientside callback
    dcc.Store(id='scroll-trigger-store', data=None), # dummy output for scroll clientside callback
    dcc.Store(id='fast-plot-figure-store', data=None),
    dcc.Store(id='plot-cache-meta-store', data=None),
    dcc.Store(id='map-tooltip-store', data=None),
    dcc.Interval(
        id='percentile-refresh-interval',
        interval=30_000,   # poll every 30 seconds
        n_intervals=0,
    ),
    # Fast startup poll: fires every 1s for the first 10s so percentile colors
    # appear immediately after the background thread populates the cache.
    dcc.Interval(
        id='percentile-startup-interval',
        interval=1_000,
        max_intervals=10,
        n_intervals=0,
    ),
    
    
    # Toast container for notifications
    html.Div(id='toast-container', style={
        'position': 'fixed',
        'top': '80px',
        'right': '20px',
        'zIndex': '9999',
        'width': 'min(350px, calc(100vw - 20px))'
    }),

    # Map station hover panel — follows cursor, shows station info + PNG thumbnail.
    # display/left/top are owned exclusively by assets/hover_zoom.js. Everything
    # here is written once by React at mount and never updated — no callback may
    # output this component's `style`, or the two writers desync (see hover_zoom.js).
    html.Div(
        id='map-hover-panel',
        className='hover-card',
        style={
            'display': 'none',
            'position': 'fixed',
            'left': '0px',
            'top': '0px',
            'width': '462px',      # must match PW in hover_zoom.js
            'zIndex': 9000,
            'padding': '0',
            'overflow': 'hidden',
            'pointerEvents': 'none',
        },
        children=[
            html.Div(id='map-hover-info-text', className='hover-info'),
            html.Img(
                id='map-hover-tooltip-img',
                src='',
                style={
                    'width': '462px',
                    'height': '268px',
                    'display': 'block',
                    'borderRadius': '0 0 6px 6px',
                },
            ),
        ],
    ),

    ], fluid=True, className="pt-3"),
])


# ── Mobile clientside helpers ─────────────────────────────────────────────────

# Capture browser viewport width once on page load so server callbacks can
# cap chart height on narrow screens without re-querying the browser.
app.clientside_callback(
    "function(href) { return window.innerWidth || 1200; }",
    Output('window-width-store', 'data'),
    Input('url', 'href'),
)

# On mobile, auto-scroll to the chart card after a gauge is selected so the
# user doesn't have to manually scroll past the map.
app.clientside_callback(
    """
    function(children) {
        if (children && children.length && children[0] && children[0].type === 'Card'
                && window.innerWidth < 1200) {
            setTimeout(function() {
                var el = document.getElementById('multi-plot-container');
                if (el) el.scrollIntoView({behavior: 'smooth', block: 'start'});
            }, 500);
        }
        return null;
    }
    """,
    Output('scroll-trigger-store', 'data'),
    Input('multi-plot-container', 'children'),
)


# Authentication and Navigation Callbacks

@app.callback(
    [Output('dashboard-content', 'style'),
     Output('admin-content', 'style')],
    [Input('show-dashboard-btn', 'n_clicks'),
     Input('show-admin-btn', 'n_clicks')],
    prevent_initial_call=False
)
def show_hide_content(dashboard_clicks, admin_clicks):
    """Toggle between dashboard and admin panel views."""
    ctx = callback_context
    if ctx.triggered and ctx.triggered[0]['prop_id'].split('.')[0] == 'show-admin-btn':
        return {"display": "none"}, {"display": "block"}
    return {"display": "block"}, {"display": "none"}


# Data Update Management Callbacks
# (Legacy callbacks removed - components no longer exist in layout)

# Manual job execution callbacks


# Admin Panel Callbacks
# (Legacy Admin callbacks removed - components no longer exist in layout)


# Main Dashboard Callbacks

@app.callback(
    [Output('gauges-store', 'data'),
     Output('status-alerts', 'children'),
     Output('site-limit-store', 'data')],
    [Input('url', 'pathname')],
    prevent_initial_call=False
)
def load_gauge_data(pathname):
    """Load gauge data on app start from DataOps API."""
    
    logger.debug(f"load_gauge_data callback fired: pathname={pathname}")

    try:
        # Load stations from DataOps API via data_manager
        filters_df = data_manager.load_regional_gauges()

        if filters_df.empty:
            logger.warning("No stations returned from DataOps API")
            alert = dbc.Alert(
                "No gauge data available. Check DataOps API connection.",
                color="warning",
                dismissable=True
            )
            return [], alert, 0
        
        logger.info(f"Loaded {len(filters_df)} stations from DataOps API")
        
        global gauges_df
        gauges_df = filters_df.copy()
        
        # Drop columns that can't be JSON-serialized
        if 'years_of_record' in gauges_df.columns:
            gauges_df = gauges_df.drop('years_of_record', axis=1)
        
        # Slim payload: keep only columns needed by map + filter callbacks
        _keep_cols = [
            'site_id', 'station_number', 'station_name', 'state',
            'latitude', 'longitude', 'drainage_area', 'station_status',
            'huc_code', 'basin', 'nwrfc_id', 'color', 'catchment_area',
            'site_no', 'station_nm', 'name', 'status',
        ]
        available = [c for c in _keep_cols if c in gauges_df.columns]
        gauges_df = gauges_df[available]

        # Convert any remaining binary columns to None
        for col in gauges_df.columns:
            if gauges_df[col].dtype == object:
                sample = gauges_df[col].dropna().head(1)
                if len(sample) > 0 and isinstance(sample.iloc[0], bytes):
                    gauges_df[col] = None

        alert_msg = f"Successfully loaded {len(gauges_df)} USGS gauges from {', '.join(TARGET_STATES)}"
        if 'station_status' in gauges_df.columns:
            active_count = (gauges_df['station_status'] == 'Active').sum()
            alert_msg += f" ({active_count} active, {len(gauges_df) - active_count} inactive)"
        
        gauges_data = gauges_df.to_dict('records')
        logger.debug(f"Returning {len(gauges_data)} gauge records")
        
        alert = dbc.Alert(
            alert_msg,
            color="success",
            dismissable=True,
            duration=4000
        )
        return gauges_data, alert, len(gauges_data)
        
    except Exception as e:
        logger.error(f"Error in load_gauge_data: {e}", exc_info=True)
        alert = dbc.Alert(
            f"Error loading gauge data: {str(e)}",
            color="danger",
            dismissable=True
        )
        return [], alert, 0


# Legacy callbacks removed - UI components no longer exist


@app.callback(
    [Output('percentile-bands-store', 'data'),
     Output('forecast-run-date-store', 'data')],
    Input('percentile-refresh-interval', 'n_intervals'),
    Input('percentile-startup-interval', 'n_intervals'),
    Input('selected-percentile-date-store', 'data'),
    State('percentile-bands-store', 'data'),
    prevent_initial_call=False,
)
def refresh_percentile_bands(n_intervals, startup_n_intervals, selected_date, current_bands):
    """Route to forecast or observed bands depending on selected date."""
    today = date.today().isoformat()

    if selected_date and selected_date > today:
        result = data_manager.get_forecast_percentile_bands_for_date(selected_date)
        new_bands = result.get('bands', {})
        run_date = result.get('forecast_run_date')
        if new_bands == (current_bands or {}):
            return no_update, run_date
        return new_bands, run_date
    elif selected_date:
        new_bands = data_manager.get_percentile_bands_for_date(selected_date)
        if new_bands == (current_bands or {}):
            return no_update, None
        return new_bands, None
    else:
        new_bands = data_manager.get_cached_percentile_bands()
        if new_bands == (current_bands or {}):
            return no_update, None
        return new_bands, None


@app.callback(
    Output('flood-status-store', 'data'),
    Input('percentile-refresh-interval', 'n_intervals'),
    Input('percentile-startup-interval', 'n_intervals'),
    Input('map-color-mode', 'value'),
    State('flood-status-store', 'data'),
)
def refresh_flood_status_store(n_intervals, startup_intervals, color_mode, current):
    """Pick up new flood data, in flood mode only so that the percentile map isn't redrawn for it."""
    if color_mode != 'flood':
        return no_update
    status = data_manager.get_flood_status()
    return no_update if status == current else status


@app.callback(
    [Output('flood-controls', 'style'),
     Output('percentile-date-picker', 'disabled'),
     Output('prev-date-btn', 'disabled'),
     Output('next-date-btn', 'disabled')],
    Input('map-color-mode', 'value'),
)
def toggle_flood_controls(color_mode):
    """Flood status is always current, so the flow-date controls don't apply to it."""
    flood = color_mode == 'flood'
    return {} if flood else {'display': 'none'}, flood, flood, flood


# Ages the flood colors in the browser too: if the server can't be reached, nothing else would.
# The 3 hours match flood_status.EXPIRED_AFTER.
app.clientside_callback(
    """
    function(n, status, colorMode) {
        var age = status && status.fetched_at ? Date.now() - Date.parse(status.fetched_at) : 0;
        var expired = colorMode === 'flood' && age > 3 * 60 * 60 * 1000;
        document.body.classList.toggle('flood-expired', expired);
        return expired ? {} : {display: 'none'};
    }
    """,
    Output('flood-expired-banner', 'style'),
    Input('percentile-refresh-interval', 'n_intervals'),
    Input('flood-status-store', 'data'),
    Input('map-color-mode', 'value'),
)


@app.callback(
    Output('flood-status-note', 'children'),
    Input('flood-status-store', 'data'),
)
def update_flood_status_note(status):
    return status_note(status)


@app.callback(
    Output('percentile-date-range-store', 'data'),
    Input('percentile-refresh-interval', 'n_intervals'),
    Input('percentile-startup-interval', 'n_intervals'),
    State('percentile-date-range-store', 'data'),
    prevent_initial_call=False,
)
def load_percentile_date_range(n_intervals, startup_intervals, current_range):
    """Fetch the available date range once on load; skip if already populated."""
    if current_range:
        return no_update
    range_data = data_manager.get_percentile_date_range()
    if not range_data.get('min_date') or not range_data.get('max_date'):
        return {}
    min_d = date.fromisoformat(range_data['min_date'])
    max_d = date.fromisoformat(range_data['max_date'])
    return {
        'min_date': range_data['min_date'],
        'max_date': range_data['max_date'],
        'num_days': (max_d - min_d).days,
    }


@app.callback(
    Output('forecast-date-range-store', 'data'),
    Input('percentile-startup-interval', 'n_intervals'),
    State('forecast-date-range-store', 'data'),
    prevent_initial_call=False,
)
def load_forecast_date_range(startup_intervals, current_range):
    """Fetch forecast date range once on load; skip if already populated."""
    if current_range:
        return no_update
    return data_manager.get_forecast_percentile_date_range()


@app.callback(
    [Output('percentile-date-picker', 'min'),
     Output('percentile-date-picker', 'max'),
     Output('percentile-date-picker', 'value')],
    [Input('percentile-date-range-store', 'data'),
     Input('forecast-date-range-store', 'data')],
    prevent_initial_call=True,
)
def init_date_picker(obs_range, fcst_range):
    """Set picker bounds: min from observed, max extended to forecast window if available."""
    if not obs_range or not obs_range.get('max_date'):
        return no_update, no_update, no_update
    min_date = obs_range['min_date']
    obs_max = obs_range['max_date']
    fcst_max = (fcst_range or {}).get('max_date')
    max_date = fcst_max if (fcst_max and fcst_max > obs_max) else obs_max
    return min_date, max_date, obs_max  # default to latest observed date, not forecast end


@app.callback(
    Output('percentile-source-label', 'children'),
    [Input('selected-percentile-date-store', 'data'),
     Input('forecast-run-date-store', 'data')],
    prevent_initial_call=False,
)
def update_source_label(selected_date, forecast_run_date):
    """Show 'Observed conditions' or 'Forecast: NWRFC — issued [run date]'."""
    today = date.today().isoformat()
    if selected_date and selected_date > today and forecast_run_date:
        try:
            from datetime import datetime
            run_dt = datetime.fromisoformat(forecast_run_date.replace('Z', '+00:00'))
            run_local = run_dt.strftime('%-m/%-d/%Y %-I:%M %p UTC')
        except Exception:
            run_local = forecast_run_date
        return f"Forecast: NWRFC — issued {run_local}"
    return "Observed conditions"


@app.callback(
    [Output('selected-percentile-date-store', 'data'),
     Output('percentile-date-picker', 'value', allow_duplicate=True)],
    [Input('prev-date-btn', 'n_clicks'),
     Input('next-date-btn', 'n_clicks'),
     Input('percentile-date-picker', 'value')],
    [State('percentile-date-range-store', 'data'),
     State('forecast-date-range-store', 'data')],
    prevent_initial_call=True,
)
def update_date_selection(prev_clicks, next_clicks, picker_value, range_data, fcst_range):
    """Handle − / + buttons and direct date input.

    The date input is always the single source of truth for what date is
    displayed. The − / + buttons shift it by one day and write back to it.
    When the selected date equals max_date, selected-percentile-date-store is
    set to None so the map uses the background-refresh cache instead of making
    an extra API call.
    """
    if not range_data or not range_data.get('max_date'):
        return no_update, no_update

    ctx = callback_context
    triggered_id = ctx.triggered[0]['prop_id'].split('.')[0] if ctx.triggered else None

    obs_max = range_data['max_date']
    fcst_max = (fcst_range or {}).get('max_date')
    max_d = date.fromisoformat(fcst_max if (fcst_max and fcst_max > obs_max) else obs_max)
    min_d = date.fromisoformat(range_data['min_date'])
    try:
        current = date.fromisoformat(picker_value) if picker_value else max_d
    except ValueError:
        return no_update, no_update

    if triggered_id == 'prev-date-btn':
        selected = max(current - timedelta(days=1), min_d)
    elif triggered_id == 'next-date-btn':
        selected = min(current + timedelta(days=1), max_d)
    elif triggered_id == 'percentile-date-picker':
        # Clamp typed value to valid range
        selected = max(min_d, min(current, max_d))
    else:
        return no_update, no_update

    date_str = selected.isoformat()
    # Use background cache (None) when at the observed max date; forecast dates always need explicit fetch
    obs_max_d = date.fromisoformat(obs_max)
    # None = use background cache (only when exactly at the latest observed date)
    # Future dates must use an explicit date string to trigger the forecast API call
    store_val = None if selected == obs_max_d else date_str
    return store_val, date_str


def product_a_badge(fig):
    """Build the Product A freshness badge for a water-year figure.

    Mirrors the source-label pattern of ``update_source_label`` above
    ("Forecast: NWRFC — issued …") rather than inventing a second one.

    Reads ``fig.layout.meta['product_a']``, which ``_add_ensemble_overlay``
    writes when it draws the fan — **not** a fresh adapter call. The fast path
    serves figures straight out of ``plot_cache_manager``, so a separately
    fetched freshness block could be newer than the traces actually on screen.
    That is ARCHITECTURE.md §6.6 one layer down: a forecast presented as more
    current than it is. Deriving the badge from the figure makes the two
    incapable of disagreeing.

    Staleness is the service's determination (``stale``, against its own
    ``stale_threshold_days``), never recomputed here from ``age_days``.

    A figure with no ``product_a`` key at all was rendered before this layer
    existed; it has no fan on it, so it reads as "no forecast". That understates
    rather than overstating, and the cache rebuilds within a day.
    """
    meta = fig.layout.meta if isinstance(fig.layout.meta, dict) else {}
    state = meta.get("product_a") or {}
    issue_date = state.get("issue_date")

    if not state.get("available") or not issue_date:
        # Explicit, not silent. An unexplained absence of a forecast line is
        # what let a 2026-09-11 forecast look current for three months.
        return html.Div(
            f"No {ENSEMBLE_MODEL_NAME} forecast available for this basin",
            className="text-muted",
            style={'fontSize': '0.9em', 'fontWeight': 'normal'},
        )

    stale = bool(state.get("stale"))
    age_days = state.get("age_days")
    label = f"{ENSEMBLE_MODEL_NAME} — issued {issue_date}"
    if stale and isinstance(age_days, int):
        label += f" · {age_days} day{'s' if age_days != 1 else ''} old"

    detail = []
    if stale:
        reason = state.get("stale_reason")
        if reason:
            detail.append(str(reason))
        missing = state.get("missing_issue_dates") or []
        if missing:
            detail.append(f"{len(missing)} missing issue dates")

    # The service's own wording for what the five quantiles are, surfaced
    # rather than paraphrased.
    basis = state.get("quantile_basis")
    members = state.get("n_members_means")
    tooltip = " · ".join(str(t) for t in (basis, members) if t)

    children = [
        dbc.Badge(
            label,
            color="warning" if stale else "success",
            className="me-2",
            title=tooltip,
            style={'fontSize': '0.8em'},
        )
    ]
    if detail:
        children.append(html.Span(
            " — ".join(detail),
            className="text-muted",
            style={'fontSize': '0.85em'},
        ))
    if tooltip:
        children.append(html.Small(
            tooltip,
            className="text-muted d-block",
            style={'fontSize': '0.75em'},
        ))
    return html.Div(children, style={'fontWeight': 'normal'})


def ensemble_model_caveat(variant_meta):
    """Render the forecast service's own description of its quantiles.

    The sidebar's description of this model carries one caveat that is not
    optional: the five quantiles are a Vincent average over eight trained
    checkpoints, so the fan is a quantile band and **not** a member spread.
    Reading it as a member spread would turn a model-uncertainty band into a
    weather-uncertainty one.

    The read API documents itself -- ``quantile_basis`` and ``n_members_means``
    are strings the service ships for exactly this purpose -- so they are
    surfaced **verbatim** rather than paraphrased. A paraphrase in the UI is a
    second copy of the truth, and the two drift the first time the service
    changes its basis.

    When the service says nothing, this says *that*, rather than substituting
    wording of its own: a confidently wrong caveat is worse than an absent one,
    and a service that cannot describe its quantiles is also not serving a fan
    to caveat.
    """
    meta = variant_meta if isinstance(variant_meta, dict) else {}
    basis = meta.get("quantile_basis")
    members = meta.get("n_members_means")

    lines = []
    if basis:
        lines.append(f"quantile_basis: {basis}")
    if members:
        lines.append(f"n_members: {members}")

    if not lines:
        return html.Small(
            "The forecast service is not reporting its quantile basis right now.",
            className="rail-hint d-block",
        )

    return html.Div(
        [html.Small(line, className="rail-hint d-block") for line in lines],
        title="Reported by the forecast service, verbatim",
    )


@app.callback(
    Output('ensemble-model-caveat', 'children'),
    Input('url', 'pathname'),
)
def update_ensemble_model_caveat(_pathname):
    """Fill the rail's caveat from the service, once per page load.

    Keyed on the URL rather than an interval because the variant metadata
    changes when the model version changes, not every 30 seconds. The adapter
    caches the registry response for an hour, so repeat page loads cost nothing.
    """
    return ensemble_model_caveat(data_manager.get_ensemble_variant_metadata())


def apply_product_a_filter(gauges, product_a_site_ids):
    """Narrow the gauge table to the stations Product A currently forecasts.

    An empty id set narrows to **nothing**, never to everything: an outage or a
    zero-coverage day must not silently present all 10,000+ gauges as having an
    ensemble forecast. Same shape as the three filters above it.

    This replaces the EA-LSTM filter, which read
    config/resid_cast_stations.json. In production that file has zero
    ``ealstm_available: true`` entries, so the toggle it backed empties the map
    — the layer being superseded here is already inert.
    """
    if product_a_site_ids:
        return gauges[gauges['site_id'].isin(product_a_site_ids)]
    return pd.DataFrame(columns=gauges.columns)


@app.callback(
    [Output('gauge-map', 'figure'),
     Output('gauge-count-badge', 'children'),
     Output('results-count', 'children')],
    [Input('gauges-store', 'data'),
     Input('map-style-dropdown', 'value'),
     Input('map-height-dropdown', 'value'),
     Input('basin-boundaries-checklist', 'value'),
     Input('search-input', 'value'),
     Input('state-filter', 'value'),
     Input('drainage-area-filter', 'value'),
     Input('basin-filter', 'value'),
     Input('huc-filter', 'value'),
     Input('realtime-filter', 'value'),
     Input('station-status-filter', 'value'),
     Input('forecast-filter', 'value'),
     Input('resid-cast-filter', 'value'),
     Input('product-a-filter', 'value'),
     Input('percentile-bands-store', 'data'),
     Input('dark-mode-store', 'data')],
    [State('selected-gauge-store', 'data'),
     State('url', 'pathname')],
    [Input('map-color-mode', 'value'),
     Input('flood-view', 'value'),
     Input('flood-hide-no-level', 'value'),
     Input('flood-status-store', 'data')],
)
def update_map_with_simplified_filters(gauges_data, map_style, map_height, basin_boundaries, search_text, states,
                                     drainage_range, basins, hucs, show_realtime_only, station_status, show_forecast_only,
                                     show_resid_cast_only, show_product_a_only, percentile_bands, dark_mode, selected_gauge, pathname=None,
                                     color_mode='percentile', flood_view='forecast', flood_hide=None, flood_status=None):
    """Update the gauge map based on simplified filters."""
    if is_station_page(pathname):
        # Station page hides the map; skip the rebuild. (The URL is known by the time gauges load.)
        return no_update, no_update, no_update
    if not gauges_data:
        empty_fig = go.Figure()
        empty_fig.update_layout(
            title="Loading gauge data...",
            xaxis=dict(visible=False),
            yaxis=dict(visible=False),
            height=700
        )
        return empty_fig, "Loading...", "Loading..."
    
    # Check what triggered the callback - don't auto-fit bounds if just changing map style/height
    ctx = callback_context
    auto_fit = True  # Default to auto-fit
    if ctx.triggered:
        trigger_id = ctx.triggered[0]['prop_id'].split('.')[0]
        # Don't auto-fit for map style, height changes, or when map is just being built from store
        if trigger_id in ['map-style-dropdown', 'map-height-dropdown', 'gauges-store', 'percentile-bands-store', 'dark-mode-store',
                          'map-color-mode', 'flood-view', 'flood-hide-no-level', 'flood-status-store']:
            auto_fit = False
    
    # Convert data to DataFrame
    all_gauges = pd.DataFrame(gauges_data)
    original_count = len(all_gauges)
    
    # Apply filters
    filtered_gauges = all_gauges.copy()
    
    # Search filter — matches USGS ID, station name, or NWRFC ID
    if search_text and search_text.strip():
        search_lower = search_text.lower().strip()
        search_filter = (
            filtered_gauges['site_id'].str.lower().str.contains(search_lower, na=False) |
            filtered_gauges['station_name'].str.lower().str.contains(search_lower, na=False)
        )
        if 'nwrfc_id' in filtered_gauges.columns:
            search_filter = search_filter | filtered_gauges['nwrfc_id'].str.lower().str.contains(search_lower, na=False)
        filtered_gauges = filtered_gauges[search_filter]
    
    # State filter (default to all if none selected)
    if states:
        filtered_gauges = filtered_gauges[filtered_gauges['state'].isin(states)]
    
    # Station status filter (Active / Inactive)
    if station_status and station_status != 'all' and 'station_status' in filtered_gauges.columns:
        wanted = {'active': 'Active', 'inactive': 'Inactive'}.get(station_status)
        if wanted:
            keep = filtered_gauges['station_status'] == wanted
            if color_mode == 'flood':
                # Some gauges NOAA reports on have no recent data here. Flooding ones always show.
                keep |= filtered_gauges['site_id'].map(lambda s: is_flooding(flood_status, s)).astype(bool)
            filtered_gauges = filtered_gauges[keep]
    
    # Drainage area filter - only apply if not at default range [0, 90000]
    if drainage_range and len(drainage_range) == 2:
        min_area, max_area = drainage_range
        # Only filter if the user has changed from default range
        if min_area > 0 or max_area < 90000:
            # Filter for stations with drainage area in range (excluding None/NaN)
            area_filter = (
                filtered_gauges['drainage_area'].notna() &
                (filtered_gauges['drainage_area'] >= min_area) & 
                (filtered_gauges['drainage_area'] <= max_area)
            )
            filtered_gauges = filtered_gauges[area_filter]
    
    # Basin filter
    if basins:
        filtered_gauges = filtered_gauges[filtered_gauges['basin'].isin(basins)]
    
    # HUC filter
    if hucs:
        filtered_gauges = filtered_gauges[filtered_gauges['huc_code'].isin(hucs)]
    
    # Real-time data filter
    if show_realtime_only:
        try:
            realtime_sites = data_manager.get_sites_with_realtime_data()
            if realtime_sites:
                filtered_gauges = filtered_gauges[filtered_gauges['site_id'].isin(realtime_sites)]
            else:
                # No real-time sites available, return empty DataFrame
                filtered_gauges = pd.DataFrame()
        except Exception as e:
            logger.warning(f"Error filtering by real-time data: {e}")
    
    # NWRFC forecast filter — keep only stations with active NWRFC forecast data
    # Always use get_forecast_station_ids() (queries DataOps NOAA_RFC stations) rather
    # than the nwrfc_id crosswalk column, which covers ~1,567 entries regardless of
    # whether the station has current forecast data.
    if show_forecast_only:
        try:
            forecast_site_ids = data_manager.get_forecast_station_ids()
            if forecast_site_ids:
                filtered_gauges = filtered_gauges[filtered_gauges['site_id'].isin(forecast_site_ids)]
            else:
                filtered_gauges = pd.DataFrame()
        except Exception as e:
            logger.warning(f"Error filtering by NWRFC forecast data: {e}")

    # ResidCast ML forecast filter — per-station models only (13 quality stations)
    if show_resid_cast_only:
        try:
            rc_ids = data_manager.get_resid_cast_perstation_ids()
            if rc_ids:
                filtered_gauges = filtered_gauges[filtered_gauges['site_id'].isin(rc_ids)]
            else:
                filtered_gauges = pd.DataFrame()
        except Exception as e:
            logger.warning(f"Error filtering by ResidCast stations: {e}")

    # Product A ensemble forecast filter — 512 basins, replacing the EA-LSTM
    # layer this supersedes. The available set comes from the API's bulk
    # /latest/?summary=true (one request), not from config/resid_cast_stations.json.
    if show_product_a_only:
        try:
            filtered_gauges = apply_product_a_filter(
                filtered_gauges, data_manager.get_product_a_station_ids()
            )
        except Exception as e:
            logger.warning(f"Error filtering by Product A stations: {e}")

    # Flood mode option: drop gauges that have no flood level ("no current data" gauges stay)
    if color_mode == 'flood' and flood_hide and len(filtered_gauges) > 0:
        keep = filtered_gauges['site_id'].map(
            lambda s: display_class(flood_status, s, flood_view)[0] != 'no_level'
            or is_flooding(flood_status, s))
        filtered_gauges = filtered_gauges[keep]

    # Create map figure
    if len(filtered_gauges) > 0:
        fig = map_component.create_gauge_map(
            filtered_gauges,
            selected_gauge=selected_gauge,
            map_style=map_style,
            height=None if map_height == 'fit' else map_height,   # None = autosize to the container
            auto_fit_bounds=auto_fit,
            percentile_bands=percentile_bands or {},
            color_mode=color_mode,
            flood_status=flood_status,
            flood_view=flood_view,
        )
        
        # Apply dark mode tooltip styling (basemap is unchanged)
        if dark_mode:
            fig.update_layout(
                hoverlabel=dict(
                    bgcolor="#2d2d2d",
                    bordercolor="#555555",
                    font=dict(color="#e0e0e0"),
                ),
            )

        # Add watershed boundaries if selected
        if basin_boundaries:
            show_huc2 = 'huc2' in basin_boundaries
            show_huc4 = 'huc4' in basin_boundaries
            show_huc6 = 'huc6' in basin_boundaries
            show_huc8 = 'huc8' in basin_boundaries
            fig = map_component.add_watershed_boundaries(
                fig, 
                show_huc2=show_huc2, 
                show_huc4=show_huc4,
                show_huc6=show_huc6,
                show_huc8=show_huc8,
                region='pnw'  # Pacific Northwest region
            )
    else:
        fig = go.Figure()
        fig.update_layout(
            title="No gauges match the current filters",
            xaxis=dict(visible=False),
            yaxis=dict(visible=False),
            height=700
        )
    
    # Calculate statistics
    filtered_count = len(filtered_gauges)
    gauge_badge = f"{filtered_count:,} / {original_count:,}"
    
    # Show active/inactive breakdown in results
    if 'station_status' in all_gauges.columns and filtered_count > 0:
        active_shown = (filtered_gauges['station_status'] == 'Active').sum() if 'station_status' in filtered_gauges.columns else 0
        inactive_shown = filtered_count - active_shown
        results_count = f"{filtered_count:,} sites shown ({active_shown:,} active, {inactive_shown:,} inactive)"
    else:
        results_count = f"{filtered_count:,} sites shown"
    
    return fig, gauge_badge, results_count


# Callback to update map container height dynamically
@app.callback(
    Output('gauge-map', 'style'),
    [Input('map-height-dropdown', 'value')]
)
def update_map_container_height(map_height):
    """Update the map container height based on user selection."""
    if map_height == 'fit':
        return {"height": "calc(100vh - 140px)", "minHeight": "420px"}   # viewport minus top bar + gutters
    return {"height": f"{map_height}px"}


def build_gauge_selection(site_id, gauges_data):
    """(site_id, badge_text, badge_style, info_children) for a known station, else None."""
    site_id = str(site_id)
    # Get gauge metadata
    gauges_df = pd.DataFrame(gauges_data)
    gauge_info = gauges_df[gauges_df['site_id'] == site_id]
    
    if gauge_info.empty:
        return None
    
    gauge = gauge_info.iloc[0]
    
    # Create gauge info display
    info_content = [
        html.H6(f"Site {site_id}", className="text-primary mb-2"),
        html.P([html.Strong("Name: "), gauge['station_name']], className="mb-1"),
        html.P([html.Strong("State: "), gauge['state']], className="mb-1"),
    ]
    
    # Add catchment area if available
    if 'catchment_area' in gauge and pd.notna(gauge['catchment_area']) and gauge['catchment_area'] > 0:
        # Convert from sq km to sq mi
        catchment_sq_mi = gauge['catchment_area'] * 0.386102
        info_content.append(
            html.P([html.Strong("Catchment Area: "), f"{catchment_sq_mi:,.1f} sq mi"], className="mb-1")
        )
    elif pd.notna(gauge.get('drainage_area')) and gauge['drainage_area'] > 0:
        info_content.append(
            html.P([html.Strong("Catchment Area: "), f"{gauge['drainage_area']:,.1f} sq mi"], className="mb-1")
        )
    
    # Add years of record if available
    if 'years_of_record' in gauge and pd.notna(gauge['years_of_record']):
        info_content.append(
            html.P([html.Strong("Years of Record: "), f"{int(gauge['years_of_record'])} years"], className="mb-1")
        )
    
    # Add agency/data source
    agency = gauge.get('agency', 'USGS')
    data_source = 'StreamFlow DataOps API' if 'catchment_area' in gauge or 'station_status' in gauge else 'USGS'
    info_content.append(
        html.P([html.Strong("Data Source: "), f"{agency} via {data_source}"], className="mb-1")
    )
    
    # Add coordinates
    info_content.extend([
        html.P([html.Strong("Location: "), 
               f"{gauge['latitude']:.4f}, {gauge['longitude']:.4f}"], className="mb-1"),
        html.P(html.A("Open station page \u2197", href=station_path(site_id), target="_blank"),
               className="mb-1 small"),
        html.Hr(),
        html.P("Streamflow analysis will load when available.", 
              className="text-muted small")
    ])
    
    badge_text = f"Selected: {site_id}"
    badge_style = {"display": "inline"}
    
    return site_id, badge_text, badge_style, info_content


def url_selection_outputs(site_id_from_url, gauges_data, current_selection, url_changed):
    """Outputs for selecting the station named in the URL (see select_gauge_from_url)."""
    skip = (no_update, no_update, no_update, no_update)
    if not site_id_from_url or not gauges_data:
        return skip
    if not url_changed and current_selection is not None:
        return skip  # gauge list refreshed; don't clobber the user's click
    selection = build_gauge_selection(site_id_from_url, gauges_data)
    if selection is None:
        return (None, "", {"display": "none"},
                dbc.Alert(f"Station {site_id_from_url} not found.", color="warning", className="mb-0"))
    return selection


@app.callback(
    [Output('selected-gauge-store', 'data'),
     Output('selected-gauge-badge', 'children'),
     Output('selected-gauge-badge', 'style'),
     Output('gauge-info-content', 'children')],
    Input('gauge-map', 'clickData'),
    State('gauges-store', 'data')
)
def handle_gauge_selection(clickData, gauges_data):
    """Handle gauge selection from map click."""
    if not clickData or not gauges_data:
        return None, "", {"display": "none"}, html.P("Select a gauge on the map to view details.", className="text-muted")
    
    # Extract site ID from click data
    try:
        site_id = clickData['points'][0]['customdata']
        # Ensure site_id is a single string value, not an array
        if isinstance(site_id, (list, tuple)):
            site_id = site_id[0] if len(site_id) > 0 else None
        if site_id is None:
            return no_update, no_update, no_update, no_update
        site_id = str(site_id)  # Ensure it's a string
    except (KeyError, IndexError, TypeError):
        return no_update, no_update, no_update, no_update
    
    selection = build_gauge_selection(site_id, gauges_data)
    if selection is None:
        return no_update, no_update, no_update, no_update
    return selection


@app.callback(
    [Output('selected-gauge-store', 'data', allow_duplicate=True),
     Output('selected-gauge-badge', 'children', allow_duplicate=True),
     Output('selected-gauge-badge', 'style', allow_duplicate=True),
     Output('gauge-info-content', 'children', allow_duplicate=True)],
    [Input('url', 'pathname'),
     Input('url', 'search'),
     Input('gauges-store', 'data')],
    State('selected-gauge-store', 'data'),
    prevent_initial_call=True
)
def select_gauge_from_url(pathname, search, gauges_data, current_selection):
    """Select the station named by /station/<id> or /?site=<id> once the gauge list is loaded."""
    url_changed = callback_context.triggered_id in ('url',)
    return url_selection_outputs(parse_station_site_id(pathname, search),
                                 gauges_data, current_selection, url_changed)


# Keep the address bar shareable: map clicks rewrite the URL to /?site=<id> without a navigation
# (history.replaceState does not touch dcc.Location, so nothing re-fires). Station pages keep their URL.
app.clientside_callback(
    """
    function(selected, pathname) {
        if (!selected || (pathname && pathname.indexOf('/station/') === 0)) { return window.dash_clientside.no_update; }
        var url = '/?site=' + encodeURIComponent(selected);
        if (window.location.pathname + window.location.search !== url) {
            window.history.replaceState(null, '', url);
        }
        return window.dash_clientside.no_update;
    }
    """,
    Output('url-sync-dummy', 'data'),
    Input('selected-gauge-store', 'data'),
    State('url', 'pathname'),
)

# Deep link (/?site=<id>): zoom the live map to that station once. Plotly.relayout on the graph div
# (not a figure replacement) so the view survives later map rebuilds, which keep the user's view via
# uirevision. Retries until the map has rendered. No-op on /station/ pages (map hidden) and for clicks.
app.clientside_callback(
    """
    function(selected, gauges, search, pathname) {
        var NU = window.dash_clientside.no_update;
        if (!selected || !gauges || window.__deepLinkZoomed) { return NU; }
        if (pathname && pathname.indexOf('/station/') === 0) { return NU; }
        var site = new URLSearchParams(search || '').get('site');
        if (!site || String(site) !== String(selected)) { return NU; }
        var g = null;
        for (var i = 0; i < gauges.length; i++) {
            if (String(gauges[i].site_id) === String(selected)) { g = gauges[i]; break; }
        }
        if (!g || g.latitude == null || g.longitude == null) { return NU; }
        window.__deepLinkZoomed = true;
        var tries = 0;
        (function zoom() {
            var gd = document.querySelector('#gauge-map .js-plotly-plot');
            if (gd && gd.data && gd.data.length && window.Plotly) {
                window.Plotly.relayout(gd, {'map.center': {lat: g.latitude, lon: g.longitude}, 'map.zoom': 9});
            } else if (tries++ < 50) {
                setTimeout(zoom, 200);
            }
        })();
        return NU;
    }
    """,
    Output('deep-link-zoom-dummy', 'data'),
    Input('selected-gauge-store', 'data'),
    [State('gauges-store', 'data'),
     State('url', 'search'),
     State('url', 'pathname')],
    prevent_initial_call=True,
)

# Station page mode: a body class lets CSS hide the map and rail and widen the detail panel.
app.clientside_callback(
    """
    function(pathname) {
        var on = !!pathname && pathname.indexOf('/station/') === 0 && pathname.length > 9;
        document.body.classList.toggle('station-page', on);
        window.dispatchEvent(new Event('resize'));
        return window.dash_clientside.no_update;
    }
    """,
    Output('station-page-dummy', 'data'),
    Input('url', 'pathname'),
)

# Copy the station-page link of the selected gauge to the clipboard.
app.clientside_callback(
    """
    function(n, selected) {
        if (!n || !selected) { return window.dash_clientside.no_update; }
        var link = window.location.origin + '/station/' + encodeURIComponent(selected);
        if (navigator.clipboard) { navigator.clipboard.writeText(link); }
        return 'Copied!';
    }
    """,
    Output('copy-station-link-btn', 'children'),
    Input('copy-station-link-btn', 'n_clicks'),
    State('selected-gauge-store', 'data'),
    prevent_initial_call=True,
)


# Clientside callback: patch selection highlight into the map without a server round-trip.
# Triggered only when the user clicks a station; does not cause a full map rebuild.
app.clientside_callback(
    """
    function(selectedGauge, gaugesData, figure, colorMode) {
        if (!figure) return window.dash_clientside.no_update;

        // Remove any existing selection highlight traces
        var filteredData = figure.data.filter(function(trace) {
            return trace.name !== 'Selected Gauge' && trace.name !== 'Selection Outer Ring';
        });

        if (!selectedGauge || !gaugesData) {
            return Object.assign({}, figure, {data: filteredData});
        }

        // Find the clicked station
        var gauge = null;
        for (var i = 0; i < gaugesData.length; i++) {
            if (String(gaugesData[i].site_id) === String(selectedGauge)) {
                gauge = gaugesData[i];
                break;
            }
        }
        if (!gauge) return Object.assign({}, figure, {data: filteredData});

        // Flood mode: ring the gauge and repeat its own color on top (same as the server's
        // _add_flood_selection_ring). The orange dot below would read as minor flooding.
        if (colorMode === 'flood') {
            var own = filteredData.find(function(t) {
                return t.marker && (t.customdata || []).some(function(row) {
                    return String(row[0]) === String(selectedGauge);
                });
            });
            if (!own) return Object.assign({}, figure, {data: filteredData});
            var size = own.marker.size;
            var rings = [[size + 14, '#0B1F33'], [size + 7, '#FFFFFF'], [size, own.marker.color]];
            return Object.assign({}, figure, {data: filteredData.concat(rings.map(function(r) {
                return {
                    type: 'scattermap', mode: 'markers',
                    lat: [gauge.latitude], lon: [gauge.longitude],
                    marker: {size: r[0], color: r[1]},
                    showlegend: false, hoverinfo: 'skip', name: 'Selected Gauge'
                };
            }))});
        }

        return Object.assign({}, figure, {
            data: filteredData.concat([
                {
                    type: 'scattermap',
                    lat: [gauge.latitude],
                    lon: [gauge.longitude],
                    mode: 'markers',
                    marker: {size: 28, color: 'rgba(255, 69, 0, 0.4)'},
                    showlegend: false,
                    hoverinfo: 'skip',
                    name: 'Selection Outer Ring'
                },
                {
                    type: 'scattermap',
                    lat: [gauge.latitude],
                    lon: [gauge.longitude],
                    mode: 'markers',
                    marker: {size: 16, color: '#FF4500'},
                    showlegend: false,
                    hoverinfo: 'skip',
                    name: 'Selected Gauge'
                }
            ])
        });
    }
    """,
    Output('gauge-map', 'figure', allow_duplicate=True),
    Input('selected-gauge-store', 'data'),
    [State('gauges-store', 'data'),
     State('gauge-map', 'figure'),
     State('map-color-mode', 'value')],
    prevent_initial_call=True,
)


# Callback: manage history-mode-store and history buttons visibility
@app.callback(
    [Output('history-mode-store', 'data'),
     Output('history-buttons-row', 'style')],
    [Input('selected-gauge-store', 'data'),
     Input('show-30yr-history-btn', 'n_clicks'),
     Input('show-full-history-btn', 'n_clicks'),
     Input('show-fast-plot-btn', 'n_clicks')],
    prevent_initial_call=True,
)
def update_history_mode(selected_gauge, n_30yr, n_full, n_fast):
    """Track which history mode the user has selected."""
    from dash import ctx
    triggered = ctx.triggered_id if ctx.triggered_id else None

    buttons_visible = {"display": "block"} if selected_gauge else {"display": "none"}

    if triggered == 'selected-gauge-store':
        # New station selected — reset to fast mode
        return None, buttons_visible
    if triggered == 'show-30yr-history-btn':
        return '30yr', buttons_visible
    if triggered == 'show-full-history-btn':
        return 'all', buttons_visible
    if triggered == 'show-fast-plot-btn':
        return None, buttons_visible

    return None, buttons_visible


# Multi-plot callback: generates all plots for selected site
def parse_highlight_years(text):
    """Parse the sidebar's comma- or space-separated "Years to highlight" text into a list of ints."""
    if not text:
        return []
    return [int(y) for y in _re.split(r'[,\s]+', str(text)) if y.isdigit()]


@app.callback(
    [Output('multi-plot-container', 'children'),
     Output('fast-plot-figure-store', 'data'),
     Output('plot-cache-meta-store', 'data')],
    [Input('selected-gauge-store', 'data'),
     Input('highlight-years-input', 'value'),
     Input('chart-height-dropdown', 'value'),
     Input('plot-options-checklist', 'value'),
     Input('history-mode-store', 'data'),
     Input('dark-mode-store', 'data'),
     Input('refresh-live-plot-btn', 'n_clicks'),
     Input('flow-unit-store', 'data')],
    [State('gauges-store', 'data'),
     State('window-width-store', 'data')],
    Input('flood-levels-option', 'value'),
)
def update_multi_plots(selected_gauge, highlight_years_text, chart_height, plot_options,
                       history_mode, dark_mode, refresh_n_clicks, flow_unit, gauges_data, window_width,
                       flood_levels_option=None):
    """Generate and display all streamflow plots for the selected site."""
    if not selected_gauge:
        return [html.P("Select a gauge on the map to view streamflow plots.", className="text-muted")], None, None

    triggered_id = callback_context.triggered_id if callback_context.triggered else None
    force_live = (triggered_id == 'refresh-live-plot-btn')
    flow_unit = flow_unit or 'cfs'

    highlight_years = parse_highlight_years(highlight_years_text)

    # Get station name and NWRFC ID
    station_name = "Unknown Station"
    nwrfc_id = None
    if gauges_data:
        for gauge in gauges_data:
            if gauge.get('site_id') == selected_gauge:
                station_name = gauge.get('station_name', 'Unknown Station')
                nwrfc_id = gauge.get('nwrfc_id')
                break

    if history_mode in ('30yr', 'all'):
        data_source_text = data_manager.get_data_source_info().get('source_name', 'Unknown')
    else:
        data_source_text = "Local Stats Cache"

    # Calculate current water year
    today = datetime.today()
    current_wy = today.year + 1 if today.month >= 10 else today.year
    if current_wy not in highlight_years:
        highlight_years.append(current_wy)

    # Fetch NWRFC and ResidCast forecasts (fast — small payloads)
    forecast_data = None
    try:
        forecast_data = data_manager.get_nwrfc_forecasts(selected_gauge, num_runs=5, display_unit=flow_unit)
    except Exception as e:
        logger.warning(f"Forecast fetch failed for {selected_gauge}: {e}")
    resid_cast_data = data_manager.get_resid_cast_forecasts(selected_gauge, num_runs=5, display_unit=flow_unit)
    blended_data = data_manager.get_blended_forecasts(selected_gauge, num_runs=5, display_unit=flow_unit)
    ensemble_data = data_manager.get_ensemble_forecasts(selected_gauge, display_unit=flow_unit)
    # Recent-performance overlay: fetched only when its plot option is ticked.
    recent_verification = None
    if 'recent_performance' in (plot_options or []):
        recent_verification = data_manager.get_recent_verification(selected_gauge)
    flood_info = None
    try:
        flood_info = data_manager.get_flood_levels(selected_gauge)
    except Exception as e:
        logger.warning(f"Flood levels failed for {selected_gauge}: {e}")
    flood_panel = build_flood_panel(
        flood_info, unit=flow_unit,
        peak_flow_missing=data_manager.flood_peak_flow_missing(selected_gauge))

    # ── Water year plot: fast vs full-history paths ───────────────────────
    fast_fig_dict = None
    cache_meta = None

    if history_mode in ('30yr', 'all'):
        # Full history path: fetch complete record, render with year traces
        streamflow_data = data_manager.get_streamflow_data(selected_gauge, display_unit=flow_unit)
        if streamflow_data is None or streamflow_data.empty:
            return [dbc.Alert(f"No streamflow data available for site {selected_gauge}", color="warning"), flood_panel], None, None
        wy_fig = viz_manager.create_streamflow_plot(
            selected_gauge, streamflow_data,
            plot_type='water_year',
            highlight_years=highlight_years,
            show_percentiles=True, show_statistics=True,
            data_manager=data_manager,
            forecast_data=forecast_data,
            resid_cast_data=resid_cast_data,
            blended_data=blended_data,
            ensemble_data=ensemble_data,
            history_mode=history_mode,
            unit=flow_unit,
        )
    else:
        # Fast path: serve the historical hydrograph from the plot cache when
        # available, else compute and cache it. Either way the forecast overlays
        # are drawn fresh below, never served from the cache: an entry is valid
        # until Oct 1, so a cached fan would keep plotting the issue date it was
        # built with (ARCHITECTURE.md §6.6 one layer up). See
        # viz_manager.add_forecast_layers.
        use_plot_cache = (flow_unit == 'cfs')  # cached figures are always cfs
        if use_plot_cache and not force_live and plot_cache_manager.exists(selected_gauge):
            fig_dict, generated_at = plot_cache_manager.get(selected_gauge)
            if fig_dict is not None:
                wy_fig = go.Figure(fig_dict)
                age = plot_cache_manager.age_seconds(selected_gauge)
                cache_meta = {
                    'cached': True,
                    'generated_at': generated_at.isoformat(),
                    'age_seconds': age,
                }
                # The badge beside this figure reads the figure, so the fan has
                # to be on it before the card is built.
                wy_fig = viz_manager.add_forecast_layers(
                    wy_fig,
                    forecast_data=forecast_data,
                    resid_cast_data=resid_cast_data,
                    blended_data=blended_data,
                    ensemble_data=ensemble_data,
                    unit=flow_unit,
                    recent_verification=recent_verification,
                )
                fast_fig_dict = wy_fig.to_dict()
            else:
                force_live = True  # cache read failed, fall through to live

        if force_live or not use_plot_cache or not plot_cache_manager.exists(selected_gauge) or fast_fig_dict is None:
            current_year_data = data_manager.get_current_year_data(selected_gauge, display_unit=flow_unit)
            statistics = data_manager.get_flow_statistics(selected_gauge, display_unit=flow_unit)
            if current_year_data is None or current_year_data.empty:
                # Station has no current water-year data (inactive/historical).
                # Fall back to full period of record so historical stations are still viewable.
                streamflow_data = data_manager.get_streamflow_data(selected_gauge, display_unit=flow_unit)
                if streamflow_data is None or streamflow_data.empty:
                    return [dbc.Alert(f"No streamflow data available for site {selected_gauge}", color="warning"), flood_panel], None, None
                wy_fig = viz_manager.create_streamflow_plot(
                    selected_gauge, streamflow_data,
                    plot_type='water_year',
                    highlight_years=highlight_years,
                    show_percentiles=True, show_statistics=True,
                    data_manager=data_manager,
                    forecast_data=forecast_data,
                    resid_cast_data=resid_cast_data,
                    blended_data=blended_data,
                    ensemble_data=ensemble_data,
                    history_mode='all',
                    unit=flow_unit,
                )
                now_iso = datetime.now().isoformat()
                cache_meta = {'cached': False, 'generated_at': now_iso, 'age_seconds': 0}
                fast_fig_dict = wy_fig.to_dict()
            else:
                # Build and cache the historical half, then overlay the
                # forecasts. Saving before the overlays is what keeps a stale
                # fan out of the cache in the first place.
                wy_fig = viz_manager.create_water_year_base(
                    site_id=selected_gauge,
                    current_year_data=current_year_data,
                    statistics=statistics,
                    data_manager=data_manager,
                    unit=flow_unit,
                )
                if use_plot_cache:
                    plot_cache_manager.save(selected_gauge, wy_fig)
                wy_fig = viz_manager.add_forecast_layers(
                    wy_fig,
                    forecast_data=forecast_data,
                    resid_cast_data=resid_cast_data,
                    blended_data=blended_data,
                    ensemble_data=ensemble_data,
                    unit=flow_unit,
                    recent_verification=recent_verification,
                )
                now_iso = datetime.now().isoformat()
                cache_meta = {'cached': False, 'generated_at': now_iso, 'age_seconds': 0}
                fast_fig_dict = wy_fig.to_dict()

    # Flood levels go on last: which ones are drawn depends on how high everything else reaches.
    if flood_levels_option is None or 'show' in flood_levels_option:
        wy_fig = viz_manager.add_flood_levels(wy_fig, flood_info, unit=flow_unit)

    # ── Build plot option config ───────────────────────────────────────────
    selected_options = plot_options or []
    graph_config = {
        "displaylogo": False,
        "displayModeBar": "hover" if "show_toolbar" in selected_options else False,
        "scrollZoom": "enable_zoom" in selected_options,
        "doubleClick": "autosize" if "enable_zoom" in selected_options else "reset",
    }
    effective_height = min(chart_height, 400) if window_width and window_width < 600 else chart_height
    graph_style = {"height": f"{effective_height}px"}
    if "responsive" in selected_options:
        graph_style["width"] = "100%"

    site_label = f"USGS {selected_gauge}"
    if nwrfc_id:
        site_label += f" / NWRFC {nwrfc_id}"

    def _card(title, fig, graph_id=None):
        plot_theme.apply_theme(fig, bool(dark_mode))
        fig.update_layout(hovermode='x unified')
        graph_kwargs = dict(figure=fig, config=graph_config, style=graph_style)
        if graph_id:
            graph_kwargs['id'] = graph_id
        return dbc.Card([
            dbc.CardHeader([
                html.Div(f"{title} — {site_label} — {station_name}",
                         style={'fontWeight': 'bold'}),
                html.Div(f"Data Source: {data_source_text}",
                         style={'fontSize': '0.9em', 'fontWeight': 'normal', 'color': '#6c757d'}),
                # Age of the Product A forecast drawn on *this* figure, or an
                # explicit "no forecast" note. Read off the figure so a plot
                # served from plot_cache_manager can never be badged fresher
                # than the traces it actually carries.
                product_a_badge(fig),
            ]),
            dbc.CardBody([dcc.Graph(**graph_kwargs)])
        ], className="mb-3")

    return ([_card("Water Year Plot", wy_fig, graph_id='water-year-graph'), flood_panel],
            fast_fig_dict, cache_meta)


def _format_cache_age(seconds: float) -> str:
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{int(seconds / 60)}m ago"
    if seconds < 86400:
        return f"{seconds / 3600:.1f}h ago"
    return f"{int(seconds / 86400)}d ago"


@app.callback(
    [Output('refresh-live-plot-btn', 'disabled'),
     Output('refresh-live-plot-btn', 'style'),
     Output('cache-age-badge', 'children'),
     Output('cache-age-badge', 'color'),
     Output('cache-age-badge', 'style')],
    [Input('selected-gauge-store', 'data'),
     Input('history-mode-store', 'data'),
     Input('plot-cache-meta-store', 'data')],
)
def update_refresh_controls(selected_gauge, history_mode, cache_meta):
    hidden = {'display': 'none'}
    visible = {'display': 'inline-block'}

    if not selected_gauge:
        return True, hidden, "", "secondary", hidden

    in_history_mode = history_mode in ('30yr', 'all')
    disabled = in_history_mode

    if cache_meta and not in_history_mode:
        if cache_meta.get('cached'):
            age_str = _format_cache_age(cache_meta.get('age_seconds', 0))
            badge_text = f"⏱ Cached {age_str}"
            badge_color = "secondary"
        else:
            badge_text = "⚡ Live"
            badge_color = "success"
        badge_style = {'display': 'inline-block', 'fontSize': '11px', 'cursor': 'default'}
    else:
        badge_text = ""
        badge_color = "secondary"
        badge_style = hidden

    return disabled, visible, badge_text, badge_color, badge_style


# ── Period-of-record lazy-load callbacks ──────────────────────────────────────

@app.callback(
    [Output('annual-summary-requested', 'data'),
     Output('annual-summary-prompt-row', 'style'),
     Output('annual-summary-container', 'children', allow_duplicate=True)],
    [Input('selected-gauge-store', 'data'),
     Input('load-annual-summary-btn', 'n_clicks')],
    prevent_initial_call=True,
)
def toggle_annual_summary_requested(selected_gauge, n_clicks):
    """Reset to False on new gauge selection; set True when button clicked."""
    from dash import ctx
    triggered = ctx.triggered_id if ctx.triggered_id else None
    prompt_visible = {"display": "block"} if selected_gauge else {"display": "none"}
    if triggered == 'load-annual-summary-btn' and n_clicks:
        return True, {"display": "none"}, no_update
    # New gauge selected — clear container directly (no spinner) and reset state
    return False, prompt_visible, []


@app.callback(
    Output('annual-summary-container', 'children'),
    [Input('annual-summary-requested', 'data'),
     Input('flow-unit-store', 'data')],
    [State('dark-mode-store', 'data'),
     State('selected-gauge-store', 'data'),
     State('gauges-store', 'data'),
     State('chart-height-dropdown', 'value'),
     State('plot-options-checklist', 'value'),
     State('window-width-store', 'data')],
    prevent_initial_call=True,
)
def render_annual_summary(requested, flow_unit, dark_mode, selected_gauge, gauges_data,
                          chart_height, plot_options, window_width):
    """Render period-of-record plots only when explicitly requested via button."""
    from dash.exceptions import PreventUpdate
    flow_unit = flow_unit or 'cfs'
    if not requested or not selected_gauge:
        raise PreventUpdate

    # ── Full render ───────────────────────────────────────────────────────────
    station_name = "Unknown Station"
    nwrfc_id = None
    if gauges_data:
        for gauge in gauges_data:
            if gauge.get('site_id') == selected_gauge:
                station_name = gauge.get('station_name', 'Unknown Station')
                nwrfc_id = gauge.get('nwrfc_id')
                break

    streamflow_data = data_manager.get_streamflow_data(selected_gauge, display_unit=flow_unit)
    if streamflow_data is None or streamflow_data.empty:
        return [dbc.Alert(
            f"No historical data available for site {selected_gauge}.",
            color="warning", className="mb-3",
        )]

    data_source_text = data_manager.get_data_source_info().get('source_name', 'Unknown')
    site_label = f"USGS {selected_gauge}"
    if nwrfc_id:
        site_label += f" / NWRFC {nwrfc_id}"

    selected_options = plot_options or []
    graph_config = {
        "displaylogo": False,
        "displayModeBar": "hover" if "show_toolbar" in selected_options else False,
        "scrollZoom": "enable_zoom" in selected_options,
        "doubleClick": "autosize" if "enable_zoom" in selected_options else "reset",
    }
    effective_height = min(chart_height, 400) if window_width and window_width < 600 else chart_height
    graph_style = {"height": f"{effective_height}px"}
    if "responsive" in selected_options:
        graph_style["width"] = "100%"

    def _por_card(title, fig):
        plot_theme.apply_theme(fig, bool(dark_mode))
        return dbc.Card([
            dbc.CardHeader([
                html.Div(f"{title} — {site_label} — {station_name}",
                         style={'fontWeight': 'bold'}),
                html.Div(f"Data Source: {data_source_text}",
                         style={'fontSize': '0.9em', 'fontWeight': 'normal', 'color': '#6c757d'}),
            ]),
            dbc.CardBody([dcc.Graph(figure=fig, config=graph_config, style=graph_style)])
        ], className="mb-3")

    cards = []
    for title, plot_type in [("Annual Summary", "annual"), ("Flow Duration Curve", "flow_duration")]:
        try:
            if plot_type == "flow_duration":
                fig = viz_manager.create_flow_duration_curve(selected_gauge, streamflow_data, unit=flow_unit)
            else:
                fig = viz_manager.create_streamflow_plot(
                    selected_gauge, streamflow_data,
                    plot_type=plot_type,
                    highlight_years=[],
                    show_percentiles=True, show_statistics=True,
                    data_manager=data_manager,
                    unit=flow_unit,
                )
            cards.append(_por_card(title, fig))
        except Exception as e:
            logger.error(f"Error creating {plot_type} plot: {e}", exc_info=True)
            cards.append(dbc.Alert(
                f"Error generating {title}: {str(e)}", color="warning", className="mb-3"
            ))

    return cards


# ── Forecast verification tab (lazy: nothing is fetched until it is opened) ───

def render_verification(active_tab, selected_gauge, flow_unit, dark_mode):
    """Fill the Forecast verification tab for the selected gauge."""
    from dash.exceptions import PreventUpdate
    from usgs_dashboard.components.verification_panel import build_verification_panel
    if active_tab != 'tab-verification' or not selected_gauge:
        raise PreventUpdate
    result = data_manager.get_recent_verification(selected_gauge)
    return build_verification_panel(result, unit=flow_unit or 'cfs', dark_mode=bool(dark_mode))


if VERIFICATION_ENABLED:
    # Registered only with the tabs in the layout; test_layout_ids rejects a
    # callback whose ids the layout does not have.
    app.callback(
        Output('verification-container', 'children'),
        [Input('detail-analysis-tabs', 'active_tab'),
         Input('selected-gauge-store', 'data'),
         Input('flow-unit-store', 'data'),
         Input('dark-mode-store', 'data')],
    )(render_verification)

    # Metric and axis-scale switches: the panel already holds every figure, so
    # the browser swaps them without another server call (plan 4e, B8).
    app.clientside_callback(
        """
        function(metric, figures) {
            return (figures && figures[metric]) || window.dash_clientside.no_update;
        }
        """,
        Output({'type': 'verification-lead-bars', 'index': MATCH}, 'figure'),
        Input({'type': 'verification-metric', 'index': MATCH}, 'value'),
        State({'type': 'verification-metric-figures', 'index': MATCH}, 'data'),
    )
    app.clientside_callback(
        """
        function(scales, stores) {
            var figures = stores && stores[0] && stores[0][scales && scales[0]];
            return figures || window.dash_clientside.no_update;
        }
        """,
        Output({'type': 'verification-scatter', 'index': ALL}, 'figure'),
        Input({'type': 'verification-scatter-scale', 'index': ALL}, 'value'),
        State({'type': 'verification-scatter-figures', 'index': ALL}, 'data'),
    )


# ── Water Year Volume card (observed; independent of the cfs/cms toggle) ──────

@app.callback(
    Output('wyv-section', 'style'),
    Input('annual-summary-requested', 'data'),
    prevent_initial_call=True,
)
def toggle_wyv_section(requested):
    """Show the card with the other period-of-record cards; hide it on a new gauge."""
    return {"display": "block"} if requested else {"display": "none"}


@app.callback(
    [Output('wyv-graph', 'figure'),
     Output('wyv-graph', 'config'),
     Output('wyv-graph', 'style'),
     Output('wyv-title', 'children')],
    Input('annual-summary-requested', 'data'),
    Input('wyv-mode', 'value'),
    Input('wyv-unit', 'value'),
    Input('dark-mode-store', 'data'),
    State('selected-gauge-store', 'data'),
    State('gauges-store', 'data'),
    State('chart-height-dropdown', 'value'),
    State('plot-options-checklist', 'value'),
    State('window-width-store', 'data'),
    Input('highlight-years-input', 'value'),   # last, so the original 9-argument call still works
    prevent_initial_call=True,
)
def render_water_year_volume(requested, mode, vol_unit, dark_mode, selected_gauge, gauges_data,
                             chart_height, plot_options, window_width, highlight_text=None):
    """Render the Water Year Volume figure (data logic lives in data_manager/viz_manager)."""
    selected_options = plot_options or []
    config = {
        "displaylogo": False,
        "displayModeBar": "hover" if "show_toolbar" in selected_options else False,
        "scrollZoom": "enable_zoom" in selected_options,
        "doubleClick": "autosize" if "enable_zoom" in selected_options else "reset",
    }
    height = min(chart_height, 400) if window_width and window_width < 600 else chart_height
    style = {"height": f"{height}px"}
    if "responsive" in selected_options:
        style["width"] = "100%"

    if not requested or not selected_gauge:
        return go.Figure(), config, style, "Water Year Volume"

    station_name = next((g.get('station_name', 'Unknown Station') for g in (gauges_data or [])
                         if g.get('site_id') == selected_gauge), 'Unknown Station')
    title = f"Water Year Volume — USGS {selected_gauge} — {station_name}"
    vol = data_manager.get_water_year_volume(selected_gauge)
    # Same list (and so the same per-year colors) the Water Year Plot builds.
    highlight_years = parse_highlight_years(highlight_text)
    today = datetime.today()
    current_wy = today.year + 1 if today.month >= 10 else today.year
    if current_wy not in highlight_years:
        highlight_years.append(current_wy)
    fig = viz_manager.create_water_year_volume_plot(
        selected_gauge, vol, mode or 'cumulative', vol_unit or 'kaf', bool(dark_mode),
        highlight_years=highlight_years)
    return fig, config, style, title


# Callbacks to populate dropdown options
@app.callback(
    [Output("basin-filter", "options"),
     Output("huc-filter", "options")],
    [Input("state-filter", "value")]
)
def update_dropdown_options(selected_states):
    """Update basin and HUC options based on selected states."""
    try:
        filters_df = data_manager.get_filters_table()
        
        if selected_states:
            state_filtered = filters_df[filters_df['state'].isin(selected_states)]
        else:
            state_filtered = filters_df
        
        # Get unique basins - convert to string and filter out invalid values
        basins = state_filtered['basin'].dropna().unique()
        basins_str = [str(b) for b in basins if b and not isinstance(b, bytes)]
        basin_options = [{"label": basin, "value": basin} for basin in sorted(basins_str)]
        
        # Get unique HUC codes - convert to string and filter out invalid values
        huc_codes = state_filtered['huc_code'].dropna().unique()
        huc_str = [str(h) for h in huc_codes if h and not isinstance(h, bytes)]
        huc_options = [{"label": huc, "value": huc} for huc in sorted(huc_str)]
        
        return basin_options, huc_options
    except Exception as e:
        logger.warning(f"Error updating dropdown options: {e}")
        import traceback
        traceback.print_exc()
        return [], []


# Dynamic filter summary callbacks
@app.callback(
    [Output('filter-summary-text', 'children'),
     Output('state-filter', 'options')],
    Input('gauges-store', 'data')
)
def update_filter_summary(gauges_data):
    """Update the dynamic filter summary text and state options."""
    if not gauges_data:
        return "Loading gauge data...", []
    
    try:
        gauges_df = pd.DataFrame(gauges_data)
        total_sites = len(gauges_df)
        
        # Count sites by state
        state_counts = gauges_df['state'].value_counts()
        
        # Create dynamic state options with current counts
        state_options = []
        state_labels = {
            'OR': 'Oregon',
            'WA': 'Washington', 
            'ID': 'Idaho',
            'MT': 'Montana',
            'CA': 'California',
            'NV': 'Nevada',
            'UT': 'Utah',
            'AZ': 'Arizona',
            'CO': 'Colorado',
            'BC': 'British Columbia'
        }
        
        for state in ['OR', 'WA', 'ID', 'MT', 'CA', 'NV', 'UT', 'AZ', 'CO', 'BC']:
            count = state_counts.get(state, 0)
            if count > 0:  # Only show states that have stations
                # Show active count breakdown if available
                if 'station_status' in gauges_df.columns:
                    state_data = gauges_df[gauges_df['state'] == state]
                    active = (state_data['station_status'] == 'Active').sum()
                    label = f"{state_labels[state]} ({count} sites, {active} active)"
                else:
                    label = f"{state_labels[state]} ({count} sites)"
                state_options.append({"label": label, "value": state})
        
        # Create summary text
        summary_text = f"Filter {total_sites} streamflow gauges (USGS & Environment Canada)"
        
        return summary_text, state_options
        
    except Exception as e:
        logger.warning(f"Error updating filter summary: {e}")
        return "Error loading gauge data", []


# Clear search callback
@app.callback(
    Output("search-input", "value"),
    [Input("clear-search", "n_clicks")],
    prevent_initial_call=True
)
def clear_search(n_clicks):
    """Clear the search input."""
    if n_clicks:
        return ""
    return no_update


# Simplified filter display callbacks
@app.callback(
    Output("drainage-area-display", "children"),
    [Input("drainage-area-filter", "value")]
)
def update_drainage_display(value):
    """Update drainage area display."""
    if value:
        return f"Selected: {value[0]:,} - {value[1]:,} sq mi"
    return ""


# Real-time filter info callback
@app.callback(
    Output("realtime-filter-info", "children"),
    [Input("gauges-store", "data")],
    prevent_initial_call=True
)
def update_realtime_filter_info(gauges_data):
    """Update the real-time filter info text with station count."""
    if not gauges_data:
        return "Loading real-time station data..."
    
    try:
        # Get sites with real-time data
        realtime_sites = data_manager.get_sites_with_realtime_data()
        total_sites = len(gauges_data)
        realtime_count = len(realtime_sites)
        
        if realtime_count > 0:
            return f"Stations with enhanced visualizations: {realtime_count} of {total_sites} ({realtime_count/total_sites*100:.0f}%)"
        else:
            return "No real-time data currently available"
    except Exception as e:
        logger.warning(f"Error updating real-time filter info: {e}")
        return "Real-time data status unavailable"


from usgs_dashboard.components.map_component import (
    FLOOD_CLASS_CONFIG, PERCENTILE_GROUP_CONFIG as _PG_CONFIG, flood_class_label,
)
# Map condition label → exact hex color used for map markers (single source of truth)
_CONDITION_COLORS = {cfg[1]: cfg[2] for cfg in _PG_CONFIG}
_CONDITION_COLORS.update({
    flood_class_label(cls, view): cfg['color']
    for cls, cfg in FLOOD_CLASS_CONFIG.items() for view in ('forecast', 'now')
})

def _condition_color(label: str) -> str:
    return _CONDITION_COLORS.get(label, '#aaaaaa')


@app.callback(
    Output('map-tooltip-store', 'data'),
    Output('map-hover-info-text', 'children'),
    Input('gauge-map', 'hoverData'),
    prevent_initial_call=True,
)
def update_map_tooltip_store(hover_data):
    """Populate station info panel and store; clientside callback handles positioning."""
    from usgs_dashboard.data import png_cache_manager as _png_mgr

    if not hover_data or not hover_data.get('points'):
        return {'show': False}, []

    pt = hover_data['points'][0]
    customdata = pt.get('customdata')
    if not customdata:
        return {'show': False}, []

    site_id    = str(customdata[0])
    state      = customdata[1] or ''
    area       = customdata[2] or 'N/A'
    years      = customdata[3] or 'N/A'
    lat        = customdata[5] or 0
    lon        = customdata[6] or 0
    name       = customdata[8] or site_id
    condition  = customdata[9] or 'Unknown'
    cond_color = _condition_color(condition)
    # Flood mode adds which view the condition is for, and the other view's condition.
    cond_key, cond_other = customdata[10:12] if len(customdata) > 11 else ("Condition", None)

    has_png = _png_mgr.exists(site_id)
    if has_png:
        mtime = int(_png_mgr.get_path(site_id).stat().st_mtime)
        src = f"/plot-png/{site_id}?v={mtime}"
    else:
        src = ''

    # Classes (not inline colors): the hover card is a light card in both themes; see assets/theme.css.
    info = html.Div([
        html.Div(name, className="hover-name"),
        html.Hr(className="hover-rule"),
        html.Div([
            html.Span("Site ", className="hover-key"),
            html.Span(site_id, className="hover-val hover-mono me-3"),
            html.Span("State ", className="hover-key"),
            html.Span(state, className="hover-val"),
        ]),
        html.Div([
            html.Span("Area ", className="hover-key"),
            html.Span(area, className="hover-val me-3"),
            html.Span("Record ", className="hover-key"),
            html.Span(years, className="hover-val"),
        ]),
        html.Div([
            html.Span(f"{cond_key} ", className="hover-key"),
            html.Span(className="hover-dot", style={'backgroundColor': cond_color}),
            html.Span(condition, className="hover-val hover-strong"),
        ]),
        html.Div(cond_other, className="hover-key") if cond_other else None,
        html.Div(f"{lat:.4f}°N, {lon:.4f}°W", className="hover-coord"),
    ])

    return {'show': True, 'src': src, 'has_png': has_png}, info


# Map hover panel: hand the panel's visibility and placement to hover_zoom.js, which
# is its sole owner. This callback only fills in the thumbnail — it must never
# output 'map-hover-panel'.'style' (see the comment in hover_zoom.js).
app.clientside_callback(
    """
    function(storeData) {
        var noUpdate = window.dash_clientside.no_update;

        if (!storeData || !storeData.show) {
            if (window._hideHoverPanel) { window._hideHoverPanel(false); }
            return [noUpdate, {'display': 'none'}];
        }

        if (window._showHoverPanel) { window._showHoverPanel(storeData); }

        var imgStyle = storeData.has_png
            ? {'display': 'block', 'width': '462px', 'height': '268px', 'borderRadius': '0 0 6px 6px'}
            : {'display': 'none'};

        return [storeData.src || '', imgStyle];
    }
    """,
    [Output('map-hover-tooltip-img', 'src'),
     Output('map-hover-tooltip-img', 'style')],
    Input('map-tooltip-store', 'data'),
)


# Map legend: built in the browser from the figure's traces so the rail legend always
# matches what is drawn (percentile bands with counts, NWRFC marker, HUC boundary layers).
# Click handling lives in assets/map_legend.js.
app.clientside_callback(
    """
    function(fig) {
        var data = (fig && fig.data) || [];
        var items = [], groups = {};
        data.forEach(function(t, i) {
            if (!t) { return; }
            var g = t.legendgroup;
            if (g && groups[g] !== undefined) { items[groups[g]].idx.push(i); return; }
            if (t.showlegend === false || !t.name) { return; }
            var isLine = t.mode === 'lines';
            var c = isLine ? (t.line && t.line.color) : (t.marker && t.marker.color);
            items.push({
                idx: [i], line: isLine, name: t.name, rank: t.legendrank || 1000,
                hollow: g === 'no_data',
                color: (typeof c === 'string') ? c : '#888888',
                off: t.visible === 'legendonly' || t.visible === false
            });
            if (g) { groups[g] = items.length - 1; }
        });
        items.sort(function(a, b) { return a.rank - b.rank; });
        return items.map(function(it) {
            var m = /^(.*?)\\s*\\((\\d[\\d,]*)\\)$/.exec(it.name);
            var label = m ? m[1] : it.name, count = m ? m[2] : '';
            return {namespace: 'dash_html_components', type: 'Button', props: {
                className: 'legend-item' + (it.off ? ' is-off' : ''),
                'data-traces': it.idx.join(','),
                'aria-pressed': it.off ? 'false' : 'true',
                title: 'Show / hide on map',
                children: [
                    {namespace: 'dash_html_components', type: 'Span', props: {
                        className: it.line ? 'legend-swatch legend-swatch-line' : 'legend-swatch',
                        style: it.hollow ? {border: '3px solid ' + it.color} : {backgroundColor: it.color}}},
                    {namespace: 'dash_html_components', type: 'Span', props: {className: 'legend-label', children: label}},
                    {namespace: 'dash_html_components', type: 'Span', props: {className: 'legend-count', children: count}}
                ]}};
        });
    }
    """,
    Output('map-legend', 'children'),
    Input('gauge-map', 'figure'),
)


# Detail panel collapse (wide screens): toggles a class on the workspace grid. Pure CSS does the layout.
app.clientside_callback(
    """
    function(n) {
        var collapsed = !!(n && n % 2 === 1);
        // Plotly only re-measures on window resize; nudge it after the grid transition.
        setTimeout(function() { window.dispatchEvent(new Event('resize')); }, 260);
        return ['workspace' + (collapsed ? ' panel-collapsed' : ''), collapsed ? 'Expand' : 'Collapse'];
    }
    """,
    [Output('workspace', 'className'),
     Output('detail-collapse-btn', 'children')],
    Input('detail-collapse-btn', 'n_clicks'),
)


# Dark mode: pure clientside toggle — no server round-trip needed
app.clientside_callback(
    """
    function(n_clicks) {
        if (!n_clicks) { return [window.dash_clientside.no_update, window.dash_clientside.no_update]; }
        var isDark = document.body.classList.toggle('dark-mode');
        return [isDark ? 'Light Mode' : 'Dark Mode', isDark];
    }
    """,
    [Output('dark-mode-btn', 'children'),
     Output('dark-mode-store', 'data')],
    Input('dark-mode-btn', 'n_clicks'),
    prevent_initial_call=True,
)

# Mirror the flow-unit radio into its store (plot callbacks read the store)
app.clientside_callback(
    "function(v) { return v || 'cfs'; }",
    Output('flow-unit-store', 'data'),
    Input('flow-unit-toggle', 'value'),
)


# Sidebar toggle callback (desktop + mobile)
@app.callback(
    [Output("sidebar-col", "className"),
     Output("sidebar-toggle-btn", "children"),
     Output("main-content-wrapper", "className"),
     Output("mobile-sidebar-btn", "children")],
    [Input("sidebar-toggle-btn", "n_clicks"),
     Input("mobile-sidebar-btn", "n_clicks")],
    [State("sidebar-col", "className")],
    prevent_initial_call=False
)
def toggle_sidebar(desktop_clicks, mobile_clicks, current_class):
    """Toggle sidebar visibility for desktop and mobile."""
    ctx = callback_context
    trigger = ctx.triggered[0]['prop_id'].split('.')[0] if ctx.triggered else None

    if trigger == "mobile-sidebar-btn":
        # Mobile toggle: show full-width or hide
        current_class = current_class or ""
        if "d-block" in current_class and "d-none" not in current_class:
            # Currently visible on mobile -> hide
            return ("sidebar-col d-none d-lg-block",
                    "Hide filters", "main-content-col flex-grow-1", "Filters")
        else:
            # Currently hidden on mobile -> show full-width
            return ("sidebar-col d-block",
                    "Hide filters", "main-content-col flex-grow-1", "Close")

    if trigger == "sidebar-toggle-btn":
        # Desktop toggle
        is_hidden = desktop_clicks and (desktop_clicks % 2 == 1)
        if is_hidden:
            return ("sidebar-col d-none",
                    "Show filters", "main-content-col w-100", "Filters")
        else:
            return ("sidebar-col d-none d-lg-block",
                    "Hide filters", "main-content-col flex-grow-1", "Filters")

    # Default state (initial load)
    return ("sidebar-col d-none d-lg-block",
            "Hide filters", "main-content-col flex-grow-1", "Filters")


# =============================================
# ADMIN INTERFACE CALLBACKS
# =============================================

@app.callback(
    Output('admin-tab-content', 'children'),
    [Input('admin-dashboard-tab', 'n_clicks'),
     Input('admin-stations-tab', 'n_clicks'),
     Input('admin-schedules-tab', 'n_clicks'),
     Input('admin-monitoring-tab', 'n_clicks')],
    [State('admin-tab-content', 'children')]
)
def update_admin_tab_content(dash_clicks, station_clicks, 
                           schedule_clicks, monitor_clicks, current_content):
    """Update admin tab content based on selected tab."""
    from dashboard_admin import (get_system_health_display, 
                                get_recent_activity_table)
    
    ctx = callback_context
    if not ctx.triggered:
        button_id = 'admin-dashboard-tab'
    else:
        button_id = ctx.triggered[0]['prop_id'].split('.')[0]
    
    # If no button was actually clicked, return current content (prevents refresh interval from resetting tabs)
    if not any([dash_clicks, station_clicks, schedule_clicks, monitor_clicks]):
        return current_content or no_update
    
    try:
        if button_id == 'admin-stations-tab':
            from dashboard_admin import get_stations_table
            return dbc.Container([
                html.H4("🗺️ Station Browser", className="mb-4"),
                
                # Filter controls
                dbc.Row([
                    dbc.Col([
                        dbc.Label("States:"),
                        dcc.Dropdown(
                            id="station-state-filter",
                            options=[
                                {'label': 'Washington', 'value': 'WA'},
                                {'label': 'Oregon', 'value': 'OR'},
                                {'label': 'Idaho', 'value': 'ID'},
                                {'label': 'Montana', 'value': 'MT'},
                                {'label': 'Nevada', 'value': 'NV'},
                                {'label': 'California', 'value': 'CA'}
                            ],
                            multi=True,
                            placeholder="All states"
                        )
                    ], width=3),
                    dbc.Col([
                        dbc.Label("HUC Code:"),
                        dbc.Input(
                            id="station-huc-filter",
                            placeholder="e.g., 1701",
                            type="text"
                        )
                    ], width=2),
                    dbc.Col([
                        dbc.Label("Source:"),
                        dcc.Dropdown(
                            id="station-source-filter",
                            options=[
                                {'label': 'HADS PNW', 'value': 'HADS_PNW'},
                                {'label': 'HADS Columbia', 'value': 'HADS_Columbia'}
                            ],
                            multi=True,
                            placeholder="All sources"
                        )
                    ], width=3),
                    dbc.Col([
                        dbc.Label("Search:"),
                        dbc.Input(
                            id="station-search-filter",
                            placeholder="Name or ID...",
                            type="text"
                        )
                    ], width=3),
                    dbc.Col([
                        dbc.Label("Action:"),
                        dbc.Button("🔍 Filter", id="filter-stations-btn", color="primary", className="w-100")
                    ], width=1)
                ], className="mb-4"),
                
                # Results area
                html.Div(id="stations-table-content", children=[
                    get_stations_table(limit=50)  # Default view
                ])
            ])
        
        elif button_id == 'admin-schedules-tab':
            from dashboard_admin import get_schedules_table
            return dbc.Container([
                html.H4("⏰ Schedule Management", className="mb-4"),
                
                dbc.Row([
                    dbc.Col([
                        dbc.Button("➕ New Schedule", id="new-schedule-btn", color="success", className="me-2", disabled=True),
                        dbc.Button("▶️ Run Selected", id="run-selected-schedule-btn", color="primary", className="me-2"),
                        dbc.Button("🔄 Toggle Selected", id="toggle-schedule-btn", color="warning", className="me-2"),
                        dbc.Button("🔄 Refresh", id="refresh-schedules-btn", color="info")
                    ])
                ], className="mb-4"),
                
                html.Div(id="schedule-status-message"),
                
                html.Div(id="schedules-table-container", children=[get_schedules_table()])
            ])
        
        elif button_id == 'admin-monitoring-tab':
            return dbc.Container([
                html.H4("📊 Collection Monitoring", className="mb-4"),
                dbc.Alert([
                    html.H5("Data Collection Managed by DataOps", className="alert-heading"),
                    html.P("All data collection is handled by the StreamFlow DataOps service."),
                    html.Hr(),
                    html.P([
                        "View collection status and logs at: ",
                        html.A("StreamFlow DataOps Admin",
                               href="https://streamflowops.3rdplaces.io/admin/",
                               target="_blank",
                               className="alert-link")
                    ]),
                ], color="info")
            ])
        
        else:  # Dashboard tab (default)
            return dbc.Container([
                html.H4("📈 System Dashboard", className="mb-4"),
                
                # System health overview
                dbc.Card([
                    dbc.CardHeader("🏥 System Health"),
                    dbc.CardBody([
                        get_system_health_display()
                    ])
                ], className="mb-4"),
                
                # Recent activity
                dbc.Card([
                    dbc.CardHeader("🔄 Recent Collection Activity"),
                    dbc.CardBody([
                        get_recent_activity_table()
                    ])
                ])
            ])
    
    except Exception as e:
        return dbc.Alert(f"Error loading admin content: {e}", color="danger")


@app.callback(
    [Output('admin-dashboard-tab', 'color'),
     Output('admin-stations-tab', 'color'),
     Output('admin-schedules-tab', 'color'),
     Output('admin-monitoring-tab', 'color')],
    [Input('admin-dashboard-tab', 'n_clicks'),
     Input('admin-stations-tab', 'n_clicks'),
     Input('admin-schedules-tab', 'n_clicks'),
     Input('admin-monitoring-tab', 'n_clicks')]
)
def update_admin_tab_styles(dash_clicks, station_clicks, 
                          schedule_clicks, monitor_clicks):
    """Update tab button colors based on active tab."""
    ctx = callback_context
    if not ctx.triggered:
        active_tab = 'admin-dashboard-tab'
    else:
        active_tab = ctx.triggered[0]['prop_id'].split('.')[0]
    
    colors = ['outline-primary'] * 4
    tab_ids = ['admin-dashboard-tab', 'admin-stations-tab', 
               'admin-schedules-tab', 'admin-monitoring-tab']
    
    if active_tab in tab_ids:
        colors[tab_ids.index(active_tab)] = 'primary'
    
    return colors


# Removed filter_stations_table callback - component doesn't exist

@app.callback(
    [Output('system-health-indicators', 'children'),
     Output('recent-activity-table', 'children')],
    [Input('admin-refresh-interval', 'n_intervals'),
     Input('refresh-monitoring-btn', 'n_clicks')]
)
def update_monitoring_displays(n_intervals, refresh_clicks):
    """Update monitoring tab displays - runs every 30 seconds or on refresh button."""
    from dashboard_admin import get_system_health_display, get_recent_activity_table
    
    try:
        return (
            get_system_health_display(),
            get_recent_activity_table()
        )
    except Exception as e:
        error_msg = dbc.Alert(f"Error updating monitoring displays: {e}", color="danger")
        return error_msg, error_msg


@app.callback(
    [Output('schedule-status-message', 'children'),
     Output('schedules-table-container', 'children'),
     Output('toast-container', 'children')],
    [Input('run-selected-schedule-btn', 'n_clicks'),
     Input('toggle-schedule-btn', 'n_clicks'),
     Input('refresh-schedules-btn', 'n_clicks')],
    [State('schedules-table', 'selected_rows'),
     State('schedules-table', 'data')]
)
def handle_schedule_actions(run_clicks, toggle_clicks, refresh_clicks, selected_rows, table_data):
    """
    Handle schedule management actions.
    
    Data collection is managed by StreamFlow DataOps — this dashboard
    only displays data. Schedule management is deferred to the DataOps
    admin interface.
    """
    from dashboard_admin import get_schedules_table
    
    ctx = callback_context
    if not ctx.triggered:
        return "", get_schedules_table(), None
    
    button_id = ctx.triggered[0]['prop_id'].split('.')[0]
    
    # Handle refresh
    if button_id == 'refresh-schedules-btn':
        return "", get_schedules_table(), None
    
    # All management actions redirect to DataOps
    dataops_url = os.environ.get('DATAOPS_API_URL', 'https://streamflowops.3rdplaces.io')
    msg = dbc.Alert([
        html.H5("ℹ️ Data Collection Managed by DataOps", className="alert-heading"),
        html.P("Schedule and collection management is handled by the StreamFlow DataOps system."),
        dbc.Button(
            "Open DataOps Admin",
            href=f"{dataops_url}/admin/",
            target="_blank",
            color="primary",
            size="sm"
        )
    ], color="info", dismissable=True)
    
    return msg, get_schedules_table(), None

@app.callback(
    Output('admin-system-info', 'children'),
    [Input('admin-content', 'style'),
     Input('url', 'pathname')]
)
def update_admin_system_info(admin_style, pathname):
    """Update the admin system information section when admin panel is visible."""
    from dashboard_admin import get_system_info
    
    # Load system info when admin content is visible (display: block)
    if admin_style and admin_style.get('display') == 'block':
        return get_system_info()
    
    # Also load if pathname is /admin (for direct URL access)
    if pathname == '/admin':
        return get_system_info()
    
    return None


if __name__ == '__main__':
    import os
    
    print(f"Starting {APP_TITLE}...")
    print(f"Data source: StreamFlow DataOps API")
    
    # Ensure data directory exists (for local cache)
    os.makedirs('data', exist_ok=True)
    
    # Get port from environment (Render provides this) or default to 8050
    port = int(os.environ.get('PORT', 8050))
    host = os.environ.get('HOST', '0.0.0.0')
    
    # Debug mode off for production
    debug_mode = os.environ.get('DASH_DEBUG', 'False').lower() == 'true'
    
    print(f"Host: {host}")
    print(f"Port: {port}")
    print(f"Debug: {debug_mode}")
    
    if not debug_mode:
        print("Production mode - Dashboard running")
    else:
        print(f"Development mode - Open your browser to: http://localhost:{port}")
    
    app.run(debug=debug_mode, host=host, port=port)