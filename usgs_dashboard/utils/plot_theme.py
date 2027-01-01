"""Plotly light/dark themes for the dashboard's figures.

Colors mirror the tokens in assets/theme.css (surface, line, fg, ...). The browser can't
share CSS variables with Plotly, so the values are repeated here; change both together.

Usage:
    from usgs_dashboard.utils import plot_theme
    plot_theme.apply_theme(fig, dark=bool(dark_mode))
"""
from __future__ import annotations

import plotly.graph_objects as go
import plotly.io as pio

# Okabe-Ito colorblind-safe cycle, used only for traces that don't set their own color.
COLORWAY = ["#0072B2", "#E69F00", "#009E73", "#D55E00", "#56B4E9", "#CC79A7", "#F0E442", "#000000"]

_PALETTES = {
    "light": dict(
        surface="#FFFFFF", grid="#E3E9F0", line="#C9D4E0", fg="#14243A", fg_muted="#4A5C73",
        menu_bg="#EDF2F7", menu_border="#C9D4E0", menu_fg="#14243A", hover_bg="#FFFFFF",
        strong_line="#14243A",
    ),
    "dark": dict(
        surface="#142133", grid="#26384F", line="#3A4F69", fg="#E6EDF6", fg_muted="#A4B4C8",
        menu_bg="#DCE5EF", menu_border="#3A4F69", menu_fg="#14243A", hover_bg="#1B2B41",
        strong_line="#F2F6FB",
    ),
}

_FONT_FAMILY = "Fira Sans, system-ui, -apple-system, 'Segoe UI', sans-serif"


def _build_template(p: dict) -> go.layout.Template:
    axis = dict(gridcolor=p["grid"], linecolor=p["line"], zerolinecolor=p["grid"],
                tickcolor=p["line"], title=dict(font=dict(color=p["fg_muted"])))
    return go.layout.Template(layout=dict(
        paper_bgcolor=p["surface"],
        plot_bgcolor=p["surface"],
        font=dict(family=_FONT_FAMILY, size=12, color=p["fg"]),
        colorway=COLORWAY,
        margin=dict(l=56, r=16, t=40, b=48),
        xaxis=axis,
        yaxis=axis,
        hoverlabel=dict(bgcolor=p["hover_bg"], bordercolor=p["line"], font=dict(color=p["fg"])),
        legend=dict(font=dict(color=p["fg"])),
        updatemenudefaults=dict(bgcolor=p["menu_bg"], bordercolor=p["menu_border"],
                                font=dict(color=p["menu_fg"], size=11)),
    ))


for _name, _pal in _PALETTES.items():
    pio.templates[f"streamflow_{_name}"] = _build_template(_pal)


def template_name(dark: bool) -> str:
    return "streamflow_dark" if dark else "streamflow_light"


def _darken_model_trace(trace) -> None:
    """Swap a tagged forecast trace's light colour for its dark one, in place.

    ``meta['model']`` tags a model's own lines. ``meta['dark_color']`` is for a line in
    another shade (the Mamba mean), which is not the model's main line.
    """
    meta = getattr(trace, "meta", None)
    if not isinstance(meta, dict):
        return
    if meta.get("dark_color"):
        trace.line.color = meta["dark_color"]
        return
    model = meta.get("model")
    light = VERIFICATION_COLORS["light"].get(model)
    if light is None:
        return
    for holder in (getattr(trace, "line", None), getattr(trace, "marker", None)):
        if holder is not None and getattr(holder, "color", None) == light:
            holder.color = VERIFICATION_COLORS["dark"][model]


def apply_theme(fig: go.Figure, dark: bool) -> go.Figure:
    """Apply the light/dark template to `fig` in place and return it.

    Traces drawn in plain "black" (the observed line) are flipped to the theme's strong
    foreground so they stay visible on the dark surface, forecast traces (tagged with
    ``meta['model']``) take their model's dark colour, and any button menus take the
    theme's menu colors (explicit colors on them would otherwise override the template).

    Menu buttons stay light chips with dark text in BOTH themes: plotly.js paints the active
    and hovered button a fixed near-white (#F4FAFF), so light text on a dark menu would vanish.
    """
    pal = _PALETTES["dark" if dark else "light"]
    fig.update_layout(template=template_name(dark))
    if dark:
        for shape in fig.layout.shapes:
            if (shape.name or "").startswith(FLOOD_LEVEL_PREFIX):
                shape.line.color = FLOOD_LEVEL_COLORS["dark"]
        for note in fig.layout.annotations:
            if (note.name or "").startswith(FLOOD_LEVEL_PREFIX):
                note.font.color = FLOOD_LEVEL_COLORS["dark"]
                note.bgcolor = pal["surface"]
        for trace in fig.data:
            line = getattr(trace, "line", None)
            if line is not None and getattr(line, "color", None) == "black":
                line.color = pal["strong_line"]
            _darken_model_trace(trace)
    for menu in fig.layout.updatemenus:
        menu.update(bgcolor=pal["menu_bg"], bordercolor=pal["menu_border"],
                    font=dict(color=pal["menu_fg"], size=11))
    return fig


# Flood level lines and labels: one brown for all four, told apart by their labels and line
# width, because NOAA's yellow, orange, red and purple would clash with the forecast models.
FLOOD_LEVEL_COLORS = {"light": "#7A4A2B", "dark": "#DDB08F"}
FLOOD_LEVEL_PREFIX = "flood-level-"   # names the shapes and annotations, so apply_theme finds them

# One colour per forecast model, everywhere: its latest forecast (solid), its recent
# mean (dotted, with markers), the verification tab and the hover PNGs. Checked for
# colour-blind separation from each other and from the blue observed / red real-time
# lines. Mirrors --verif-* in assets/theme.css.
VERIFICATION_COLORS = {
    "light": {"nwrfc": "#7B2D8E", "resid_cast": "#E69F00", "ecmwf_mamba": "#009E73"},
    "dark": {"nwrfc": "#B86AD4", "resid_cast": "#C98500", "ecmwf_mamba": "#12A57A"},
}
# Signed percent error: brown = under-forecast, teal = over-forecast.
VERIFICATION_DIVERGING_SCALE = "BrBG"
# Forecast lead 1-8 (ordered, so a sequential scale: viridis). The end that would
# vanish into the background is cut off in each mode.
VERIFICATION_LEAD_COLORS = {
    "light": ("#440154", "#472C7A", "#3B518A", "#2D728E", "#22918B", "#2DAE7E", "#62C95F", "#AFDD2F"),
    "dark": ("#FDE725", "#B8DE2B", "#73CF55", "#3BB975", "#22A287", "#25878D", "#2F6E8E", "#3B518A"),
}


def verification_colors(dark: bool) -> dict:
    return dict(VERIFICATION_COLORS["dark" if dark else "light"])


def verification_lead_color(lead: int, dark: bool) -> str:
    """Colour of one forecast lead (days), the same in every model's scatter."""
    colors = VERIFICATION_LEAD_COLORS["dark" if dark else "light"]
    return colors[(int(lead) - 1) % len(colors)]
