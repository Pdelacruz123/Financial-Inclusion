"""Financial inclusion dashboard (Streamlit). One tab per view.

Uses data/monitor.duckdb if it exists (run src/load_indicator.py first);
otherwise it downloads the latest weekly release from GitHub.

Texts are written in English and wrapped in tr(); their Spanish versions are in SPANISH,
at the end of this file (tests/test_translations.py checks that none is missing).

Usage:  streamlit run src/dashboard.py
"""

import math
import tempfile
import time
from datetime import timedelta
from pathlib import Path

import altair as alt
import duckdb
import pandas as pd
import requests
import streamlit as st
import yaml

ROOT = Path(__file__).resolve().parent.parent
LOCAL_DB = ROOT / "data" / "monitor.duckdb"
CONFIG_PATH = ROOT / "config.yaml"
REPO_URL = "https://github.com/Pdelacruz123/Financial-Inclusion"
RELEASE_DB_URL = f"{REPO_URL}/releases/latest/download/monitor.duckdb"

LANGUAGES = {"en": "English", "es": "Español"}  # Spanish texts: SPANISH, at the end of the file

FINDEX_GROUPS = {
    "FX.OWN.TOTL.ZS": "All adults",
    "FX.OWN.TOTL.FE.ZS": "Women",
    "FX.OWN.TOTL.40.ZS": "Poorest 40%",
}
TOTAL = "FX.OWN.TOTL.ZS"  # the only group with a published sample size, so the only one with margins

SERIES_COLOR = "#2a78d6"
GROUP_COLOR = "#eb6834"  # second slot of the validated categorical palette
MUTED_COLOR = "#8a8984"
TEXT_COLOR = {"light": "#0b0b0b", "dark": "#f0efec"}

# Dataset names stay as the World Bank publishes them (CC BY 4.0 attribution), in every language.
ATTRIBUTION_SOURCES = (
    "The World Bank: World Development Indicators: Global Findex Database; "
    "IMF Financial Access Survey; ITU World Telecommunication/ICT Indicators Database; "
    "IMF International Financial Statistics and World Bank/OECD estimates; "
    "World Bank and OECD national accounts data."
)

SUPPLY_INDICATORS = {
    "FB.ATM.TOTL.P5": "ATMs per 100,000 adults",
    "FB.CBK.BRCH.P5": "Commercial bank branches per 100,000 adults",
}
CONTEXT_INDICATORS = {
    "IT.NET.USER.ZS": "Internet users, % of population",
    "IT.CEL.SETS.P2": "Mobile subscriptions per 100 people",
    "FS.AST.PRVT.GD.ZS": "Domestic credit to private sector, % of GDP",
    "NY.GDP.PCAP.CD": "GDP per capita, current US$",
}
# Indicators whose values span orders of magnitude across countries.
LOG_SCALE = {"FB.ATM.TOTL.P5", "FB.CBK.BRCH.P5", "NY.GDP.PCAP.CD"}
MAX_YEARS_APART = 2  # data older than this, relative to the survey, is not paired
INDICATOR_NOTES = {
    # Found by the validation sample (tests/test_validation_sample.py), checked 2026-11-02.
    "FB.ATM.TOTL.P5": (
        "**Brazil**: the IMF, the original source, revised its ATM figures for 2020-2024 down "
        "(2024: 66.4 instead of the 89.9 shown here). The World Bank has not republished them yet."
    ),
    "IT.NET.USER.ZS": (
        "Internet use is a share of the whole population (all ages), while account ownership "
        "covers adults 15+, so the two measure different groups of people."
    ),
    "IT.CEL.SETS.P2": (
        "It counts lines, not people: one person can have several SIM cards, so values above "
        "100 are normal."
    ),
    "FS.AST.PRVT.GD.ZS": (
        "**Financial depth, not inclusion.** It measures how much credit there is relative to "
        "the economy, not how many people get it; credit can be concentrated in large firms "
        "and wealthy households."
    ),
    "NY.GDP.PCAP.CD": (
        "In current US dollars, so it moves with exchange rates: a change can reflect the "
        "currency rather than living standards."
    ),
}


def tr(text):
    """The text in the language chosen in the header; English when it has no translation."""
    if st.session_state.get("lang", "en") == "es":
        return SPANISH.get(text, text)
    return text  # English texts are the keys


# Radios whose options are shown through tr().
TRANSLATED_RADIOS = ("overview_group", "evolution_group", "gaps_group", "infrastructure_supply", "context_indicator")


def keep_selections():
    """A radio remembers its option by the label shown, which the new language no longer has.

    Setting each value again (an indicator code) makes Streamlit store it with the new label.
    """
    for key in TRANSLATED_RADIOS:
        if key in st.session_state:
            st.session_state[key] = st.session_state[key]


def download_database(directory):
    """Download the latest release; if GitHub fails, reuse the newest earlier download."""
    # A new file per download: an open connection may still be reading the previous one.
    path = directory / f"financial-inclusion-monitor-{int(time.time())}.duckdb"
    try:
        response = requests.get(RELEASE_DB_URL, timeout=60)
        response.raise_for_status()
        path.write_bytes(response.content)
        return path
    except requests.RequestException:
        # Names end in a Unix timestamp of equal length, so the last one sorted is the newest.
        previous = sorted(directory.glob("financial-inclusion-monitor-*.duckdb"))
        if not previous:
            raise
        return previous[-1]


@st.cache_resource(ttl=timedelta(days=1))  # re-download once a day so the weekly release shows up
def connect():
    path = LOCAL_DB if LOCAL_DB.exists() else download_database(Path(tempfile.gettempdir()))
    return duckdb.connect(str(path), read_only=True)


def query(sql, params=None):
    # One cursor per query: the cached connection is shared between sessions.
    return connect().cursor().execute(sql, params or []).df()


def margin_text(margins):
    """Readable margin for tooltips: Altair would print an empty value as "null"."""
    return margins.map(lambda m: tr("not available") if pd.isna(m) else f"±{m:.1f}")


def bar_label(row):
    """Value and margin; the edition only for outdated bars, so labels stay short on phones."""
    text = f"{row['value']:.1f}"
    if pd.notna(row["margin"]):
        text += f" ±{row['margin']:.1f}"
    return text if row.get("is_current", True) else f"{text}  ({row['edition']})"


def finding(label, value, headline, detail):
    """Main result of a view: a big number, a plain-language headline and the detail below it."""
    # wrap=False: a long detail would otherwise drop below the number instead of beside it.
    with st.container(border=True, horizontal=True, vertical_alignment="center", gap="medium", wrap=False):
        # label is hidden but still read by screen readers.
        st.metric(label, value, label_visibility="collapsed", width="content")
        st.markdown(f"**{headline}**  \n{detail}")


def overview_chart(latest, median, median_label):
    # Domain goes past 100 only to leave room for the labels; ticks stop at 100.
    x_scale = alt.Scale(domain=[0, 125])
    x_axis = alt.Axis(values=list(range(0, 101, 20)), title=tr("% of adults 15+"))
    # Altair text marks do not follow the Streamlit theme, so pick the color ourselves.
    text_color = TEXT_COLOR.get(st.context.theme.type, TEXT_COLOR["light"])
    base = alt.Chart(latest).encode(
        y=alt.Y("name:N", sort="-x", title=None, axis=alt.Axis(labelLimit=250)),
        tooltip=[
            alt.Tooltip("name:N", title=tr("Country")),
            alt.Tooltip("value:Q", title=tr("% of adults"), format=".1f"),
            alt.Tooltip("margin_text:N", title=tr("Margin of error (95%)")),
            alt.Tooltip("edition:Q", title=tr("Findex edition")),
            alt.Tooltip("survey_year:Q", title=tr("Surveyed in")),
        ],
    )
    bars = base.mark_bar(cornerRadiusEnd=4, height=16).encode(
        x=alt.X("value:Q", scale=x_scale, axis=x_axis),
        # Countries whose latest data is an older edition are drawn in grey.
        color=alt.condition("datum.is_current", alt.value(SERIES_COLOR), alt.value(MUTED_COLOR)),
    )
    margins = base.mark_rule(color=MUTED_COLOR, strokeWidth=2).encode(x="low:Q", x2="high:Q")
    labels = base.mark_text(align="left", dx=6, fontSize=12, color=text_color).encode(
        x="label_x:Q", text="label:N"
    )
    median_rule = (
        alt.Chart(pd.DataFrame({"median": [median], "text": [median_label]}))
        .mark_rule(color=MUTED_COLOR, strokeDash=[4, 4], strokeWidth=1.5)
        .encode(x="median:Q", tooltip=alt.Tooltip("text:N", title=tr("Median")))
    )
    return (bars + margins + labels + median_rule).properties(height=26 * len(latest))


def data_notes(latest, indicator):
    notes = []
    gaps = query(
        """
        SELECT c.name, g.gap, g.latest_period
        FROM v_data_gaps AS g JOIN countries AS c USING (country_iso3)
        WHERE g.indicator = ?
        ORDER BY c.name
        """,
        [indicator],
    )
    for row in gaps.itertuples():
        if row.gap == "no data":
            notes.append(tr("**{name}**: no data in Global Findex.").format(name=row.name))
        else:
            notes.append(
                tr("**{name}**: latest edition is {edition}; it is shown but left out of the median.")
                .format(name=row.name, edition=row.latest_period)
            )
    for row in latest[latest["survey_year"] != latest["edition"]].itertuples():
        notes.append(
            tr("**{name}**: {edition} edition, surveyed in {year}.")
            .format(name=row.name, edition=row.edition, year=row.survey_year)
        )
    if indicator == TOTAL:
        notes.append(tr("Margins of error (95%) are only available for the 2021 and 2024 editions."))
    else:
        notes.append(tr(
            "The margin of error for this group is not published. It is larger than the "
            "margin for all adults, because fewer people in the survey belong to this group."
        ))
    notes.append(tr("Findex is a survey run every three years; years in between are not interpolated."))
    return notes


def overview():
    st.subheader(tr("Account ownership: latest available data"))
    st.caption(tr(
        "Share of adults (15+) with an account at a financial institution or a "
        "mobile-money provider."
    ))
    indicator = st.radio(
        tr("Group"),
        list(FINDEX_GROUPS),
        format_func=lambda code: tr(FINDEX_GROUPS[code]),
        horizontal=True,
        key="overview_group",
    )

    latest = query(
        """
        SELECT c.name, f.value, f.margin, f.edition, f.survey_year
        FROM v_findex_change AS f JOIN countries AS c USING (country_iso3)
        WHERE f.indicator = ?
        QUALIFY row_number() OVER (PARTITION BY f.country_iso3 ORDER BY f.edition DESC) = 1
        """,
        [indicator],
    )
    newest = latest["edition"].max()
    current = latest[latest["edition"] == newest]
    median = current["value"].median()
    median_label = tr("Median of {n} countries with {edition} data, unweighted: {median}").format(
        n=len(current), edition=newest, median=f"{median:.1f}"
    )

    latest["is_current"] = latest["edition"] == newest
    latest["low"] = latest["value"] - latest["margin"]
    latest["high"] = latest["value"] + latest["margin"]
    latest["label_x"] = latest["high"].fillna(latest["value"])
    latest["label"] = latest.apply(bar_label, axis=1)
    latest["margin_text"] = margin_text(latest["margin"])

    st.altair_chart(overview_chart(latest, median, median_label), width="stretch")
    legend = tr("Dashed line: {median}. Grey bars: latest data is from an edition older than {edition}, shown in brackets.").format(
        median=median_label[0].lower() + median_label[1:], edition=newest
    )
    if latest["margin"].notna().any():
        legend += " " + tr("Thin lines: margin of error (95%).")
    st.markdown(legend)

    notes_expander(tr("Data notes ({n})"), data_notes(latest, indicator))

    with st.expander(tr("Table")):
        st.dataframe(
            latest[["name", "value", "margin", "edition", "survey_year"]].sort_values(
                "value", ascending=False
            ),
            hide_index=True,
            column_config={
                "name": tr("Country"),
                "value": st.column_config.NumberColumn(tr("% of adults"), format="%.1f"),
                "margin": st.column_config.NumberColumn(tr("Margin of error (95%)"), format="%.1f"),
                "edition": st.column_config.NumberColumn(tr("Findex edition"), format="%d"),
                "survey_year": st.column_config.NumberColumn(tr("Surveyed in"), format="%d"),
            },
        )


def verdict(change, significant):
    """Plain-language reading of a change between editions (icon + text, never color alone)."""
    if pd.isna(change):
        return tr("No previous edition")
    if pd.isna(significant):
        return tr("Cannot assess: no margin")
    if not significant:
        return tr("● No significant change")
    return tr("▲ Increase") if change > 0 else tr("▼ Decrease")


def change_detail(row):
    """Why a change between editions is, or is not, significant."""
    if pd.isna(row["significant"]):
        return tr("A margin of error is not available for both editions, so this change cannot be assessed.")
    margin = f"{row['change_margin']:.1f}"
    if row["significant"]:
        return tr("Significant: larger than the margin of the change (±{margin}).").format(margin=margin)
    return tr("Not significant: smaller than the margin of the change (±{margin}).").format(margin=margin)


def notes_expander(title, notes):
    """Notes stay closed so the chart comes first; the count in the title shows they exist."""
    with st.expander(title.format(n=len(notes))):
        st.markdown("\n".join(f"- {note}" for note in notes))


def evolution_chart(series):
    text_color = TEXT_COLOR.get(st.context.theme.type, TEXT_COLOR["light"])
    x = alt.X(
        "edition:Q",
        title=tr("Findex edition"),
        scale=alt.Scale(domain=[2010, 2025]),
        # No vertical grid: it would hide the grey margin lines drawn at each edition.
        axis=alt.Axis(values=series["edition"].tolist(), format="d", grid=False),
    )
    y = alt.Y("value:Q", title=tr("% of adults 15+"), scale=alt.Scale(domain=[0, 100]))
    base = alt.Chart(series).encode(
        x=x,
        tooltip=[
            alt.Tooltip("edition:Q", title=tr("Findex edition"), format="d"),
            alt.Tooltip("survey_year:Q", title=tr("Surveyed in"), format="d"),
            alt.Tooltip("value:Q", title=tr("% of adults"), format=".1f"),
            alt.Tooltip("margin_text:N", title=tr("Margin of error (95%)")),
        ],
    )
    line = base.mark_line(color=SERIES_COLOR, strokeWidth=2).encode(y=y)
    margins = base.mark_rule(color=MUTED_COLOR, strokeWidth=2).encode(y="low:Q", y2="high:Q")
    points = base.mark_circle(color=SERIES_COLOR, size=90, opacity=1).encode(y=y)
    # Label only the latest edition; the rest is read from the axis or the tooltip.
    last_label = (
        alt.Chart(series.tail(1))
        .mark_text(dy=-16, fontSize=12, color=text_color)
        .encode(x=x, y=y, text="label:N")
    )
    return (line + margins + points + last_label).properties(height=320)


def evolution():
    st.subheader(tr("Account ownership over time"))
    st.caption(tr("Did account ownership really change, or is the change smaller than the margin of error?"))

    countries = query(
        """
        SELECT DISTINCT f.country_iso3, c.name
        FROM v_findex_change AS f
        JOIN countries AS c USING (country_iso3)
        ORDER BY c.name
        """
    )
    names = dict(zip(countries["country_iso3"], countries["name"]))
    country = st.selectbox(tr("Country"), list(names), format_func=names.get, key="evolution_country")

    indicator = st.radio(
        tr("Group"),
        list(FINDEX_GROUPS),
        format_func=lambda code: tr(FINDEX_GROUPS[code]),
        horizontal=True,
        key="evolution_group",  # the Overview tab has a radio with the same label and options
    )

    series = query(
        """
        SELECT edition, survey_year, value, margin,
               previous_edition, change, change_margin, significant
        FROM v_findex_change
        WHERE country_iso3 = ? AND indicator = ?
        ORDER BY edition
        """,
        [country, indicator],
    )
    series["low"] = series["value"] - series["margin"]
    series["high"] = series["value"] + series["margin"]
    series["label"] = series.apply(bar_label, axis=1)
    series["margin_text"] = margin_text(series["margin"])

    # The answer first: did the latest edition change significantly?
    last = series.iloc[-1]
    if pd.isna(last["change"]):
        st.markdown(
            f"**{names[country]}**: "
            + tr("{edition} is the first edition with data.").format(edition=int(last["edition"]))
        )
    else:
        finding(
            tr("Change from the previous edition"),
            tr("{change} pts").format(change=f"{last['change']:+.1f}"),  # short: it shares a phone row
            tr("{verdict}: {country}, {previous} → {edition}").format(
                verdict=verdict(last["change"], last["significant"]),
                country=names[country],
                previous=int(last["previous_edition"]),
                edition=int(last["edition"]),
            ),
            change_detail(last),
        )
    st.altair_chart(evolution_chart(series), width="stretch")
    st.caption(tr(
        "Lines only connect survey editions; values between editions were not measured. "
        "Grey vertical lines: margin of error (95%), available for the 2021 and 2024 editions only."
    ))

    st.markdown("#### " + tr("All countries: change from the previous edition"))
    newest = int(query("SELECT max(edition) AS e FROM v_findex_change")["e"].iloc[0])
    table = query(
        """
        SELECT c.name AS country, f.previous_edition, f.previous_value, f.edition,
               f.value, f.change, f.change_margin, f.significant
        FROM v_findex_change AS f JOIN countries AS c USING (country_iso3)
        WHERE f.indicator = ? AND f.edition = ?
        ORDER BY f.change DESC
        """,
        [indicator, newest],
    )
    table["verdict"] = [verdict(c, s) for c, s in zip(table["change"], table["significant"])]
    one_decimal = "%.1f"
    st.dataframe(
        table.drop(columns="significant"),
        hide_index=True,
        column_config={
            "country": tr("Country"),
            "previous_edition": st.column_config.NumberColumn(tr("From"), format="%d"),
            "previous_value": st.column_config.NumberColumn(tr("Value"), format=one_decimal),
            "edition": st.column_config.NumberColumn(tr("To"), format="%d"),
            # Trailing space: two columns cannot share the same label.
            "value": st.column_config.NumberColumn(tr("Value") + " ", format=one_decimal),
            "change": st.column_config.NumberColumn(tr("Change (points)"), format="%+.1f"),
            "change_margin": st.column_config.NumberColumn(tr("Margin of change (±)"), format=one_decimal),
            "verdict": tr("Verdict"),
        },
    )
    notes = [
        tr("Only countries with data in the {edition} edition are listed.").format(edition=newest),
        tr(
            "A change counts as significant only when it is larger than the margin of the change, "
            "sqrt(m1² + m2²), because both surveys have their own error."
        ),
    ]
    if indicator != TOTAL:
        notes.append(tr(
            "The margin of error for this group is not published, so its changes cannot be assessed."
        ))
    notes_expander(tr("Notes ({n})"), notes)


def gaps_chart(table, group_label):
    all_adults = tr("All adults")
    # Long format: one row per country and series, so Altair draws a legend.
    points = table.melt(
        id_vars=["name", "edition", "gap"], value_vars=["all_adults", "group_value"],
        var_name="series", value_name="value",
    )
    points["series"] = points["series"].map({"all_adults": all_adults, "group_value": group_label})
    # labelOverlap=False: otherwise Vega hides every other country name when rows are tight.
    y = alt.Y("name:N", sort=alt.EncodingSortField("gap", order="descending"), title=None,
              axis=alt.Axis(labelLimit=250, labelOverlap=False))
    x_scale = alt.Scale(domain=[0, 100])
    x_axis = alt.Axis(values=list(range(0, 101, 20)), title=tr("% of adults 15+"))
    lines = alt.Chart(table).mark_rule(color=MUTED_COLOR, strokeWidth=2).encode(
        y=y, x=alt.X("group_value:Q", scale=x_scale, axis=x_axis), x2="all_adults:Q"
    )
    dots = alt.Chart(points).mark_circle(size=90, opacity=1).encode(
        y=y,
        x=alt.X("value:Q", scale=x_scale, axis=x_axis),
        color=alt.Color(
            "series:N",
            scale=alt.Scale(domain=[all_adults, group_label], range=[SERIES_COLOR, GROUP_COLOR]),
            legend=alt.Legend(title=None, orient="top"),
        ),
        tooltip=[
            alt.Tooltip("name:N", title=tr("Country")),
            alt.Tooltip("series:N", title=tr("Group")),
            alt.Tooltip("value:Q", title=tr("% of adults"), format=".1f"),
            alt.Tooltip("gap:Q", title=tr("Gap (points)"), format=".1f"),
            alt.Tooltip("edition:Q", title=tr("Findex edition"), format="d"),
        ],
    )
    return (lines + dots).properties(height=28 * len(table))


def gaps():
    st.subheader(tr("Gaps: who is left behind?"))
    st.caption(tr(
        "Points between the share of all adults with an account and the share in a group. "
        "The data has no figures for men or the richest 60%, so the gap is measured "
        "against all adults, not against the other half."
    ))
    groups = {code: tr(label) for code, label in FINDEX_GROUPS.items() if code != TOTAL}
    indicator = st.radio(
        tr("Group"), list(groups), format_func=groups.get, horizontal=True, key="gaps_group"
    )
    table = query(
        """
        SELECT c.name, t.edition, t.value AS all_adults, g.value AS group_value,
               t.value - g.value AS gap
        FROM v_findex_change AS t
        JOIN v_findex_change AS g
            ON g.country_iso3 = t.country_iso3 AND g.edition = t.edition AND g.indicator = ?
        JOIN countries AS c ON c.country_iso3 = t.country_iso3
        WHERE t.indicator = ?
        QUALIFY row_number() OVER (PARTITION BY t.country_iso3 ORDER BY t.edition DESC) = 1
        """,
        [indicator, TOTAL],
    )
    newest = table["edition"].max()
    outdated = table["edition"] != newest
    table.loc[outdated, "name"] = table["name"] + " (" + table["edition"].astype(str) + ")"
    st.altair_chart(gaps_chart(table, groups[indicator]), width="stretch")

    current = table[~outdated]
    st.markdown(tr(
        "Median gap of {n} countries with {edition} data, unweighted: **{gap} points**. "
        "Sorted from the largest gap to the smallest."
    ).format(n=len(current), edition=newest, gap=f"{current['gap'].median():.1f}"))
    notes = [
        tr(
            "The margin of error for this group is not published and is larger than the national "
            "margin, so small gaps (a few points) may be survey noise."
        ),
        tr("A gap below zero means the group is above all adults."),
    ]
    for row in table[outdated].itertuples():
        notes.append(
            tr("**{name}**: latest edition is {edition}; left out of the median.")
            .format(name=row.name, edition=row.edition)
        )
    notes_expander(tr("Notes ({n})"), notes)
    with st.expander(tr("Table")):
        st.dataframe(
            table.sort_values("gap", ascending=False),
            hide_index=True,
            column_config={
                "name": tr("Country"),
                "edition": st.column_config.NumberColumn(tr("Edition"), format="%d"),
                "all_adults": st.column_config.NumberColumn(tr("All adults"), format="%.1f"),
                "group_value": st.column_config.NumberColumn(groups[indicator], format="%.1f"),
                "gap": st.column_config.NumberColumn(tr("Gap (points)"), format="%.1f"),
            },
        )


def rank_correlation(x, y):
    """Spearman correlation: Pearson on the ranks (avoids adding scipy for one number)."""
    return x.rank().corr(y.rank())


def relation_headline(rho):
    """Plain reading of a rank correlation. Below 0.5 in absolute value it may be chance (n < 20)."""
    if rho >= 0.5:
        return tr("Countries with higher values tend to have more adults with an account.")
    if rho <= -0.5:
        return tr("Countries with higher values tend to have fewer adults with an account.")
    return tr("No clear relation with account ownership.")


def label_side(pairs):
    """"left" when a close neighbour sits just to the right (their labels would overlap)."""
    log_x = pairs["supply"].map(math.log10)  # the x axis is logarithmic
    sides = []
    for i, row in pairs.iterrows():
        close_on_right = (
            ((pairs["account"] - row["account"]).abs() < 2.5)
            & ((log_x - log_x[i]).abs() < 0.15)
            & (pairs["supply"] > row["supply"])
        )
        sides.append("left" if close_on_right.any() else "right")
    return sides


def relation_chart(pairs, supply_label, log_scale):
    text_color = TEXT_COLOR.get(st.context.theme.type, TEXT_COLOR["light"])
    pairs = pairs.assign(side=label_side(pairs))
    # Log scale: one country with a very high value would otherwise squeeze all others left.
    x_title = tr("{indicator} (log scale)").format(indicator=supply_label) if log_scale else supply_label
    x_scale = alt.Scale(type="log") if log_scale else alt.Scale(zero=False)
    base = alt.Chart(pairs).encode(
        x=alt.X("supply:Q", title=x_title, scale=x_scale, axis=alt.Axis(grid=False)),
        y=alt.Y("account:Q", title=tr("Account ownership, % of adults 15+"),
                scale=alt.Scale(domain=[0, 100])),
        tooltip=[
            alt.Tooltip("name:N", title=tr("Country")),
            alt.Tooltip("account:Q", title=tr("% of adults with an account"), format=".1f"),
            alt.Tooltip("survey_year:Q", title=tr("Surveyed in"), format="d"),
            alt.Tooltip("supply:Q", title=supply_label, format=".1f"),
            alt.Tooltip("supply_year:Q", title=tr("Data year"), format="d"),
        ],
    )
    points = base.mark_circle(size=90, opacity=1, color=SERIES_COLOR)
    right = base.mark_text(align="left", dx=7, fontSize=11, color=text_color).encode(
        text="name:N"
    ).transform_filter("datum.side == 'right'")
    left = base.mark_text(align="right", dx=-7, fontSize=11, color=text_color).encode(
        text="name:N"
    ).transform_filter("datum.side == 'left'")
    return (points + right + left).properties(height=480)


def relation_view(indicators, key, cause_note):
    """Scatter of one indicator against account ownership, with its rank correlation.

    "supply" is the compared indicator (named after the Infrastructure view, its first use).
    """
    supply = st.radio(
        tr("Indicator"),
        list(indicators),
        format_func=lambda code: tr(indicators[code]),
        horizontal=True,
        key=key,
    )
    supply_label = tr(indicators[supply])
    # ASOF JOIN: for each survey, take the latest value of the indicator from that year or before.
    table = query(
        """
        SELECT c.name, t.survey_year, t.value AS account, s.year AS supply_year, s.value AS supply
        FROM observations AS t
        ASOF LEFT JOIN observations AS s
            ON s.country_iso3 = t.country_iso3 AND s.indicator = ? AND s.year <= t.survey_year
        JOIN countries AS c ON c.country_iso3 = t.country_iso3
        WHERE t.indicator = ? AND t.edition = (SELECT max(edition) FROM observations WHERE indicator = ?)
        """,
        [supply, TOTAL, TOTAL],
    )
    paired = table["supply"].notna() & (table["survey_year"] - table["supply_year"] <= MAX_YEARS_APART)
    pairs = table[paired]

    rho = rank_correlation(pairs["supply"], pairs["account"])
    finding(
        tr("Rank correlation"),
        f"{rho:.2f}",
        relation_headline(rho),
        tr(
            "Rank correlation across {n} countries: 1 means a higher value always comes with more "
            "accounts, 0 means no relation. With fewer than 20 countries, values between about -0.5 "
            "and 0.5 can easily appear by chance. Correlation is not cause."
        ).format(n=len(pairs)),
    )
    st.altair_chart(relation_chart(pairs, supply_label, supply in LOG_SCALE), width="stretch")
    # Kept outside the notes: these warnings change how the chart must be read.
    if supply in INDICATOR_NOTES:
        st.markdown("⚠ " + tr(INDICATOR_NOTES[supply]))
    notes = [
        cause_note,
        tr(
            "Each survey is paired with the latest figure from the same year or up to "
            "{years} years before."
        ).format(years=MAX_YEARS_APART),
    ]
    for row in table[~paired].itertuples():
        if pd.isna(row.supply):
            notes.append(tr("**{name}**: left out, no data.").format(name=row.name))
        else:
            notes.append(
                tr("**{name}**: left out, latest data is from {year}.")
                .format(name=row.name, year=int(row.supply_year))
            )
    missing = query(
        """
        SELECT c.name FROM v_data_gaps AS g JOIN countries AS c USING (country_iso3)
        WHERE g.indicator = ? ORDER BY c.name
        """,
        [TOTAL],
    )["name"]
    if len(missing):
        notes.append(
            tr("Not shown, without the latest Findex edition: {countries}.")
            .format(countries=", ".join(missing))
        )
    notes_expander(tr("Notes ({n})"), notes)
    with st.expander(tr("Table")):
        st.dataframe(
            pairs.sort_values("supply", ascending=False),
            hide_index=True,
            column_config={
                "name": tr("Country"),
                "survey_year": st.column_config.NumberColumn(tr("Surveyed in"), format="%d"),
                "account": st.column_config.NumberColumn(tr("Account, %"), format="%.1f"),
                "supply_year": st.column_config.NumberColumn(tr("Data year"), format="%d"),
                "supply": st.column_config.NumberColumn(supply_label, format="%.1f"),
            },
        )


def infrastructure():
    st.subheader(tr("Infrastructure vs inclusion"))
    st.caption(tr(
        "Do countries with more ATMs or bank branches have more adults with an account? "
        "ATMs and branches measure supply (where people could go); account ownership measures "
        "use. This view shows correlation, not cause."
    ))
    relation_view(
        SUPPLY_INDICATORS,
        key="infrastructure_supply",
        cause_note=tr(
            "**Correlation is not cause.** Richer countries tend to have both more ATMs and more "
            "accounts, and mobile money can give people an account without any ATM or branch "
            "nearby."
        ),
    )


def context():
    st.subheader(tr("Connectivity and context"))
    st.caption(tr(
        "How do connectivity and the size of the economy relate to account ownership? "
        "None of these indicators measures financial inclusion itself."
    ))
    relation_view(
        CONTEXT_INDICATORS,
        key="context_indicator",
        cause_note=tr(
            "**Correlation is not cause.** Income, education and city life tend to rise together "
            "with connectivity and with accounts; this view cannot tell them apart."
        ),
    )


def subtitle():
    """Region, country count and latest Findex edition, read from the data instead of hardcoded."""
    region = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8")).get("region_name")
    countries = query("SELECT count(*) AS n FROM countries")["n"].iloc[0]
    edition = query("SELECT max(edition) AS e FROM v_findex_change")["e"].iloc[0]
    parts = [tr(region)] if region else []  # translated if SPANISH lists it
    parts += [
        tr("{n} countries").format(n=countries),
        tr("latest Global Findex edition: {edition}").format(edition=edition),
        f"[{tr('How the data is checked')}]({REPO_URL}#validation)",
    ]
    return " · ".join(parts)


def attribution():
    return " ".join([
        tr("Data (CC BY 4.0):"),
        ATTRIBUTION_SOURCES,
        tr("Margins of error from the Global Findex survey methodology, Table A.1."),
        tr("This project is not affiliated with or endorsed by the World Bank."),
    ])


def main():
    st.set_page_config(page_title=tr("Financial inclusion monitor"), layout="wide")
    # A segmented control, not a radio: tests reach the first group radio as app.radio[0].
    with st.container(horizontal=True, horizontal_alignment="right"):
        st.segmented_control(
            "Language", list(LANGUAGES), format_func=LANGUAGES.get, default="en", required=True,
            key="lang", label_visibility="collapsed", on_change=keep_selections,
        )
    st.title(tr("Financial inclusion monitor"))
    st.caption(subtitle())

    overview_tab, evolution_tab, gaps_tab, infrastructure_tab, context_tab = st.tabs(
        [
            f":material/bar_chart: {tr('Overview')}",
            f":material/trending_up: {tr('Evolution')}",
            f":material/compare_arrows: {tr('Gaps')}",
            f":material/account_balance: {tr('Infrastructure')}",
            f":material/public: {tr('Context')}",
        ]
    )
    with overview_tab:
        overview()
    with evolution_tab:
        evolution()
    with gaps_tab:
        gaps()
    with infrastructure_tab:
        infrastructure()
    with context_tab:
        context()

    st.divider()
    st.caption(attribution())


# Spanish texts. Key: the English text exactly as written in tr("..."); value: its translation.
# Keep every {placeholder} (tests/test_translations.py checks it). Country and dataset names
# are not translated: they come from the World Bank. Kept at the end because it is long.
SPANISH = {
    # Header and tabs
    "Financial inclusion monitor": "Monitor de inclusión financiera",
    "Latin America": "América Latina",  # default region_name in config.yaml
    "{n} countries": "{n} países",
    "latest Global Findex edition: {edition}": "última edición de Global Findex: {edition}",
    "How the data is checked": "Cómo se verifican los datos",
    "Overview": "Resumen",
    "Evolution": "Evolución",
    "Gaps": "Brechas",
    "Infrastructure": "Infraestructura",
    "Context": "Contexto",
    "Data (CC BY 4.0):": "Datos (CC BY 4.0):",
    "Margins of error from the Global Findex survey methodology, Table A.1.": "Márgenes de error tomados de la metodología de la encuesta Global Findex, tabla A.1.",
    "This project is not affiliated with or endorsed by the World Bank.": "Este proyecto no está afiliado al Banco Mundial ni cuenta con su respaldo.",

    # Shared labels
    "All adults": "Todos los adultos",
    "Women": "Mujeres",
    "Poorest 40%": "40% más pobre",
    "Group": "Grupo",
    "Country": "País",
    "Table": "Tabla",
    "Median": "Mediana",
    "% of adults 15+": "% de adultos de 15+ años",
    "% of adults": "% de adultos",
    "Margin of error (95%)": "Margen de error (95%)",
    "Findex edition": "Edición de Findex",
    "Surveyed in": "Año de la encuesta",
    "not available": "no disponible",

    # Overview
    "Account ownership: latest available data": "Titularidad de cuentas: último dato disponible",
    "Share of adults (15+) with an account at a financial institution or a mobile-money provider.": "Porcentaje de adultos (15+ años) con una cuenta en una institución financiera o en un proveedor de dinero móvil.",
    "Median of {n} countries with {edition} data, unweighted: {median}": "Mediana de {n} países con datos de {edition}, sin ponderar: {median}",
    "Dashed line: {median}. Grey bars: latest data is from an edition older than {edition}, shown in brackets.": "Línea punteada: {median}. Barras grises: el último dato es de una edición anterior a {edition}, indicada entre paréntesis.",
    "Thin lines: margin of error (95%).": "Líneas finas: margen de error (95%).",
    "Data notes ({n})": "Notas sobre los datos ({n})",
    "Notes ({n})": "Notas ({n})",
    "**{name}**: no data in Global Findex.": "**{name}**: sin datos en Global Findex.",
    "**{name}**: latest edition is {edition}; it is shown but left out of the median.": "**{name}**: la última edición es {edition}; se muestra, pero no entra en la mediana.",
    "**{name}**: {edition} edition, surveyed in {year}.": "**{name}**: edición {edition}, encuestado en {year}.",
    "Margins of error (95%) are only available for the 2021 and 2024 editions.": "Los márgenes de error (95%) solo están disponibles para las ediciones 2021 y 2024.",
    "The margin of error for this group is not published. It is larger than the margin for all adults, because fewer people in the survey belong to this group.": "El margen de error de este grupo no se publica. Es mayor que el de todos los adultos, porque menos personas de la encuesta pertenecen a este grupo.",
    "Findex is a survey run every three years; years in between are not interpolated.": "Findex es una encuesta que se hace cada tres años; los años intermedios no se interpolan.",

    # Evolution
    "Account ownership over time": "Titularidad de cuentas en el tiempo",
    "Did account ownership really change, or is the change smaller than the margin of error?": "¿La titularidad de cuentas cambió de verdad, o el cambio es menor que el margen de error?",
    "No previous edition": "Sin edición anterior",
    "Cannot assess: no margin": "No evaluable: sin margen",
    "● No significant change": "● Sin cambio significativo",
    "▲ Increase": "▲ Aumento",
    "▼ Decrease": "▼ Disminución",
    "{edition} is the first edition with data.": "{edition} es la primera edición con datos.",
    "Change from the previous edition": "Cambio desde la edición anterior",
    "{change} pts": "{change} pts",
    "{verdict}: {country}, {previous} → {edition}": "{verdict}: {country}, {previous} → {edition}",
    "A margin of error is not available for both editions, so this change cannot be assessed.": "No hay margen de error para ambas ediciones, así que este cambio no se puede evaluar.",
    "Significant: larger than the margin of the change (±{margin}).": "Significativo: mayor que el margen del cambio (±{margin}).",
    "Not significant: smaller than the margin of the change (±{margin}).": "No significativo: menor que el margen del cambio (±{margin}).",
    "Lines only connect survey editions; values between editions were not measured. Grey vertical lines: margin of error (95%), available for the 2021 and 2024 editions only.": "Las líneas solo unen ediciones de la encuesta; los valores entre ediciones no se midieron. Líneas verticales grises: margen de error (95%), disponible solo para las ediciones 2021 y 2024.",
    "All countries: change from the previous edition": "Todos los países: cambio desde la edición anterior",
    "From": "Desde",
    "To": "Hasta",
    "Value": "Valor",
    "Change (points)": "Cambio (puntos)",
    "Margin of change (±)": "Margen del cambio (±)",
    "Verdict": "Veredicto",
    "Only countries with data in the {edition} edition are listed.": "Solo se listan los países con datos en la edición {edition}.",
    "A change counts as significant only when it is larger than the margin of the change, sqrt(m1² + m2²), because both surveys have their own error.": "Un cambio cuenta como significativo solo si es mayor que el margen del cambio, sqrt(m1² + m2²), porque cada encuesta tiene su propio error.",
    "The margin of error for this group is not published, so its changes cannot be assessed.": "El margen de error de este grupo no se publica, así que sus cambios no se pueden evaluar.",

    # Gaps
    "Gaps: who is left behind?": "Brechas: ¿quién se queda atrás?",
    "Points between the share of all adults with an account and the share in a group. The data has no figures for men or the richest 60%, so the gap is measured against all adults, not against the other half.": "Puntos de diferencia entre el porcentaje de todos los adultos con cuenta y el de un grupo. Los datos no traen cifras de hombres ni del 60% más rico, así que la brecha se mide contra todos los adultos, no contra la otra mitad.",
    "Gap (points)": "Brecha (puntos)",
    "Edition": "Edición",
    "Median gap of {n} countries with {edition} data, unweighted: **{gap} points**. Sorted from the largest gap to the smallest.": "Brecha mediana de {n} países con datos de {edition}, sin ponderar: **{gap} puntos**. Ordenado de la brecha más grande a la más pequeña.",
    "The margin of error for this group is not published and is larger than the national margin, so small gaps (a few points) may be survey noise.": "El margen de error de este grupo no se publica y es mayor que el nacional, así que las brechas pequeñas (pocos puntos) pueden ser ruido de la encuesta.",
    "A gap below zero means the group is above all adults.": "Una brecha menor que cero significa que el grupo está por encima de todos los adultos.",
    "**{name}**: latest edition is {edition}; left out of the median.": "**{name}**: la última edición es {edition}; no entra en la mediana.",

    # Infrastructure and Context
    "Indicator": "Indicador",
    "ATMs per 100,000 adults": "Cajeros automáticos por cada 100 000 adultos",
    "Commercial bank branches per 100,000 adults": "Sucursales de bancos comerciales por cada 100 000 adultos",
    "Internet users, % of population": "Usuarios de internet, % de la población",
    "Mobile subscriptions per 100 people": "Suscripciones móviles por cada 100 personas",
    "Domestic credit to private sector, % of GDP": "Crédito interno al sector privado, % del PIB",
    "GDP per capita, current US$": "PIB per cápita, US$ a precios actuales",
    "{indicator} (log scale)": "{indicator} (escala logarítmica)",
    "Account ownership, % of adults 15+": "Titularidad de cuentas, % de adultos de 15+ años",
    "% of adults with an account": "% de adultos con cuenta",
    "Data year": "Año del dato",
    "Account, %": "Cuenta, %",
    "Rank correlation": "Correlación de rangos",
    "Rank correlation across {n} countries: 1 means a higher value always comes with more accounts, 0 means no relation. With fewer than 20 countries, values between about -0.5 and 0.5 can easily appear by chance. Correlation is not cause.": "Correlación de rangos en {n} países: 1 significa que un valor más alto siempre viene con más cuentas; 0, que no hay relación. Con menos de 20 países, valores entre -0.5 y 0.5 aproximadamente pueden aparecer fácilmente por azar. Correlación no es causa.",
    "Countries with higher values tend to have more adults with an account.": "Los países con valores más altos tienden a tener más adultos con cuenta.",
    "Countries with higher values tend to have fewer adults with an account.": "Los países con valores más altos tienden a tener menos adultos con cuenta.",
    "No clear relation with account ownership.": "Sin relación clara con la titularidad de cuentas.",
    "Each survey is paired with the latest figure from the same year or up to {years} years before.": "Cada encuesta se empareja con el dato más reciente del mismo año o de hasta {years} años antes.",
    "**{name}**: left out, no data.": "**{name}**: excluido, sin datos.",
    "**{name}**: left out, latest data is from {year}.": "**{name}**: excluido, el último dato es de {year}.",
    "Not shown, without the latest Findex edition: {countries}.": "No se muestran, por no tener la última edición de Findex: {countries}.",
    "Infrastructure vs inclusion": "Infraestructura e inclusión",
    "Do countries with more ATMs or bank branches have more adults with an account? ATMs and branches measure supply (where people could go); account ownership measures use. This view shows correlation, not cause.": "¿Los países con más cajeros o sucursales tienen más adultos con cuenta? Cajeros y sucursales miden la oferta (adónde podría ir la gente); la titularidad de cuentas mide el uso. Esta vista muestra correlación, no causa.",
    "**Correlation is not cause.** Richer countries tend to have both more ATMs and more accounts, and mobile money can give people an account without any ATM or branch nearby.": "**Correlación no es causa.** Los países más ricos suelen tener a la vez más cajeros y más cuentas, y el dinero móvil puede dar una cuenta sin ningún cajero ni sucursal cerca.",
    "Connectivity and context": "Conectividad y contexto",
    "How do connectivity and the size of the economy relate to account ownership? None of these indicators measures financial inclusion itself.": "¿Cómo se relacionan la conectividad y el tamaño de la economía con la titularidad de cuentas? Ninguno de estos indicadores mide la inclusión financiera en sí.",
    "**Correlation is not cause.** Income, education and city life tend to rise together with connectivity and with accounts; this view cannot tell them apart.": "**Correlación no es causa.** El ingreso, la educación y la vida urbana suelen crecer junto con la conectividad y con las cuentas; esta vista no puede separarlos.",

    # Indicator notes
    "**Brazil**: the IMF, the original source, revised its ATM figures for 2020-2024 down (2024: 66.4 instead of the 89.9 shown here). The World Bank has not republished them yet.": "**Brazil**: el FMI, la fuente original, corrigió a la baja sus cifras de cajeros de 2020-2024 (2024: 66.4 en vez del 89.9 que se muestra aquí). El Banco Mundial aún no las ha republicado.",
    "Internet use is a share of the whole population (all ages), while account ownership covers adults 15+, so the two measure different groups of people.": "El uso de internet es un porcentaje de toda la población (todas las edades), mientras que la titularidad de cuentas cubre a adultos de 15+ años, así que miden grupos de personas distintos.",
    "It counts lines, not people: one person can have several SIM cards, so values above 100 are normal.": "Cuenta líneas, no personas: una persona puede tener varias tarjetas SIM, así que valores mayores que 100 son normales.",
    "**Financial depth, not inclusion.** It measures how much credit there is relative to the economy, not how many people get it; credit can be concentrated in large firms and wealthy households.": "**Profundidad financiera, no inclusión.** Mide cuánto crédito hay en relación con la economía, no cuántas personas lo reciben; el crédito puede concentrarse en grandes empresas y hogares ricos.",
    "In current US dollars, so it moves with exchange rates: a change can reflect the currency rather than living standards.": "En dólares corrientes, así que se mueve con el tipo de cambio: un cambio puede reflejar la moneda más que el nivel de vida.",
}


# streamlit run (and AppTest) execute this file as __main__; tests import it to reach the helpers.
if __name__ == "__main__":
    main()
