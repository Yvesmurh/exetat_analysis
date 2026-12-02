"""
Province performance trend — one card + one figure per province, success
rate over time (small multiples), plus a flat pivot table.

`build_trend_cards()` is what home.py's "3. Province Performance Trend"
section renders: a responsive grid (see assets/style.css
`.province-trend-grid`) of per-province cards, each with its own bigger
line/area chart, a current-rate readout, and a delta badge. Selecting a
province (`highlight_province`) pins its card first and gives it the
`.province-trend-card--selected` treatment.
"""

import re

import plotly.graph_objects as go
from dash import dash_table, dcc, html

from exetat_dashboard.config import COLORS, FONT_FAMILY


def _hex_to_rgba(hex_color: str, alpha: float) -> str:
    """'#5B35D5' -> 'rgba(91,53,213,0.12)'. Falls back to a flat grey if
    hex_color isn't a plain #rrggbb string (e.g. it's already an rgba())."""
    match = re.fullmatch(r"#?([0-9A-Fa-f]{6})", hex_color or "")
    if not match:
        return f"rgba(107,114,128,{alpha})"
    r, g, b = (int(match.group(1)[i : i + 2], 16) for i in (0, 2, 4))
    return f"rgba({r},{g},{b},{alpha})"


TREND_CARD_TYPE = "province-trend-card"
TREND_GRAPH_TYPE = "province-trend-graph"
CARD_CLASS = "province-trend-card"
SELECTED_CARD_CLASS = "province-trend-card province-trend-card--selected"
# The grid keeps alphabetical DOM order; CSS `order` pins the selected card
# first, so changing the selection never rebuilds or re-sends the 27 charts.
SELECTED_CARD_STYLE, CARD_STYLE = {"order": -1}, {}


def trend_line_color(highlighted: bool) -> str:
    return COLORS["primary_dark"] if highlighted else COLORS["primary"]


def trend_card_selection(highlighted: bool) -> tuple[str, dict]:
    """(className, style) of a trend card for a given selection state."""
    return (SELECTED_CARD_CLASS, SELECTED_CARD_STYLE) if highlighted else (CARD_CLASS, CARD_STYLE)


def trend_figure_color_patch(highlighted: bool):
    """dash.Patch recoloring an existing card figure (no data re-sent)."""
    from dash import Patch

    color = trend_line_color(highlighted)
    patch = Patch()
    patch["data"][0]["line"]["color"] = color
    patch["data"][0]["marker"]["color"] = color
    patch["data"][0]["fillcolor"] = _hex_to_rgba(color, 0.10)
    return patch


def _province_card_figure(prov_df, highlighted: bool) -> go.Figure:
    """Single-series line+area chart for one province, sized for the
    bigger per-card layout (see .province-trend-graph, height: 320px)."""
    color = trend_line_color(highlighted)

    fig = go.Figure()
    fig.add_trace(
        go.Scatter(
            x=prov_df["year"],
            y=prov_df["success_rate"] * 100,
            mode="lines+markers",
            line=dict(width=2.5, color=color, shape="spline", smoothing=0.25),
            marker=dict(size=5, color=color, line=dict(width=1.5, color="#FFFFFF")),
            fill="tozeroy",
            fillcolor=_hex_to_rgba(color, 0.10),
            hovertemplate="Année %{x}<br>Taux de réussite: %{y:.1f}%<extra></extra>",
        )
    )
    fig.update_layout(
        margin=dict(l=36, r=12, t=6, b=24),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        height=145,
        font=dict(family=FONT_FAMILY, color=COLORS["text"], size=11),
        xaxis=dict(
            dtick=1,
            showgrid=False,
            showline=True,
            linecolor="#E2E8F0",
            tickfont=dict(size=11, color=COLORS["text_secondary"], family=FONT_FAMILY),
        ),
        yaxis=dict(
            ticksuffix="%",
            showgrid=True,
            gridcolor="#F1F5F9",
            zeroline=False,
            rangemode="tozero",
            tickfont=dict(size=11, color=COLORS["text_secondary"], family=FONT_FAMILY),
        ),
        hovermode="x unified",
        hoverlabel=dict(bgcolor="#FFFFFF", bordercolor=COLORS["primary"], font=dict(family=FONT_FAMILY, color=COLORS["text"], size=12.5)),
        showlegend=False,
    )
    return fig


def build_trend_cards(df, highlight_province: str | None = None) -> html.Div:
    """df: pandas.DataFrame from queries.trends.get_province_trends()
    with columns province, year, success_rate (0-1).

    Renders one card per province into `.province-trend-grid`. The
    highlighted province (if any) is shown first (CSS `order`) with the
    `--selected` card style; every card gets its own bigger figure rather
    than all provinces sharing a single combined chart. Cards and graphs
    carry pattern-matching ids ({"type": TREND_CARD_TYPE / TREND_GRAPH_TYPE,
    "province": name}) so the highlight can later be moved in place."""
    if df is None or df.empty:
        return html.Div("Aucune donnée d'évolution disponible pour cette sélection.", className="empty-state")

    provinces = sorted(df["province"].unique())

    cards = []
    for province in provinces:
        prov_df = df[df["province"] == province].sort_values("year")
        if prov_df.empty:
            continue

        series = prov_df["success_rate"].dropna()
        current = series.iloc[-1] * 100 if not series.empty else None
        is_highlighted = highlight_province is not None and province == highlight_province

        if len(series) >= 2:
            delta = (series.iloc[-1] - series.iloc[0]) * 100
            if delta > 0.05:
                delta_class, arrow = "delta-up", "↗"
            elif delta < -0.05:
                delta_class, arrow = "delta-down", "↘"
            else:
                delta_class, arrow = "delta-neutral", "→"
            delta_text = f"{arrow} {delta:+.1f} pts depuis {int(prov_df['year'].iloc[0])}"
        else:
            delta_class, delta_text = "delta-neutral", "Données insuffisantes pour établir une tendance"

        card_class, card_style = trend_card_selection(is_highlighted)
        card = html.Div(
            [
                html.Div(
                    [
                        html.H3(province.title(), className="province-trend-title"),
                        html.Span(
                            f"{current:.1f}%" if current is not None else "—",
                            className="province-trend-rate",
                        ),
                    ],
                    className="province-trend-heading",
                ),
                html.P(delta_text, className=f"province-trend-delta {delta_class}"),
                dcc.Graph(
                    id={"type": TREND_GRAPH_TYPE, "province": province},
                    figure=_province_card_figure(prov_df, is_highlighted),
                    config={"displayModeBar": False},
                    className="province-trend-graph",
                ),
            ],
            id={"type": TREND_CARD_TYPE, "province": province},
            className=card_class,
            style=card_style,
        )
        cards.append(card)

    return html.Div(cards, id="province-trend-grid", className="province-trend-grid")


def build_trend_table(df) -> html.Div:
    """df: pandas.DataFrame from queries.trends.get_province_trends()
    with columns province, year, success_rate (0-1). Pivots to one row per
    province, one column per year, plus a simple up/down trend arrow
    comparing the first and last available year."""
    if df is None or df.empty:
        return html.Div("Aucune donnée d'évolution disponible pour cette sélection.", className="empty-state")

    pivot = df.pivot_table(index="province", columns="year", values="success_rate", aggfunc="mean")
    years = sorted(pivot.columns.tolist())
    pivot = pivot.reindex(columns=years)

    records = []
    for province, row in pivot.iterrows():
        record = {"province": str(province).title()}
        series = row.dropna()
        for year in years:
            val = row.get(year)
            record[str(year)] = f"{val * 100:.1f}%" if val == val else "—"
        if len(series) >= 2:
            delta = series.iloc[-1] - series.iloc[0]
            record["trend"] = "↗" if delta > 0 else ("↘" if delta < 0 else "→")
        else:
            record["trend"] = "—"
        records.append(record)

    columns = [{"name": "Province", "id": "province"}]
    columns += [{"name": str(y), "id": str(y)} for y in years]
    columns.append({"name": "Évolution", "id": "trend"})

    return html.Div(
        dash_table.DataTable(
            id="trend-table",
            columns=columns,
            data=records,
            style_as_list_view=True,
            style_table={"overflowX": "auto"},
            style_header={
                "backgroundColor": COLORS["primary_light"],
                "color": COLORS["primary_dark"],
                "fontWeight": "700",
                "border": "none",
                "fontSize": "12.5px",
                "fontFamily": FONT_FAMILY,
                "whiteSpace": "nowrap",
            },
            style_cell={
                "backgroundColor": COLORS["card_bg"],
                "color": COLORS["text"],
                "padding": "8px 12px",
                "fontFamily": FONT_FAMILY,
                "fontSize": "12.5px",
                "border": "none",
                "borderBottom": f"1px solid {COLORS['border']}",
                "whiteSpace": "nowrap",
            },
            style_cell_conditional=[{"if": {"column_id": "province"}, "textAlign": "left", "fontWeight": "600"}],
            style_data_conditional=[
                {"if": {"column_id": "trend", "filter_query": "{trend} = '↗'"}, "color": COLORS["success"], "fontWeight": "700"},
                {"if": {"column_id": "trend", "filter_query": "{trend} = '↘'"}, "color": COLORS["danger"], "fontWeight": "700"},
            ],
        ),
        className="trend-table-wrap",
    )
