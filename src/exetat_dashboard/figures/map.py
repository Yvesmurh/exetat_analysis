"""
map.py
======

Choropleth mapping module for the EXETAT School Rankings Dashboard.

Builds Plotly choropleth figures of the DRC's 26 provinces from
`26provinces_features.json`. The GeoJSON uses `properties.name` for
province names; matching is normalized so database naming differences
do not prevent a province from rendering.

Usage
-----
    from map import create_choropleth

    fig = create_choropleth(
        df,
        location_col="province",
        value_col="pass_rate",
    )
    fig.show()
"""

from __future__ import annotations

import copy
import json
import logging
import os
from functools import lru_cache
from typing import Optional

import pandas as pd
import plotly.graph_objects as go

from exetat_dashboard.config import COLORS, FONT_FAMILY
from exetat_dashboard.utils.province_names import normalize_province_name

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
# __file__-anchored so this works regardless of the caller's cwd
# (consistent with the BASE_DIR pattern already used elsewhere in the project).
#
# Layout: exetat_dashboard/figures/map.py + exetat_dashboard/data/26provinces_features.json
# The GeoJSON lives one level up from this file, in a sibling data/ folder.
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
GEOJSON_PATH = os.path.join(BASE_DIR, "..", "data", "26provinces_features.json")

# Property in the geojson that (in theory) matches the DB's province naming
# (French, upper-case, e.g. "HAUT-UELE"). Kept for reference/back-compat —
# actual joining now goes through the normalized key below, since the
# hand-reconciled "province" property and the DB column are two
# independently-maintained strings that aren't guaranteed to agree
# byte-for-byte (accents, "-" vs " ", stray whitespace, casing...).
# Property used by the new GeoJSON file.
FEATURE_ID_KEY = "properties.name"

# The property injected by `load_geojson()` holding the *normalized* province
# key (see utils/province_names.normalize_province_name). This is what
# `create_choropleth`/`diagnose_matches` actually join on by default, so a
# single messy name on either side (DB or GeoJSON) no longer silently drops
# that province from the map.
NORMALIZED_FEATURE_ID_KEY = "properties.province_key"
_NORMALIZED_PROPERTY = "province_key"

# Geometry sent to the browser. The source file has ~105k vertices (2.7 MB of
# figure JSON). The DRC spans ~19° of longitude, so on a ~600 px map one pixel
# is ~0.03°. Simplifying with a 0.005° (~550 m) tolerance — about 1/6 px, still
# under 1 px at 4x zoom — keeps ~12k vertices (~0.2 MB) with at most a 0.18%
# change in any province's area. Coordinates are rounded to 4 decimals (~11 m).
MAP_SIMPLIFY_TOLERANCE = 0.005
MAP_COORDINATE_DECIMALS = 4

SELECTED_LINE_COLOR, DEFAULT_LINE_COLOR = "#007FFF", "#94A3B8"
SELECTED_LINE_WIDTH, DEFAULT_LINE_WIDTH = 2.4, 0.8

logger = logging.getLogger(__name__)


def load_geojson(path: str = GEOJSON_PATH) -> dict:
    """Load the DRC provinces GeoJSON from disk.

    Also injects a `province_key` property into every feature: the
    normalized (accent-stripped, upper-cased, hyphen/space-insensitive)
    form of `properties.name`. This is what matching is actually done
    against — see NORMALIZED_FEATURE_ID_KEY.
    """
    if not os.path.exists(path):
        raise FileNotFoundError(
            f"26provinces_features.json not found at {path}. "
            "map.py resolves this path relative to its own file location "
            "(BASE_DIR = dirname(__file__)) — if you moved map.py, either "
            "move the geojson alongside it or update GEOJSON_PATH."
        )
    with open(path, "r", encoding="utf-8") as f:
        geojson = json.load(f)

    for feature in geojson.get("features", []):
        props = feature.setdefault("properties", {})
        props[_NORMALIZED_PROPERTY] = normalize_province_name(props.get("name"))

    return geojson


def _round_coordinates(coords, decimals: int):
    if coords and isinstance(coords[0], (list, tuple)):
        return [_round_coordinates(c, decimals) for c in coords]
    return [round(coords[0], decimals), round(coords[1], decimals)]


def simplify_geojson(geojson: dict, tolerance: float = MAP_SIMPLIFY_TOLERANCE,
                     decimals: int = MAP_COORDINATE_DECIMALS) -> dict:
    """Return a lighter copy of `geojson` for display (input is not modified).

    Each geometry is simplified with shapely (topology-preserving, so no
    polygon self-intersects or vanishes) and coordinates are rounded. If
    shapely is unavailable, only the rounding is applied.
    """
    result = copy.deepcopy(geojson)
    try:
        from shapely.geometry import mapping, shape
    except ImportError:  # shapely is a declared dependency; degrade gracefully
        logger.warning("shapely not installed; map geometry will not be simplified")
        shape = None
    for feature in result.get("features", []):
        geometry = feature.get("geometry")
        if not geometry:
            continue
        if shape is not None and tolerance:
            simplified = mapping(shape(geometry).simplify(tolerance, preserve_topology=True))
            geometry = {"type": simplified["type"], "coordinates": simplified["coordinates"]}
        geometry["coordinates"] = _round_coordinates(geometry["coordinates"], decimals)
        feature["geometry"] = geometry
    return result


@lru_cache(maxsize=1)
def get_map_geojson() -> dict:
    """Display GeoJSON, read and simplified once per process.

    Previously every map callback re-read the 2.6 MB file from disk and
    re-normalized it. Treat the returned dict as read-only.
    """
    return simplify_geojson(load_geojson())


def selection_line_styles(location_values, selected_location: Optional[str] = None):
    """Per-location border (colors, widths): the selected province is thicker.

    `location_values` and `selected_location` must already use the same key
    convention (normalized keys for the default featureidkey).
    """
    colors, widths = [], []
    for loc in location_values:
        is_selected = bool(selected_location) and loc == selected_location
        colors.append(SELECTED_LINE_COLOR if is_selected else DEFAULT_LINE_COLOR)
        widths.append(SELECTED_LINE_WIDTH if is_selected else DEFAULT_LINE_WIDTH)
    return colors, widths


def choropleth_trace_data(
    df: pd.DataFrame,
    location_col: str = "province",
    value_col: str = "value",
    hover_name_col: Optional[str] = None,
    hover_cols: Optional[list[str]] = None,
    selected_location: Optional[str] = None,
    featureidkey: str = NORMALIZED_FEATURE_ID_KEY,
) -> dict:
    """The data-dependent arrays of the choropleth trace, as plain lists.

    Shared by `create_choropleth` (full figure) and callers that update an
    already-rendered map in place with `dash.Patch`, so the GeoJSON is not
    re-sent to the browser when only the data or selection changes.
    """
    missing = {location_col, value_col} - set(df.columns)
    if missing:
        raise ValueError(f"df is missing required column(s): {missing}")

    # Join key actually sent to Plotly. When matching against the geojson's
    # normalized property (the default), normalize the df's raw province
    # names the same way, so accent/case/hyphen-vs-space differences between
    # the DB and the GeoJSON no longer drop provinces from the map. The
    # original df[location_col] values are untouched and still used for the
    # hover text.
    prop_name = featureidkey.split(".", 1)[1]
    if prop_name == _NORMALIZED_PROPERTY:
        location_values = [normalize_province_name(v) for v in df[location_col]]
        selected_location = normalize_province_name(selected_location)
    else:
        location_values = list(df[location_col])

    customdata = None
    if hover_cols:
        missing_hover = set(hover_cols) - set(df.columns)
        if missing_hover:
            raise ValueError(f"hover_cols not found in df: {missing_hover}")
        customdata = df[hover_cols].to_numpy().tolist()

    line_colors, line_widths = selection_line_styles(location_values, selected_location)
    return {
        "locations": location_values,
        "z": df[value_col].tolist(),
        "hovertext": list(df[hover_name_col] if hover_name_col else df[location_col]),
        "customdata": customdata,
        "line_colors": line_colors,
        "line_widths": line_widths,
    }


def diagnose_matches(
    df: pd.DataFrame,
    location_col: str = "province",
    geojson: Optional[dict] = None,
    geojson_path: str = GEOJSON_PATH,
    featureidkey: str = NORMALIZED_FEATURE_ID_KEY,
) -> None:
    """
    Debugging helper — prints which values in df[location_col] DO and DON'T
    match a feature in the geojson. Plotly silently drops any location that
    doesn't find an exact string match via featureidkey, which is why a
    handful of mismatched names can make most of the map disappear while
    the rest of the dashboard (fed by the same query) looks fine.

    By default this compares NORMALIZED values (see
    utils.province_names.normalize_province_name) — the same normalization
    `create_choropleth` uses to actually build the map — so this function's
    report matches what you'll really see rendered. Pass
    featureidkey="properties.name" to instead diagnose *raw* (pre-fix)
    values, e.g. to see the original mismatch that was breaking the map.

    Call this once from a notebook/shell with your real query's output:

        from exetat_dashboard.figures.map import diagnose_matches
        from exetat_dashboard.queries.province import get_province_stats
        df = get_province_stats(2023, None)
        diagnose_matches(df)
    """
    if geojson is None:
        geojson = load_geojson(geojson_path)

    # featureidkey is a dotted path like "properties.name"
    prop_name = featureidkey.split(".", 1)[1]
    normalized = prop_name == _NORMALIZED_PROPERTY

    geo_values = {f["properties"][prop_name] for f in geojson["features"]}
    raw_df_values = df[location_col].dropna().unique()
    if normalized:
        df_values = {normalize_province_name(v) for v in raw_df_values}
    else:
        df_values = set(raw_df_values)

    matched = df_values & geo_values
    unmatched_in_df = sorted(v for v in (df_values - geo_values) if v is not None)
    unmatched_in_geo = sorted(v for v in (geo_values - df_values) if v is not None)

    print(f"GeoJSON provinces: {len(geo_values)}")
    print(f"DataFrame provinces: {len(df_values)}")
    print(f"Matched: {len(matched)}")
    print(f"Unmatched: {len(unmatched_in_df) + len(unmatched_in_geo)}\n")

    if unmatched_in_df:
        print("In df but NOT found in geojson (won't render on the map):")
        for v in unmatched_in_df:
            print(f"  {v!r}")
        print()

    if unmatched_in_geo:
        print("In geojson but NOT found in df (will render with no data / blank):")
        for v in unmatched_in_geo:
            print(f"  {v!r}")


def create_choropleth(
    df: pd.DataFrame,
    location_col: str = "province",
    value_col: str = "value",
    geojson: Optional[dict] = None,
    geojson_path: str = GEOJSON_PATH,
    featureidkey: str = NORMALIZED_FEATURE_ID_KEY,
    colorscale: str = "YlGnBu",
    title: Optional[str] = None,
    colorbar_title: Optional[str] = None,
    hover_name_col: Optional[str] = None,
    hover_cols: Optional[list[str]] = None,
    hover_labels: Optional[dict[str, str]] = None,
    zmid: Optional[float] = None,
    selected_location: Optional[str] = None,
) -> go.Figure:
    """
    Build a choropleth map of the DRC's 26 provinces.

    Parameters
    ----------
    df : pd.DataFrame
        Data containing at least `location_col` and `value_col`.
        Values in `location_col` are matched to the GeoJSON's `name`
        property after normalization.
    location_col : str
        Column in `df` with province names.
    value_col : str
        Column in `df` with the numeric value to color by
        (e.g. pass rate, average score, number of schools).
    geojson : dict, optional
        Pre-loaded geojson dict. If omitted: the cached, simplified display
        geometry for the default path (see `get_map_geojson`), otherwise the
        full geometry loaded from `geojson_path`.
    geojson_path : str
        Path to the geojson file (defaults to the file next to this module).
    featureidkey : str
        Path within each geojson feature used to match `location_col`.
    colorscale : str
        Plotly colorscale name.
    title : str, optional
        Figure title.
    colorbar_title : str, optional
        Label for the color bar. Defaults to `value_col`.
    hover_name_col : str, optional
        Column to show as the hover title instead of the raw province code.
    hover_cols : list[str], optional
        Extra columns from `df` to show as additional lines in the hover
        tooltip (e.g. ["num_schools", "num_participants", "rate_change_pts"]).
    hover_labels : dict[str, str], optional
        Display label overrides for `hover_cols`, e.g. {"rate_change_pts": "YoY change (pts)"}.
        Columns not listed fall back to their raw column name.
    zmid : float, optional
        Center point of the colorscale (e.g. 0, for a diverging scale showing
        year-over-year change where positive/negative should diverge from white).
    selected_location : str, optional
        A value from `location_col` to visually highlight (thicker border)
        — e.g. the province currently picked in a filter dropdown.

    Returns
    -------
    go.Figure
    """
    if geojson is None:
        geojson = get_map_geojson() if geojson_path == GEOJSON_PATH else load_geojson(geojson_path)

    hover_labels = hover_labels or {}
    data = choropleth_trace_data(
        df, location_col, value_col, hover_name_col, hover_cols, selected_location, featureidkey,
    )

    # Extra hover lines for the customdata columns, if requested.
    extra_lines = ""
    for i, col in enumerate(hover_cols or []):
        label = hover_labels.get(col, col)
        extra_lines += f"{label}: %{{customdata[{i}]}}<br>"

    fig = go.Figure(
        go.Choropleth(
            geojson=geojson,
            locations=data["locations"],
            z=data["z"],
            featureidkey=featureidkey,
            colorscale=colorscale,
            zmid=zmid,
            marker_line_color=data["line_colors"],
            marker_line_width=data["line_widths"],
            colorbar=dict(
                title=dict(text=colorbar_title or value_col, font=dict(color=COLORS["text"], size=12, family=FONT_FAMILY)),
                thickness=12,
                len=0.65,
                x=0.98,
                tickfont=dict(color=COLORS["text_secondary"], size=11.5, family=FONT_FAMILY),
                outlinewidth=1,
                outlinecolor="#E2E8F0",
                bgcolor="rgba(255, 255, 255, 0.9)",
            ),
            hovertext=data["hovertext"],
            customdata=data["customdata"],
            hovertemplate="<b>%{hovertext}</b><br>"
            + f"{colorbar_title or value_col}: "
            + "%{z:.1f}%<br>"
            + extra_lines
            + "<extra></extra>",
        )
    )

    # No basemap needed — zoom tightly to the provinces themselves.
    fig.update_geos(fitbounds="locations", visible=False, projection_type="mercator")
    fig.update_layout(
        title=title,
        autosize=True,
        margin=dict(l=0, r=0, t=40 if title else 8, b=0),
        geo=dict(bgcolor="rgba(0,0,0,0)"),
        paper_bgcolor="rgba(0,0,0,0)",
        font=dict(family=FONT_FAMILY, color=COLORS["text"]),
        hoverlabel=dict(
            bgcolor="#FFFFFF",
            bordercolor=COLORS["primary"],
            font=dict(color=COLORS["text"], size=13, family=FONT_FAMILY),
        ),
        transition=dict(duration=250, easing="cubic-in-out"),
    )

    return fig


if __name__ == "__main__":
    # Quick smoke test with random data over the 26 provinces
    import random

    geo = load_geojson()
    provinces = [f["properties"]["name"] for f in geo["features"]]

    sample_df = pd.DataFrame(
        {
            "province": provinces,
            "pass_rate": [round(random.uniform(40, 95), 1) for _ in provinces],
        }
    )

    test_fig = create_choropleth(
        sample_df,
        location_col="province",
        value_col="pass_rate",
        title="Taux de réussite EXETAT par province (données fictives)",
        colorbar_title="Taux de réussite (%)",
    )
    test_fig.write_html(os.path.join(BASE_DIR, "map_smoke_test.html"))
    print("Smoke test OK -> map_smoke_test.html")

    # Second smoke test: deliberately "messy" province names (accents,
    # spaces instead of hyphens, mixed case, stray whitespace) — simulates
    # a DB column that doesn't byte-for-byte match the GeoJSON's `province`
    # property, which is what broke the real map down to a single matching
    # feature. diagnose_matches() should report 26/26 matched afterwards.
    def _messify(name: str) -> str:
        variants = [
            name.title(),
            name.replace("-", " "),
            f" {name.lower()} ",
            name.replace("E", "É", 1),
        ]
        return random.choice(variants)

    messy_df = pd.DataFrame(
        {
            "province": [_messify(p) for p in provinces],
            "pass_rate": [round(random.uniform(40, 95), 1) for _ in provinces],
        }
    )
    print("\n--- diagnose_matches() on deliberately messy province names ---")
    diagnose_matches(messy_df)
    messy_fig = create_choropleth(messy_df, location_col="province", value_col="pass_rate")
    print(f"Messy-name matched trace locations: {sum(v is not None for v in messy_fig.data[0].locations)}/26")
