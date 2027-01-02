(() => {
  "use strict";

  const FUEL_COLORS = {
    WIND: "#1F6A43",
    SOLAR: "#D4A024",
    HYDRO: "#3B8B6F",
    NUCLEAR: "#2F6585",
    BIOMASS: "#6C8B58",
    IMPORTS: "#C67D2E",
    GAS: "#B84234",
    OTHER: "#74827A",
  };

  const STORAGE_POSTCODE_KEY = "uk_live_grid_postcode";

  let state = {
    data: null,
    chartRange: "24h",
    chartMode: "carbon",
    farmsMode: "24h",
    farmQuery: "",
    selectedRegion: "London",
    savedPostcode: "",
  };

  function getSavedPostcode() {
    try {
      return (window.localStorage.getItem(STORAGE_POSTCODE_KEY) || "").trim().toUpperCase();
    } catch {
      return "";
    }
  }

  function setSavedPostcode(outcode) {
    state.savedPostcode = outcode || "";
    try {
      if (outcode) {
        window.localStorage.setItem(STORAGE_POSTCODE_KEY, outcode);
      } else {
        window.localStorage.removeItem(STORAGE_POSTCODE_KEY);
      }
    } catch {
      // Ignore storage errors in private browsing modes
    }
  }

  const $ = (id) => document.getElementById(id);

  const fmtInt = (n) => (n == null || Number.isNaN(Number(n)) ? "—" : Math.round(Number(n)).toLocaleString("en-GB"));
  const fmt1 = (n) => (n == null || Number.isNaN(Number(n)) ? "—" : Number(n).toFixed(1));
  const fmtGBP = (n) => {
    if (n == null || Number.isNaN(Number(n))) return "—";
    const val = Number(n);
    if (Math.abs(val) >= 1_000_000) return `£${(val / 1_000_000).toFixed(2)}m`;
    if (Math.abs(val) >= 10_000) return `£${(val / 1_000).toFixed(1)}k`;
    return `£${Math.round(val).toLocaleString("en-GB")}`;
  };
  const fmtHomes = (n) => {
    if (!n) return "0";
    if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`;
    if (n >= 1_000) return `${Math.round(n / 1_000).toLocaleString("en-GB")}k`;
    return String(n);
  };

  function bandClass(band) {
    const b = String(band || "").toLowerCase();
    if (b === "optimal" || b === "very low" || b === "low") return "badge-optimal";
    if (b === "moderate") return "badge-moderate";
    return "badge-high";
  }

  function intensityBand(g) {
    if (g == null) return "Unknown";
    if (g <= 75) return "Optimal";
    if (g <= 140) return "Moderate";
    return "High";
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function renderKPIs(d) {
    const k = d.kpis;
    const s = (d.yesterday_vs_today && d.yesterday_vs_today.same_hour) || {};
    $("updatedLabel").textContent = `Updated ${d.updated_utc.slice(0, 16)} UTC · hourly auto-sync`;

    const setDelta = (elId, text, cls) => {
      const el = $(elId);
      if (!el) return;
      el.textContent = text;
      el.className = `kpi-delta${cls ? ` ${cls}` : ""}`;
    };

    // 1. GB Carbon + same hour yesterday
    $("gbVal").textContent = k.gb_g_kwh != null ? Math.round(k.gb_g_kwh) : "—";
    const gbB = $("gbBand");
    gbB.textContent = k.gb_band || "—";
    gbB.className = `badge ${bandClass(k.gb_band)}`;
    if (s.g_yesterday != null && s.g_diff != null) {
      const sign = s.g_diff > 0 ? "+" : "";
      const pct = s.g_pct != null ? ` (${s.g_pct > 0 ? "+" : ""}${Math.round(s.g_pct)}%)` : "";
      setDelta("gbYday", `Yday: ${Math.round(s.g_yesterday)} g · ${sign}${Math.round(s.g_diff)} g${pct}`, s.g_diff <= 0 ? "good" : "bad");
    } else {
      setDelta("gbYday", "Same hr yday —", "");
    }
    const minMax = k.gb_24h_min != null && k.gb_24h_max != null ? `${Math.round(k.gb_24h_min)}–${Math.round(k.gb_24h_max)} g` : "—";
    $("gbFoot").textContent = `24h range ${minMax}`;

    // 2. London Carbon + same hour yesterday
    $("lonVal").textContent = k.london_g_kwh != null ? Math.round(k.london_g_kwh) : "—";
    const lonB = $("lonBand");
    lonB.textContent = k.london_band || "—";
    lonB.className = `badge ${bandClass(k.london_band)}`;
    if (k.london_yday_g_kwh != null && k.london_diff_g != null) {
      const sign = k.london_diff_g > 0 ? "+" : "";
      const pct = k.london_diff_pct != null ? ` (${k.london_diff_pct > 0 ? "+" : ""}${Math.round(k.london_diff_pct)}%)` : "";
      setDelta("lonYday", `Yday: ${Math.round(k.london_yday_g_kwh)} g · ${sign}${Math.round(k.london_diff_g)} g${pct}`, k.london_diff_g <= 0 ? "good" : "bad");
    } else {
      setDelta("lonYday", "Same hr yday —", "");
    }
    const best = d.forecast_24h && d.forecast_24h.best_window;
    $("lonFoot").textContent = best
      ? `Next 24h best: ${Math.round(best.intensity_g_kwh)} g (${best.short_time} UTC)`
      : "UKPN London regional grid";

    // 3. Power & Clean + same hour yesterday
    $("totalGw").textContent = fmt1(k.total_gw);
    $("cleanPct").textContent = `${fmt1(k.clean_share_pct)}% Clean`;
    if (k.total_yday_gw != null && k.total_diff_gw != null) {
      const sign = k.total_diff_gw > 0 ? "+" : "";
      const pct = k.total_diff_pct != null ? ` (${k.total_diff_pct > 0 ? "+" : ""}${Math.round(k.total_diff_pct)}%)` : "";
      setDelta("powerYday", `Yday: ${fmt1(k.total_yday_gw)} GW · ${sign}${fmt1(k.total_diff_gw)} GW${pct}`, "");
    } else {
      setDelta("powerYday", "Same hr yday —", "");
    }
    $("powerFoot").textContent = `Wind ${fmt1(k.wind_gw)} GW · ${Number(k.frequency_hz || 50).toFixed(2)} Hz`;

    // 4. Wasted Wind + same hour yesterday
    $("wastedMwh").textContent = fmtInt(k.wasted_hour_mwh);
    $("wastedCost").textContent = fmtGBP(k.wasted_hour_paid_gbp);
    if (k.wasted_hour_yday_mwh != null && k.wasted_hour_diff_mwh != null) {
      const sign = k.wasted_hour_diff_mwh > 0 ? "+" : "";
      setDelta("wastedYday", `Yday: ${fmtInt(k.wasted_hour_yday_mwh)} MWh · ${sign}${fmtInt(k.wasted_hour_diff_mwh)} MWh`, k.wasted_hour_diff_mwh <= 0 ? "good" : "bad");
    } else {
      setDelta("wastedYday", "Same hr yday —", "");
    }
    $("wastedFoot").textContent = `24h: ${fmtInt(k.wasted_24h_mwh)} MWh (${fmtGBP(k.wasted_24h_paid_gbp)})`;
  }

  function renderFuelMix(d) {
    $("fuelWindow").textContent = `${d.generation_window_utc} · incl. embedded wind & solar`;
    $("fuelTotalChip").textContent = `${fmt1(d.kpis.total_gw)} GW`;

    const maxGw = Math.max(...d.fuel_mix.map((f) => f.gw), 1);
    $("fuelList").innerHTML = d.fuel_mix
      .map((f) => {
        const pctWidth = Math.max(f.gw > 0 ? 2 : 0, (f.gw / maxGw) * 100);
        const col = FUEL_COLORS[f.code] || "#74827A";
        const noteHtml = f.code === "WIND" && f.note ? ` <span class="bar-note">(${escapeHtml(f.note)})</span>` : "";
        return `
          <div class="bar-row">
            <div class="bar-row-head">
              <span class="bar-name">${escapeHtml(f.name)}${noteHtml}</span>
              <span class="bar-val">${fmt1(f.gw)} GW <span class="sub">(${fmt1(f.share_pct)}%)</span></span>
            </div>
            <div class="track"><div class="fill" style="width:${pctWidth.toFixed(1)}%;background:${col}"></div></div>
          </div>`;
      })
      .join("");

    const ic = d.interconnectors || [];
    $("interconnectorSummary").textContent = `Subsea interconnectors (${ic.length} active cables · net ${fmt1(d.kpis.imports_net_gw ?? ic.reduce((a, b) => a + b.gw, 0))} GW)`;
    $("interconnectorList").innerHTML = ic
      .map(
        (c) => `
        <div class="mini-pill">
          <span>${escapeHtml(c.name)}</span>
          <strong>${c.gw >= 0 ? "+" : ""}${fmt1(c.gw)} GW</strong>
        </div>`
      )
      .join("");
  }

  function renderSameHourStrip(d) {
    const el = $("ydayStrip");
    const cmp = d.yesterday_vs_today;
    if (!el || !cmp || !cmp.same_hour) {
      if (el) el.innerHTML = "";
      return;
    }
    const s = cmp.same_hour;

    const gDiffStr =
      s.g_diff != null
        ? `${s.g_diff > 0 ? "+" : ""}${Math.round(s.g_diff)} g${s.g_pct != null ? ` (${s.g_pct > 0 ? "+" : ""}${Math.round(s.g_pct)}%)` : ""}`
        : "—";
    const gCls = s.g_diff == null ? "" : s.g_diff <= 0 ? "good" : "bad";

    const wDiffStr =
      s.wind_diff_gw != null
        ? `${s.wind_diff_gw > 0 ? "+" : ""}${fmt1(s.wind_diff_gw)} GW${s.wind_pct != null ? ` (${s.wind_pct > 0 ? "+" : ""}${Math.round(s.wind_pct)}%)` : ""}`
        : "—";
    const wCls = s.wind_diff_gw == null ? "" : s.wind_diff_gw >= 0 ? "good" : "bad";

    const cwDiffStr =
      s.wasted_diff_mwh != null
        ? `${s.wasted_diff_mwh > 0 ? "+" : ""}${fmtInt(s.wasted_diff_mwh)} MWh`
        : "—";
    const cwCls = s.wasted_diff_mwh == null ? "" : s.wasted_diff_mwh <= 0 ? "good" : "bad";

    el.innerHTML = `
      <div class="yday-label">
        <span>Today vs Yesterday · Same Hour (${escapeHtml(cmp.current_hour_label)})</span>
        <span>${escapeHtml(cmp.today_label)} vs ${escapeHtml(cmp.yesterday_label)}</span>
      </div>
      <div class="yday-grid">
        <div class="yday-box">
          <span class="k">Carbon</span>
          <span class="v">${s.g_today != null ? `${Math.round(s.g_today)} g` : "—"}</span>
          <span class="d ${gCls}">${gDiffStr} vs ${s.g_yesterday != null ? `${Math.round(s.g_yesterday)} g` : "—"}</span>
        </div>
        <div class="yday-box">
          <span class="k">Wind</span>
          <span class="v">${s.wind_today_gw != null ? `${fmt1(s.wind_today_gw)} GW` : "—"}</span>
          <span class="d ${wCls}">${wDiffStr} vs ${s.wind_yesterday_gw != null ? `${fmt1(s.wind_yesterday_gw)} GW` : "—"}</span>
        </div>
        <div class="yday-box">
          <span class="k">Wasted (${escapeHtml(cmp.wasted_hour_label || cmp.current_hour_label)})</span>
          <span class="v">${s.wasted_today_mwh != null ? `${fmtInt(s.wasted_today_mwh)} MWh` : "—"}</span>
          <span class="d ${cwCls}">${cwDiffStr} vs ${s.wasted_yesterday_mwh != null ? `${fmtInt(s.wasted_yesterday_mwh)} MWh` : "—"}</span>
        </div>
      </div>`;
  }

  function render24hChart(d) {
    const svg = $("liveChart");
    const tip = $("chartTooltip");
    const mode = state.chartMode;
    const range = state.chartRange;

    renderSameHourStrip(d);

    // Forecast strip (Next 24h Best vs Peak)
    const fc = d.forecast_24h || {};
    if (fc.best_window && fc.peak_window) {
      $("forecastStrip").innerHTML = `
        <div class="fc-box clean">
          <span class="k">Next 24h Cleanest Window</span>
          <span class="v">${Math.round(fc.best_window.intensity_g_kwh)} g/kWh · ${escapeHtml(fc.best_window.label)}</span>
        </div>
        <div class="fc-box peak">
          <span class="k">Next 24h Peak to Avoid</span>
          <span class="v">${Math.round(fc.peak_window.intensity_g_kwh)} g/kWh · ${escapeHtml(fc.peak_window.label)}</span>
        </div>`;
    } else {
      $("forecastStrip").innerHTML = "";
    }

    const W = 600;
    const H = 220;
    const pad = { top: 18, right: 14, bottom: 28, left: 42 };
    const iw = W - pad.left - pad.right;
    const ih = H - pad.top - pad.bottom;

    // MODE A: Yesterday vs Today (00:00..23:00 UTC overlay)
    if (range === "vs_yday") {
      const cmp = d.yesterday_vs_today;
      const hrs = (cmp && cmp.hourly) || [];
      if (!hrs.length) return;

      const mCfg = {
        carbon: {
          title: "Carbon intensity (gCO₂/kWh) · Same-hour comparison",
          seriesLabel: "Carbon (g/kWh)",
          tVal: (p) => p.today_g,
          yVal: (p) => p.yday_g,
          color: "#1F6A43",
          unit: "g/kWh",
          fmt: (v) => `${Math.round(v)} g`,
        },
        wind: {
          title: "Transmission wind (GW) · Same-hour comparison",
          seriesLabel: "Wind (GW)",
          tVal: (p) => p.today_wind_gw,
          yVal: (p) => p.yday_wind_gw,
          color: "#2F6585",
          unit: "GW",
          fmt: (v) => `${fmt1(v)} GW`,
        },
        wasted: {
          title: "Curtailed wind (MWh/hr) · Same-hour comparison",
          seriesLabel: "Wasted Wind (MWh/hr)",
          tVal: (p) => p.today_wasted_mwh,
          yVal: (p) => p.yday_wasted_mwh,
          color: "#B84234",
          unit: "MWh",
          fmt: (v) => `${fmtInt(v)} MWh`,
        },
      }[mode];

      $("chartSubtitle").textContent = mCfg.title;
      const leg = $("chartLegend");
      if (leg) {
        leg.innerHTML = `
          <span class="legend-item"><i class="leg-line" style="border-top-color:${mCfg.color}"></i>Today (${escapeHtml(cmp.today_label)})</span>
          <span class="legend-item"><i class="leg-line dashed"></i>Yesterday (${escapeHtml(cmp.yesterday_label)})</span>
          <span class="legend-meta">UTC 00:00–23:00</span>`;
      }

      const allVals = [];
      hrs.forEach((p) => {
        const tv = mCfg.tVal(p);
        const yv = mCfg.yVal(p);
        if (tv != null) allVals.push(Number(tv));
        if (yv != null) allVals.push(Number(yv));
      });
      const rawMax = allVals.length ? Math.max(...allVals) : 10;
      const rawMin = mode === "wasted" ? 0 : allVals.length ? Math.min(...allVals) : 0;
      const yMax = Math.max(rawMax * 1.15, mode === "wasted" ? 100 : 20);
      const yMin = mode === "wasted" ? 0 : Math.max(0, Math.floor(rawMin * 0.85));

      const xAt = (i) => pad.left + (i / Math.max(1, hrs.length - 1)) * iw;
      const yAt = (v) => pad.top + ih - ((v - yMin) / Math.max(1e-6, yMax - yMin)) * ih;

      let html = "";
      [yMin, (yMin + yMax) / 2, yMax].forEach((tv) => {
        const y = yAt(tv);
        const lbl = tv >= 1000 ? `${(tv / 1000).toFixed(1)}k` : Math.round(tv);
        html += `<line x1="${pad.left}" y1="${y.toFixed(1)}" x2="${W - pad.right}" y2="${y.toFixed(1)}" stroke="#E6ECE2" stroke-dasharray="3 3" />`;
        html += `<text x="${pad.left - 8}" y="${(y + 4).toFixed(1)}" text-anchor="end" font-size="10.5" fill="#68786E">${lbl}</text>`;
      });

      [0, 6, 12, 18, 23].forEach((idx) => {
        if (hrs[idx]) {
          html += `<text x="${xAt(idx).toFixed(1)}" y="${H - 7}" text-anchor="middle" font-size="10.5" fill="#68786E">${hrs[idx].hhmm}</text>`;
        }
      });

      // Yesterday dashed line (full 00:00..23:00)
      const yCoords = [];
      hrs.forEach((p, i) => {
        const v = mCfg.yVal(p);
        if (v != null) yCoords.push([xAt(i), yAt(v)]);
      });
      if (yCoords.length > 1) {
        const yPath = yCoords.map((c, idx) => `${idx === 0 ? "M" : "L"}${c[0].toFixed(1)},${c[1].toFixed(1)}`).join(" ");
        html += `<path d="${yPath}" fill="none" stroke="#8C9B91" stroke-width="2" stroke-dasharray="5 4" stroke-linejoin="round" />`;
      }

      // Today solid line (00:00 up to current hour)
      const tCoords = [];
      hrs.forEach((p, i) => {
        const v = mCfg.tVal(p);
        if (v != null) tCoords.push([xAt(i), yAt(v)]);
      });
      if (tCoords.length > 1) {
        const tPath = tCoords.map((c, idx) => `${idx === 0 ? "M" : "L"}${c[0].toFixed(1)},${c[1].toFixed(1)}`).join(" ");
        html += `<path d="${tPath}" fill="none" stroke="${mCfg.color}" stroke-width="2.6" stroke-linejoin="round" stroke-linecap="round" />`;
      }
      if (tCoords.length >= 1) {
        const last = tCoords[tCoords.length - 1];
        html += `<circle cx="${last[0].toFixed(1)}" cy="${last[1].toFixed(1)}" r="4.5" fill="${mCfg.color}" stroke="#ffffff" stroke-width="2" />`;
      }

      html += `<line id="chartGuide" x1="0" y1="${pad.top}" x2="0" y2="${pad.top + ih}" stroke="#19241D" stroke-opacity="0.25" stroke-dasharray="3 3" visibility="hidden" />`;
      svg.innerHTML = html;

      const showAtClientX = (clientX) => {
        const rect = svg.getBoundingClientRect();
        const relX = ((clientX - rect.left) / rect.width) * W;
        const frac = Math.max(0, Math.min(1, (relX - pad.left) / iw));
        const idx = Math.round(frac * (hrs.length - 1));
        const p = hrs[idx];
        const guide = svg.querySelector("#chartGuide");
        if (guide) {
          const gx = xAt(idx).toFixed(1);
          guide.setAttribute("x1", gx);
          guide.setAttribute("x2", gx);
          guide.setAttribute("visibility", "visible");
        }
        const tv = mCfg.tVal(p);
        const yv = mCfg.yVal(p);
        const tStr = tv != null ? mCfg.fmt(tv) : "upcoming";
        const yStr = yv != null ? mCfg.fmt(yv) : "—";
        let deltaStr = "";
        if (tv != null && yv != null) {
          const diff = tv - yv;
          const pct = Math.abs(yv) > 1e-6 ? ` (${diff > 0 ? "+" : ""}${Math.round((diff / yv) * 100)}%)` : "";
          deltaStr = ` · Δ ${diff > 0 ? "+" : ""}${mCfg.fmt(diff)}${pct}`;
        }
        tip.innerHTML = `<strong>${p.hhmm} UTC</strong> · Today: ${tStr} vs Yesterday: ${yStr}${deltaStr}`;
        tip.hidden = false;
      };

      svg.onpointermove = (e) => showAtClientX(e.clientX);
      svg.onpointerdown = (e) => showAtClientX(e.clientX);
      svg.onpointerleave = () => {
        tip.hidden = true;
        const guide = svg.querySelector("#chartGuide");
        if (guide) guide.setAttribute("visibility", "hidden");
      };
      return;
    }

    // MODE B: 24H or 7D continuous trend
    const is7d = range === "7d";
    const pts = is7d ? d.timeseries_7d || [] : d.timeseries_24h || [];
    if (!pts.length) return;

    const cfg = {
      carbon: {
        subtitle: is7d ? "GB carbon intensity (gCO₂/kWh) · past 7 days (hourly)" : "GB carbon intensity (gCO₂/kWh) · past 24h",
        legendLabel: "GB Carbon Intensity (gCO₂/kWh)",
        val: (p) => p.g,
        color: "#1F6A43",
        fill: "rgba(31, 106, 67, 0.14)",
        fmtRange: (lo, hi) => `Range ${Math.round(lo)}–${Math.round(hi)} g/kWh`,
        isBar: false,
      },
      wind: {
        subtitle: is7d ? "Transmission wind output (GW) · past 7 days (hourly)" : "Transmission wind output (GW) · past 24h",
        legendLabel: "Transmission Wind (GW)",
        val: (p) => p.wind_gw,
        color: "#2F6585",
        fill: "rgba(47, 101, 133, 0.16)",
        fmtRange: (lo, hi) => `Range ${fmt1(lo)}–${fmt1(hi)} GW`,
        isBar: false,
      },
      wasted: {
        subtitle: is7d
          ? "Curtailed wind per hour (MWh) · past 7 days (Elexon BOAV)"
          : `Curtailed wind per 30-min (MWh) · settled to ${d.curtailment_window_utc}`,
        legendLabel: is7d ? "Curtailed Wind (MWh / hr)" : "Curtailed Wind (MWh / 30 min)",
        val: (p) => p.wasted_mwh,
        color: "#B84234",
        fill: "rgba(184, 66, 52, 0.78)",
        fmtRange: (_lo, hi) => `Peak ${fmtInt(hi)} MWh`,
        isBar: true,
      },
    }[mode];

    $("chartSubtitle").textContent = cfg.subtitle;

    const validVals = pts.map(cfg.val).filter((v) => v != null && !Number.isNaN(Number(v)));
    const rawMax = validVals.length ? Math.max(...validVals) : 10;
    const rawMin = cfg.isBar ? 0 : validVals.length ? Math.min(...validVals) : 0;

    const leg = $("chartLegend");
    if (leg) {
      const swatch = cfg.isBar
        ? `<i class="leg-bar" style="background:${cfg.color}"></i>`
        : `<i class="leg-line" style="border-top-color:${cfg.color}"></i>`;
      const rangeStr = validVals.length ? cfg.fmtRange(Math.min(...validVals), rawMax) : "";
      leg.innerHTML = `
        <span class="legend-item">${swatch}${escapeHtml(cfg.legendLabel)}</span>
        <span class="legend-meta">${escapeHtml(rangeStr)}</span>`;
    }
    const yMax = Math.max(rawMax * 1.12, cfg.isBar ? 100 : 20);
    const yMin = cfg.isBar ? 0 : Math.max(0, Math.floor(rawMin * 0.85));

    const xAt = (i) => pad.left + (pts.length > 1 ? (i / (pts.length - 1)) * iw : iw / 2);
    const yAt = (v) => pad.top + ih - ((v - yMin) / Math.max(1e-6, yMax - yMin)) * ih;

    let html = "";
    [yMin, (yMin + yMax) / 2, yMax].forEach((tv) => {
      const y = yAt(tv);
      const lbl = tv >= 1000 ? `${(tv / 1000).toFixed(1)}k` : Math.round(tv);
      html += `<line x1="${pad.left}" y1="${y.toFixed(1)}" x2="${W - pad.right}" y2="${y.toFixed(1)}" stroke="#E6ECE2" stroke-dasharray="3 3" />`;
      html += `<text x="${pad.left - 8}" y="${(y + 4).toFixed(1)}" text-anchor="end" font-size="10.5" fill="#68786E">${lbl}</text>`;
    });

    const xCount = 5;
    for (let k = 0; k < xCount; k++) {
      const idx = Math.min(pts.length - 1, Math.round((k / (xCount - 1)) * (pts.length - 1)));
      const x = xAt(idx);
      const lbl = is7d ? pts[idx].day : pts[idx].hhmm;
      html += `<text x="${x.toFixed(1)}" y="${H - 7}" text-anchor="middle" font-size="10.5" fill="#68786E">${escapeHtml(lbl)}</text>`;
    }

    if (cfg.isBar) {
      const barW = Math.max(is7d ? 2.2 : 4, (iw / pts.length) * (is7d ? 0.78 : 0.68));
      pts.forEach((p, i) => {
        const v = cfg.val(p);
        if (v == null) return;
        const x = xAt(i) - barW / 2;
        const y = yAt(v);
        const bh = Math.max(0, pad.top + ih - y);
        html += `<rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${barW.toFixed(1)}" height="${bh.toFixed(1)}" rx="${is7d ? 1 : 2}" fill="${cfg.fill}" />`;
      });
    } else {
      const coords = [];
      pts.forEach((p, i) => {
        const v = cfg.val(p);
        if (v != null) coords.push([xAt(i), yAt(v)]);
      });
      if (coords.length > 1) {
        const linePath = coords.map((c, idx) => `${idx === 0 ? "M" : "L"}${c[0].toFixed(1)},${c[1].toFixed(1)}`).join(" ");
        const areaPath = `${linePath} L${coords[coords.length - 1][0].toFixed(1)},${(pad.top + ih).toFixed(1)} L${coords[0][0].toFixed(1)},${(pad.top + ih).toFixed(1)} Z`;
        html += `<path d="${areaPath}" fill="${cfg.fill}" />`;
        html += `<path d="${linePath}" fill="none" stroke="${cfg.color}" stroke-width="${is7d ? 2 : 2.4}" stroke-linejoin="round" stroke-linecap="round" />`;
        const last = coords[coords.length - 1];
        html += `<circle cx="${last[0].toFixed(1)}" cy="${last[1].toFixed(1)}" r="4.2" fill="${cfg.color}" stroke="#ffffff" stroke-width="2" />`;
      }
    }

    html += `<line id="chartGuide" x1="0" y1="${pad.top}" x2="0" y2="${pad.top + ih}" stroke="#19241D" stroke-opacity="0.25" stroke-dasharray="3 3" visibility="hidden" />`;
    svg.innerHTML = html;

    const showAtClientX = (clientX) => {
      const rect = svg.getBoundingClientRect();
      const relX = ((clientX - rect.left) / rect.width) * W;
      const frac = Math.max(0, Math.min(1, (relX - pad.left) / iw));
      const idx = Math.round(frac * (pts.length - 1));
      const p = pts[idx];
      const guide = svg.querySelector("#chartGuide");
      if (guide) {
        const gx = xAt(idx).toFixed(1);
        guide.setAttribute("x1", gx);
        guide.setAttribute("x2", gx);
        guide.setAttribute("visibility", "visible");
      }
      const when = is7d ? `${p.day} ${p.hhmm} UTC` : `${p.hhmm} UTC`;
      const wastedStr = p.wasted_mwh != null ? `${fmtInt(p.wasted_mwh)} MWh` : "settling…";
      const priceStr = !is7d && p.price != null ? ` · £${fmt1(p.price)}/MWh` : "";
      tip.innerHTML = `<strong>${escapeHtml(when)}</strong> · ${p.g != null ? `${Math.round(p.g)} g/kWh` : "—"} · Wind ${fmt1(p.wind_gw)} GW · Wasted ${wastedStr}${priceStr}`;
      tip.hidden = false;
    };

    svg.onpointermove = (e) => showAtClientX(e.clientX);
    svg.onpointerdown = (e) => showAtClientX(e.clientX);
    svg.onpointerleave = () => {
      tip.hidden = true;
      const guide = svg.querySelector("#chartGuide");
      if (guide) guide.setAttribute("visibility", "hidden");
    };
  }

  function renderWastedFarms(d) {
    const mode = state.farmsMode;
    const allList = (d.wasted_farms && d.wasted_farms[mode]) || [];
    const totalCount = mode === "24h" ? d.wasted_farms.total_24h_count : d.wasted_farms.total_latest_count;
    const q = (state.farmQuery || "").trim().toLowerCase();
    const list = q ? allList.filter((f) => f.name.toLowerCase().includes(q)) : allList;

    $("farmsSubtitle").textContent =
      mode === "24h"
        ? `Past 24h · ${totalCount} UK wind farms curtailed (Elexon BOAV)`
        : `Latest settled hour (${d.curtailment_window_utc}) · ${totalCount} farms`;

    if (!list.length) {
      $("farmsList").innerHTML = q
        ? `<div class="empty-state">No curtailment match for "<strong>${escapeHtml(state.farmQuery.trim())}</strong>" in this window. Smaller local wind farms (&lt;50 MW) plug into regional grids (rolled into Embedded Wind) and are rarely curtailed.</div>`
        : `<div class="empty-state">No wind farms curtailed in this window — grid cables had room for all wind power.</div>`;
    } else {
      const maxMwh = Math.max(...allList.map((f) => f.curtailed_mwh), 1);
      const shown = q ? list : list.slice(0, 8);
      $("farmsList").innerHTML = shown
        .map((f) => {
          const w = Math.max(3, (f.curtailed_mwh / maxMwh) * 100);
          return `
            <div class="bar-row">
              <div class="bar-row-head">
                <span class="bar-name">${escapeHtml(f.name)}</span>
                <span class="bar-val">${fmtInt(f.curtailed_mwh)} MWh <span class="sub">· ${fmtGBP(f.paid_gbp)}</span></span>
              </div>
              <div class="track"><div class="fill" style="width:${w.toFixed(1)}%;background:#B84234"></div></div>
            </div>`;
        })
        .join("");
    }

    const k = d.kpis;
    $("farmsFootnote").textContent =
      mode === "24h"
        ? `24h total: ${fmtInt(k.wasted_24h_mwh)} MWh wasted (${fmtGBP(k.wasted_24h_paid_gbp)} paid to switch turbines off) — enough to power ~${fmtHomes(k.wasted_24h_homes)} UK homes for a day.`
        : `Current settled hour: ${fmtInt(k.wasted_hour_mwh)} MWh wasted (${fmtGBP(k.wasted_hour_paid_gbp)} paid) — enough to power ~${fmtHomes(k.wasted_hour_homes)} UK homes for a day.`;
  }

  function renderLocalMixCard(info) {
    const box = $("localResult");
    if (!info) {
      box.hidden = true;
      return;
    }
    if (info.error) {
      box.hidden = false;
      box.innerHTML = `<div class="local-error">${escapeHtml(info.error)}</div>`;
      return;
    }
    const band = intensityBand(info.g);
    const pills = [
      { label: "Wind", val: info.wind_pct, cls: "wind" },
      { label: "Solar", val: info.solar_pct, cls: "solar" },
      { label: "Nuclear", val: info.nuclear_pct, cls: "" },
      { label: "Gas", val: info.gas_pct, cls: "" },
      { label: "Imports", val: info.imports_pct, cls: "" },
      { label: "Biomass", val: info.biomass_pct, cls: "" },
    ].filter((p) => p.val != null && (p.label === "Wind" || p.label === "Solar" || Number(p.val) > 0));

    box.hidden = false;
    box.innerHTML = `
      <div class="local-head">
        <div>
          <div class="local-title">${escapeHtml(info.title)}</div>
          <div class="local-sub">${escapeHtml(info.subtitle || "")}</div>
        </div>
        <div class="local-head-right">
          <span class="badge ${bandClass(band)}">${Math.round(info.g)} g/kWh · ${band}</span>
          <button class="local-clear" id="clearLocalBtn" type="button" title="Clear selection" aria-label="Clear saved postcode">×</button>
        </div>
      </div>
      <div class="local-mix">
        ${pills.map((p) => `<span class="mix-pill ${p.cls}">${p.label} <strong>${fmt1(p.val)}%</strong></span>`).join("")}
      </div>`;

    const clearBtn = $("clearLocalBtn");
    if (clearBtn) {
      clearBtn.addEventListener("click", () => {
        setSavedPostcode("");
        const inp = $("postcodeInput");
        if (inp) inp.value = "";
        renderLocalMixCard(null);
      });
    }
  }

  function renderRegions(d) {
    const regs = d.regions || [];
    if (!regs.length) return;
    const minG = Math.round(regs[0].g);
    const maxG = Math.round(regs[regs.length - 1].g);
    $("regionSpreadChip").textContent = `${minG} – ${maxG} g/kWh`;

    const denom = Math.max(maxG, 100);
    $("regionList").innerHTML = regs
      .map((r) => {
        const w = Math.max(r.g > 0 ? 3 : 1.5, (r.g / denom) * 100);
        const col = r.g <= 75 ? "#1F6A43" : r.g <= 140 ? "#C67D2E" : "#B84234";
        const isSelected = r.name === state.selectedRegion;
        return `
          <div class="region-row ${isSelected ? "highlight" : ""}" data-region="${escapeHtml(r.name)}" role="button" tabindex="0">
            <span class="region-name">${escapeHtml(r.name)}</span>
            <div class="track"><div class="fill" style="width:${w.toFixed(1)}%;background:${col}"></div></div>
            <span class="region-g">${Math.round(r.g)} g</span>
          </div>`;
      })
      .join("");

    $("regionList").querySelectorAll("[data-region]").forEach((rowEl) => {
      const pick = () => {
        const name = rowEl.dataset.region;
        const reg = regs.find((r) => r.name === name);
        if (!reg) return;
        state.selectedRegion = name;
        renderRegions(d);
        renderLocalMixCard({
          title: reg.name,
          subtitle: `Regional live mix · ${fmt1(reg.clean_pct)}% clean`,
          g: reg.g,
          wind_pct: reg.wind_pct,
          solar_pct: reg.solar_pct,
          nuclear_pct: reg.nuclear_pct,
          gas_pct: reg.gas_pct,
          imports_pct: reg.imports_pct,
          biomass_pct: reg.biomass_pct,
        });
      };
      rowEl.addEventListener("click", pick);
      rowEl.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          pick();
        }
      });
    });
  }

  async function lookupPostcode(rawInput) {
    const cleaned = rawInput.trim().toUpperCase().replace(/\s+/g, "");
    if (!cleaned) {
      renderLocalMixCard(null);
      return;
    }
    // NESO API expects the outward postcode (e.g. CV21 from "CV21 3AA" or "CV21")
    const outcode = cleaned.length > 4 ? cleaned.slice(0, cleaned.length - 3) : cleaned;
    const btn = $("postcodeBtn");
    btn.disabled = true;
    btn.textContent = "…";
    try {
      const res = await fetch(`https://api.carbonintensity.org.uk/regional/postcode/${encodeURIComponent(outcode)}`, {
        cache: "no-store",
      });
      if (!res.ok) throw new Error(`Postcode "${outcode}" not found in GB grid`);
      const json = await res.json();
      const reg = json?.data?.[0];
      const slot = reg?.data?.[0];
      if (!reg || !slot) throw new Error(`No live reading for "${outcode}"`);

      const mix = {};
      (slot.generationmix || []).forEach((m) => {
        mix[String(m.fuel).toLowerCase()] = Number(m.perc || 0);
      });
      const gVal = slot.intensity?.forecast;
      const win = slot.from ? `${slot.from.slice(11, 16)}–${(slot.to || "").slice(11, 16)} UTC` : "live";

      state.selectedRegion = reg.shortname;
      setSavedPostcode(outcode);
      if (state.data) renderRegions(state.data);
      renderLocalMixCard({
        title: `${outcode} · ${reg.shortname}`,
        subtitle: `${reg.dnoregion} · Live ${win} · saved on this device`,
        g: gVal,
        wind_pct: mix.wind ?? 0,
        solar_pct: mix.solar ?? 0,
        nuclear_pct: mix.nuclear ?? 0,
        gas_pct: mix.gas ?? 0,
        imports_pct: mix.imports ?? 0,
        biomass_pct: mix.biomass ?? 0,
      });
    } catch (err) {
      renderLocalMixCard({ error: err.message || "Enter a valid GB outward postcode (e.g. CV21, SW1A, EH1)." });
    } finally {
      btn.disabled = false;
      btn.textContent = "Check";
    }
  }

  function renderAccuracy(d) {
    const acc = d.accuracy || {};
    const ok = acc.status === "Verified";
    const btn = $("verifyBtn");
    btn.classList.toggle("warn", !ok);
    $("verifyLabel").textContent = ok ? "Verified" : "Check Data";

    const x = acc.neso_crosscheck || {};
    $("accuracySummary").textContent =
      `Every hourly GitHub Actions run reconciles Elexon Insights generation + NESO embedded wind + Sheffield solar against NESO's live /generation mix. Generation window: ${d.generation_window_utc} · Settled curtailment window: ${d.curtailment_window_utc} (~15 min Elexon settlement lag).`;

    const checks = [
      { k: "Fuel Share Sum", v: `${fmt1(acc.fuel_share_sum_pct)}%` },
      { k: "Embedded Wind Added", v: `+${fmt1(acc.embedded_wind_gw)} GW` },
      { k: "Gas vs NESO", v: x.gas_delta_pp != null ? `${x.gas_delta_pp >= 0 ? "+" : ""}${x.gas_delta_pp} pp` : "—" },
      { k: "Nuclear vs NESO", v: x.nuclear_delta_pp != null ? `${x.nuclear_delta_pp >= 0 ? "+" : ""}${x.nuclear_delta_pp} pp` : "—" },
    ];
    $("accuracyMetrics").innerHTML = checks
      .map((c) => `<div class="check-item"><span class="k">${c.k}</span><span class="v">${c.v}</span></div>`)
      .join("");

    $("sourcesList").innerHTML = (acc.sources || [])
      .map((s) => `<span class="source-chip"><strong>${escapeHtml(s.name)}:</strong> ${escapeHtml(s.covers)}</span>`)
      .join("");
  }

  // Optional live 30-min top-up straight from NESO's CORS-enabled public API
  // Also syncs the Today vs Yesterday same-time Carbon figure so Top KPI & Vs Yesterday always match 1-to-1
  async function tryLiveNesoTopUp() {
    try {
      const [natRes, lonRes] = await Promise.all([
        fetch("https://api.carbonintensity.org.uk/intensity", { cache: "no-store" }),
        fetch("https://api.carbonintensity.org.uk/regional/regionid/13", { cache: "no-store" }),
      ]);
      if (!natRes.ok || !lonRes.ok) return;
      const nat = await natRes.json();
      const lon = await lonRes.json();

      const natEntry = nat?.data?.[0];
      const liveGb = natEntry?.intensity?.actual ?? natEntry?.intensity?.forecast;
      const liveLon = lon?.data?.[0]?.data?.[0]?.intensity?.forecast;
      if (liveGb != null) {
        state.data.kpis.gb_g_kwh = Number(liveGb);
        state.data.kpis.gb_band = intensityBand(Number(liveGb));
      }
      if (liveLon != null) {
        state.data.kpis.london_g_kwh = Number(liveLon);
        state.data.kpis.london_band = intensityBand(Number(liveLon));
      }

      // Sync Yesterday vs Today Carbon at the exact same live 30-min slot
      if (liveGb != null && natEntry?.from && state.data.yesterday_vs_today) {
        const cmp = state.data.yesterday_vs_today;
        const slotFrom = new Date(natEntry.from);
        if (!Number.isNaN(slotFrom.getTime())) {
          const liveVal = Number(liveGb);
          const hr = slotFrom.getUTCHours();
          cmp.current_hour_label = `${natEntry.from.slice(11, 16)} UTC`;
          cmp.same_hour.g_today = liveVal;

          // Fetch yesterday's exact same 30-min slot for GB & London from NESO
          try {
            const yFrom = new Date(slotFrom.getTime() - 24 * 3600 * 1000);
            const yTo = new Date(yFrom.getTime() + 30 * 60 * 1000);
            const iso = (dt) => dt.toISOString().slice(0, 16) + "Z";
            const [yRes, yLonRes] = await Promise.all([
              fetch(`https://api.carbonintensity.org.uk/intensity/${iso(yFrom)}/${iso(yTo)}`, { cache: "no-store" }),
              fetch(`https://api.carbonintensity.org.uk/regional/intensity/${iso(yFrom)}/${iso(yTo)}/regionid/13`, { cache: "no-store" }),
            ]);
            if (yRes.ok) {
              const yJson = await yRes.json();
              const yEntry = yJson?.data?.[0]?.intensity;
              const yVal = yEntry?.actual ?? yEntry?.forecast;
              if (yVal != null) cmp.same_hour.g_yesterday = Number(yVal);
            }
            if (yLonRes.ok && liveLon != null) {
              const yLonJson = await yLonRes.json();
              const yLonVal = yLonJson?.data?.data?.[0]?.intensity?.forecast;
              if (yLonVal != null) {
                const yl = Number(yLonVal);
                const lDiff = Math.round((Number(liveLon) - yl) * 10) / 10;
                state.data.kpis.london_yday_g_kwh = yl;
                state.data.kpis.london_diff_g = lDiff;
                state.data.kpis.london_diff_pct = Math.abs(yl) > 1e-6 ? Math.round((lDiff / yl) * 1000) / 10 : null;
              }
            }
          } catch {
            // Keep snapshot yesterday value on network hiccup
          }

          if (cmp.same_hour.g_yesterday != null) {
            const diff = Math.round((liveVal - cmp.same_hour.g_yesterday) * 10) / 10;
            cmp.same_hour.g_diff = diff;
            cmp.same_hour.g_pct =
              Math.abs(cmp.same_hour.g_yesterday) > 1e-6
                ? Math.round((diff / cmp.same_hour.g_yesterday) * 1000) / 10
                : null;
          }
          if (cmp.hourly && cmp.hourly[hr]) {
            cmp.hourly[hr].today_g = liveVal;
          }
        }
      }

      renderKPIs(state.data);
      render24hChart(state.data);
      if (natEntry?.from) {
        $("updatedLabel").textContent = `Live carbon ${natEntry.from.slice(11, 16)} UTC · Elexon hourly ${state.data.updated_utc.slice(11, 16)} UTC`;
      }
    } catch {
      // Silently keep the hourly GitHub Actions snapshot when offline
    }
  }

  function wireControls() {
    const drawer = $("accuracyDrawer");
    const btn = $("verifyBtn");
    const toggleDrawer = (forceClose) => {
      const open = forceClose ? false : drawer.hidden;
      drawer.hidden = !open;
      btn.setAttribute("aria-expanded", String(open));
    };
    btn.addEventListener("click", () => toggleDrawer(false));
    $("closeDrawerBtn").addEventListener("click", () => toggleDrawer(true));

    document.querySelectorAll("[data-range]").forEach((el) => {
      el.addEventListener("click", () => {
        state.chartRange = el.dataset.range;
        document.querySelectorAll("[data-range]").forEach((b) => {
          const active = b === el;
          b.classList.toggle("active", active);
          b.setAttribute("aria-selected", String(active));
        });
        if (state.data) render24hChart(state.data);
      });
    });

    document.querySelectorAll("[data-mode]").forEach((el) => {
      el.addEventListener("click", () => {
        state.chartMode = el.dataset.mode;
        document.querySelectorAll("[data-mode]").forEach((b) => {
          const active = b === el;
          b.classList.toggle("active", active);
          b.setAttribute("aria-selected", String(active));
        });
        if (state.data) render24hChart(state.data);
      });
    });

    document.querySelectorAll("[data-farms]").forEach((el) => {
      el.addEventListener("click", () => {
        state.farmsMode = el.dataset.farms;
        document.querySelectorAll("[data-farms]").forEach((b) => {
          const active = b === el;
          b.classList.toggle("active", active);
          b.setAttribute("aria-selected", String(active));
        });
        if (state.data) renderWastedFarms(state.data);
      });
    });

    const farmInput = $("farmSearchInput");
    if (farmInput) {
      farmInput.addEventListener("input", (e) => {
        state.farmQuery = e.target.value || "";
        if (state.data) renderWastedFarms(state.data);
      });
    }

    const pcForm = $("postcodeForm");
    if (pcForm) {
      pcForm.addEventListener("submit", (e) => {
        e.preventDefault();
        lookupPostcode($("postcodeInput").value || "");
      });
    }

    const refreshBtn = $("refreshBtn");
    if (refreshBtn) {
      refreshBtn.addEventListener("click", () => refreshAll(true));
    }
  }

  async function refreshAll(isManual) {
    const refreshBtn = $("refreshBtn");
    if (refreshBtn && isManual) {
      refreshBtn.disabled = true;
      refreshBtn.classList.add("spinning");
    }
    try {
      const res = await fetch(`data/dashboard.json?v=${Date.now()}`, { cache: "no-store" });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      state.data = await res.json();
      $("errorBanner").hidden = true;
      renderKPIs(state.data);
      renderFuelMix(state.data);
      render24hChart(state.data);
      renderWastedFarms(state.data);
      renderRegions(state.data);
      renderAccuracy(state.data);

      const tasks = [tryLiveNesoTopUp()];
      const saved = getSavedPostcode();
      if (saved) {
        const inp = $("postcodeInput");
        if (inp && !inp.value) inp.value = saved;
        tasks.push(lookupPostcode(saved));
      }
      await Promise.all(tasks);
    } catch (err) {
      const banner = $("errorBanner");
      banner.hidden = false;
      banner.textContent = `Could not load data/dashboard.json (${err.message}). If opening locally, serve this folder with "python -m http.server 8000".`;
    } finally {
      if (refreshBtn) {
        refreshBtn.disabled = false;
        refreshBtn.classList.remove("spinning");
      }
    }
  }

  async function init() {
    wireControls();
    await refreshAll(false);
  }

  document.addEventListener("DOMContentLoaded", init);
})();
