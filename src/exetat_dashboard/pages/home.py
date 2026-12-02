"""
Home page — Exetat National Results Dashboard.

Sections: global filters (year / province / educational option), national
overview KPI cards, top performing students per option, province
performance trend, DRC province choropleth map + dynamic legend, success
rate distribution, and scrollable province ranking.

Layout follows a 3-column dashboard grid (see assets/style.css
`.dashboard-grid`):

    1. National Overview    |                          | 5. Province Ranking
    2. Top Students         |  4. Province Map          | 6. Success Rate by Range
    3. Province Performance Trend (full width)
"""

import logging

import dash
import pandas as pd
from dash import ALL, Input, Output, Patch, State, dcc, html

from exetat_dashboard.config import (
    AVAILABLE_YEARS,
    DEFAULT_OPTION,
    DEFAULT_YEAR,
    MAP_COLORSCALE,
    OPTIONS_LIST,
    PROVINCES_26,
    SUCCESS_RATE_BUCKETS,
)
from exetat_dashboard.figures.distribution import build_distribution_figure
from exetat_dashboard.figures.map import (
    choropleth_trace_data,
    create_choropleth,
    get_map_geojson,
    selection_line_styles,
)
from exetat_dashboard.figures.overview_cards import (
    build_overview_cards,
    build_top_students_table,
)
from exetat_dashboard.figures.ranking import build_ranking_table
from exetat_dashboard.figures.trend import (
    TREND_CARD_TYPE,
    TREND_GRAPH_TYPE,
    build_trend_cards,
    trend_card_selection,
    trend_figure_color_patch,
)
from exetat_dashboard.utils.province_names import normalize_province_name
from exetat_dashboard.queries.overview import (
    get_national_overview,
    get_top_students_by_option,
)
from exetat_dashboard.queries.province import (
    get_province_stats,
    get_student_percentage_distribution,
)
from exetat_dashboard.queries.trends import get_province_trends

dash.register_page(__name__, path="/", name="Vue d'ensemble")

logger = logging.getLogger(__name__)

ALL_PROVINCES_LABEL = "Toutes les provinces"
TREND_YEARS = [2018, 2019, 2020, 2021, 2022, 2023]

MAP_HOVER_COLS = ["schools", "participants", "delta_vs_prev_year"]
MAP_HOVER_LABELS = {
    "schools": "Établissements",
    "participants": "Participants",
    "delta_vs_prev_year": "Évolution / an (pts)",
}
MAP_COLORBAR_TITLE = "Taux de réussite (%)"


def _clean(value: str | None, all_label: str) -> str | None:
    """Normalize a dropdown's 'all' sentinel to None for the query layer."""
    return None if value in (None, "", all_label) else value


def _default_year():
    if DEFAULT_YEAR in AVAILABLE_YEARS:
        return DEFAULT_YEAR
    return AVAILABLE_YEARS[-1] if AVAILABLE_YEARS else None


def warm_home_cache() -> None:
    """Pre-run the home page's default-filter queries into the query cache.

    The national default view costs ~25 s of SQL when cold (top students and
    student distribution scan ~1.3M results). Called once in a background
    thread at startup so the first visitor gets cached results. Arguments
    mirror the callbacks exactly, so the cache keys match.
    """
    year, option = _default_year(), DEFAULT_OPTION
    if year is None:
        return
    for load in (
        lambda: get_province_stats(year, option),
        lambda: get_national_overview(year, option, None),
        lambda: get_top_students_by_option(year, option, None),
        lambda: get_student_percentage_distribution(year, option),
        lambda: get_province_trends(PROVINCES_26, TREND_YEARS, option),
    ):
        try:
            load()
        except Exception:  # warming is best-effort; callbacks retry normally
            logger.exception("Home cache warm-up query failed")


def _map_frame(records) -> pd.DataFrame:
    df = pd.DataFrame(records) if records else pd.DataFrame(columns=["province", "success_rate", *MAP_HOVER_COLS])
    # success_rate arrives as a 0-1 fraction (matches SUCCESS_RATE_BUCKETS);
    # scale to a percentage just for the map's color/hover display.
    return df.assign(success_rate_pct=pd.to_numeric(df["success_rate"], errors="coerce") * 100)


def _base_map_figure():
    """Map shell rendered with the page: the (simplified) GeoJSON, colorscale,
    hover template and every province outline, without data. Callbacks then
    only patch the data arrays, so the geometry crosses the network once per
    page view instead of on every filter or province change."""
    names = [f["properties"].get("name") for f in get_map_geojson().get("features", [])]
    shell = pd.DataFrame({"province": names, "success_rate_pct": [None] * len(names),
                          **{col: [None] * len(names) for col in MAP_HOVER_COLS}})
    return create_choropleth(
        shell,
        location_col="province",
        value_col="success_rate_pct",
        hover_name_col="province",
        hover_cols=MAP_HOVER_COLS,
        hover_labels=MAP_HOVER_LABELS,
        colorbar_title=MAP_COLORBAR_TITLE,
        colorscale=MAP_COLORSCALE,
    )


def _map_line_patch(patch: Patch, colors, widths) -> Patch:
    patch["data"][0]["marker"]["line"]["color"] = colors
    patch["data"][0]["marker"]["line"]["width"] = widths
    return patch


def _bucket_provinces_from_df(df: pd.DataFrame, rate_col: str = "success_rate") -> pd.DataFrame:
    """Count provinces per SUCCESS_RATE_BUCKETS band from an
    already-fetched province-level dataframe (fraction 0-1 scale, same as
    SUCCESS_RATE_BUCKETS' min/max). Used for the map legend only — the
    distribution donut now queries get_success_rate_distribution() directly."""
    labels = [b["label"] for b in SUCCESS_RATE_BUCKETS]
    counts = {label: 0 for label in labels}
    if df is not None and not df.empty and rate_col in df:
        for rate in df[rate_col].dropna():
            for bucket in SUCCESS_RATE_BUCKETS:
                if bucket["min"] <= rate < bucket["max"]:
                    counts[bucket["label"]] += 1
                    break
    return pd.DataFrame({"bucket_label": labels, "province_count": [counts[label] for label in labels]})


def _build_map_legend(df: pd.DataFrame, rate_col: str = "success_rate") -> html.Div:
    """Simple bucketed legend under the map: how many provinces fall in
    each success-rate band, colored to match SUCCESS_RATE_BUCKETS. Built
    inline here since the new map.py module only returns the figure."""
    bucket_df = _bucket_provinces_from_df(df, rate_col=rate_col)
    counts_by_label = dict(zip(bucket_df["bucket_label"], bucket_df["province_count"]))
    items = []
    for bucket in SUCCESS_RATE_BUCKETS:
        items.append(
            html.Div(
                [
                    html.Span(className="legend-swatch", style={"backgroundColor": bucket.get("color", "#ccc")}),
                    html.Span(f"{bucket['label']} : {counts_by_label.get(bucket['label'], 0)} provinces"),
                ],
                className="legend-item",
            )
        )
    return html.Div(items, className="map-legend")


def _filters_row() -> html.Div:
    return html.Div(
        [
            html.Div(
                [
                    html.Label("Année", className="filter-label"),
                    dcc.Dropdown(
                        id="year-dropdown",
                        options=[{"label": str(y), "value": y} for y in AVAILABLE_YEARS],
                        value=_default_year(),
                        clearable=False,
                    ),
                ],
                className="filter-item",
            ),
            html.Div(
                [
                    html.Label("Province", className="filter-label"),
                    dcc.Dropdown(
                        id="province-dropdown",
                        options=[{"label": ALL_PROVINCES_LABEL, "value": ALL_PROVINCES_LABEL}]
                        + [{"label": p.title(), "value": p} for p in PROVINCES_26],
                        value=ALL_PROVINCES_LABEL,
                        clearable=False,
                    ),
                ],
                className="filter-item",
            ),
            html.Div(
                [
                    html.Label("Option d'enseignement", className="filter-label"),
                    dcc.Dropdown(
                        id="option-dropdown",
                        options=[{"label": o, "value": o} for o in OPTIONS_LIST],
                        value=DEFAULT_OPTION,
                        clearable=False,
                    ),
                ],
                className="filter-item",
            ),
            html.Button("Appliquer les filtres", id="apply-filters-btn", n_clicks=0, className="apply-filters-btn"),
        ],
        className="filters-row",
    )


def _header() -> html.Div:
    brand_icon = html.Img(
        src=(
            "data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' "
            "fill='none' stroke='%23007FFF' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'>"
            "<path d='M22 10 12 4 2 10l10 6 10-6Z'/><path d='M6 12v5c0 1.5 2.7 3 6 3s6-1.5 6-3v-5'/>"
            "<path d='M22 10v6'/></svg>"
        ),
        alt="Icône éducation",
    )
    return html.Div(
        [
            html.Div(
                [
                    html.Div(brand_icon, className="header-brand-icon"),
                    html.Div(
                        [
                            html.Div("ANALYSES DE L'ÉDUCATION NATIONALE", className="eyebrow"),
                            html.H1("Performance & Analyses EXETAT", className="page-title"),
                            html.P("Résultats des examens d'État, indicateurs provinciaux et performance éducative", className="page-subtitle"),
                        ],
                        className="header-titles",
                    ),
                ],
                className="header-brand",
            ),
            html.Div(
                [
                    html.Div([html.Span("ANNÉE ACTIVE"), html.Strong(id="active-year-label")], className="active-dataset"),
                    _filters_row(),
                ],
                className="header-controls",
            ),
        ],
        className="dashboard-header",
    )


def _card(number: str, title: str, subtitle: str, body, extra_class: str = "") -> html.Div:
    header_children = [
        html.H2([html.Span(f"0{number}", className="section-number"), html.Span(title)], className="card-title"),
    ]
    if subtitle:
        header_children.append(html.P(subtitle, className="card-subtitle"))
    return html.Div(
        [html.Div(header_children, className="card-header"), body],
        className=f"dash-card {extra_class}".strip(),
    )

layout = html.Div(
    [
        _header(),

        html.Div(
            [
                # LEFT COLUMN: National Overview + Top Performing Students, stacked
                html.Div(
                    [
                        _card(
                            "1",
                            "Vue d'ensemble nationale",
                            "Établissements, participants et taux de réussite",
                            html.Div(id="overview-cards"),
                        ),
                        _card(
                            "2",
                            "Meilleurs lauréats par option",
                            "Meilleur pourcentage par option d'enseignement",
                            html.Div(id="top-students-container"),
                        ),
                    ],
                    className="area-left",
                ),

                # MIDDLE COLUMN: Province Performance Map
                html.Div(
                    _card(
                        "4",
                        "Carte de performance des provinces",
                        "Taux de réussite par province, comparé à l'année précédente",
                        html.Div(
                            [
                                dcc.Graph(
                                    id="province-map",
                                    figure=_base_map_figure(),
                                    config={"displayModeBar": False, "responsive": True},
                                    className="map-graph",
                                    style={"width": "100%", "height": "100%"},
                                ),
                                html.Div(id="map-legend"),
                            ],
                            className="map-row",
                        ),
                        extra_class="dash-card--map",
                    ),
                    className="area-map",
                ),

                # RIGHT COLUMN: Province Ranking + Success Rate by Range, stacked
                html.Div(
                    [
                        _card(
                            "5",
                            "Classement des provinces",
                            "Par taux de réussite",
                            html.Div(id="ranking-table-container"),
                        ),
                        _card(
                            "6",
                            "Répartition des élèves par tranche",
                            "Effectif d'élèves par tranche de pourcentage",
                            dcc.Graph(id="distribution-graph", config={"displayModeBar": False}),
                        ),
                    ],
                    className="area-right",
                ),

                # FULL-WIDTH: Province Performance Trend
                html.Div(
                    _card(
                        "3",
                        "Évolution de la performance des provinces",
                        "Taux de réussite (%) par province — sélectionnez une province pour la mettre en surbrillance",
                        html.Div(id="trend-cards-container"),
                    ),
                    className="area-trend",
                ),
            ],
            className="dashboard-grid",
        ),

        dcc.Store(id="province-stats-store"),
    ],
    className="home-page",
)

# ---------------------------------------------------------------------------
# Callbacks
# ---------------------------------------------------------------------------

@dash.callback(
    Output("province-stats-store", "data"),
    Input("year-dropdown", "value"),
    Input("option-dropdown", "value"),
)
def _update_province_stats(year, option):
    """Single query shared by the map and ranking — avoids re-running
    get_province_stats() per component on a filter change.
    Intentionally NOT filtered by province: these components are
    inherently province-to-province comparisons.

    The dropdowns apply live, so `apply-filters-btn` is no longer an Input of
    any data callback: clicking it re-ran every home query (~28 s of SQL when
    uncached) only to redraw identical results. The button stays in the UI."""
    if year is None:
        return []
    df = get_province_stats(year, option)
    if df is None or df.empty:
        return []
    df = df.where(pd.notnull(df), None)
    return df.to_dict("records")


@dash.callback(Output("active-year-label", "children"), Input("year-dropdown", "value"))
def _render_active_year(year):
    return str(year) if year is not None else "—"


@dash.callback(
    Output("overview-cards", "children"),
    Input("year-dropdown", "value"),
    Input("province-dropdown", "value"),
    Input("option-dropdown", "value"),
)
def _render_overview_cards(year, province, option):
    if year is None:
        return build_overview_cards({})
    overview = get_national_overview(year, option, _clean(province, ALL_PROVINCES_LABEL))
    return build_overview_cards(overview)


@dash.callback(
    Output("top-students-container", "children"),
    Input("year-dropdown", "value"),
    Input("province-dropdown", "value"),
    Input("option-dropdown", "value"),
)
def _render_top_students(year, province, option):
    if year is None:
        return build_top_students_table(pd.DataFrame())
    df = get_top_students_by_option(year, option, _clean(province, ALL_PROVINCES_LABEL))
    return build_top_students_table(df)


@dash.callback(
    Output("trend-cards-container", "children"),
    Input("option-dropdown", "value"),
    State("province-dropdown", "value"),
)
def _render_trend(option, province):
    """Trend data depends only on the option filter. The province selection
    is read as State for the initial highlight; later selection changes go
    through _highlight_trend instead of re-querying and rebuilding 27 charts."""
    df = get_province_trends(PROVINCES_26, TREND_YEARS, option)
    highlight = _clean(province, ALL_PROVINCES_LABEL)
    return build_trend_cards(df, highlight_province=highlight)


@dash.callback(
    Output({"type": TREND_CARD_TYPE, "province": ALL}, "className"),
    Output({"type": TREND_CARD_TYPE, "province": ALL}, "style"),
    Output({"type": TREND_GRAPH_TYPE, "province": ALL}, "figure"),
    Input("province-dropdown", "value"),
    State({"type": TREND_CARD_TYPE, "province": ALL}, "className"),
    prevent_initial_call=True,
)
def _highlight_trend(province, class_names):
    """Move the trend highlight in place: only the previously and newly
    selected cards change (class, CSS order, line color via Patch). No SQL
    query and no figure data are sent."""
    highlight = _clean(province, ALL_PROVINCES_LABEL)
    card_ids = [item["id"]["province"] for item in dash.ctx.outputs_list[0]]
    graph_ids = [item["id"]["province"] for item in dash.ctx.outputs_list[2]]
    was_selected = {
        pid: "province-trend-card--selected" in (cls or "")
        for pid, cls in zip(card_ids, class_names)
    }
    changed = {pid for pid in card_ids if was_selected[pid] != (pid == highlight)}

    classes, styles = [], []
    for pid in card_ids:
        if pid in changed:
            cls, style = trend_card_selection(pid == highlight)
            classes.append(cls)
            styles.append(style)
        else:
            classes.append(dash.no_update)
            styles.append(dash.no_update)
    figures = [
        trend_figure_color_patch(pid == highlight) if pid in changed else dash.no_update
        for pid in graph_ids
    ]
    return classes, styles, figures


# The selected card is moved first with CSS `order`; scroll the (scrollable)
# grid back to the top so it is visible, as the former full rebuild did.
dash.clientside_callback(
    """
    function(_province) {
        var grid = document.getElementById("province-trend-grid");
        if (grid) { grid.scrollTop = 0; }
    }
    """,
    Input("province-dropdown", "value"),
    prevent_initial_call=True,
)


@dash.callback(
    Output("province-map", "figure"),
    Input("province-stats-store", "data"),
    State("province-dropdown", "value"),
)
def _render_map(records, province):
    """Patch the data arrays of the map shell; the GeoJSON is not re-sent."""
    data = choropleth_trace_data(
        _map_frame(records),
        location_col="province",
        value_col="success_rate_pct",
        hover_name_col="province",
        hover_cols=MAP_HOVER_COLS,
        selected_location=_clean(province, ALL_PROVINCES_LABEL),
    )
    patch = Patch()
    patch["data"][0]["locations"] = data["locations"]
    patch["data"][0]["z"] = data["z"]
    patch["data"][0]["hovertext"] = data["hovertext"]
    patch["data"][0]["customdata"] = data["customdata"]
    return _map_line_patch(patch, data["line_colors"], data["line_widths"])


@dash.callback(
    Output("province-map", "figure", allow_duplicate=True),
    Input("province-dropdown", "value"),
    State("province-stats-store", "data"),
    prevent_initial_call=True,
)
def _highlight_map_selection(province, records):
    """A province selection only changes border colors/widths (two small
    arrays), instead of rebuilding and re-sending the whole map."""
    if not records:
        return dash.no_update
    locations = [normalize_province_name(row.get("province")) for row in records]
    selected = normalize_province_name(_clean(province, ALL_PROVINCES_LABEL))
    colors, widths = selection_line_styles(locations, selected)
    return _map_line_patch(Patch(), colors, widths)


@dash.callback(
    Output("distribution-graph", "figure"),
    Input("year-dropdown", "value"),
    Input("option-dropdown", "value"),
)
def _render_distribution(year, option):
    if year is None:
        return build_distribution_figure(pd.DataFrame(columns=["bucket_label", "province_count"]))
    df = get_student_percentage_distribution(year, option)
    return build_distribution_figure(df)


@dash.callback(
    Output("ranking-table-container", "children"),
    Input("province-stats-store", "data"),
)
def _render_ranking(records):
    df = pd.DataFrame(records) if records else pd.DataFrame()
    return build_ranking_table(df)
