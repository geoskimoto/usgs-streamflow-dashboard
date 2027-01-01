"""
Modern Map Component for USGS Dashboard - MapLibre Implementation

Uses the new px.scatter_map and go.Scattermap (replaces deprecated mapbox).
This should resolve the grey box issue by using the current Plotly map API.
"""

import logging
import plotly.graph_objects as go
import plotly.express as px
import pandas as pd
import numpy as np
import json

logger = logging.getLogger(__name__)
from pathlib import Path
from typing import Dict, List, Optional
from ..utils.flood_status import FLOOD_CLASSES, display_class, site_class
from ..utils.config import (
    MAP_CONFIG, GAUGE_COLORS, MAP_CENTER_LAT, MAP_CENTER_LON,
    MIN_ZOOM_LEVEL, MAX_ZOOM_LEVEL, DEFAULT_ZOOM_LEVEL
)

# Flow-vs-normal classes. The API reports 10 fine percentile bands; the map shows 5 classes
# (the usual "much below ... much above normal" reading), so related bands share one color,
# one legend entry and one trace. Colors are the colorblind-safe palette from assets/theme.css
# (light-theme values, because the basemap stays light in both themes).
# Row: (label, color, opacity, size_factor, [band keys from the API])
_PERCENTILE_CLASSES = [
    ('Much below normal (< 10th)',  '#D55E00', 0.92, 1.20, ['p0_4', 'p5_10']),
    ('Below normal (10th–25th)',    '#E69F00', 0.90, 1.10, ['p11_25']),
    ('Normal (25th–75th)',          '#4C9A7B', 0.88, 1.00, ['p26_50', 'p51_75']),
    # 'p76_100' is the backward-compat alias: remove after StreamflowOps deploys the new band keys
    ('Above normal (75th–90th)',    '#56B4E9', 0.90, 1.10, ['p76_85', 'p86_90', 'p76_100']),
    ('Much above normal (> 90th)',  '#0A4F9C', 0.93, 1.25, ['p91_95', 'p96_98', 'p99_100']),
    # Non-percentile states keep the colors defined in Documentation/DISPLAY_BEHAVIOR_SPEC.md
    ('Active — No Percentile',      '#32CD32', 0.70, 0.90, ['active_no_band']),
    ('No Flow Data',                '#808080', 0.60, 0.90, ['no_data']),
    ('Inactive',                    '#404040', 0.40, 0.80, ['inactive']),
]

# Per-band view of the same table: (band_key, label, color, opacity, size_factor).
PERCENTILE_GROUP_CONFIG = [
    (band, label, color, opacity, size)
    for label, color, opacity, size, bands in _PERCENTILE_CLASSES
    for band in bands
]

PERCENTILE_LABELS = {cfg[0]: cfg[1] for cfg in PERCENTILE_GROUP_CONFIG}

# Flood mode: National Weather Service categories (usgs_dashboard/utils/flood_status.py).
# Sizes are fixed, not scaled by drainage area, so that size means severity. The gray classes are
# also told apart by shape: 'no_data' is a hollow ring, 'no_level' a small faint dot.
FLOOD_CLASS_CONFIG = {
    'no_level': {'label': 'No flood level known',   'color': '#8A8F94', 'opacity': 0.35, 'size': 6},
    'no_data':  {'label': 'No current data',      'color': '#6B7075', 'opacity': 0.80, 'size': 10},
    'none':     {'label': 'No flooding',          'color': '#7FA8C4', 'opacity': 0.95, 'size': 11},
    'action':   {'label': 'Near flood stage',     'color': '#F2C230', 'opacity': 0.95, 'size': 14},
    'minor':    {'label': 'Minor flooding',       'color': '#E8731A', 'opacity': 0.95, 'size': 17},
    'moderate': {'label': 'Moderate flooding',    'color': '#C4161C', 'opacity': 0.95, 'size': 20},
    'major':    {'label': 'Major flooding',       'color': '#5C0A3A', 'opacity': 0.95, 'size': 24},
}
_FLOOD_VIEW_LABELS = {'forecast': 'Forecast peak', 'now': 'Now'}
_FLOOD_NO_DATA_LABELS = {'forecast': 'No current forecast', 'now': 'No current reading'}


def flood_class_label(cls: str, view: str) -> str:
    """Class name for the hover card, where 'no data' says which kind is missing."""
    return _FLOOD_NO_DATA_LABELS[view] if cls == 'no_data' else FLOOD_CLASS_CONFIG[cls]['label']


# Suppress native Plotly hoverlabel — custom map-hover-panel in app.py handles all station info
_HOVERTEMPLATE = "<extra></extra>"


class ModernMapComponent:
    """Modern map component using MapLibre (not deprecated mapbox)."""
    
    def __init__(self):
        """Initialize the modern map component."""
        self.current_gauges = pd.DataFrame()
        self.selected_gauge = None
        # Store last map view state to preserve zoom/pan between rebuilds
        self.last_center = dict(lat=MAP_CENTER_LAT, lon=MAP_CENTER_LON)
        self.last_zoom = DEFAULT_ZOOM_LEVEL
        
        # Watershed boundary data cache
        self._basin_cache = {}
        self._basemaps_dir = Path(__file__).parent.parent.parent / "data" / "basemaps"
        
    def create_gauge_map(self, gauges_df: pd.DataFrame,
                        selected_gauge: Optional[str] = None,
                        map_style: str = 'open-street-map',
                        height: int = 700,
                        auto_fit_bounds: bool = True,
                        percentile_bands: dict = None,
                        color_mode: str = 'percentile',
                        flood_status: dict = None,
                        flood_view: str = 'forecast') -> go.Figure:
        """
        Create interactive map using modern px.scatter_map (no deprecation warnings).
        
        Parameters:
        -----------
        gauges_df : pd.DataFrame
            DataFrame with gauge data including lat, lon, status, etc.
        selected_gauge : str, optional
            Site ID of gauge to highlight
        map_style : str
            Map style ('open-street-map', 'carto-positron', etc.)
        height : int
            Height of the map in pixels (default: 700)
        color_mode : str
            'percentile' (flow vs normal) or 'flood' (NOAA flood category)
        flood_status : dict
            USGSDataManager.get_flood_status(); used in flood mode only
        flood_view : str
            'forecast' (forecast peak) or 'now' (latest reading)
            
        Returns:
        --------
        plotly.graph_objects.Figure
            Interactive map figure
        """
        self.current_gauges = gauges_df.copy()
        self.selected_gauge = selected_gauge
        
        # Handle empty dataframe
        if gauges_df.empty:
            return self._create_empty_map(map_style)
        
        # Calculate optimal map bounds if auto_fit_bounds is enabled
        if auto_fit_bounds:
            self._calculate_optimal_view(gauges_df)
        
        # Prepare data for px.scatter_map
        map_data = self._prepare_map_data(gauges_df, percentile_bands=percentile_bands)
        
        # Create modern map using px.scatter_map (NEW METHOD)
        # Prepare custom_data for tooltips
        # Note: years_of_record column may have been dropped for serialization
        custom_data_fields = [
            'site_id', 'state', 'catchment_area_display', 'years_of_record_display', 'status',
            'latitude', 'longitude', 'size_value', 'station_name'
        ]
        
        # Use go.Scattermap for all map styles with custom tile layers
        flood_mode = color_mode == 'flood'
        fig = self._create_map_with_tiles(
            map_data, gauges_df, height, map_style,
            traces=self._flood_traces(map_data, flood_status, flood_view) if flood_mode else None)
        for trace in fig.data:
            trace.hovertemplate = _HOVERTEMPLATE
        
        # Update layout with modern map configuration
        fig.update_layout(
            margin=dict(r=0, t=0, l=0, b=0),
            font=dict(family="Arial", size=12),
            # The legend is rendered in the filter rail (#map-legend), built from the
            # trace names/colors by a clientside callback in app.py.
            showlegend=False,
            # NEW: hover configuration for modern maps
            hoverlabel=dict(
                bgcolor="white",
                bordercolor="black",
                font=dict(size=12)
            )
        )
        
        # Flood mode leaves both white-dot layers out: there, a white center means "no current data".
        if not flood_mode:
            # Add white inner dots to all colored stations for consistent bordered-circle look
            self._add_station_inner_dots(fig, map_data)

            # Add NWRFC overlay (diamond outline on top of band-colored circles)
            self._add_nwrfc_overlay(fig, map_data)

        # Add selected gauge highlight if specified
        if selected_gauge and selected_gauge in gauges_df['site_id'].values:
            if flood_mode:
                self._add_flood_selection_ring(fig, map_data, selected_gauge, flood_status, flood_view)
            else:
                self._add_selected_gauge_highlight(fig, gauges_df, selected_gauge)

        return fig
    
    def _prepare_map_data(self, gauges_df: pd.DataFrame, percentile_bands: dict = None) -> pd.DataFrame:
        """Prepare data for modern scatter_map visualization."""
        map_data = gauges_df.copy()
        
        # Ensure required columns exist
        if 'status' not in map_data.columns:
            # Use station_status if available, otherwise default
            if 'station_status' in map_data.columns:
                map_data['status'] = map_data['station_status']
            else:
                map_data['status'] = 'Active'  # Default status
        
        # Handle catchment_area (from API in sq km) - convert to display format
        if 'catchment_area' not in map_data.columns:
            map_data['catchment_area'] = None
        
        # Convert catchment/drainage area to display format
        # Check both drainage_area (from CSV in sq mi) and catchment_area (from API in sq km)
        def format_catchment_area(row):
            # First try drainage_area from CSV (already in sq mi)
            if 'drainage_area' in row and pd.notna(row['drainage_area']) and row['drainage_area'] > 0:
                try:
                    return f"{float(row['drainage_area']):,.1f} sq mi"
                except (ValueError, TypeError):
                    pass
            
            # Fall back to catchment_area from API (needs conversion from sq km)
            if pd.notna(row.get('catchment_area')) and row.get('catchment_area'):
                try:
                    sq_mi = float(row['catchment_area']) * 0.386102
                    return f"{sq_mi:,.1f} sq mi"
                except (ValueError, TypeError):
                    pass
            
            return 'N/A'
        
        map_data['catchment_area_display'] = map_data.apply(format_catchment_area, axis=1)
        
        # Ensure drainage_area exists for marker sizing
        # Use CSV drainage_area if available, otherwise try converting catchment_area
        if 'drainage_area' not in map_data.columns:
            map_data['drainage_area'] = pd.to_numeric(map_data['catchment_area'], errors='coerce') * 0.386102
        
        # Fill NaN drainage_area with default for sizing
        map_data['drainage_area'] = map_data['drainage_area'].fillna(100)
        
        # Handle years_of_record display
        def format_years_of_record(row):
            # Try years_of_record from API first
            if 'years_of_record' in row and pd.notna(row['years_of_record']):
                try:
                    years = int(float(row['years_of_record']))
                    return f"{years} years"
                except (ValueError, TypeError):
                    pass
            
            # Try to calculate from record dates
            if 'record_start_date' in row and 'record_end_date' in row:
                if pd.notna(row['record_start_date']) and pd.notna(row['record_end_date']):
                    try:
                        start = pd.to_datetime(row['record_start_date'])
                        end = pd.to_datetime(row['record_end_date'])
                        years = (end - start).days / 365.25
                        return f"{int(years)} years"
                    except Exception:
                        pass
            
            # Fall back to num_water_years if available
            if 'num_water_years' in row and pd.notna(row['num_water_years']):
                try:
                    years = int(row['num_water_years'])
                    return f"{years} years"
                except (ValueError, TypeError):
                    pass
            
            return 'N/A'
        
        map_data['years_of_record_display'] = map_data.apply(format_years_of_record, axis=1)
            
        # Create size values for markers (normalized) - Increased for better visibility
        if 'drainage_area' in map_data.columns and map_data['drainage_area'].notna().any():
            size_values = map_data['drainage_area'].fillna(100)
            # Normalize to reasonable marker sizes (10-25) - Increased from (5-20)
            size_min, size_max = size_values.min(), size_values.max()
            if size_max > size_min:
                normalized_size = 10 + 15 * (size_values - size_min) / (size_max - size_min)
            else:
                normalized_size = pd.Series([15] * len(size_values), index=size_values.index)
        else:
            normalized_size = pd.Series([15] * len(map_data), index=map_data.index)
            
        map_data['size_value'] = normalized_size

        # Assign map_group: prefer percentile band, fall back to status
        if percentile_bands:
            station_col = 'station_number' if 'station_number' in map_data.columns else 'site_id'
            map_data['map_group'] = map_data[station_col].map(percentile_bands)
            no_band = map_data['map_group'].isna()
            map_data.loc[no_band & (map_data['status'] == 'Inactive'), 'map_group'] = 'inactive'
            map_data.loc[no_band & (map_data['status'] == 'Active'), 'map_group'] = 'active_no_band'
            map_data.loc[no_band & (map_data['status'] != 'Active') & (map_data['status'] != 'Inactive'), 'map_group'] = 'no_data'
        else:
            map_data['map_group'] = map_data['status'].map(
                {'Active': 'active_no_band', 'Inactive': 'inactive'}
            ).fillna('no_data')

        known_keys = {cfg[0] for cfg in PERCENTILE_GROUP_CONFIG}
        unknown = set(map_data['map_group'].dropna().unique()) - known_keys
        if unknown:
            logger.warning(f"Unknown percentile band keys from API (will not render): {unknown}")

        map_data['percentile_label'] = map_data['map_group'].map(PERCENTILE_LABELS).fillna('Unknown')

        return map_data
    
    # Tile layer configs keyed by map_style value
    _TILE_CONFIGS = {
        'usgs-national': {
            'url': 'https://basemap.nationalmap.gov/arcgis/rest/services/USGSHydroCached/MapServer/tile/{z}/{y}/{x}',
            'attribution': 'United States Geological Survey',
            'label': 'USGS National Map',
        },
        'stamen-terrain': {
            'url': 'https://basemaps.cartocdn.com/rastertiles/voyager/{z}/{x}/{y}.png',
            'attribution': '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors © <a href="https://carto.com/attributions">CARTO</a>',
            'label': 'Terrain',
        },
        'natgeo': {
            'url': 'https://services.arcgisonline.com/ArcGIS/rest/services/NatGeo_World_Map/MapServer/tile/{z}/{y}/{x}',
            'attribution': 'Esri, National Geographic, DeLorme, HERE, UNEP-WCMC, USGS, NASA, ESA, METI, NRCAN, GEBCO, NOAA, iPC',
            'label': 'National Geographic',
        },
        'esri-satellite': {
            'url': 'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}',
            'attribution': 'Esri, Maxar, Earthstar Geographics, and the GIS User Community',
            'label': 'Satellite',
        },
    }

    def _create_map_with_tiles(self, map_data: pd.DataFrame, gauges_df: pd.DataFrame,
                               height: int = 700, map_style: str = 'usgs-national',
                               traces: list = None) -> go.Figure:
        """Render station traces (default: the percentile classes) onto any raster tile basemap."""
        tile = self._TILE_CONFIGS.get(map_style, self._TILE_CONFIGS['usgs-national'])
        fig = go.Figure(data=traces)

        for label, color, opacity, size_factor, band_keys in ([] if traces is not None else _PERCENTILE_CLASSES):
            group_df = map_data[map_data['map_group'].isin(band_keys)]
            if group_df.empty:
                continue

            custom_data = [
                [row['site_id'], row['state'], row['catchment_area_display'],
                 row['years_of_record_display'], row['status'], row['latitude'],
                 row['longitude'], row['size_value'], row['station_name'],
                 row['percentile_label']]
                for _, row in group_df.iterrows()
            ]

            fig.add_trace(go.Scattermap(
                lat=group_df['latitude'],
                lon=group_df['longitude'],
                mode='markers',
                marker=dict(
                    size=group_df['size_value'] * size_factor,
                    color=color,
                    opacity=opacity,
                ),
                text=group_df['station_name'],
                name=f"{label} ({len(group_df)})",
                customdata=custom_data,
                hovertemplate=_HOVERTEMPLATE
            ))

        map_layers = [{"below": "traces", "sourcetype": "raster",
                       "sourceattribution": tile['attribution'],
                       "source": [tile['url']]}]

        fig.update_layout(
            map=dict(style="white-bg", layers=map_layers,
                     center=self.last_center, zoom=self.last_zoom,
                     uirevision=map_style),
            uirevision=map_style,
            height=height,
            margin=dict(r=0, t=0, l=0, b=0),
            font=dict(family="Arial", size=12),
            showlegend=False,   # legend lives in the filter rail (#map-legend)
        )

        return fig
        
    def update_view_state(self, center_lat: float, center_lon: float, zoom: float):
        """Update stored view state to preserve zoom/pan between map rebuilds."""
        self.last_center = dict(lat=center_lat, lon=center_lon)
        self.last_zoom = zoom
    
    def _calculate_optimal_view(self, gauges_df: pd.DataFrame):
        """Calculate optimal center and zoom based on gauge locations."""
        if gauges_df.empty:
            return
        
        # Calculate bounds
        lat_min, lat_max = gauges_df['latitude'].min(), gauges_df['latitude'].max()
        lon_min, lon_max = gauges_df['longitude'].min(), gauges_df['longitude'].max()
        
        # Calculate center
        center_lat = (lat_min + lat_max) / 2
        center_lon = (lon_min + lon_max) / 2
        
        # Calculate zoom level based on data spread
        lat_range = lat_max - lat_min
        lon_range = lon_max - lon_min
        max_range = max(lat_range, lon_range)
        
        # Auto-zoom logic: larger spread = lower zoom level
        if max_range > 8:  # Very large area (multi-state)
            zoom_level = 4
        elif max_range > 4:  # Large area (state-wide)
            zoom_level = 5
        elif max_range > 2:  # Medium area (regional)
            zoom_level = 6
        elif max_range > 1:  # Smaller area (county-wide)
            zoom_level = 7
        elif max_range > 0.5:  # Small area (city-wide)
            zoom_level = 8
        else:  # Very small area
            zoom_level = 9
        
        # Constrain zoom to reasonable bounds
        zoom_level = max(MIN_ZOOM_LEVEL, min(MAX_ZOOM_LEVEL, zoom_level))
        
        # Update stored view state
        self.last_center = dict(lat=center_lat, lon=center_lon)
        self.last_zoom = zoom_level

    def _get_color_map(self) -> Dict[str, str]:
        """Get color mapping for gauge status."""
        return {
            'Active': '#32CD32',         # Lime Green - has recent data
            'Inactive': '#808080',       # Gray - no recent data
            'excellent': '#2E8B57',      # Sea Green (legacy)
            'good': '#FFD700',           # Gold (legacy)
            'fair': '#FF8C00',           # Dark Orange (legacy)
            'poor': '#DC143C',           # Crimson (legacy)
            'inactive': '#808080',       # Gray (legacy alias)
        }
    
    @staticmethod
    def _build_customdata(df: pd.DataFrame) -> list:
        """Build customdata rows matching _HOVERTEMPLATE indices."""
        return [
            [row.get('site_id', ''), row.get('state', ''),
             row.get('catchment_area_display', 'N/A'), row.get('years_of_record_display', 'N/A'),
             row.get('status', 'Active'), row.get('latitude', 0), row.get('longitude', 0),
             row.get('size_value', 15), row.get('station_name', ''),
             row.get('percentile_label', 'Unknown')]
            for _, row in df.iterrows()
        ]

    def _flood_traces(self, map_data: pd.DataFrame, flood_status: dict, view: str) -> list:
        """One trace per flood class, least important first so that flooding is drawn on top."""
        shown = {s: display_class(flood_status, s, view) for s in map_data['site_id']}
        classes = map_data['site_id'].map(lambda s: shown[s][0])
        traces = []
        for rank, cls in enumerate(FLOOD_CLASSES):
            group = map_data[classes == cls]
            if group.empty:
                continue
            cfg = FLOOD_CLASS_CONFIG[cls]
            customdata = []
            for row in self._build_customdata(group):
                own = shown[row[0]][1]
                other = 'now' if own == 'forecast' else 'forecast'
                other_label = flood_class_label(site_class(flood_status, row[0], other), other)
                customdata.append(row[:9] + [
                    flood_class_label(cls, own),
                    _FLOOD_VIEW_LABELS[own],
                    f"{_FLOOD_VIEW_LABELS[other]}: {other_label}",
                ])
            common = dict(lat=group['latitude'], lon=group['longitude'], mode='markers',
                          customdata=customdata, legendgroup=cls)
            traces.append(go.Scattermap(
                marker=dict(size=cfg['size'], color=cfg['color'], opacity=cfg['opacity']),
                text=group['station_name'],
                name=f"{cfg['label']} ({len(group)})",
                legendrank=len(FLOOD_CLASSES) - rank,   # the legend lists the most severe first
                **common,
            ))
            if cls == 'no_data':   # Scattermap has no marker outline, so a white dot makes the ring
                traces.append(go.Scattermap(
                    marker=dict(size=cfg['size'] * 0.6, color='rgba(255, 255, 255, 0.95)'),
                    showlegend=False, **common,
                ))
        return traces

    def _add_station_inner_dots(self, fig: go.Figure, map_data: pd.DataFrame):
        """Add white inner dots to all colored stations to create a bordered-circle appearance.

        go.Scattermap does not support marker.line, so we layer a white dot (0.5x size)
        on top of every colored station. inactive and no_data stations are excluded since
        they are already dim/grey.
        """
        colored_bands = {cfg[0] for cfg in PERCENTILE_GROUP_CONFIG} - {'inactive', 'no_data'}
        colored_df = map_data[map_data['map_group'].isin(colored_bands)]
        if colored_df.empty:
            return
        fig.add_trace(go.Scattermap(
            lat=colored_df['latitude'],
            lon=colored_df['longitude'],
            mode='markers',
            marker=dict(
                size=colored_df['size_value'] * 0.5,
                color='rgba(255, 255, 255, 0.85)',
            ),
            showlegend=False,
            customdata=self._build_customdata(colored_df),
            hovertemplate=_HOVERTEMPLATE,
        ))

    def _add_nwrfc_overlay(self, fig: go.Figure, map_data: pd.DataFrame):
        """Add a single diamond-stroked overlay trace for NWRFC forecast stations."""
        if 'nwrfc_id' not in map_data.columns:
            return
        nwrfc_df = map_data[
            map_data['nwrfc_id'].notna() &
            (map_data['nwrfc_id'].astype(str).str.strip() != '') &
            (map_data['nwrfc_id'].astype(str) != 'nan')
        ]
        if nwrfc_df.empty:
            return
        fig.add_trace(go.Scattermap(
            lat=nwrfc_df['latitude'],
            lon=nwrfc_df['longitude'],
            mode='markers',
            marker=dict(
                size=nwrfc_df['size_value'] * 0.5,
                color='rgba(255, 255, 255, 0.85)',
            ),
            name=f'◆ NWRFC Forecast ({len(nwrfc_df)})',
            showlegend=True,
            customdata=self._build_customdata(nwrfc_df),
            hovertemplate=_HOVERTEMPLATE,
        ))

    def _add_selected_gauge_highlight(self, fig: go.Figure, gauges_df: pd.DataFrame,
                                    selected_gauge: str):
        """Add highlight for selected gauge using Scattermap."""
        match = gauges_df[gauges_df['site_id'] == selected_gauge]
        if match.empty:
            return fig
        selected_data = match.iloc[0]

        # Layer 1: Outer ring (larger size, semi-transparent orange)
        fig.add_trace(go.Scattermap(
            lat=[selected_data['latitude']],
            lon=[selected_data['longitude']],
            mode='markers',
            marker=dict(
                size=28,
                color='rgba(255, 69, 0, 0.4)',
            ),
            name='Selection Outer Ring',
            showlegend=False,
            hoverinfo='skip'
        ))

        # Layer 2: Inner circle (solid, bright orange)
        fig.add_trace(go.Scattermap(
            lat=[selected_data['latitude']],
            lon=[selected_data['longitude']],
            mode='markers',
            marker=dict(
                size=16,
                color='#FF4500',
            ),
            hovertemplate="<extra></extra>",
            name='Selected Gauge',
            showlegend=False
        ))
    
    def _add_flood_selection_ring(self, fig: go.Figure, map_data: pd.DataFrame, selected_gauge: str,
                                  flood_status: dict, view: str):
        """Ring the selected gauge and redraw it on top, so its flood color stays visible.

        The solid orange highlight used in percentile mode would read as minor flooding here.
        """
        row = map_data[map_data['site_id'] == selected_gauge]
        cfg = FLOOD_CLASS_CONFIG[display_class(flood_status, selected_gauge, view)[0]]
        size = cfg['size']
        for ring, color in ((size + 14, '#0B1F33'), (size + 7, '#FFFFFF'), (size, cfg['color'])):
            fig.add_trace(go.Scattermap(
                lat=row['latitude'], lon=row['longitude'], mode='markers',
                marker=dict(size=ring, color=color), name='Selected Gauge',
                showlegend=False, hoverinfo='skip',
            ))

    def _create_empty_map(self, map_style: str = "open-street-map") -> go.Figure:
        """Create empty map with specified basemap style."""
        fig = go.Figure()
        fig.add_trace(go.Scattermap(
            lat=[],
            lon=[],
            mode='markers',
            showlegend=False
        ))

        tile = self._TILE_CONFIGS.get(map_style, self._TILE_CONFIGS['usgs-national'])
        map_layers = [{"below": "traces", "sourcetype": "raster",
                       "sourceattribution": tile['attribution'], "source": [tile['url']]}]

        fig.update_layout(
            map=dict(
                style="white-bg",
                layers=map_layers,
                center=self.last_center,
                zoom=self.last_zoom,
                uirevision='map_state',
            ),
            uirevision='map_state',
            height=700,
            margin=dict(r=0, t=50, l=0, b=0),
            title="No data available for selected filters"
        )

        return fig

    def _load_basin_geojson(self, basin_level: str, region: str = "pnw") -> Optional[Dict]:
        """
        Load watershed boundary GeoJSON file.
        
        Parameters:
        -----------
        basin_level : str
            Basin level: 'huc2', 'huc4', or 'huc8'
        region : str
            Region: 'pnw' (Pacific Northwest) or 'national'
            
        Returns:
        --------
        dict or None
            GeoJSON data if file exists, None otherwise
        """
        cache_key = f"{basin_level}_{region}"
        
        # Return cached data if available
        if cache_key in self._basin_cache:
            return self._basin_cache[cache_key]
        
        # Construct filename
        filename = f"{basin_level}_{region}.geojson"
        filepath = self._basemaps_dir / filename
        
        # Load from file
        if filepath.exists():
            try:
                with open(filepath, 'r') as f:
                    geojson_data = json.load(f)
                    self._basin_cache[cache_key] = geojson_data
                    return geojson_data
            except Exception as e:
                print(f"Error loading {filename}: {e}")
                return None
        else:
            print(f"Basin file not found: {filepath}")
            return None
    
    def add_watershed_boundaries(self, fig: go.Figure, 
                                 show_huc2: bool = True,
                                 show_huc4: bool = True,
                                 show_huc6: bool = False,
                                 show_huc8: bool = False,
                                 region: str = "pnw") -> go.Figure:
        """
        Add watershed boundary layers to the map.
        
        Parameters:
        -----------
        fig : go.Figure
            Existing Plotly figure to add boundaries to
        show_huc2 : bool
            Show major regional basins (default: True)
        show_huc4 : bool
            Show sub-regional watersheds (default: True)
        show_huc6 : bool
            Show accounting units (default: False)
        show_huc8 : bool
            Show sub-basin watersheds (default: False, can be slow)
        region : str
            Region to display: 'pnw' or 'national' (default: 'pnw')
            
        Returns:
        --------
        go.Figure
            Figure with watershed boundary layers added
        """
        # Define layer styles
        layer_styles = {
            'huc2': {
                'color': 'rgba(139, 0, 139, 0.8)',  # Dark Magenta
                'width': 3,
                'name': 'Major Basins (HUC2)',
                'fill': 'rgba(139, 0, 139, 0.05)'
            },
            'huc4': {
                'color': 'rgba(0, 100, 200, 0.7)',  # Blue
                'width': 2,
                'name': 'Sub-Regions (HUC4)',
                'fill': 'rgba(0, 100, 200, 0.03)'
            },
            'huc6': {
                'color': 'rgba(255, 140, 0, 0.65)',  # Dark Orange
                'width': 1.5,
                'name': 'Accounting Units (HUC6)',
                'fill': 'rgba(255, 140, 0, 0.025)'
            },
            'huc8': {
                'color': 'rgba(34, 139, 34, 0.6)',  # Forest Green
                'width': 1,
                'name': 'Sub-Basins (HUC8)',
                'fill': 'rgba(34, 139, 34, 0.02)'
            }
        }
        
        # Add layers in order (largest to smallest)
        layers_to_add = []
        if show_huc8:
            layers_to_add.append('huc8')
        if show_huc6:
            layers_to_add.append('huc6')
        if show_huc4:
            layers_to_add.append('huc4')
        if show_huc2:
            layers_to_add.append('huc2')
        
        for level in layers_to_add:
            geojson_data = self._load_basin_geojson(level, region)
            if geojson_data:
                style = layer_styles[level]
                self._add_geojson_layer(fig, geojson_data, style)
        
        return fig
    
    def _add_geojson_layer(self, fig: go.Figure, geojson_data: Dict, style: Dict):
        """
        Add a GeoJSON layer to the map figure.
        
        Parameters:
        -----------
        fig : go.Figure
            Figure to add layer to
        geojson_data : dict
            GeoJSON FeatureCollection
        style : dict
            Style configuration (color, width, name, fill)
        """
        # Track if we've shown legend for this layer yet
        first_feature = True
        
        for feature in geojson_data.get('features', []):
            geometry = feature.get('geometry', {})
            properties = feature.get('properties', {})
            
            if geometry.get('type') == 'Polygon':
                coords = geometry.get('coordinates', [[]])[0]
                lons, lats = zip(*coords) if coords else ([], [])
                
                # Create hover text with basin info
                huc_code = properties.get('huc2') or properties.get('huc4') or properties.get('huc6') or properties.get('huc8', 'N/A')
                basin_name = properties.get('name', 'Unknown Basin')
                area_sqkm = properties.get('areasqkm', 'N/A')
                hover_text = f"<b>{basin_name}</b><br>HUC: {huc_code}<br>Area: {area_sqkm} km²"
                
                # Add filled polygon
                fig.add_trace(go.Scattermap(
                    lon=list(lons),
                    lat=list(lats),
                    mode='lines',
                    fill='toself',
                    fillcolor=style['fill'],
                    line=dict(color=style['color'], width=style['width']),
                    name=style['name'],
                    hovertext=hover_text,
                    hoverinfo='text',
                    showlegend=first_feature,  # Only show legend for first feature
                    legendgroup=style['name']
                ))
                first_feature = False
                
            elif geometry.get('type') == 'MultiPolygon':
                # Handle multi-polygon features
                for polygon in geometry.get('coordinates', []):
                    coords = polygon[0] if polygon else []
                    lons, lats = zip(*coords) if coords else ([], [])
                    
                    huc_code = properties.get('huc2') or properties.get('huc4') or properties.get('huc6') or properties.get('huc8', 'N/A')
                    basin_name = properties.get('name', 'Unknown Basin')
                    area_sqkm = properties.get('areasqkm', 'N/A')
                    hover_text = f"<b>{basin_name}</b><br>HUC: {huc_code}<br>Area: {area_sqkm} km²"
                    
                    fig.add_trace(go.Scattermap(
                        lon=list(lons),
                        lat=list(lats),
                        mode='lines',
                        fill='toself',
                        fillcolor=style['fill'],
                        line=dict(color=style['color'], width=style['width']),
                        name=style['name'],
                        hovertext=hover_text,
                        hoverinfo='text',
                        showlegend=first_feature,  # Only show legend for first feature
                        legendgroup=style['name']
                    ))
                    first_feature = False

    def create_simple_test_map(self) -> go.Figure:
        """Create a simple test map to verify functionality."""
        # Test data
        test_data = pd.DataFrame({
            'latitude': [45.0, 46.0, 44.0],
            'longitude': [-120.0, -121.0, -119.0],
            'station_name': ['Test Station 1', 'Test Station 2', 'Test Station 3'],
            'site_id': ['12345678', '87654321', '11111111'],
            'state': ['OR', 'WA', 'ID'],
            'drainage_area': [1000, 2000, 500],
            'status': ['excellent', 'good', 'fair'],
            'years_of_record': [25, 15, 10]
        })
        
        return self.create_gauge_map(test_data)
    
    def create_gauge_summary_stats(self, gauges_df: pd.DataFrame) -> Dict:
        """Create summary statistics for all gauges."""
        stats = {
            'total_gauges': len(gauges_df),
            'by_status': gauges_df['status'].value_counts().to_dict() if 'status' in gauges_df.columns else {},
            'by_state': gauges_df['state'].value_counts().to_dict() if 'state' in gauges_df.columns else {},
            'avg_years_record': gauges_df['num_water_years'].mean() if 'num_water_years' in gauges_df.columns else 0,
            'total_drainage_area': gauges_df['drainage_area'].sum() if 'drainage_area' in gauges_df.columns else 0,
            'active_gauges': len(gauges_df[gauges_df['status'] != 'inactive']) if 'status' in gauges_df.columns else len(gauges_df)
        }
        
        return stats

# Factory function for compatibility
def get_modern_map_component():
    """Get modern map component instance."""
    return ModernMapComponent()


# For backwards compatibility, but recommend using ModernMapComponent
class MapComponent(ModernMapComponent):
    """Backwards compatible map component using modern implementation."""
    pass


def get_map_component():
    """Get map component instance (modern implementation)."""
    return MapComponent()
