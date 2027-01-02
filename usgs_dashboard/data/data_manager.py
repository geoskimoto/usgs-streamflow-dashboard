"""
USGS Data Manager for streamflow dashboard
REFACTORED: Now uses DataOps adapter for all data operations
SIMPLIFIED: Reduced from 1,465 LOC to ~400 LOC (73% reduction)
"""

import pandas as pd
import numpy as np
from datetime import datetime, timedelta, timezone
from typing import Optional, Dict, Any, List
import json
import os
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from zoneinfo import ZoneInfo

from ..utils.config import TARGET_STATES, CACHE_DURATION, MAX_YEARS_LOAD, GAUGE_COLORS
from ..utils.units import convert_frame, normalize_unit
from ..utils.water_year_volume import water_year_volume_table, cumulative_bands

# Import DataOps adapter
from dataops_adapter import get_adapter

# Import ResidCast adapter (optional — only active when USE_RESID_CAST=true)
import os as _os
_USE_RESID_CAST = _os.environ.get("USE_RESID_CAST", "false").lower() == "true"
if _USE_RESID_CAST:
    from resid_cast import ResidCastAdapter

# Import BlendedForecastAdapter (optional — only active when USE_BLENDED_FORECAST=true)
_USE_BLENDED_FORECAST = _os.environ.get("USE_BLENDED_FORECAST", "false").lower() == "true"
if _USE_BLENDED_FORECAST:
    from resid_cast import BlendedForecastAdapter

# Product A ensemble adapter — imported unconditionally; it disables itself when
# no API URL is configured.
from resid_cast.ensemble_forecast_adapter import EnsembleForecastAdapter
from resid_cast.recent_verification_client import RecentVerificationClient, SourceUnavailable
from ..utils import forecast_verification as fv
from ..utils.flood_levels import build_levels, impacts_with_units, real_number
from ..utils.flood_status import build_flood_status
from . import nwps_client

#: ARCHITECTURE.md 6.19 cutoff config. Read at call time so a test (or an
#: operator) can point it elsewhere; a missing or unreadable file lists nothing.
STAGE_GAUGES_PATH = os.path.join(
    os.path.dirname(__file__), '..', '..', 'config', 'stage_as_discharge_gauges.json'
)
_RECENT_VERIFICATION_TTL = 3600.0

logger = logging.getLogger(__name__)


_PACIFIC = ZoneInfo('America/Los_Angeles')


class USGSDataManager:
    """
    Manages USGS data retrieval using DataOps adapter.
    
    This is now a lightweight wrapper around the DataOpsAdapter that:
    1. Provides backward compatibility with existing dashboard code
    2. Handles data format conversions for visualization components
    3. Maintains the same interface as the old data_manager
    
    All data collection, storage, and management is now handled by
    StreamFlow DataOps (https://streamflowops.3rdplaces.io).
    """
    
    def __init__(self, cache_dir: str = "data"):
        """
        Initialize the data manager with DataOps adapter.
        
        Parameters:
        -----------
        cache_dir : str
            Directory to store cache database (used by adapter)
        """
        self.cache_dir = cache_dir
        os.makedirs(cache_dir, exist_ok=True)
        
        # Select adapter based on USE_DATAOPS_API env var
        self.adapter = get_adapter()
        
        # Cached stations DataFrame (refreshed on load_regional_gauges)
        self._stations_cache = None

        # Active station numbers cache (1-hour TTL — avoids repeat API call on each load)
        self._active_stations_cache: Optional[set] = None
        self._active_stations_cache_time: float = 0.0
        self._active_stations_cache_ttl: int = 3600
        self._active_stations_cache_lock = threading.Lock()

        # Percentile bands cache (latest date, refreshed by background thread)
        self._percentile_cache: dict = {}
        self._percentile_cache_time: float = 0.0
        self._percentile_cache_ttl: int = 1800        # 30 minutes
        self._percentile_cache_lock = threading.Lock()
        self._percentile_refresh_event = threading.Event()
        self._percentile_bg_thread: threading.Thread = None

        # NOAA flood categories (refreshed by a background thread; see flood_status.py)
        self._flood_gauge_map: dict = self._load_flood_gauge_map()
        self._flood_gauges: Optional[list] = None
        self._flood_fetched_at: Optional[datetime] = None
        self._flood_lock = threading.Lock()
        self._flood_bg_thread: Optional[threading.Thread] = None
        self._flood_levels_cache: dict = {}   # lid -> {'levels', 'impacts', 'read_at', 'failed_at'}

        # Date range cache (grows by one day each morning — refresh hourly)
        self._date_range_cache: dict = {}
        self._date_range_cache_time: float = 0.0

        # Water-year volume results, keyed by site (short TTL; mode/unit toggles reuse it)
        self._wyv_cache: dict = {}
        self._wyv_cache_ttl: float = 300.0
        self._wyv_cache_lock = threading.Lock()

        # Forecast date range cache (1-hour TTL)
        self._forecast_date_range_cache: dict = {}
        self._forecast_date_range_cache_time: float = 0.0

        # NWRFC web forecast flag (off by default — set USE_NWRFC_WEB_FORECASTS=true to enable)
        self._use_nwrfc_web = os.getenv('USE_NWRFC_WEB_FORECASTS', 'false').lower() == 'true'

        # ResidCast ML forecast adapter (None when USE_RESID_CAST is false)
        self._resid_cast: Optional[Any] = None
        if _USE_RESID_CAST:
            try:
                self._resid_cast = ResidCastAdapter()
                logger.info("ResidCast adapter initialised")
            except Exception as e:
                logger.warning(f"ResidCast adapter failed to initialise: {e}")

        # model-blender blended forecast adapter (None when USE_BLENDED_FORECAST is false)
        self._blended_forecast: Optional[Any] = None
        if _USE_BLENDED_FORECAST:
            try:
                self._blended_forecast = BlendedForecastAdapter()
                logger.info("BlendedForecast adapter initialised")
            except Exception as e:
                logger.warning(f"BlendedForecast adapter failed to initialise: {e}")

        # Product A ensemble adapter. No env flag: the adapter disables itself
        # when no API URL is configured (available() is False), matching the
        # unconditional PrecipRunoffAdapter in app.py. One instance so the basin
        # registry and bulk summary caches are shared by the map and the plots.
        self._ensemble_forecast: Optional[Any] = None
        try:
            self._ensemble_forecast = EnsembleForecastAdapter()
            logger.info(
                "Product A ensemble adapter initialised (available=%s)",
                self._ensemble_forecast.available(),
            )
        except Exception as e:
            logger.warning(f"Product A ensemble adapter failed to initialise: {e}")

        # Recent forecast verification (experimental). The client disables
        # itself unless USE_RECENT_VERIFICATION is true and its API is configured.
        self._recent_verification: Optional[Any] = None
        try:
            self._recent_verification = RecentVerificationClient()
        except Exception as e:
            logger.warning(f"Recent verification client failed to initialise: {type(e).__name__}")

        logger.info(f"✅ USGSDataManager initialized with DataOps adapter")
        logger.info(f"   Mode: {self.adapter.mode}")
        logger.info(f"   API enabled: {self.adapter.api_enabled}")
        logger.info(f"   Cache enabled: {self.adapter.cache_enabled}")
    
    # What the map, filters and plots need of a station.
    _GAUGE_COLUMNS = (
        'site_id', 'station_number', 'station_name', 'state',
        'latitude', 'longitude', 'drainage_area', 'station_status',
        'huc_code', 'basin', 'nwrfc_id', 'color', 'catchment_area',
        'site_no', 'station_nm', 'name', 'status',
    )

    def gauge_records(self) -> List[Dict]:
        """Every gauge as a JSON-safe dict with the columns the callbacks use. [] on failure, never raises.

        Made once per process, and again when the station list is reloaded.
        """
        try:
            if self._stations_cache is None:
                self.load_regional_gauges()
            source = self._stations_cache
            if source is None:
                return []
            kept = getattr(self, '_gauge_records', None)
            if kept is None or kept[0] is not source:
                table = source[[c for c in self._GAUGE_COLUMNS if c in source.columns]].astype(object)
                for col in table.columns:
                    if table[col].map(lambda v: isinstance(v, bytes)).any():
                        table[col] = None
                kept = (source, table.where(table.notna(), None).to_dict('records'))
                self._gauge_records = kept
            return [dict(record) for record in kept[1]]
        except Exception as e:
            logger.error(f"Gauge records unavailable: {e}", exc_info=True)
            return []

    @staticmethod
    def current_runs(runs, now: Optional[datetime] = None) -> List[Dict]:
        """The forecast runs that reach today (Pacific) or later, in the same order.

        When a source stops, its last run would otherwise stay on the plots for good, and after
        Oct 1 it is drawn a year late, because the axis has no year.
        """
        today = pd.Timestamp(now or datetime.now(timezone.utc)).tz_convert(_PACIFIC).date()
        current = []
        for run in runs or []:
            try:
                times = [pd.Timestamp(t) for t in run['data']['datetime'] if pd.notna(t)]
                days = [(t.tz_convert(_PACIFIC) if t.tzinfo else t).date() for t in times]
                if days and max(days) >= today:
                    current.append(run)
            except Exception as e:
                logger.warning(f"Forecast run without usable dates left out: {e}")
        return current

    def load_regional_gauges(self, refresh=False, max_sites=None) -> pd.DataFrame:
        """
        Load all USGS gauges with metadata from DataOps API.
        
        Fetches stations per-state from TARGET_STATES to ensure state
        metadata is available even if the list serializer omits it.
        
        Parameters:
        -----------
        refresh : bool
            Force refresh of cached data (passed to adapter)
        max_sites : int, optional
            Maximum number of sites to load
        
        Returns:
        --------
        pd.DataFrame
            DataFrame with gauge metadata
        """
        # Return in-memory cache if available and refresh not forced
        if not refresh and self._stations_cache is not None:
            logger.info(f"load_regional_gauges: returning {len(self._stations_cache)} cached stations (skip re-fetch)")
            return self._stations_cache.copy()

        t0 = time.perf_counter()
        logger.info("Loading regional gauges via DataOps adapter")

        # Use high limit to fetch all stations per state
        # (max_sites is per-state limit, not total)
        limit = max_sites if max_sites else 10000

        try:
            all_stations = []

            if TARGET_STATES:
                # Fetch per-state concurrently to ensure state metadata is available
                t_fetch = time.perf_counter()

                def _fetch_state(state):
                    t_s = time.perf_counter()
                    agency = 'EC' if state == 'BC' else 'USGS'
                    df = self.adapter.get_stations(agency=agency, state=state, limit=limit)
                    elapsed = time.perf_counter() - t_s
                    if not df.empty:
                        if 'state' not in df.columns or df['state'].isna().all():
                            df['state'] = state
                        logger.info(f"  [{elapsed:.2f}s] Loaded {len(df)} {agency} stations for {state}")
                    else:
                        logger.info(f"  [{elapsed:.2f}s] No stations for {state}")
                    return state, df

                with ThreadPoolExecutor(max_workers=10) as pool:
                    futures = {pool.submit(_fetch_state, s): s for s in TARGET_STATES}
                    for future in as_completed(futures):
                        try:
                            _, state_df = future.result()
                            if not state_df.empty:
                                all_stations.append(state_df)
                        except Exception as e:
                            logger.warning(f"Error loading stations: {e}")

                logger.info(f"  [PERF] Parallel state fetch total: {time.perf_counter() - t_fetch:.2f}s")

                if all_stations:
                    stations_df = pd.concat(all_stations, ignore_index=True)
                    # Remove duplicates (station might appear in multiple state queries)
                    if 'station_number' in stations_df.columns:
                        stations_df = stations_df.drop_duplicates(subset=['station_number'], keep='first')
                else:
                    stations_df = pd.DataFrame()
            else:
                # No target states configured, fetch all
                stations_df = self.adapter.get_stations(
                    agency='USGS',
                    limit=limit
                )

            if stations_df.empty:
                logger.warning("No stations returned from DataOps")
                return pd.DataFrame()

            _REQUIRED_RAW_COLS = {'station_number', 'latitude', 'longitude', 'name'}
            missing = _REQUIRED_RAW_COLS - set(stations_df.columns)
            if missing:
                logger.error(f"Station API response missing required columns: {missing} — map will not render")
                return pd.DataFrame()

            # Classify station activity based on recent discharge data
            t_classify = time.perf_counter()
            stations_df = self._classify_station_activity(stations_df)
            logger.info(f"  [PERF] Activity classification: {time.perf_counter() - t_classify:.2f}s")

            # Enrich with CSV data (drainage area, etc.)
            t_csv = time.perf_counter()
            stations_df = self._enrich_from_csv(stations_df)
            logger.info(f"  [PERF] CSV enrichment: {time.perf_counter() - t_csv:.2f}s")

            # Enrich with visualization metadata
            t_meta = time.perf_counter()
            stations_df = self._enrich_station_metadata(stations_df)
            logger.info(f"  [PERF] Metadata enrichment: {time.perf_counter() - t_meta:.2f}s")

            # Cache for use by get_filters_table() and other methods
            self._stations_cache = stations_df.copy()

            total = time.perf_counter() - t0
            logger.info(f"✅ Loaded {len(stations_df)} stations in {total:.2f}s total")
            return stations_df
            
        except Exception as e:
            logger.error(f"Error loading stations: {e}")
            # Return empty DataFrame on error
            return pd.DataFrame()
    
    def _classify_station_activity(self, df: pd.DataFrame) -> pd.DataFrame:
        """
        Classify stations as Active or Inactive based on recent discharge data.
        
        Active = has discharge observations in the last 6 months.
        Inactive = no discharge observations in the last 6 months.
        
        Parameters:
        -----------
        df : pd.DataFrame
            Station data with 'station_number' column
        
        Returns:
        --------
        pd.DataFrame
            Station data with 'station_status' column added
        """
        if df.empty:
            return df
        
        try:
            # Get set of station numbers with recent discharge data (cached 1 hr).
            # Lock prevents cache stampede when multiple callbacks fire simultaneously.
            now = time.time()
            with self._active_stations_cache_lock:
                if (self._active_stations_cache is not None and
                        (now - self._active_stations_cache_time) < self._active_stations_cache_ttl):
                    active_stations = self._active_stations_cache
                    logger.info("Station activity: using cached active-station set")
                else:
                    active_stations = self.adapter.get_active_station_numbers(months_back=6)
                    self._active_stations_cache = active_stations
                    self._active_stations_cache_time = now

            if active_stations:
                df['station_status'] = df['station_number'].apply(
                    lambda sn: 'Active' if sn in active_stations else 'Inactive'
                )
                active_count = (df['station_status'] == 'Active').sum()
                inactive_count = (df['station_status'] == 'Inactive').sum()
                logger.info(f"Station activity: {active_count} active, {inactive_count} inactive")
            else:
                # Fallback: mark all as Unknown when activity cannot be determined.
                # 'Unknown' renders as gray (no_data) on the map — never falsely green.
                logger.warning("Could not determine station activity — empty active-station set returned; defaulting to 'Unknown'")
                df['station_status'] = 'Unknown'
        except Exception as e:
            logger.error(f"Error classifying station activity: {e}")
            df['station_status'] = 'Unknown'
        
        return df
    
    def _enrich_from_csv(self, df: pd.DataFrame) -> pd.DataFrame:
        """
        Enrich station data with information from CSV files.
        
        Merges drainage_area and other metadata from HUC17 CSV file
        with the API station data. This supplements fields not available
        in the API list endpoint.
        
        Parameters:
        -----------
        df : pd.DataFrame
            Station data from API
        
        Returns:
        --------
        pd.DataFrame
            Enriched station data
        """
        if df.empty:
            return df
        
        try:
            # Load HUC17 CSV with drainage area data
            csv_path = os.path.join(os.path.dirname(__file__), '../../data/huc17_discharge_stations.csv')
            if os.path.exists(csv_path):
                csv_df = pd.read_csv(csv_path)
                
                # Rename columns to match our schema
                csv_df = csv_df.rename(columns={
                    'site_no': 'station_number',
                    'station_nm': 'name'
                })

                if 'station_number' not in csv_df.columns:
                    logger.warning("CSV enrichment skipped: no station_number column after rename")
                    return df

                # Ensure station_number is string on both sides to prevent silent merge mismatches
                csv_df['station_number'] = csv_df['station_number'].astype(str)
                df['station_number'] = df['station_number'].astype(str)

                # Select only the enrichment columns we need
                enrich_cols = ['station_number', 'drainage_area']
                csv_enrichment = csv_df[enrich_cols].copy()
                
                # Convert drainage_area to numeric (handle any formatting issues)
                csv_enrichment['drainage_area'] = pd.to_numeric(
                    csv_enrichment['drainage_area'], 
                    errors='coerce'
                )
                
                # Merge with existing data
                # Only update rows where catchment_area is None or drainage_area doesn't exist
                if 'drainage_area' not in df.columns or df['drainage_area'].isna().all():
                    # Left merge to add drainage_area from CSV
                    df = df.merge(
                        csv_enrichment, 
                        on='station_number', 
                        how='left',
                        suffixes=('', '_csv')
                    )
                    
                    # Use CSV drainage_area if API catchment_area is not available
                    if 'drainage_area_csv' in df.columns:
                        if 'drainage_area' in df.columns:
                            df['drainage_area'] = df['drainage_area'].fillna(df['drainage_area_csv'])
                        else:
                            df['drainage_area'] = df['drainage_area_csv']
                        df = df.drop(columns=['drainage_area_csv'])
                
                logger.info(f"Enriched {len(df)} stations with CSV data")
            else:
                logger.warning(f"CSV file not found: {csv_path}")
        except Exception as e:
            logger.error(f"Error enriching from CSV: {e}")
        
        return df
    
    def _enrich_station_metadata(self, df: pd.DataFrame) -> pd.DataFrame:
        """
        Enrich station metadata with visualization-specific fields.
        
        Maps API field names to the names expected by the dashboard
        components (map, filters, etc.).
        
        Parameters:
        -----------
        df : pd.DataFrame
            Raw station data from DataOps
        
        Returns:
        --------
        pd.DataFrame
            Enriched station data with color coding, aliases, etc.
        """
        if df.empty:
            return df
        
        # === Column name mappings for backward compatibility ===
        
        # site_id: primary identifier used by map component and callbacks
        if 'station_number' in df.columns and 'site_id' not in df.columns:
            df['site_id'] = df['station_number']
        
        # site_no: alias used by some visualization code
        if 'station_number' in df.columns and 'site_no' not in df.columns:
            df['site_no'] = df['station_number']
        
        # station_name: display name used by map hover and info panels
        if 'name' in df.columns and 'station_name' not in df.columns:
            df['station_name'] = df['name']
        
        # station_nm: legacy alias
        if 'name' in df.columns and 'station_nm' not in df.columns:
            df['station_nm'] = df['name']
        
        # drainage_area: map sizing (API returns catchment_area in sq km)
        if 'catchment_area' in df.columns and 'drainage_area' not in df.columns:
            # Convert sq km to sq mi (1 sq km = 0.386102 sq mi)
            df['drainage_area'] = pd.to_numeric(df['catchment_area'], errors='coerce') * 0.386102
        elif 'drainage_area' not in df.columns:
            df['drainage_area'] = None
        
        # basin: filter dropdown (API returns 'basin' directly)
        if 'basin_name' in df.columns and 'basin' not in df.columns:
            df['basin'] = df['basin_name']
        
        # Ensure required columns exist with defaults
        required_defaults = {
            'latitude': None,
            'longitude': None,
            'state': None,
            'huc_code': None,
            'basin': None,
            'drainage_area': None,
            'is_active': True,
        }
        for col, default in required_defaults.items():
            if col not in df.columns:
                logger.warning(f"Missing column '{col}', using default: {default}")
                df[col] = default
        
        # Add color coding based on station activity status (for map visualization)
        if 'station_status' in df.columns:
            df['status'] = df['station_status']
            df['color'] = df['station_status'].apply(
                lambda s: '#32CD32' if s == 'Active' else '#808080'
            )
        elif 'state' in df.columns:
            df['status'] = 'Active'
            df['color'] = '#32CD32'
        else:
            df['status'] = 'Active'
            df['color'] = '#32CD32'
        
        # Add NWRFC ID via reverse lookup of nwrfc_usgs_crosswalk.json
        if 'nwrfc_id' not in df.columns:
            try:
                import json
                crosswalk_path = os.path.join(
                    os.path.dirname(__file__), '../../data/nwrfc_usgs_crosswalk.json'
                )
                with open(crosswalk_path) as f:
                    nwrfc_to_usgs = json.load(f)
                usgs_to_nwrfc = {v: k for k, v in nwrfc_to_usgs.items()}
                df['nwrfc_id'] = df['station_number'].map(usgs_to_nwrfc)
            except Exception as e:
                logger.warning(f"Could not load NWRFC crosswalk: {e}")
                df['nwrfc_id'] = None

        # Filter by target states if configured
        if TARGET_STATES and 'state' in df.columns:
            df = df[df['state'].isin(TARGET_STATES)]

        return df
    
    def get_filters_table(self) -> pd.DataFrame:
        """
        Get station data for populating filter dropdowns (basin, HUC, state).
        
        Returns the cached stations DataFrame from the last load_regional_gauges()
        call. If no cache exists, fetches fresh data.
        
        Returns:
        --------
        pd.DataFrame
            Station data with state, basin, huc_code columns
        """
        if self._stations_cache is not None and not self._stations_cache.empty:
            return self._stations_cache
        
        # Cache miss — load fresh
        logger.info("get_filters_table: no cache, loading fresh station data")
        return self.load_regional_gauges()
    
    def get_sites_with_realtime_data(self) -> List[str]:
        """
        Get list of site IDs that have real-time (15-min) data available.
        
        Queries the DataOps API for stations that have realtime observations.
        Falls back to returning all sites if the query fails.
        
        Returns:
        --------
        list
            List of site IDs with real-time data
        """
        try:
            # Use cached stations if available
            if self._stations_cache is not None and not self._stations_cache.empty:
                if 'site_id' in self._stations_cache.columns:
                    return self._stations_cache['site_id'].tolist()
                elif 'station_number' in self._stations_cache.columns:
                    return self._stations_cache['station_number'].tolist()
            
            # Fallback: return all available sites
            return self.get_available_sites()
            
        except Exception as e:
            logger.error(f"Error getting sites with realtime data: {e}")
            return []
    
    def get_data_source_info(self) -> Dict[str, Any]:
        """
        Get information about the data source for discharge data.
        
        Returns:
        --------
        dict
            Dictionary with keys:
            - mode: 'api', 'cache', or 'hybrid'
            - api_enabled: bool
            - cache_enabled: bool
            - source_name: Human-readable source name
        """
        mode = self.adapter.mode
        api_enabled = self.adapter.api_enabled
        cache_enabled = self.adapter.cache_enabled
        
        # Determine source name
        if mode == 'api':
            source_name = "StreamFlow DataOps API"
        elif mode == 'cache':
            source_name = "Local Cache (Offline)"
        elif mode == 'hybrid':
            source_name = "StreamFlow DataOps API (Cache Fallback)"
        elif mode == 'direct_db':
            source_name = "Local Database"
        else:
            source_name = "Unknown"
        
        return {
            'mode': mode,
            'api_enabled': api_enabled,
            'cache_enabled': cache_enabled,
            'source_name': source_name
        }
    
    def get_streamflow_data(
        self, 
        site_id: str, 
        start_date: str = None, 
        end_date: str = None,
        years_back: int = None,
        display_unit: Optional[str] = None,
        raise_on_error: bool = False
    ) -> pd.DataFrame:
        """
        Get daily mean discharge data for a site.

        Returned in each station's native unit (cfs/cms, see 'unit' column)
        unless display_unit is given; the stats cache must be fed native data.
        
        Parameters:
        -----------
        site_id : str
            USGS site identifier
        start_date : str, optional
            Start date (YYYY-MM-DD)
        end_date : str, optional
            End date (YYYY-MM-DD)
        years_back : int, optional
            Number of years to fetch (alternative to start_date)
        raise_on_error : bool, default False
            By default API/adapter errors are logged and an empty DataFrame is returned.
            When True the exception is re-raised (unlogged here) so the caller can tell
            "no data" from "could not load".
        
        Returns:
        --------
        pd.DataFrame
            DataFrame with discharge data
        """
        # Calculate dates if not provided
        if end_date is None:
            end_date = datetime.now().strftime('%Y-%m-%d')
        
        if start_date is None:
            if years_back:
                start_date = (datetime.now() - timedelta(days=years_back*365)).strftime('%Y-%m-%d')
            else:
                start_date = '1800-01-01'  # full period of record — no artificial floor
        
        logger.debug(f"Fetching streamflow data: {site_id} ({start_date} to {end_date})")
        
        try:
            # Get data from DataOps
            df = self.adapter.get_discharge_data(
                station_number=site_id,
                start_date=start_date,
                end_date=end_date,
                data_type='daily_mean'
            )
            
            if df.empty:
                logger.warning(f"No data returned for {site_id}")
                return pd.DataFrame()
            
            # Format for dashboard compatibility
            df = self._format_streamflow_data(df, site_id)
            
            logger.info(f"✅ Retrieved {len(df)} observations for {site_id}")
            if display_unit is not None:
                df = convert_frame(df, display_unit)
            return df
            
        except Exception as e:
            if raise_on_error:
                raise
            logger.error(f"Error fetching streamflow data for {site_id}: {e}")
            return pd.DataFrame()

    def get_current_year_data(self, site_id: str, display_unit: str = 'cfs') -> pd.DataFrame:
        """
        Return daily mean discharge for the current water year only (Oct 1 → today).

        Much faster than get_streamflow_data() because it fetches ~200 rows
        instead of the full historical record.
        """
        from ..utils.water_year_calculator import get_water_year
        from ..utils.config import WATER_YEAR_START
        now = datetime.now()
        current_wy = get_water_year(now, WATER_YEAR_START)
        wy_start = datetime(current_wy - 1, WATER_YEAR_START, 1)
        df = self.get_streamflow_data(
            site_id,
            start_date=wy_start.strftime("%Y-%m-%d"),
            end_date=now.strftime("%Y-%m-%d"),
        )
        if df.empty:
            return df
        return convert_frame(df, display_unit)

    def get_flow_statistics(self, site_id: str, display_unit: str = 'cfs') -> pd.DataFrame:
        """
        Return cached per-day-of-water-year statistics for site_id.

        On cache hit (same water year): returns in milliseconds.
        On cache miss: fetches full historical discharge, computes
        percentile bands + mean/median, writes parquet cache, and returns.
        Cache is valid for the entire current water year and rebuilt
        automatically each Oct 1 when a new completed year is available.

        Returns
        -------
        pd.DataFrame with columns: day_of_wy, q10, q25, q50, q75, q90, mean, median
        Empty DataFrame if insufficient historical data.

        The stats cache is always computed and stored in the station's native
        unit (cfs for USGS, cms for Environment Canada). display_unit only
        converts the returned copy — the cache is never written converted.
        """
        from .stats_cache_manager import get_statistics
        full_data = self.get_streamflow_data(site_id)
        if full_data.empty:
            return pd.DataFrame()
        stats = get_statistics(site_id, full_data)
        if stats.empty:
            return stats
        stats = stats.copy()
        stats['unit'] = self._native_unit(full_data)
        return convert_frame(stats, display_unit)

    def get_water_year_volume(self, site_id: str) -> Dict[str, Any]:
        """
        Observed water-year volume for the Water Year Volume card. Never raises.

        Volumes are always in cfs-days (kaf is a display scale applied by the figure
        builder). Returns a dict with ``status`` ('ok' | 'empty' | 'error'); when 'ok':
        ``table``/``summary`` (see utils.water_year_volume), ``bands`` (cumulative
        percentile bands result), ``daily_bands`` (existing per-day flow stats, which
        are already cfs-days because 1 cfs for 1 day = 1 cfs-day), ``current_wy`` and
        ``current_missing_days``. Only 'ok' results are cached.
        """
        now = time.monotonic()
        with self._wyv_cache_lock:
            hit = self._wyv_cache.get(site_id)
            if hit and now - hit[0] < self._wyv_cache_ttl:
                return hit[1]
        try:
            history = self.get_streamflow_data(site_id, raise_on_error=True)
            if history is None or history.empty:
                return {'status': 'empty', 'site_id': site_id}
            table, summary = water_year_volume_table(history)
            if table.empty:
                return {'status': 'empty', 'site_id': site_id}

            current_wy = int(table['water_year'].max())
            row = summary[summary['water_year'] == current_wy].iloc[0]
            missing = int(row['missing_days'])
            if missing:
                logger.info("WYV %s: current water year %d has %d missing day(s) of %d elapsed",
                            site_id, current_wy, missing, int(row['elapsed_days']))

            stats = self.get_flow_statistics(site_id, display_unit='cfs')
            daily_bands = (stats.drop(columns=['unit'], errors='ignore')
                           if stats is not None and not stats.empty else pd.DataFrame())

            result = {
                'status': 'ok', 'site_id': site_id, 'current_wy': current_wy,
                'table': table, 'summary': summary,
                'bands': cumulative_bands(table, current_wy, summary, site_id),
                'daily_bands': daily_bands, 'current_missing_days': missing,
            }
        except Exception as exc:
            # Type name only: exception text from the API client can carry URLs or tokens.
            logger.error("Water-year volume failed for %s: %s", site_id, type(exc).__name__)
            return {'status': 'error', 'site_id': site_id}

        with self._wyv_cache_lock:
            self._wyv_cache = {k: v for k, v in self._wyv_cache.items()
                               if now - v[0] < self._wyv_cache_ttl}
            self._wyv_cache[site_id] = (now, result)
        return result

    @staticmethod
    def _native_unit(df: pd.DataFrame) -> str:
        """Native flow unit of a station frame (most common 'unit' value; cfs if absent)."""
        if 'unit' not in df.columns:
            return 'cfs'
        units = df['unit'].dropna()
        return normalize_unit(units.mode().iloc[0]) if not units.empty else 'cfs'

    @staticmethod
    def convert_forecast_runs(runs, display_unit: str):
        """Convert flow columns of forecast runs (sources are always cfs) for display."""
        if not runs or normalize_unit(display_unit) == 'cfs':
            return runs
        out = []
        for run in runs:
            df = run.get('data')
            if not isinstance(df, pd.DataFrame) or df.empty:
                out.append(run)
                continue
            cols = [c for c in df.columns
                    if any(t in c.lower() for t in ('discharge', 'flow', 'cfs'))
                    and pd.api.types.is_numeric_dtype(df[c])]
            converted = dict(run)
            converted['data'] = convert_frame(df.assign(unit='cfs'), display_unit, cols=cols)
            out.append(converted)
        return out

    @staticmethod
    def convert_ensemble_runs(runs, display_unit: str):
        """Convert Product A runs for display, quantile columns included.

        convert_forecast_runs() picks columns by name ('discharge'/'flow'/'cfs'),
        which matches none of q05..q95. Using it here would convert
        discharge_cfs and leave the whole quantile fan in cfs on an m3/s axis --
        a 35x error drawn as a perfectly plausible band. units.py's
        _is_flow_column already matches ^q\\d+$, so convert_frame is left to
        choose the columns (cols=None) rather than keeping a second list here.
        """
        if not runs or normalize_unit(display_unit) == 'cfs':
            return runs
        out = []
        for run in runs:
            df = run.get('data')
            if not isinstance(df, pd.DataFrame) or df.empty:
                out.append(run)
                continue
            converted = dict(run)
            converted['data'] = convert_frame(df.assign(unit='cfs'), display_unit)
            out.append(converted)
        return out

    def _format_streamflow_data(self, df: pd.DataFrame, site_id: str) -> pd.DataFrame:
        """
        Format discharge data for dashboard compatibility.
        
        Parameters:
        -----------
        df : pd.DataFrame
            Raw discharge data from DataOps
        site_id : str
            Site identifier
        
        Returns:
        --------
        pd.DataFrame
            Formatted data
        """
        if df.empty:
            return df
        
        # Ensure datetime column
        if 'date' in df.columns:
            df['datetime'] = pd.to_datetime(df['date'])
        
        # Ensure discharge column (rename if needed)
        if 'discharge' not in df.columns and 'discharge_value' in df.columns:
            df['discharge'] = df['discharge_value']
        
        # Add site_no column for compatibility
        df['site_no'] = site_id
        
        # Ensure sorted by date
        if 'datetime' in df.columns:
            df = df.sort_values('datetime')
        
        # Remove any duplicates
        if 'datetime' in df.columns:
            df = df.drop_duplicates(subset=['datetime'], keep='first')
        
        return df
    
    def get_realtime_data(
        self, 
        site_id: str, 
        start_date: str = None, 
        end_date: str = None,
        hours_back: int = 48,
        display_unit: str = 'cfs'
    ) -> pd.DataFrame:
        """
        Get real-time 15-minute discharge data.
        
        Parameters:
        -----------
        site_id : str
            USGS site identifier
        start_date : str, optional
            Start date (YYYY-MM-DD)
        end_date : str, optional
            End date (YYYY-MM-DD)
        hours_back : int, optional
            Hours of data to retrieve (default: 48)
        
        Returns:
        --------
        pd.DataFrame
            DataFrame with real-time discharge data
        """
        # Calculate dates if not provided
        if end_date is None:
            end_date = datetime.now().strftime('%Y-%m-%d')
        
        if start_date is None:
            start_date = (datetime.now() - timedelta(hours=hours_back)).strftime('%Y-%m-%d')
        
        logger.debug(f"Fetching realtime data: {site_id} ({start_date} to {end_date})")
        
        try:
            # Get real-time data from DataOps
            df = self.adapter.get_discharge_data(
                station_number=site_id,
                start_date=start_date,
                end_date=end_date,
                data_type='realtime_15min'
            )
            
            if df.empty:
                logger.warning(f"No realtime data for {site_id}")
                return pd.DataFrame()
            
            # Format for dashboard compatibility
            df = self._format_realtime_data(df, site_id)
            
            logger.info(f"✅ Retrieved {len(df)} realtime observations for {site_id}")
            return convert_frame(df, display_unit)
            
        except Exception as e:
            logger.error(f"Error fetching realtime data for {site_id}: {e}")
            return pd.DataFrame()
    
    def _format_realtime_data(self, df: pd.DataFrame, site_id: str) -> pd.DataFrame:
        """
        Format real-time data for dashboard compatibility.
        
        Parameters:
        -----------
        df : pd.DataFrame
            Raw realtime data from DataOps
        site_id : str
            Site identifier
        
        Returns:
        --------
        pd.DataFrame
            Formatted data
        """
        if df.empty:
            return df
        
        # Ensure datetime column
        if 'date' in df.columns:
            df['datetime'] = pd.to_datetime(df['date'])
        elif 'datetime' not in df.columns and 'observed_at' in df.columns:
            df['datetime'] = pd.to_datetime(df['observed_at'])
        
        # Ensure discharge column
        if 'discharge' not in df.columns and 'discharge_value' in df.columns:
            df['discharge'] = df['discharge_value']
        
        # Add site_no for compatibility
        df['site_no'] = site_id
        
        # Ensure sorted by datetime
        if 'datetime' in df.columns:
            df = df.sort_values('datetime')
        
        return df
    
    def get_station_info(self, site_id: str) -> Dict[str, Any]:
        """
        Get detailed information for a station.
        
        Parameters:
        -----------
        site_id : str
            USGS site identifier
        
        Returns:
        --------
        dict
            Station metadata
        """
        try:
            info = self.adapter.get_station_info(site_id)
            return info
        except Exception as e:
            logger.error(f"Error getting station info for {site_id}: {e}")
            return {}
    
    def get_available_sites(self, state: str = None) -> List[str]:
        """
        Get list of available site IDs.
        
        Parameters:
        -----------
        state : str, optional
            Filter by state code
        
        Returns:
        --------
        list
            List of site IDs
        """
        try:
            df = self.adapter.get_stations(state=state, limit=10000)
            if 'station_number' in df.columns:
                return df['station_number'].tolist()
            return []
        except Exception as e:
            logger.error(f"Error getting available sites: {e}")
            return []
    
    def clear_cache(self):
        """Clear the adapter cache."""
        logger.info("Clearing adapter cache")
        self.adapter.clear_cache()
    
    def get_adapter_status(self) -> Dict[str, Any]:
        """
        Get status of the DataOps adapter.
        
        Returns:
        --------
        dict
            Adapter status information
        """
        return self.adapter.get_status()

    def get_forecast_data(self, site_id: str, num_days: int = 5, display_unit: str = 'cfs') -> Optional[List[Dict]]:
        """
        Get NWRFC forecast data for a USGS station (multiple days).
        
        Uses the NWRFC→USGS crosswalk to look up the forecast code,
        then fetches the last num_days of forecasts from the DataOps API.
        
        Parameters:
        -----------
        site_id : str
            USGS station number (e.g., '14187500')
        num_days : int
            Number of distinct calendar days of forecasts (default: 5)
        
        Returns:
        --------
        list or None
            List of dicts with 'run_date' (str) and 'data' (DataFrame),
            ordered newest-first. None if no forecast available.
        """
        try:
            forecast_runs = self.adapter.get_forecast_data(site_id, num_days=num_days)
            if forecast_runs:
                logger.info(f"Got {len(forecast_runs)} forecast runs for {site_id}")
            return self.convert_forecast_runs(forecast_runs, display_unit)
        except Exception as e:
            logger.warning(f"Error getting forecast data for {site_id}: {e}")
            return None

    def get_resid_cast_station_ids(self) -> set:
        """Return the set of USGS station IDs that have ResidCast ML forecasts."""
        if self._resid_cast is None:
            return set()
        try:
            return self._resid_cast.station_usgs_ids()
        except Exception as e:
            logger.warning(f"Error getting ResidCast station IDs: {e}")
            return set()

    def get_resid_cast_perstation_ids(self) -> set:
        """Return the stations that get a ResidCast-corrected forecast.

        resid-cast's selection mode serves one composite forecast per corrected station
        (models == ["selection/composite"]); stations with no models get the raw NWRFC
        forecast only.
        """
        if self._resid_cast is None:
            return set()
        try:
            config = self._resid_cast._config
            return {usgs_id for usgs_id, cfg in config.items() if cfg.get('models')}
        except Exception as e:
            logger.warning(f"Error getting ResidCast per-station IDs: {e}")
            return set()

    def get_ealstm_station_ids(self) -> set:
        """Return the set of USGS station IDs with EA-LSTM precip-runoff forecasts."""
        if self._resid_cast is None:
            return set()
        try:
            config = self._resid_cast._config
            return {usgs_id for usgs_id, cfg in config.items() if cfg.get('ealstm_available', False)}
        except Exception as e:
            logger.warning(f"Error getting EA-LSTM station IDs: {e}")
            return set()

    def get_product_a_station_ids(self) -> set:
        """Gauge codes with a current Product A ensemble forecast.

        Sourced from the API's bulk ``/latest/?summary=true`` endpoint (one
        request for all 512 basins), never from config/resid_cast_stations.json
        — that file is excluded from deploy.sh, has drifted between trees, holds
        263 stations, and is keyed by USGS id so it cannot represent the 69 BC
        basins at all.
        """
        if self._ensemble_forecast is None:
            return set()
        try:
            return self._ensemble_forecast.forecast_site_ids()
        except Exception as e:
            logger.warning(f"Error getting Product A station IDs: {e}")
            return set()

    def get_ensemble_variant_metadata(self) -> Dict:
        """The forecast service's own description of the ensemble variant.

        Carries ``quantile_basis`` and ``n_members_means`` -- strings the
        service publishes so a client can state what the five quantiles are
        without paraphrasing. The sidebar renders them verbatim; see
        ``app.ensemble_model_caveat``.

        ``{}`` when the adapter is absent or the service is unreachable, which
        the caller must report as "not reporting" rather than fill in itself.
        """
        if self._ensemble_forecast is None:
            return {}
        try:
            return self._ensemble_forecast.variant_metadata()
        except Exception as e:
            logger.warning(f"Error getting ensemble variant metadata: {e}")
            return {}

    def get_ensemble_forecasts(
        self, site_id: str, display_unit: str = 'cfs', agency: str = 'USGS'
    ) -> List[Dict]:
        """Get the current Product A ensemble run for a gauge.

        Returns 0 or 1 entries (``latest/`` serves one current run per basin),
        each carrying the quantile columns plus the ``run`` and ``freshness``
        blocks the UI needs to show the forecast's age.
        """
        if self._ensemble_forecast is None:
            return []
        try:
            runs = self._ensemble_forecast.get_forecasts(site_id, agency=agency)
            if runs:
                logger.info(f"Got Product A ensemble forecast for {site_id}")
            return self.convert_ensemble_runs(runs, display_unit)
        except Exception as e:
            logger.warning(f"Error getting Product A forecast for {site_id}: {e}")
            return []

    def get_resid_cast_forecasts(
        self, site_id: str, num_runs: int = 5, display_unit: str = 'cfs'
    ) -> List[Dict]:
        """
        Get ResidCast ML forecast runs for a USGS station.

        Parameters:
        -----------
        site_id : str
            USGS station number (e.g., '14187500')
        num_runs : int
            Number of recent forecast runs to return (default: 5)

        Returns:
        --------
        list
            List of dicts with keys: run_date, model_label, model_key,
            source ('resid_cast'), data (DataFrame with datetime/discharge_cfs).
            Empty list if ResidCast is disabled or no data available.
        """
        if self._resid_cast is None:
            return []
        try:
            runs = self._resid_cast.get_forecasts(site_id, num_runs=num_runs)
            if runs:
                logger.info(f"Got {len(runs)} ResidCast forecast series for {site_id}")
            return self.convert_forecast_runs(runs, display_unit)
        except Exception as e:
            logger.warning(f"Error getting ResidCast forecasts for {site_id}: {e}")
            return []

    def get_blended_forecasts(
        self, site_id: str, num_runs: int = 5, display_unit: str = 'cfs'
    ) -> List[Dict]:
        """
        Get the current model-blender blended forecast for a USGS station.

        Parameters:
        -----------
        site_id : str
            USGS station number (e.g., '14187500')
        num_runs : int
            Accepted for interface parity with get_resid_cast_forecasts;
            model-blender exposes only the current blend, not historical
            runs, so this has no effect.

        Returns:
        --------
        list
            List of dicts with keys: run_date, model_label, model_key,
            source ('model_blender'), data (DataFrame with datetime/discharge_cfs).
            Always 0 or 1 entries. Empty list if disabled or no data available.
        """
        if self._blended_forecast is None:
            return []
        try:
            runs = self._blended_forecast.get_forecasts(site_id, num_runs=num_runs)
            if runs:
                logger.info(f"Got blended forecast for {site_id}")
            return self.convert_forecast_runs(runs, display_unit)
        except Exception as e:
            logger.warning(f"Error getting blended forecast for {site_id}: {e}")
            return []

    def recent_verification_enabled(self) -> bool:
        """True when the recent forecast verification feature is switched on."""
        client = getattr(self, '_recent_verification', None)
        try:
            return bool(client is not None and client.enabled())
        except Exception:
            return False

    @staticmethod
    def _stage_cutoff_for(nwrfc_id: Optional[str]):
        """Issue-date cutoff for a gauge under ARCHITECTURE.md 6.19, or None."""
        if not nwrfc_id:
            return None
        try:
            import json
            with open(STAGE_GAUGES_PATH) as f:
                cfg = json.load(f)
            listed = {str(x).upper() for x in (cfg.get('nwrfc_ids') or [])}
            applies = cfg.get('apply_to_all') is True or str(nwrfc_id).upper() in listed
            return datetime.strptime(cfg['cutoff_issue_date'], '%Y-%m-%d').date() if applies else None
        except Exception:
            return None

    def get_recent_verification(self, site_id: str, agency: str = 'USGS', today=None) -> Dict[str, Any]:
        """
        Forecast/observed pairs and scores for the last 14 days at one gauge. Never raises.

        Reads NWRFC, ResidCast and ECMWF-Mamba run history through
        ``RecentVerificationClient`` and scores it with ``utils.forecast_verification``
        (flows in cfs throughout). ``status`` is 'disabled', 'no_observations' or
        'ok'; see docs/superpowers/plans/2026-12-24-recent-forecast-verification.md
        section 4b for the 'ok' keys. One source failing never hides the others.

        Cached per (site, agency, today) for an hour, and only when every source
        answered -- a result holding an 'unavailable' model is recomputed on the
        next call so a recovered service shows up at once.
        """
        if not self.recent_verification_enabled():
            return {'status': 'disabled', 'site_id': site_id}
        client = self._recent_verification

        if today is None:
            today = pd.Timestamp.now(tz='America/Los_Angeles').date()
        elif isinstance(today, datetime):
            today = today.date()

        cache = self.__dict__.setdefault('_recent_verification_cache', {})
        key = (str(site_id), agency, today)
        now = time.monotonic()
        hit = cache.get(key)
        if hit and now - hit[0] < _RECENT_VERIFICATION_TTL:
            return hit[1]

        # Observations: one source for every model (daily means, cfs).
        try:
            frame = self.get_current_year_data(site_id, 'cfs')
            if frame is None or frame.empty:
                raise ValueError('empty')
            dates = pd.to_datetime(frame['datetime'])
            if dates.dt.tz is not None:
                dates = dates.dt.tz_localize(None)
            observed = pd.Series(
                pd.to_numeric(frame['discharge'], errors='coerce').values, index=dates.dt.date
            ).dropna()
            observed = observed[~observed.index.duplicated(keep='first')]
            if observed.empty:
                raise ValueError('empty')
        except Exception as exc:
            logger.warning("Recent verification %s: no observations (%s)", site_id, type(exc).__name__)
            return {'status': 'no_observations', 'site_id': site_id}

        try:
            nwrfc_id = client.nwrfc_id_for_site(site_id)
        except Exception:
            nwrfc_id = None
        try:
            ensemble = getattr(self, '_ensemble_forecast', None)
            basin_key = ensemble.basin_key_for_site(site_id, agency=agency) if ensemble else None
        except Exception:
            basin_key = None
        cutoff = self._stage_cutoff_for(nwrfc_id)

        sources = {
            'nwrfc': (nwrfc_id, client.fetch_nwrfc, fv.normalize_nwrfc, cutoff),
            'resid_cast': (nwrfc_id, client.fetch_resid_cast, fv.normalize_resid_cast, cutoff),
            'ecmwf_mamba': (basin_key, client.fetch_mamba, fv.normalize_mamba, None),
        }
        pairs, models = {}, {}
        for model, (ident, fetch, normalize, exclude_before) in sources.items():
            pairs[model] = fv.build_pairs(model, [], observed, today=today)
            if not ident:
                models[model] = {'status': 'not_applicable', 'newest_issue': None, 'n_pairs': 0}
                continue
            try:
                frame_m = fv.build_pairs(
                    model, normalize(fetch(ident)), observed,
                    today=today, exclude_issue_before=exclude_before,
                )
            except Exception as exc:
                # SourceUnavailable carries a safe message; anything else is logged by type only.
                detail = str(exc) if isinstance(exc, SourceUnavailable) else type(exc).__name__
                logger.warning("Recent verification %s: %s unavailable (%s)", site_id, model, detail)
                models[model] = {'status': 'unavailable', 'newest_issue': None, 'n_pairs': 0}
                continue
            pairs[model] = frame_m
            n = int(len(frame_m))
            models[model] = {
                'status': 'ok' if n else 'no_data',
                'newest_issue': max(frame_m['issue_date']) if n else None,
                'n_pairs': n,
            }

        try:
            summary = fv.summarize(pairs, observed)
        except Exception as exc:
            logger.error("Recent verification %s: scoring failed (%s)", site_id, type(exc).__name__)
            return {'status': 'no_observations', 'site_id': site_id}

        from datetime import timezone as _tz
        result = {
            'status': 'ok', 'site_id': site_id, 'today': today,
            'fetched_at': datetime.now(_tz.utc), 'observed': observed,
            'pairs': pairs, 'summary': summary,
            'stage_gauge': cutoff is not None, 'models': models,
        }
        if all(m['status'] != 'unavailable' for m in models.values()):
            for k in [k for k, v in list(cache.items()) if now - v[0] >= _RECENT_VERIFICATION_TTL]:
                cache.pop(k, None)
            cache[key] = (now, result)
        return result

    def get_nwrfc_forecasts(self, site_id: str, num_runs: int = 5, display_unit: str = 'cfs') -> Optional[List[Dict]]:
        """Get NWRFC forecast runs. Respects USE_NWRFC_WEB_FORECASTS flag.

        When USE_NWRFC_WEB_FORECASTS=true, tries nwrfc_web source first
        and falls back to NOAA API. When false, uses NOAA API only.

        Parameters:
        -----------
        site_id : str
            USGS station number (e.g., '14187500')
        num_runs : int
            Number of recent forecast runs to return (default: 5)

        Returns:
        --------
        list or None
            List of dicts with 'run_date' (str) and 'data' (DataFrame),
            ordered newest-first. None if no forecast available.
        """
        try:
            if self._use_nwrfc_web:
                runs = self.adapter.get_nwrfc_forecasts(site_id)
            else:
                runs = self.adapter.get_forecast_data(site_id)
            return self.convert_forecast_runs(runs, display_unit)
        except Exception as exc:
            logger.warning(f"get_nwrfc_forecasts({site_id}): {exc}")
            return None

    def get_forecast_station_ids(self) -> set:
        """
        Get the set of USGS station IDs that have any forecast data available.

        Unions NWRFC forecast stations (from the DataOps adapter crosswalk) with
        ResidCast stations (from resid_cast_stations.json). Results are cached.

        Returns:
        --------
        set
            Set of USGS station ID strings that have at least one forecast source.
        """
        if hasattr(self, '_forecast_station_ids_cache') and self._forecast_station_ids_cache:
            return self._forecast_station_ids_cache

        forecast_usgs_ids: set = set()

        # NWRFC stations via DataOps adapter crosswalk
        try:
            nwrfc_df = self.adapter.get_stations(agency='NOAA_RFC', limit=500)
            if not nwrfc_df.empty:
                nwrfc_codes = set(nwrfc_df['station_number'].tolist())
                logger.info(f"Found {len(nwrfc_codes)} NOAA_RFC stations")

                crosswalk_path = os.path.join(
                    os.path.dirname(__file__), '../../data/nwrfc_usgs_crosswalk.json'
                )
                import json
                with open(crosswalk_path) as f:
                    nwrfc_to_usgs = json.load(f)

                nwrfc_usgs_ids = {nwrfc_to_usgs[c] for c in nwrfc_codes if c in nwrfc_to_usgs}
                logger.info(f"Mapped to {len(nwrfc_usgs_ids)} USGS IDs with NWRFC forecasts")
                forecast_usgs_ids |= nwrfc_usgs_ids
            else:
                logger.warning("No NOAA_RFC stations returned by adapter")
        except Exception as e:
            logger.warning(f"Error getting NWRFC forecast station IDs: {e}")

        # ResidCast stations from config
        if self._resid_cast is not None:
            try:
                rc_ids = self._resid_cast.station_usgs_ids()
                logger.info(f"Found {len(rc_ids)} ResidCast station IDs")
                forecast_usgs_ids |= rc_ids
            except Exception as e:
                logger.warning(f"Error getting ResidCast station IDs: {e}")

        self._forecast_station_ids_cache = forecast_usgs_ids
        return forecast_usgs_ids


    def get_percentile_date_range(self) -> dict:
        """
        Return the min/max dates available in daily_flow_percentiles.

        Cached for 1 hour (the range grows by one day each morning).
        Returns {'min_date': 'YYYY-MM-DD', 'max_date': 'YYYY-MM-DD'} or
        empty dict when data is not available.
        """
        now = time.time()
        if self._date_range_cache and (now - self._date_range_cache_time) < 3600:
            return self._date_range_cache.copy()
        try:
            result = self.adapter.get_percentile_date_range()
            if result.get('min_date') and result.get('max_date'):
                self._date_range_cache = result
                self._date_range_cache_time = now
                logger.info(
                    f"Percentile date range: {result['min_date']} – {result['max_date']}"
                )
            return result
        except Exception as e:
            logger.error(f"Failed to fetch percentile date range: {e}")
            return self._date_range_cache.copy()

    def get_percentile_bands_for_date(self, target_date: Optional[str] = None) -> dict:
        """
        Return percentile bands for a specific date.

        If target_date is None, returns the cached latest bands (non-blocking,
        populated by the background thread).  Otherwise fetches the requested
        historical date directly from the API.
        """
        if target_date is None:
            return self.get_cached_percentile_bands()
        try:
            return self.adapter.get_flow_percentile_bands(target_date=target_date)
        except Exception as e:
            logger.error(f"Failed to fetch percentile bands for {target_date}: {e}")
            return {}

    def get_forecast_percentile_date_range(self, source: str = 'NWRFC') -> dict:
        """Return forecast min/max dates. Cached 1 hour."""
        now = time.time()
        if (
            self._forecast_date_range_cache
            and (now - self._forecast_date_range_cache_time) < 3600
        ):
            return self._forecast_date_range_cache.copy()
        try:
            result = self.adapter.get_forecast_percentile_date_range(source=source)
            if result.get('min_date') and result.get('max_date'):
                self._forecast_date_range_cache = result
                self._forecast_date_range_cache_time = now
                logger.info(
                    f"Forecast percentile date range: "
                    f"{result['min_date']} – {result['max_date']} "
                    f"(run {result.get('forecast_run_date', '?')})"
                )
            return result
        except Exception as e:
            logger.error(f"Failed to fetch forecast percentile date range: {e}")
            return self._forecast_date_range_cache.copy()

    def get_forecast_percentile_bands_for_date(
        self,
        target_date: str,
        source: str = 'NWRFC',
    ) -> dict:
        """
        Fetch forecast bands for a specific future date.
        Returns {'bands': {station_number: band}, 'forecast_run_date': str}.
        No caching — forecast data updates intraday.
        """
        try:
            return self.adapter.get_forecast_percentile_bands(
                target_date=target_date, source=source
            )
        except Exception as e:
            logger.error(f"Failed to fetch forecast percentile bands for {target_date}: {e}")
            return {}

    def get_cached_percentile_bands(self) -> dict:
        """
        Return the most recently fetched percentile bands dict.
        Non-blocking. Returns {} if never fetched.
        """
        with self._percentile_cache_lock:
            return self._percentile_cache.copy()

    def is_percentile_data_stale(self, threshold_seconds: int = 7200) -> bool:
        """Return True if percentile data has never loaded or is older than threshold."""
        with self._percentile_cache_lock:
            if not self._percentile_cache:
                return True
            return (time.time() - self._percentile_cache_time) > threshold_seconds

    def trigger_percentile_refresh(self):
        """Wake the background thread to refresh immediately."""
        if self._percentile_refresh_event is not None:
            self._percentile_refresh_event.set()

    def start_percentile_background_refresh(self, interval_seconds: int = 1800):
        """
        Start a daemon thread that refreshes percentile bands periodically.
        Call once at app startup.
        """
        if self._percentile_bg_thread and self._percentile_bg_thread.is_alive():
            return  # Already running

        def _loop():
            while True:
                try:
                    bands = self.adapter.get_flow_percentile_bands()
                    if bands:
                        with self._percentile_cache_lock:
                            self._percentile_cache = bands
                            self._percentile_cache_time = time.time()
                        logger.info(
                            f"Percentile bands refreshed: {len(bands)} stations "
                            f"at {datetime.now().strftime('%H:%M:%S')}"
                        )
                    else:
                        logger.warning("Percentile bands fetch returned empty result")
                except Exception as e:
                    logger.error(f"Percentile background refresh error: {e}")
                # Wait for next interval or manual trigger
                self._percentile_refresh_event.wait(timeout=interval_seconds)
                self._percentile_refresh_event.clear()

        self._percentile_bg_thread = threading.Thread(
            target=_loop, daemon=True, name="percentile-refresh"
        )
        self._percentile_bg_thread.start()
        logger.info("Percentile background refresh thread started")

    # ------------------------------------------------------------------
    # NOAA flood categories (map flood mode)
    # ------------------------------------------------------------------

    @staticmethod
    def _load_flood_gauge_map() -> dict:
        """{usgs_id: {'lid', 'has_flood_level'}}, built by scripts/build_nwps_gauge_map.py."""
        path = os.path.join(os.path.dirname(__file__), '../../config/nwps_gauges.json')
        try:
            with open(path) as f:
                return json.load(f)
        except (OSError, ValueError) as e:
            logger.error(f"NOAA gauge map unavailable, flood mode will show no flood levels: {e}")
            return {}

    def get_flood_status(self, now: Optional[datetime] = None) -> dict:
        """Flood class of every mapped gauge, from memory (never waits for NOAA)."""
        with self._flood_lock:
            gauges, fetched_at = self._flood_gauges, self._flood_fetched_at
        gauge_map, now = self._flood_gauge_map or {}, now or datetime.now(timezone.utc)
        try:
            return build_flood_status(gauges, gauge_map, fetched_at, now)
        except Exception as e:
            logger.error(f"NOAA flood data unusable, showing no current data: {e}", exc_info=True)
            return build_flood_status(None, gauge_map, None, now)

    def refresh_flood_status(self) -> bool:
        """Read NOAA once. On failure keep the last good data and its age, and return False."""
        try:
            gauges = nwps_client.fetch_gauges()
        except Exception as e:
            logger.error(f"NOAA flood status refresh failed: {e}")
            return False
        with self._flood_lock:
            self._flood_gauges = gauges
            self._flood_fetched_at = datetime.now(timezone.utc)
        logger.info(f"NOAA flood status refreshed: {len(gauges)} gauges")
        return True

    _FLOOD_LEVELS_FRESH = timedelta(hours=24)
    _FLOOD_LEVELS_USABLE = timedelta(days=7)
    _FLOOD_LEVELS_RETRY = timedelta(minutes=2)

    def get_flood_levels(self, site_id: str, now: Optional[datetime] = None) -> dict:
        """NOAA's flood levels for one gauge, with its current and forecast stage. Never raises.

        Levels are read when first asked for and kept for a day; if NOAA then fails, the old ones
        are used for up to a week.
        """
        now = now or datetime.now(timezone.utc)
        info = {'state': 'no_level', 'lid': None, 'levels': [], 'impacts': [],
                'now': {'class': 'no_data', 'stage_ft': None, 'time': None},
                'forecast': {'class': 'no_data', 'stage_ft': None, 'time': None}}
        try:
            entry = (self._flood_gauge_map or {}).get(site_id)
            if not entry:
                return info
            info['lid'] = entry['lid']
            info.update(self._flood_readings(site_id, entry['lid'], now))
            if not entry['has_flood_level']:
                return info
            info['state'] = 'unavailable'
            kept = self._flood_levels_for(entry['lid'], now)
            if kept:
                info.update(state='ok' if kept['levels'] else 'no_level',
                            levels=kept['levels'], impacts=kept['impacts'])
        except Exception as e:
            logger.error(f"Flood levels failed for {site_id}: {e}", exc_info=True)
            info['state'] = 'unavailable'
        return info

    def _flood_levels_for(self, lid: str, now: datetime) -> Optional[dict]:
        """Kept levels for a NOAA gauge, read again when a day old. None if there are none to use."""
        with self._flood_lock:
            kept = dict(self._flood_levels_cache.get(lid) or {})
        read_at, failed_at = kept.get('read_at'), kept.get('failed_at')
        fresh = read_at is not None and now - read_at < self._FLOOD_LEVELS_FRESH
        if not fresh and (failed_at is None or now - failed_at >= self._FLOOD_LEVELS_RETRY):
            try:
                answer = nwps_client.fetch_levels(lid)
                kept = {'levels': build_levels(answer['detail'], answer['rating']),
                        'impacts': impacts_with_units(answer['detail']),
                        'read_at': now}
            except Exception as e:
                logger.warning(f"NOAA flood levels for {lid} failed: {e}")
                kept['failed_at'] = now
            with self._flood_lock:
                self._flood_levels_cache[lid] = kept
        read_at = kept.get('read_at')
        return kept if read_at is not None and now - read_at <= self._FLOOD_LEVELS_USABLE else None

    def flood_peak_flow_missing(self, site_id: str, now: Optional[datetime] = None) -> bool:
        """True when NOAA forecasts a peak stage for this gauge but gives no flow for it. Never raises.

        The NWRFC line then has a hole at the peak, which the plot can't show.
        """
        try:
            entry = (self._flood_gauge_map or {}).get(site_id)
            status = self.get_flood_status(now)
            forecast_class = (status['sites'].get(site_id) or {}).get('forecast')
            if (not entry or status['state'] not in ('fresh', 'late')
                    or forecast_class in (None, 'no_data', 'no_level')):
                return False
            stage, flow = self._stage_and_flow(self._raw_gauge_status(entry['lid']).get('forecast'))
            return stage is not None and flow is None
        except Exception as e:
            logger.warning(f"Forecast peak flow check failed for {site_id}: {e}")
            return False

    def _raw_gauge_status(self, lid: str) -> dict:
        """NOAA's status block for one gauge from the 15-minute list, {} if it isn't there."""
        with self._flood_lock:
            gauges = self._flood_gauges or []
        gauge = next((g for g in gauges if isinstance(g, dict) and g.get('lid') == lid), {})
        return gauge.get('status') if isinstance(gauge.get('status'), dict) else {}

    @staticmethod
    def _stage_and_flow(part) -> tuple:
        """(stage in ft, flow in cfs) of a NOAA reading. NOAA puts either one first, so go by the unit."""
        stage = flow = None
        for key in ('primary', 'secondary'):
            value = real_number(part.get(key)) if isinstance(part, dict) else None
            unit = part.get(f'{key}Unit') if value is not None else None
            if unit == 'ft':
                stage = value
            elif unit in ('kcfs', 'cfs'):
                flow = value * 1000 if unit == 'kcfs' else value
        return stage, flow

    def _flood_readings(self, site_id: str, lid: str, now: datetime) -> dict:
        """Current and forecast class, stage and time, from the 15-minute list."""
        status = self.get_flood_status(now)
        classes = status['sites'].get(site_id) or {'now': 'no_data', 'forecast': 'no_data'}
        raw = {}
        if status['state'] in ('fresh', 'late'):
            raw = self._raw_gauge_status(lid)

        def reading(view, key):
            part = raw.get(key) if isinstance(raw.get(key), dict) else {}
            stage, flow = self._stage_and_flow(part)
            try:
                when = datetime.fromisoformat(str(part.get('validTime')).replace('Z', '+00:00'))
                when = when.isoformat() if when.year > 1 and when.tzinfo else None
            except ValueError:
                when = None
            found = {'class': classes[view], 'stage_ft': stage, 'time': when}
            return found if flow is None else {**found, 'flow_cfs': flow}

        return {'now': reading('now', 'observed'), 'forecast': reading('forecast', 'forecast')}

    def start_flood_background_refresh(self, interval_seconds: int = 900, retry_seconds: int = 120):
        """Start the daemon thread that keeps the flood categories current. Call once at startup."""
        if self._flood_bg_thread and self._flood_bg_thread.is_alive():
            return

        def _loop():
            while True:
                time.sleep(interval_seconds if self.refresh_flood_status() else retry_seconds)

        self._flood_bg_thread = threading.Thread(target=_loop, daemon=True, name="flood-refresh")
        self._flood_bg_thread.start()


_data_manager_instance: Optional[USGSDataManager] = None

def get_data_manager() -> USGSDataManager:
    """Return the module-level singleton USGSDataManager instance."""
    global _data_manager_instance
    if _data_manager_instance is None:
        _data_manager_instance = USGSDataManager()
    return _data_manager_instance
