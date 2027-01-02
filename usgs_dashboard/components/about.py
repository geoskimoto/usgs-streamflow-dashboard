"""The public notice at the bottom of every view, and the About dialog with the data credits."""

import dash_bootstrap_components as dbc
from dash import html

from ..utils.config import ISSUES_URL, OFFICIAL_FORECAST_URL, PUBLIC_NOTICE

_ECCC_LICENCE_URL = "https://eccc-msc.github.io/open-data/en/licence/"
_ECMWF_URL = "https://www.ecmwf.int/en/forecasts/datasets/open-data"
_CARAVAN_URL = "https://doi.org/10.1038/s41597-023-01975-w"


def _link(text, href):
    return html.A(text, href=href, target="_blank", rel="noopener noreferrer")


def _notice():
    return [PUBLIC_NOTICE, " ", _link("water.noaa.gov", OFFICIAL_FORECAST_URL)]


def build_site_notice():
    return html.Div(_notice(), id="site-notice", className="site-notice", role="note")


def build_about_dialog():
    return dbc.Modal([
        dbc.ModalHeader(dbc.ModalTitle("About this dashboard")),
        dbc.ModalBody([
            html.P("Current and historical streamflow, and streamflow forecasts, for rivers in the western "
                   "United States and British Columbia."),
            html.P(_notice(), className="about-notice"),

            html.H3("Experimental forecasts", className="rail-heading"),
            html.Ul([
                html.Li([html.Strong("ResidCast"), " (experimental) adjusts the Northwest River Forecast "
                         "Center's forecast, based on its past errors at each gauge."]),
                html.Li([html.Strong("ECMWF-Mamba"), " (experimental) is a machine learning model that turns "
                         "weather forecasts into streamflow."]),
            ]),

            html.H3("Data sources", className="rail-heading"),
            html.Ul([
                html.Li("U.S. Geological Survey (USGS): streamflow in the United States."),
                html.Li(["Environment and Climate Change Canada: streamflow in Canada. ",
                         _link("Contains information licenced under the Data Server End-use Licence of "
                               "Environment and Climate Change Canada", _ECCC_LICENCE_URL), "."]),
                html.Li("National Weather Service and its Northwest River Forecast Center (NWRFC): "
                        "river forecasts and flood levels."),
                html.Li(["ECMWF: weather forecasts, ", _link("open data, CC BY 4.0", _ECMWF_URL),
                         ", modified here to drive ECMWF-Mamba. ECMWF does not endorse this site."]),
                html.Li([_link("Caravan", _CARAVAN_URL), ": training data for ECMWF-Mamba, CC BY 4.0."]),
            ]),

            html.P(["Found a problem? ", _link("Report it on GitHub", ISSUES_URL), "."], className="mb-0"),
        ]),
    ], id="about-dialog", is_open=False, scrollable=True, size="lg")
