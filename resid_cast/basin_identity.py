"""Product A basin <-> DataOps gauge identity resolution (task B2).

Product A's ensemble registry and DataOps' ``stations`` table describe the same
gauges but share no foreign key: ``station_id`` is NULL for all 512 Product A
rows. The only usable join is ``(agency, agency_code)`` against
``(stations.agency, stations.station_number)``.

Two things make a naive join wrong:

1. **Agency naming.** Product A calls the Canadian agency ``WSC`` (Water Survey
   of Canada); DataOps calls it ``EC`` (Environment Canada). A bare ``==`` on the
   agency string silently drops all 69 BC basins -- the match count falls from
   506 to 442 with no error anywhere. :data:`AGENCY_ALIASES` is the explicit
   mapping; always route agency strings through :func:`canonical_agency`.

2. **basin_key is not derivable from the site id.** It is
   ``{dataset}_{agency_code}``, and the dataset is ``hysets`` for 507 basins but
   ``camels`` for 5. Concatenating ``"hysets_" + site_id`` 404s for those five.
   Resolution must be a lookup against the registry.

Measured overlap (2026-12-15, 512 Product A basins vs 10,483 DataOps stations)::

    matched: 506    unmatched: 6
    unmatched: WSC 08NH006, 08NH032, 08NN012, 08NN013, 08NP001; USGS 13137000
    WSC: 69 total, 64 matched

An unmatched basin still has a valid Product A forecast. The DataOps join exists
to enrich a basin with gauge metadata, so it must not gate the forecast lookup.
"""
from __future__ import annotations

import logging
from typing import Any, Iterable, Mapping

logger = logging.getLogger(__name__)

#: Product A agency label -> DataOps ``stations.agency`` label.
AGENCY_ALIASES: dict[str, str] = {
    "WSC": "EC",   # Water Survey of Canada == Environment Canada
}


def canonical_agency(agency: str | None) -> str:
    """Return the DataOps-side agency label for a Product A agency string.

    Case-insensitive; unknown agencies pass through upper-cased so a new agency
    appearing in the registry resolves on its own name rather than vanishing.

    >>> canonical_agency("WSC")
    'EC'
    >>> canonical_agency("usgs")
    'USGS'
    """
    if not agency:
        return ""
    key = str(agency).strip().upper()
    return AGENCY_ALIASES.get(key, key)


class BasinIdentityIndex:
    """Resolves Product A basins against DataOps stations, and site ids to basin keys.

    Parameters
    ----------
    basins:
        The ``basins`` list from ``GET /api/v1/ensemble-forecasts/basins/``.
        Each item needs at least ``basin_key``, ``agency`` and ``agency_code``.
    dataops_stations:
        ``{agency: [station_number, ...]}`` as held in ``streamflow_db.stations``.
        Agency keys are taken as already canonical (``EC``, not ``WSC``).
    """

    def __init__(
        self,
        basins: Iterable[Mapping[str, Any]],
        dataops_stations: Mapping[str, Iterable[str]],
    ) -> None:
        station_pairs: set[tuple[str, str]] = {
            (canonical_agency(agency), str(code))
            for agency, codes in dataops_stations.items()
            for code in codes
        }

        self._basins: list[dict[str, Any]] = [dict(b) for b in basins]

        #: basin_key -> the (agency, agency_code) DataOps pair it joined to.
        self.matched: dict[str, tuple[str, str]] = {}
        #: Registry entries with no DataOps station.
        self.unmatched: list[dict[str, Any]] = []
        #: ``(agency, agency_code)`` of each miss, in Product A's own naming.
        self.unmatched_pairs: set[tuple[str, str]] = set()

        #: site id -> basin_key, keyed by BOTH the raw and canonical agency so a
        #: caller holding either label resolves.
        self._site_to_basin_key: dict[tuple[str, str], str] = {}

        #: code -> {canonical agency: basin_key}, for callers whose agency label
        #: is a default rather than knowledge (see basin_key_for_site).
        self._code_to_basin_keys: dict[str, dict[str, str]] = {}

        for basin in self._basins:
            raw_agency = str(basin.get("agency") or "")
            code = str(basin.get("agency_code") or "")
            basin_key = basin.get("basin_key")
            if not basin_key or not code:
                logger.warning(
                    "Product A registry entry missing basin_key/agency_code: %r",
                    basin,
                )
                continue

            agency = canonical_agency(raw_agency)
            self._site_to_basin_key[(agency, code)] = basin_key
            self._site_to_basin_key[(raw_agency.upper(), code)] = basin_key
            self._code_to_basin_keys.setdefault(code, {})[agency] = basin_key

            if (agency, code) in station_pairs:
                self.matched[basin_key] = (agency, code)
            else:
                self.unmatched.append(basin)
                self.unmatched_pairs.add((raw_agency, code))

        # Only report a join result when a DataOps side was actually supplied.
        # The adapter builds a registry-only index (dataops_stations={}) purely
        # for site_id -> basin_key lookup; logging "0/512 matched" there, with
        # all 512 keys, would be both wrong and an hourly log flood.
        if station_pairs and self.unmatched:
            logger.info(
                "Product A identity resolution: %d/%d basins matched DataOps; "
                "%d unmatched: %s",
                len(self.matched),
                len(self._basins),
                len(self.unmatched),
                ", ".join(f"{a} {c}" for a, c in sorted(self.unmatched_pairs)),
            )

    # -- site id -> basin key -------------------------------------------------

    def basin_key_for_site(
        self, site_id: str | int, agency: str = "USGS"
    ) -> str | None:
        """Return the Product A ``basin_key`` for a dashboard site id, or None.

        ``agency`` is a hint, not a filter. An exact (agency, code) match wins;
        otherwise the code is looked up across every agency in the registry.
        ``agency`` defaults to ``"USGS"`` all the way up the stack, so treating
        it as a filter hides every Canadian basin while the map still offers it
        (ARCHITECTURE.md section 6.20).

        None means "this gauge is not in Product A", or that its code belongs to
        more than one agency and the caller named none of them (logged) -- the
        caller should skip the HTTP request rather than fetch and 404.
        """
        code = str(site_id).strip()
        if not code:
            return None
        canon = canonical_agency(agency)
        hit = self._site_to_basin_key.get((canon, code))
        if hit is not None:
            return hit
        hit = self._site_to_basin_key.get((str(agency).strip().upper(), code))
        if hit is not None:
            return hit

        by_agency = self._code_to_basin_keys.get(code, {})
        if len(by_agency) > 1:
            logger.warning(
                "Gauge code %s exists under several agencies (%s) and none "
                "matches %r; not guessing which basin was meant",
                code, ", ".join(sorted(by_agency)), agency,
            )
            return None
        return next(iter(by_agency.values()), None)

    def product_a_site_ids(self) -> set[str]:
        """Every ``agency_code`` Product A covers -- the map-layer filter set."""
        return {
            str(b["agency_code"])
            for b in self._basins
            if b.get("agency_code")
        }

    def __len__(self) -> int:
        return len(self._basins)
