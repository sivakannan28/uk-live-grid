#!/usr/bin/env python3
"""
Generate a ready-to-open Tableau Public workbook (.twb + optional .twbx)
pre-wired to the live UK Grid, Fuel Mix, and Wasted Energy CSVs in data/.

Sheets included:
  1. Current Hour KPIs        - Executive current-hour scorecard (GB g/kWh, London, GW, Clean %, Wasted Wind MWh & £)
  2. Current Hour Fuel Mix    - Ranked GW & % share across Wind, Nuclear, Gas, Solar, Hydro, Biomass & Interconnectors
  3. 24h Grid vs Wasted Wind  - Synchronized 24-hour panel: Carbon Intensity (g/kWh), Wind (GW), and Wasted Wind (MWh)
  4. Wasted Wind by Farm      - Individual UK wind farms curtailed (MWh & £), with Latest Hour / 24h interactive filter
  5. UK Regional Carbon       - Ranked 14 GB DNO regions (North Scotland -> London -> South West)
  6. UK Regional Map          - Geographic map of live gCO2/kWh across all 14 GB regions

Assembled into 1 clean 1440x920 dashboard: "UK Live Grid, Fuel Mix & Wasted Energy".
"""

from __future__ import annotations

import argparse
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
TABLEAU_DIR = ROOT_DIR / "tableau"

# Tableau schema definitions matching data/*.csv exactly
DATASOURCES_SPEC = [
    {
        "id": "federated.kpis",
        "conn_id": "textscan.kpis",
        "caption": "Current Hour KPIs",
        "filename": "current_hour_kpis.csv",
        "columns": [
            ("updated_utc", "datetime", "dimension", "ordinal", "Updated UTC"),
            ("snapshot_hour_utc", "datetime", "dimension", "ordinal", "Snapshot Hour UTC"),
            ("generation_hour_window_utc", "string", "dimension", "nominal", "Generation Hour"),
            ("curtailment_hour_window_utc", "string", "dimension", "nominal", "Curtailment Hour"),
            ("settlement_date", "date", "dimension", "ordinal", "Settlement Date"),
            ("settlement_period", "integer", "dimension", "ordinal", "Settlement Period"),
            ("gb_carbon_intensity_g_kwh", "real", "measure", "quantitative", "GB Carbon Intensity (g/kWh)"),
            ("gb_intensity_index", "string", "dimension", "nominal", "GB Grid Status"),
            ("london_carbon_intensity_g_kwh", "real", "measure", "quantitative", "London Carbon Intensity (g/kWh)"),
            ("total_generation_gw", "real", "measure", "quantitative", "Total Generation (GW)"),
            ("wind_gw", "real", "measure", "quantitative", "Wind (GW)"),
            ("embedded_wind_gw", "real", "measure", "quantitative", "Embedded Wind (GW)"),
            ("solar_gw", "real", "measure", "quantitative", "Solar (GW)"),
            ("nuclear_gw", "real", "measure", "quantitative", "Nuclear (GW)"),
            ("gas_gw", "real", "measure", "quantitative", "Natural Gas (GW)"),
            ("imports_net_gw", "real", "measure", "quantitative", "Net Imports (GW)"),
            ("clean_share_pct", "real", "measure", "quantitative", "Clean Share (%)"),
            ("grid_frequency_hz", "real", "measure", "quantitative", "Grid Frequency (Hz)"),
            ("system_price_gbp_mwh", "real", "measure", "quantitative", "System Price (£/MWh)"),
            ("wasted_wind_current_hour_mwh", "real", "measure", "quantitative", "Wasted Wind This Hour (MWh)"),
            ("wasted_other_clean_current_hour_mwh", "real", "measure", "quantitative", "Wasted Other Clean (MWh)"),
            ("wasted_wind_current_hour_gbp", "real", "measure", "quantitative", "Wasted Wind Net Cost This Hour (£)"),
            ("wasted_wind_current_hour_paid_gbp", "real", "measure", "quantitative", "Paid to Turn Off Wind This Hour (£)"),
            ("curtailed_wind_farms_current_hour", "integer", "measure", "quantitative", "Curtailed Wind Farms (Current Hr)"),
            ("homes_could_power_current_hour", "integer", "measure", "quantitative", "UK Homes Equivalent (Current Hr)"),
            ("wasted_wind_24h_mwh", "real", "measure", "quantitative", "Wasted Wind 24h (MWh)"),
            ("wasted_wind_24h_gbp", "real", "measure", "quantitative", "Wasted Wind 24h Net Cost (£)"),
            ("wasted_wind_24h_paid_gbp", "real", "measure", "quantitative", "Paid to Turn Off Wind 24h (£)"),
            ("homes_could_power_24h", "integer", "measure", "quantitative", "UK Homes Equivalent (24h)"),
        ],
    },
    {
        "id": "federated.fuel",
        "conn_id": "textscan.fuel",
        "caption": "Current Hour Fuel Mix",
        "filename": "fuel_mix_current.csv",
        "columns": [
            ("updated_utc", "datetime", "dimension", "ordinal", "Updated UTC"),
            ("hour_window_utc", "string", "dimension", "nominal", "Hour Window UTC"),
            ("fuel_code", "string", "dimension", "nominal", "Fuel Code"),
            ("fuel_name", "string", "dimension", "nominal", "Fuel Source"),
            ("category", "string", "dimension", "nominal", "Category"),
            ("is_clean", "string", "dimension", "nominal", "Clean vs Fossil"),
            ("generation_mw", "real", "measure", "quantitative", "Generation (MW)"),
            ("generation_gw", "real", "measure", "quantitative", "Generation (GW)"),
            ("share_pct", "real", "measure", "quantitative", "Share (%)"),
        ],
    },
    {
        "id": "federated.ts",
        "conn_id": "textscan.ts",
        "caption": "24h Grid & Curtailment Timeseries",
        "filename": "grid_timeseries_24h.csv",
        "columns": [
            ("timestamp_utc", "datetime", "dimension", "quantitative", "Timestamp UTC"),
            ("settlement_date", "date", "dimension", "ordinal", "Settlement Date"),
            ("settlement_period", "integer", "dimension", "ordinal", "Settlement Period"),
            ("is_current_hour", "string", "dimension", "nominal", "Is Current Hour"),
            ("is_latest_curtail_hour", "string", "dimension", "nominal", "Is Latest Curtail Hour"),
            ("gb_intensity_g_kwh", "real", "measure", "quantitative", "GB Carbon Intensity (g/kWh)"),
            ("gb_intensity_index", "string", "dimension", "nominal", "Grid Index"),
            ("total_generation_gw", "real", "measure", "quantitative", "Total Generation (GW)"),
            ("wind_gw", "real", "measure", "quantitative", "Wind (GW)"),
            ("solar_gw", "real", "measure", "quantitative", "Solar (GW)"),
            ("nuclear_gw", "real", "measure", "quantitative", "Nuclear (GW)"),
            ("gas_gw", "real", "measure", "quantitative", "Gas (GW)"),
            ("biomass_gw", "real", "measure", "quantitative", "Biomass (GW)"),
            ("hydro_gw", "real", "measure", "quantitative", "Hydro (GW)"),
            ("imports_net_gw", "real", "measure", "quantitative", "Net Imports (GW)"),
            ("other_gw", "real", "measure", "quantitative", "Other (GW)"),
            ("clean_share_pct", "real", "measure", "quantitative", "Clean Share (%)"),
            ("wasted_wind_mwh", "real", "measure", "quantitative", "Wasted Wind (MWh)"),
            ("wasted_other_clean_mwh", "real", "measure", "quantitative", "Wasted Other Clean (MWh)"),
            ("wasted_clean_total_mwh", "real", "measure", "quantitative", "Total Wasted Clean (MWh)"),
            ("wasted_wind_gbp", "real", "measure", "quantitative", "Wasted Wind Net Cost (£)"),
            ("wasted_wind_paid_gbp", "real", "measure", "quantitative", "Paid to Turn Off Wind (£)"),
            ("wind_curtailment_rate_pct", "real", "measure", "quantitative", "Wind Curtailment Rate (%)"),
            ("wind_farms_curtailed", "integer", "measure", "quantitative", "Wind Farms Curtailed"),
            ("system_price_gbp_mwh", "real", "measure", "quantitative", "System Price (£/MWh)"),
        ],
    },
    {
        "id": "federated.farms",
        "conn_id": "textscan.farms",
        "caption": "Wasted Wind by Farm",
        "filename": "wasted_wind_farms.csv",
        "columns": [
            ("timestamp_utc", "datetime", "dimension", "ordinal", "Timestamp UTC"),
            ("settlement_date", "date", "dimension", "ordinal", "Settlement Date"),
            ("settlement_period", "integer", "dimension", "ordinal", "Settlement Period"),
            ("is_latest_hour", "string", "dimension", "nominal", "Latest Settled Hour"),
            ("bm_unit", "string", "dimension", "nominal", "BM Unit"),
            ("ng_bm_unit", "string", "dimension", "nominal", "National Grid Unit"),
            ("wind_farm_name", "string", "dimension", "nominal", "Wind Farm"),
            ("capacity_mw", "real", "measure", "quantitative", "Capacity (MW)"),
            ("curtailed_mwh", "real", "measure", "quantitative", "Curtailed Wind (MWh)"),
            ("constraint_cost_gbp", "real", "measure", "quantitative", "Constraint Cost (£)"),
            ("avg_bid_price_gbp_mwh", "real", "measure", "quantitative", "Avg Bid Price (£/MWh)"),
        ],
    },
    {
        "id": "federated.regions",
        "conn_id": "textscan.regions",
        "caption": "UK Regional Carbon",
        "filename": "regional_carbon_current.csv",
        "columns": [
            ("updated_utc", "datetime", "dimension", "ordinal", "Updated UTC"),
            ("region_id", "integer", "dimension", "ordinal", "Region ID"),
            ("region_name", "string", "dimension", "nominal", "Region"),
            ("dno_region", "string", "dimension", "nominal", "DNO Operator"),
            ("intensity_g_kwh", "real", "measure", "quantitative", "Carbon Intensity (g/kWh)"),
            ("intensity_index", "string", "dimension", "nominal", "Grid Status"),
            ("wind_pct", "real", "measure", "quantitative", "Wind (%)"),
            ("solar_pct", "real", "measure", "quantitative", "Solar (%)"),
            ("nuclear_pct", "real", "measure", "quantitative", "Nuclear (%)"),
            ("gas_pct", "real", "measure", "quantitative", "Gas (%)"),
            ("imports_pct", "real", "measure", "quantitative", "Imports (%)"),
            ("biomass_pct", "real", "measure", "quantitative", "Biomass (%)"),
            ("hydro_pct", "real", "measure", "quantitative", "Hydro (%)"),
            ("clean_share_pct", "real", "measure", "quantitative", "Clean Share (%)"),
            ("latitude", "real", "measure", "quantitative", "Latitude"),
            ("longitude", "real", "measure", "quantitative", "Longitude"),
        ],
    },
]


def _add_datasource(parent: ET.Element, spec: dict, data_dir_attr: str) -> None:
    ds = ET.SubElement(
        parent,
        "datasource",
        caption=spec["caption"],
        inline="true",
        name=spec["id"],
        version="18.1",
    )
    conn = ET.SubElement(ds, "connection", {"class": "federated"})
    named_conns = ET.SubElement(conn, "named-connections")
    nc = ET.SubElement(
        named_conns,
        "named-connection",
        caption=spec["filename"].replace(".csv", ""),
        name=spec["conn_id"],
    )
    ET.SubElement(
        nc,
        "connection",
        {
            "class": "textscan",
            "directory": data_dir_attr,
            "filename": spec["filename"],
            "password": "",
            "server": "",
        },
    )

    table_bracket = f"[{spec['filename'].replace('.', '#')}]"
    rel = ET.SubElement(
        conn,
        "relation",
        connection=spec["conn_id"],
        name=spec["filename"],
        table=table_bracket,
        type="table",
    )
    cols_el = ET.SubElement(
        rel,
        "columns",
        {"character-set": "UTF-8", "header": "yes", "locale": "en_GB", "separator": ","},
    )
    for idx, (col_name, dtype, _role, _stype, _caption) in enumerate(spec["columns"]):
        ET.SubElement(cols_el, "column", datatype=dtype, name=col_name, ordinal=str(idx))

    meta = ET.SubElement(conn, "metadata-records")
    for idx, (col_name, dtype, _role, _stype, _caption) in enumerate(spec["columns"]):
        rec = ET.SubElement(meta, "metadata-record", {"class": "column"})
        ET.SubElement(rec, "remote-name").text = col_name
        ET.SubElement(rec, "remote-type").text = "129" if dtype == "string" else ("5" if dtype == "real" else ("20" if dtype == "integer" else "135"))
        ET.SubElement(rec, "local-name").text = f"[{col_name}]"
        ET.SubElement(rec, "parent-name").text = table_bracket
        ET.SubElement(rec, "remote-alias").text = col_name
        ET.SubElement(rec, "ordinal").text = str(idx)
        ET.SubElement(rec, "local-type").text = dtype
        ET.SubElement(rec, "aggregation").text = "Sum" if _role == "measure" else "Count"
        ET.SubElement(rec, "contains-null").text = "true"

    ET.SubElement(ds, "aliases", enabled="yes")
    for col_name, dtype, role, stype, caption in spec["columns"]:
        attrs = {
            "caption": caption,
            "datatype": dtype,
            "name": f"[{col_name}]",
            "role": role,
            "type": stype,
        }
        if col_name == "latitude":
            attrs["semantic-role"] = "[Geographical].[Latitude]"
        elif col_name == "longitude":
            attrs["semantic-role"] = "[Geographical].[Longitude]"
        ET.SubElement(ds, "column", attrs)

    ET.SubElement(
        ds,
        "layout",
        {
            "dim-ordering": "alphabetic",
            "dim-percentage": "0.5",
            "measure-ordering": "alphabetic",
            "measure-percentage": "0.4",
            "show-structure": "true",
        },
    )


def _add_title(ws: ET.Element, title_text: str, subtitle_text: str = "") -> None:
    lo = ET.SubElement(ws, "layout-options")
    title = ET.SubElement(lo, "title")
    ft = ET.SubElement(title, "formatted-text")
    r1 = ET.SubElement(ft, "run", bold="true", fontcolor="#1B2A22", fontname="Tableau Semibold", fontsize="13")
    r1.text = title_text
    if subtitle_text:
        ET.SubElement(ft, "run").text = "\n"
        r2 = ET.SubElement(ft, "run", fontcolor="#5B6B62", fontname="Tableau Book", fontsize="9")
        r2.text = subtitle_text


def _add_col_dep(deps: ET.Element, name: str, caption: str, dtype: str, role: str, stype: str) -> None:
    ET.SubElement(
        deps,
        "column",
        caption=caption,
        datatype=dtype,
        name=f"[{name}]",
        role=role,
        type=stype,
    )


def _add_col_inst(deps: ET.Element, col: str, deriv: str, inst_name: str, stype: str) -> None:
    ET.SubElement(
        deps,
        "column-instance",
        column=f"[{col}]",
        derivation=deriv,
        name=inst_name,
        pivot="key",
        type=stype,
    )


def _build_kpi_sheet(parent: ET.Element) -> None:
    ws = ET.SubElement(parent, "worksheet", name="Current Hour KPIs")
    _add_title(
        ws,
        "UK Live Grid Vitals & Wasted Wind — Current Hour",
        "Sources: NESO Carbon Intensity · Elexon Insights (BMRS) · Sheffield Solar PV Live",
    )
    tbl = ET.SubElement(ws, "table")
    view = ET.SubElement(tbl, "view")
    dss = ET.SubElement(view, "datasources")
    ET.SubElement(dss, "datasource", caption="Current Hour KPIs", name="federated.kpis")
    deps = ET.SubElement(view, "datasource-dependencies", datasource="federated.kpis")

    kpi_cols = [
        ("generation_hour_window_utc", "Generation Hour", "string", "dimension", "nominal", "Attribute", "[attr:generation_hour_window_utc:nk]"),
        ("curtailment_hour_window_utc", "Curtailment Hour", "string", "dimension", "nominal", "Attribute", "[attr:curtailment_hour_window_utc:nk]"),
        ("gb_intensity_index", "GB Grid Status", "string", "dimension", "nominal", "Attribute", "[attr:gb_intensity_index:nk]"),
        ("gb_carbon_intensity_g_kwh", "GB Carbon Intensity (g/kWh)", "real", "measure", "quantitative", "Sum", "[sum:gb_carbon_intensity_g_kwh:qk]"),
        ("london_carbon_intensity_g_kwh", "London Carbon Intensity (g/kWh)", "real", "measure", "quantitative", "Sum", "[sum:london_carbon_intensity_g_kwh:qk]"),
        ("total_generation_gw", "Total Generation (GW)", "real", "measure", "quantitative", "Sum", "[sum:total_generation_gw:qk]"),
        ("clean_share_pct", "Clean Share (%)", "real", "measure", "quantitative", "Sum", "[sum:clean_share_pct:qk]"),
        ("grid_frequency_hz", "Grid Frequency (Hz)", "real", "measure", "quantitative", "Sum", "[sum:grid_frequency_hz:qk]"),
        ("wasted_wind_current_hour_mwh", "Wasted Wind This Hour (MWh)", "real", "measure", "quantitative", "Sum", "[sum:wasted_wind_current_hour_mwh:qk]"),
        ("wasted_wind_current_hour_paid_gbp", "Paid to Turn Off Wind This Hour (£)", "real", "measure", "quantitative", "Sum", "[sum:wasted_wind_current_hour_paid_gbp:qk]"),
        ("curtailed_wind_farms_current_hour", "Curtailed Wind Farms (Current Hr)", "integer", "measure", "quantitative", "Sum", "[sum:curtailed_wind_farms_current_hour:qk]"),
        ("wasted_wind_24h_mwh", "Wasted Wind 24h (MWh)", "real", "measure", "quantitative", "Sum", "[sum:wasted_wind_24h_mwh:qk]"),
    ]
    for c_name, cap, dt, role, st, deriv, inst in kpi_cols:
        _add_col_dep(deps, c_name, cap, dt, role, st)
        _add_col_inst(deps, c_name, deriv, inst, st)

    ET.SubElement(view, "aggregation", value="true")
    style = ET.SubElement(tbl, "style")
    sr = ET.SubElement(style, "style-rule", element="worksheet")
    ET.SubElement(sr, "format", attr="display-field-labels", scope="rows", value="false")
    ET.SubElement(sr, "format", attr="display-field-labels", scope="cols", value="false")

    panes = ET.SubElement(tbl, "panes")
    pane = ET.SubElement(panes, "pane")
    pv = ET.SubElement(pane, "view")
    ET.SubElement(pv, "breakdown", value="auto")
    ET.SubElement(pane, "mark", {"class": "Text"})
    enc = ET.SubElement(pane, "encodings")
    for _c, _cap, _dt, _r, _st, _d, inst in kpi_cols:
        ET.SubElement(enc, "text", column=f"[federated.kpis].{inst}")

    cl = ET.SubElement(pane, "customized-label")
    ft = ET.SubElement(cl, "formatted-text")
    segments = [
        ("GB GRID NOW   ", "#5B6B62", "9", "false"),
        ("<[federated.kpis].[sum:gb_carbon_intensity_g_kwh:qk]> g/kWh (<[federated.kpis].[attr:gb_intensity_index:nk]>)", "#1F5B3A", "16", "true"),
        ("     |     LONDON   ", "#5B6B62", "9", "false"),
        ("<[federated.kpis].[sum:london_carbon_intensity_g_kwh:qk]> g/kWh", "#9A5B13", "16", "true"),
        ("     |     DEMAND   ", "#5B6B62", "9", "false"),
        ("<[federated.kpis].[sum:total_generation_gw:qk]> GW (<[federated.kpis].[sum:clean_share_pct:qk]>% Clean)", "#1B2A22", "15", "true"),
        ("     |     FREQ   ", "#5B6B62", "9", "false"),
        ("<[federated.kpis].[sum:grid_frequency_hz:qk]> Hz\n", "#1B2A22", "13", "true"),
        ("WASTED WIND (<[federated.kpis].[attr:curtailment_hour_window_utc:nk]>)   ", "#5B6B62", "9", "false"),
        ("<[federated.kpis].[sum:wasted_wind_current_hour_mwh:qk]> MWh", "#B43E2E", "16", "true"),
        ("  (£<[federated.kpis].[sum:wasted_wind_current_hour_paid_gbp:qk]> paid across <[federated.kpis].[sum:curtailed_wind_farms_current_hour:qk]> wind farms)     |     24H WASTED WIND   ", "#5B6B62", "10", "false"),
        ("<[federated.kpis].[sum:wasted_wind_24h_mwh:qk]> MWh", "#B43E2E", "14", "true"),
    ]
    for txt, color, size, bold in segments:
        r = ET.SubElement(ft, "run", bold=bold, fontcolor=color, fontname="Tableau Semibold" if bold == "true" else "Tableau Book", fontsize=size)
        r.text = txt

    ET.SubElement(tbl, "rows")
    ET.SubElement(tbl, "cols")


def _build_fuel_mix_sheet(parent: ET.Element) -> None:
    ws = ET.SubElement(parent, "worksheet", name="Current Hour Fuel Mix")
    _add_title(ws, "Current Hour UK Fuel Mix (GW & Share %)", "Elexon Generation Outturn + Sheffield Embedded Solar")
    tbl = ET.SubElement(ws, "table")
    view = ET.SubElement(tbl, "view")
    dss = ET.SubElement(view, "datasources")
    ET.SubElement(dss, "datasource", caption="Current Hour Fuel Mix", name="federated.fuel")
    deps = ET.SubElement(view, "datasource-dependencies", datasource="federated.fuel")

    _add_col_dep(deps, "fuel_name", "Fuel Source", "string", "dimension", "nominal")
    _add_col_dep(deps, "category", "Category", "string", "dimension", "nominal")
    _add_col_dep(deps, "generation_gw", "Generation (GW)", "real", "measure", "quantitative")
    _add_col_dep(deps, "share_pct", "Share (%)", "real", "measure", "quantitative")
    _add_col_inst(deps, "fuel_name", "None", "[none:fuel_name:nk]", "nominal")
    _add_col_inst(deps, "category", "None", "[none:category:nk]", "nominal")
    _add_col_inst(deps, "generation_gw", "Sum", "[sum:generation_gw:qk]", "quantitative")
    _add_col_inst(deps, "share_pct", "Sum", "[sum:share_pct:qk]", "quantitative")

    ET.SubElement(
        view,
        "sort",
        {
            "class": "computed",
            "column": "[federated.fuel].[none:fuel_name:nk]",
            "direction": "DESC",
            "using": "[federated.fuel].[sum:generation_gw:qk]",
        },
    )
    ET.SubElement(view, "aggregation", value="true")

    style = ET.SubElement(tbl, "style")
    sr = ET.SubElement(style, "style-rule", element="mark")
    enc_c = ET.SubElement(sr, "encoding", attr="color", field="[federated.fuel].[none:category:nk]", type="palette")
    palette = [
        ("Renewable", "#2E7D4F"),
        ("Low Carbon", "#2B6CB0"),
        ("Interconnector", "#D97724"),
        ("Fossil", "#9B3D5E"),
        ("Storage", "#319795"),
        ("Other", "#718096"),
    ]
    for val, hex_col in palette:
        m = ET.SubElement(enc_c, "map", to=hex_col)
        ET.SubElement(m, "bucket").text = f'"{val}"'

    panes = ET.SubElement(tbl, "panes")
    pane = ET.SubElement(panes, "pane")
    ET.SubElement(ET.SubElement(pane, "view"), "breakdown", value="auto")
    ET.SubElement(pane, "mark", {"class": "Bar"})
    enc = ET.SubElement(pane, "encodings")
    ET.SubElement(enc, "color", column="[federated.fuel].[none:category:nk]")
    ET.SubElement(enc, "text", column="[federated.fuel].[sum:generation_gw:qk]")
    ET.SubElement(enc, "text", column="[federated.fuel].[sum:share_pct:qk]")
    cl = ET.SubElement(pane, "customized-label")
    ft = ET.SubElement(cl, "formatted-text")
    ET.SubElement(ft, "run", fontsize="9").text = "<[federated.fuel].[sum:generation_gw:qk]> GW (<[federated.fuel].[sum:share_pct:qk]>%)"
    style_p = ET.SubElement(pane, "style")
    sr_p = ET.SubElement(style_p, "style-rule", element="mark")
    ET.SubElement(sr_p, "format", attr="mark-labels-show", value="true")

    ET.SubElement(tbl, "rows").text = "[federated.fuel].[none:fuel_name:nk]"
    ET.SubElement(tbl, "cols").text = "[federated.fuel].[sum:generation_gw:qk]"


def _build_timeseries_sheet(parent: ET.Element) -> None:
    ws = ET.SubElement(parent, "worksheet", name="24h Grid vs Wasted Wind")
    _add_title(
        ws,
        "24-Hour UK Grid Carbon Intensity, Wind Output & Wasted Wind",
        "Synchronized 30-min timeline — watch how wind curtailment spikes when wind surges past grid capacity",
    )
    tbl = ET.SubElement(ws, "table")
    view = ET.SubElement(tbl, "view")
    dss = ET.SubElement(view, "datasources")
    ET.SubElement(dss, "datasource", caption="24h Grid & Curtailment Timeseries", name="federated.ts")
    deps = ET.SubElement(view, "datasource-dependencies", datasource="federated.ts")

    _add_col_dep(deps, "timestamp_utc", "Timestamp UTC", "datetime", "dimension", "quantitative")
    _add_col_dep(deps, "gb_intensity_g_kwh", "GB Carbon Intensity (g/kWh)", "real", "measure", "quantitative")
    _add_col_dep(deps, "wind_gw", "Wind (GW)", "real", "measure", "quantitative")
    _add_col_dep(deps, "wasted_wind_mwh", "Wasted Wind (MWh)", "real", "measure", "quantitative")
    _add_col_dep(deps, "wind_curtailment_rate_pct", "Wind Curtailment Rate (%)", "real", "measure", "quantitative")
    _add_col_dep(deps, "system_price_gbp_mwh", "System Price (£/MWh)", "real", "measure", "quantitative")

    _add_col_inst(deps, "timestamp_utc", "None", "[none:timestamp_utc:qk]", "quantitative")
    _add_col_inst(deps, "gb_intensity_g_kwh", "Avg", "[avg:gb_intensity_g_kwh:qk]", "quantitative")
    _add_col_inst(deps, "wind_gw", "Avg", "[avg:wind_gw:qk]", "quantitative")
    _add_col_inst(deps, "wasted_wind_mwh", "Sum", "[sum:wasted_wind_mwh:qk]", "quantitative")
    _add_col_inst(deps, "wind_curtailment_rate_pct", "Avg", "[avg:wind_curtailment_rate_pct:qk]", "quantitative")
    _add_col_inst(deps, "system_price_gbp_mwh", "Avg", "[avg:system_price_gbp_mwh:qk]", "quantitative")
    ET.SubElement(view, "aggregation", value="true")
    ET.SubElement(tbl, "style")

    panes = ET.SubElement(tbl, "panes")
    pane_specs = [
        ("1", "[federated.ts].[avg:gb_intensity_g_kwh:qk]", "Line", "#2C5282"),
        ("2", "[federated.ts].[avg:wind_gw:qk]", "Area", "#2E7D4F"),
        ("3", "[federated.ts].[sum:wasted_wind_mwh:qk]", "Bar", "#C53030"),
    ]
    for pid, y_axis, mark_cls, color in pane_specs:
        p = ET.SubElement(panes, "pane", {"id": pid, "y-axis-name": y_axis})
        ET.SubElement(ET.SubElement(p, "view"), "breakdown", value="auto")
        ET.SubElement(p, "mark", {"class": mark_cls})
        enc = ET.SubElement(p, "encodings")
        ET.SubElement(enc, "tooltip", column="[federated.ts].[avg:wind_curtailment_rate_pct:qk]")
        ET.SubElement(enc, "tooltip", column="[federated.ts].[avg:system_price_gbp_mwh:qk]")
        st = ET.SubElement(p, "style")
        sr = ET.SubElement(st, "style-rule", element="mark")
        ET.SubElement(sr, "format", attr="mark-color", value=color)

    ET.SubElement(tbl, "rows").text = (
        "([federated.ts].[avg:gb_intensity_g_kwh:qk] + "
        "([federated.ts].[avg:wind_gw:qk] + [federated.ts].[sum:wasted_wind_mwh:qk]))"
    )
    ET.SubElement(tbl, "cols").text = "[federated.ts].[none:timestamp_utc:qk]"


def _build_wasted_farms_sheet(parent: ET.Element) -> None:
    ws = ET.SubElement(parent, "worksheet", name="Wasted Wind by Farm")
    _add_title(ws, "Curtailed Wind Farms (MWh & £ Cost)", "Elexon BOAV accepted turn-downs — filterable by Latest Hour or Full 24h")
    tbl = ET.SubElement(ws, "table")
    view = ET.SubElement(tbl, "view")
    dss = ET.SubElement(view, "datasources")
    ET.SubElement(dss, "datasource", caption="Wasted Wind by Farm", name="federated.farms")
    deps = ET.SubElement(view, "datasource-dependencies", datasource="federated.farms")

    _add_col_dep(deps, "wind_farm_name", "Wind Farm", "string", "dimension", "nominal")
    _add_col_dep(deps, "is_latest_hour", "Latest Settled Hour", "string", "dimension", "nominal")
    _add_col_dep(deps, "curtailed_mwh", "Curtailed Wind (MWh)", "real", "measure", "quantitative")
    _add_col_dep(deps, "constraint_cost_gbp", "Constraint Cost (£)", "real", "measure", "quantitative")
    _add_col_inst(deps, "wind_farm_name", "None", "[none:wind_farm_name:nk]", "nominal")
    _add_col_inst(deps, "is_latest_hour", "None", "[none:is_latest_hour:nk]", "nominal")
    _add_col_inst(deps, "curtailed_mwh", "Sum", "[sum:curtailed_mwh:qk]", "quantitative")
    _add_col_inst(deps, "constraint_cost_gbp", "Sum", "[sum:constraint_cost_gbp:qk]", "quantitative")

    # Default filter to Latest Settled Hour (user can toggle All in 1 click on dashboard!)
    flt = ET.SubElement(view, "filter", {"class": "categorical"}, column="[federated.farms].[none:is_latest_hour:nk]")
    gf = ET.SubElement(flt, "groupfilter", function="member", level="[none:is_latest_hour:nk]", member='"TRUE"', **{"user:ui-domain": "relevant", "user:ui-enumeration": "inclusive", "user:ui-marker": "enumerate"})
    _ = gf
    ET.SubElement(
        view,
        "sort",
        {
            "class": "computed",
            "column": "[federated.farms].[none:wind_farm_name:nk]",
            "direction": "DESC",
            "using": "[federated.farms].[sum:curtailed_mwh:qk]",
        },
    )
    slices = ET.SubElement(view, "slices")
    ET.SubElement(slices, "column").text = "[federated.farms].[none:is_latest_hour:nk]"
    ET.SubElement(view, "aggregation", value="true")
    ET.SubElement(tbl, "style")

    panes = ET.SubElement(tbl, "panes")
    pane = ET.SubElement(panes, "pane")
    ET.SubElement(ET.SubElement(pane, "view"), "breakdown", value="auto")
    ET.SubElement(pane, "mark", {"class": "Bar"})
    enc = ET.SubElement(pane, "encodings")
    ET.SubElement(enc, "text", column="[federated.farms].[sum:curtailed_mwh:qk]")
    ET.SubElement(enc, "text", column="[federated.farms].[sum:constraint_cost_gbp:qk]")
    cl = ET.SubElement(pane, "customized-label")
    ft = ET.SubElement(cl, "formatted-text")
    ET.SubElement(ft, "run", fontsize="9").text = "<[federated.farms].[sum:curtailed_mwh:qk]> MWh (£<[federated.farms].[sum:constraint_cost_gbp:qk]>)"
    st = ET.SubElement(pane, "style")
    sr = ET.SubElement(st, "style-rule", element="mark")
    ET.SubElement(sr, "format", attr="mark-color", value="#C53030")
    ET.SubElement(sr, "format", attr="mark-labels-show", value="true")

    ET.SubElement(tbl, "rows").text = "[federated.farms].[none:wind_farm_name:nk]"
    ET.SubElement(tbl, "cols").text = "[federated.farms].[sum:curtailed_mwh:qk]"


def _build_regional_bars_sheet(parent: ET.Element) -> None:
    ws = ET.SubElement(parent, "worksheet", name="UK Regional Carbon")
    _add_title(ws, "Live Regional Carbon Intensity Across GB (gCO₂/kWh)", "North Scotland (0 g) vs Southern England & London")
    tbl = ET.SubElement(ws, "table")
    view = ET.SubElement(tbl, "view")
    dss = ET.SubElement(view, "datasources")
    ET.SubElement(dss, "datasource", caption="UK Regional Carbon", name="federated.regions")
    deps = ET.SubElement(view, "datasource-dependencies", datasource="federated.regions")

    _add_col_dep(deps, "region_name", "Region", "string", "dimension", "nominal")
    _add_col_dep(deps, "intensity_g_kwh", "Carbon Intensity (g/kWh)", "real", "measure", "quantitative")
    _add_col_dep(deps, "wind_pct", "Wind (%)", "real", "measure", "quantitative")
    _add_col_dep(deps, "imports_pct", "Imports (%)", "real", "measure", "quantitative")
    _add_col_dep(deps, "gas_pct", "Gas (%)", "real", "measure", "quantitative")

    _add_col_inst(deps, "region_name", "None", "[none:region_name:nk]", "nominal")
    _add_col_inst(deps, "intensity_g_kwh", "Avg", "[avg:intensity_g_kwh:qk]", "quantitative")
    _add_col_inst(deps, "wind_pct", "Avg", "[avg:wind_pct:qk]", "quantitative")
    _add_col_inst(deps, "imports_pct", "Avg", "[avg:imports_pct:qk]", "quantitative")
    _add_col_inst(deps, "gas_pct", "Avg", "[avg:gas_pct:qk]", "quantitative")

    ET.SubElement(
        view,
        "sort",
        {
            "class": "computed",
            "column": "[federated.regions].[none:region_name:nk]",
            "direction": "ASC",
            "using": "[federated.regions].[avg:intensity_g_kwh:qk]",
        },
    )
    ET.SubElement(view, "aggregation", value="true")

    style = ET.SubElement(tbl, "style")
    sr = ET.SubElement(style, "style-rule", element="mark")
    ET.SubElement(
        sr,
        "encoding",
        attr="color",
        field="[federated.regions].[avg:intensity_g_kwh:qk]",
        palette="red_green_diverging_10_0",
        reverse="true",
        type="interpolated",
    )

    panes = ET.SubElement(tbl, "panes")
    pane = ET.SubElement(panes, "pane")
    ET.SubElement(ET.SubElement(pane, "view"), "breakdown", value="auto")
    ET.SubElement(pane, "mark", {"class": "Bar"})
    enc = ET.SubElement(pane, "encodings")
    ET.SubElement(enc, "color", column="[federated.regions].[avg:intensity_g_kwh:qk]")
    ET.SubElement(enc, "text", column="[federated.regions].[avg:intensity_g_kwh:qk]")
    ET.SubElement(enc, "tooltip", column="[federated.regions].[avg:wind_pct:qk]")
    ET.SubElement(enc, "tooltip", column="[federated.regions].[avg:imports_pct:qk]")
    ET.SubElement(enc, "tooltip", column="[federated.regions].[avg:gas_pct:qk]")
    st = ET.SubElement(pane, "style")
    sr_p = ET.SubElement(st, "style-rule", element="mark")
    ET.SubElement(sr_p, "format", attr="mark-labels-show", value="true")

    ET.SubElement(tbl, "rows").text = "[federated.regions].[none:region_name:nk]"
    ET.SubElement(tbl, "cols").text = "[federated.regions].[avg:intensity_g_kwh:qk]"


def _build_regional_map_sheet(parent: ET.Element) -> None:
    ws = ET.SubElement(parent, "worksheet", name="UK Regional Map")
    _add_title(ws, "GB Regional Carbon Map (Live gCO₂/kWh)", "14 DNO regions — emerald = clean wind, red = fossil/import heavy")
    tbl = ET.SubElement(ws, "table")
    view = ET.SubElement(tbl, "view")
    dss = ET.SubElement(view, "datasources")
    ET.SubElement(dss, "datasource", caption="UK Regional Carbon", name="federated.regions")
    deps = ET.SubElement(view, "datasource-dependencies", datasource="federated.regions")

    _add_col_dep(deps, "region_name", "Region", "string", "dimension", "nominal")
    _add_col_dep(deps, "latitude", "Latitude", "real", "measure", "quantitative")
    _add_col_dep(deps, "longitude", "Longitude", "real", "measure", "quantitative")
    _add_col_dep(deps, "intensity_g_kwh", "Carbon Intensity (g/kWh)", "real", "measure", "quantitative")

    _add_col_inst(deps, "region_name", "None", "[none:region_name:nk]", "nominal")
    _add_col_inst(deps, "latitude", "Avg", "[avg:latitude:qk]", "quantitative")
    _add_col_inst(deps, "longitude", "Avg", "[avg:longitude:qk]", "quantitative")
    _add_col_inst(deps, "intensity_g_kwh", "Avg", "[avg:intensity_g_kwh:qk]", "quantitative")
    ET.SubElement(view, "aggregation", value="true")

    style = ET.SubElement(tbl, "style")
    sr = ET.SubElement(style, "style-rule", element="mark")
    ET.SubElement(
        sr,
        "encoding",
        attr="color",
        field="[federated.regions].[avg:intensity_g_kwh:qk]",
        palette="red_green_diverging_10_0",
        reverse="true",
        type="interpolated",
    )

    panes = ET.SubElement(tbl, "panes")
    pane = ET.SubElement(panes, "pane")
    ET.SubElement(ET.SubElement(pane, "view"), "breakdown", value="auto")
    ET.SubElement(pane, "mark", {"class": "Circle"})
    enc = ET.SubElement(pane, "encodings")
    ET.SubElement(enc, "lod", column="[federated.regions].[none:region_name:nk]")
    ET.SubElement(enc, "color", column="[federated.regions].[avg:intensity_g_kwh:qk]")
    ET.SubElement(enc, "size", column="[federated.regions].[avg:intensity_g_kwh:qk]")
    ET.SubElement(enc, "text", column="[federated.regions].[none:region_name:nk]")

    ET.SubElement(tbl, "rows").text = "[federated.regions].[avg:latitude:qk]"
    ET.SubElement(tbl, "cols").text = "[federated.regions].[avg:longitude:qk]"


def _build_dashboard(parent: ET.Element) -> None:
    dash = ET.SubElement(parent, "dashboard", name="UK Live Grid & Wasted Energy")
    ET.SubElement(dash, "size", maxheight="940", maxwidth="1440", minheight="940", minwidth="1440")
    zones = ET.SubElement(dash, "zones")
    root_zone = ET.SubElement(zones, "zone", h="100000", id="1", type="layout-basic", w="100000", x="0", y="0")
    vbox = ET.SubElement(root_zone, "zone", h="98000", id="2", param="vert", type="layout-flow", w="98400", x="800", y="1000")

    # Row 1: Current Hour KPI Banner (top 18%)
    ET.SubElement(vbox, "zone", h="18000", id="3", name="Current Hour KPIs", w="98400", x="800", y="1000")

    # Row 2: Fuel Mix (left 48%) + 24h Grid vs Wasted Wind (right 52%) (middle 44%)
    row2 = ET.SubElement(vbox, "zone", h="44000", id="4", param="horz", type="layout-flow", w="98400", x="800", y="19000")
    ET.SubElement(row2, "zone", h="44000", id="5", name="Current Hour Fuel Mix", w="46000", x="800", y="19000")
    ET.SubElement(row2, "zone", h="44000", id="6", name="24h Grid vs Wasted Wind", w="52400", x="46800", y="19000")

    # Row 3: Wasted Wind by Farm (left 48%) + Filter + Regional Carbon (right 42%) (bottom 36%)
    row3 = ET.SubElement(vbox, "zone", h="36000", id="7", param="horz", type="layout-flow", w="98400", x="800", y="63000")
    ET.SubElement(row3, "zone", h="36000", id="8", name="Wasted Wind by Farm", w="46000", x="800", y="63000")
    ET.SubElement(
        row3,
        "zone",
        h="36000",
        id="9",
        mode="checkdropdown",
        name="Wasted Wind by Farm",
        param="[federated.farms].[none:is_latest_hour:nk]",
        type="filter",
        w="12000",
        x="46800",
        y="63000",
    )
    ET.SubElement(row3, "zone", h="36000", id="10", name="UK Regional Carbon", w="40400", x="58800", y="63000")


def build_workbook_xml(data_dir_attr: str = "../data") -> ET.ElementTree:
    wb = ET.Element(
        "workbook",
        {
            "source-build": "2024.1.0 (20241.24.0312.0340)",
            "source-platform": "win",
            "version": "18.1",
            "xmlns:user": "http://www.tableausoftware.com/xml/user",
        },
    )
    prefs = ET.SubElement(wb, "preferences")
    ET.SubElement(prefs, "preference", name="ui.encoding.shelf.height", value="24")
    ET.SubElement(prefs, "preference", name="ui.shelf.height", value="26")

    dss = ET.SubElement(wb, "datasources")
    for spec in DATASOURCES_SPEC:
        _add_datasource(dss, spec, data_dir_attr=data_dir_attr)

    wss = ET.SubElement(wb, "worksheets")
    _build_kpi_sheet(wss)
    _build_fuel_mix_sheet(wss)
    _build_timeseries_sheet(wss)
    _build_wasted_farms_sheet(wss)
    _build_regional_bars_sheet(wss)
    _build_regional_map_sheet(wss)

    dashes = ET.SubElement(wb, "dashboards")
    _build_dashboard(dashes)

    windows = ET.SubElement(wb, "windows", {"source-height": "30"})
    for ws_name in [
        "Current Hour KPIs",
        "Current Hour Fuel Mix",
        "24h Grid vs Wasted Wind",
        "Wasted Wind by Farm",
        "UK Regional Carbon",
        "UK Regional Map",
    ]:
        win = ET.SubElement(windows, "window", {"class": "worksheet", "name": ws_name})
        ET.SubElement(win, "cards")
    dwin = ET.SubElement(windows, "window", {"class": "dashboard", "maximized": "true", "name": "UK Live Grid & Wasted Energy"})
    vps = ET.SubElement(dwin, "viewpoints")
    for vp_name in [
        "Current Hour KPIs",
        "Current Hour Fuel Mix",
        "24h Grid vs Wasted Wind",
        "Wasted Wind by Farm",
        "UK Regional Carbon",
    ]:
        vp = ET.SubElement(vps, "viewpoint", name=vp_name)
        ET.SubElement(vp, "zoom", type="entire-view")
    ET.SubElement(dwin, "active", id="-1")
    ET.SubElement(dwin, "device-preview")

    ET.indent(wb, space="  ")
    return ET.ElementTree(wb)


def write_twb_and_twbx(build_twbx: bool = True) -> tuple[Path, Path | None]:
    TABLEAU_DIR.mkdir(parents=True, exist_ok=True)
    twb_path = TABLEAU_DIR / "UK_Live_Grid_Dashboard.twb"
    tree = build_workbook_xml(data_dir_attr="../data")
    tree.write(twb_path, encoding="utf-8", xml_declaration=True)
    print(f"[ok] Wrote Tableau workbook: {twb_path}")

    twbx_path: Path | None = None
    if build_twbx:
        twbx_path = TABLEAU_DIR / "UK_Live_Grid_Dashboard.twbx"
        pkg_tree = build_workbook_xml(data_dir_attr="Data")
        pkg_xml = ET.tostring(pkg_tree.getroot(), encoding="utf-8", xml_declaration=True)
        with zipfile.ZipFile(twbx_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("UK_Live_Grid_Dashboard.twb", pkg_xml)
            for spec in DATASOURCES_SPEC:
                csv_file = DATA_DIR / spec["filename"]
                if csv_file.exists():
                    zf.write(csv_file, arcname=f"Data/{spec['filename']}")
        print(f"[ok] Wrote packaged Tableau workbook: {twbx_path}")

    return twb_path, twbx_path


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Build UK Live Grid Tableau Public workbooks (.twb & .twbx)")
    parser.add_argument("--no-twbx", action="store_true", help="Skip generating packaged .twbx")
    args = parser.parse_args()
    write_twb_and_twbx(build_twbx=not args.no_twbx)
