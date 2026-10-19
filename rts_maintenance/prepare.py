"""Convert pinned RTS-GMLC sources into explicitly simplified DC-dispatch inputs."""
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

from .io import digest, read_csv, write_csv, write_json, write_npz
from .source import verify

PROFILE_PATHS = {
    "WIND": "WIND/DAY_AHEAD_wind.csv",
    "PV": "PV/DAY_AHEAD_pv.csv",
    "RTPV": "RTPV/DAY_AHEAD_rtpv.csv",
    "HYDRO": "Hydro/DAY_AHEAD_hydro.csv",
    "CSP": "CSP/DAY_AHEAD_Natural_Inflow.csv",
}


def timestamp(row):
    period = int(row["Period"])
    if not 1 <= period <= 24:
        raise ValueError(f"Invalid hourly Period: {period}")
    return datetime(int(row["Year"]), int(row["Month"]), int(row["Day"])) + timedelta(hours=period - 1)


def full_load_heat_rate(row):
    """Integrate source heat segments to Pmax; return BTU/kWh at full load."""
    previous = float(row["Output_pct_0"])
    if not 0 < previous <= 1:
        raise ValueError(f"Invalid first heat-curve point: {row['GEN UID']}")
    value = previous * float(row["HR_avg_0"])
    for k in range(1, 5):
        point = row.get(f"Output_pct_{k}", "NA")
        if point in ("NA", "", None):
            continue
        point = float(point)
        if not previous <= point <= 1:
            raise ValueError(f"Nonmonotonic heat curve: {row['GEN UID']}")
        value += (point - previous) * float(row[f"HR_incr_{k}"])
        previous = point
    if not np.isclose(previous, 1):
        raise ValueError(f"Heat curve does not end at Pmax: {row['GEN UID']}")
    return value


def representatives(net_load):
    """Actual min/median/max hours; nearest-net-load assignment supplies weights."""
    if len(net_load) != 8736 or not np.isfinite(net_load).all():
        raise ValueError("Expected 52 complete weeks of finite hourly net load")
    rows, assignments = [], []
    for week in range(52):
        ids = np.arange(week * 168, (week + 1) * 168)
        ranked = sorted(ids.tolist(), key=lambda h: (net_load[h], h))
        selected = [ranked[0], ranked[83], ranked[-1]]
        labels = ["minimum_net_load", "median_net_load", "peak_net_load"]
        choices = np.abs(net_load[ids, None] - net_load[selected][None, :]).argmin(axis=1)
        # Even when net loads tie, each distinct representative owns its actual hour.
        for k, hour in enumerate(selected):
            choices[hour - week * 168] = k
        for k, hour in enumerate(selected):
            rows.append({"week": week + 1, "role": labels[k], "hour_index": hour,
                         "weight_hours": int((choices == k).sum()), "net_load_mw": float(net_load[hour])})
        assignments.extend({"hour_index": int(hour), "representative_hour_index": selected[int(choice)]}
                           for hour, choice in zip(ids, choices))
    return rows, assignments


def prepare(raw_dir="data/raw", output="data/processed", lock_path="configs/source_lock.json"):
    lock = verify(raw_dir, lock_path)
    root = Path(raw_dir) / "RTS_Data"
    out = Path(output)
    out.mkdir(parents=True, exist_ok=True)
    buses = read_csv(root / "SourceData/bus.csv")
    branches = read_csv(root / "SourceData/branch.csv")
    generators = read_csv(root / "SourceData/gen.csv")
    if (len(buses), len(branches), len(generators)) != (73, 120, 158):
        raise ValueError("Unexpected source dimensions")
    if len({r['Bus ID'] for r in buses}) != len(buses) or len({r['GEN UID'] for r in generators}) != len(generators):
        raise ValueError("Duplicate bus or generator IDs")
    bus_map = {r["Bus ID"]: i for i, r in enumerate(buses)}
    area_totals = {area: sum(float(b["MW Load"]) for b in buses if b["Area"] == area)
                   for area in {b["Area"] for b in buses}}
    bus_rows = [{"bus_index": i, "bus_id": b["Bus ID"], "area": int(b["Area"]),
                 "base_load_mw": float(b["MW Load"]),
                 "area_load_share": float(b["MW Load"]) / area_totals[b["Area"]]}
                for i, b in enumerate(buses)]
    branch_rows = []
    for i, b in enumerate(branches):
        ratio = float(b["Tr Ratio"]) or 1.0
        reactance = float(b["X"])
        if reactance <= 0 or ratio <= 0:
            raise ValueError(f"Invalid branch electrical parameters: {b['UID']}")
        o, r = bus_map[b["From Bus"]], bus_map[b["To Bus"]]
        branch_rows.append({"branch_index": i, "branch_id": b["UID"],
                            "from_bus": b["From Bus"], "to_bus": b["To Bus"],
                            "from_index": o, "to_index": r,
                            "from_area": int(buses[o]["Area"]), "to_area": int(buses[r]["Area"]),
                            "x_pu": reactance, "tap_ratio": ratio,
                            "b_mw_per_rad": 100.0 / (reactance * ratio),
                            "rating_mw": float(b["Cont Rating"]),
                            "is_transformer": int(float(b["Tr Ratio"]) != 0)})
    load_rows = read_csv(root / "timeseries_data_files/Load/DAY_AHEAD_regional_Load.csv")
    times = [timestamp(r) for r in load_rows]
    expected = [datetime(2020, 1, 1) + timedelta(hours=h) for h in range(8784)]
    if times != expected:
        raise ValueError("Load timestamps are missing, duplicated or not ordered hourly")
    profiles = {}
    for typ, name in PROFILE_PATHS.items():
        rows = read_csv(root / "timeseries_data_files" / name)
        if [timestamp(r) for r in rows] != times:
            raise ValueError(f"Misaligned timestamps: {name}")
        profiles[typ] = rows
    demand = np.column_stack([np.array([float(r[b["Area"]]) for r in load_rows[:8736]])
                              * float(b["MW Load"]) / area_totals[b["Area"]] for b in buses])
    capacity = np.zeros((8736, len(generators)))
    gen_rows, clipping = [], []
    thermal_types = {"CT", "CC", "STEAM", "NUCLEAR"}
    for i, g in enumerate(generators):
        typ, uid = g["Unit Type"], g["GEN UID"]
        pmax = float(g["PMax MW"])
        if typ in thermal_types:
            heat = full_load_heat_rate(g)
            cost = heat * float(g["Fuel Price $/MMBTU"]) / 1000 + float(g["VOM"])
            capacity[:, i] = pmax
            treatment = "dispatchable_thermal_full_load_secant_cost"
        elif typ in {"STORAGE", "SYNC_COND"}:
            heat, cost = 0.0, 0.0
            treatment = "disabled_no_intertemporal_storage_or_reactive_model"
        else:
            source_type = "HYDRO" if typ == "ROR" else typ
            if source_type not in profiles or uid not in profiles[source_type][0]:
                raise ValueError(f"Missing availability profile: {uid} ({typ})")
            values = np.array([float(r[uid]) for r in profiles[source_type][:8736]])
            if not np.isfinite(values).all() or (values < -1e-8).any():
                raise ValueError(f"Nonfinite or negative availability: {uid}")
            capacity[:, i] = np.clip(values, 0, pmax)
            clipping.append({"generator_id": uid, "hours_above_nameplate": int((values > pmax + 1e-8).sum()),
                             "max_excess_mw": float(max(0, values.max() - pmax))})
            heat, cost = 0.0, float(g["VOM"])
            treatment = "curtailable_profile_cap_without_energy_shifting"
        gen_rows.append({"generator_index": i, "generator_id": uid, "bus_id": g["Bus ID"],
                         "bus_index": bus_map[g["Bus ID"]], "unit_type": typ, "nameplate_mw": pmax,
                         "modeled_min_mw": 0, "marginal_cost_usd_per_mwh": cost,
                         "full_load_heat_btu_per_kwh": heat, "treatment": treatment})
    if not np.isfinite(demand).all() or (demand < 0).any() or not np.isfinite(capacity).all():
        raise ValueError("Invalid demand or generator capacity")
    for area in area_totals:
        ids = [i for i, b in enumerate(buses) if b["Area"] == area]
        source = np.array([float(r[area]) for r in load_rows[:8736]])
        if not np.allclose(demand[:, ids].sum(axis=1), source, atol=1e-7, rtol=1e-12):
            raise ValueError(f"Nodal demand does not conserve area {area} load")
    # Direct controllable transfer is a modeling assumption; source MW Load is a setpoint.
    dc_rows = [{"link_id": r["UID"], "from_bus": r["From Bus"], "to_bus": r["To Bus"],
                "from_index": bus_map[r["From Bus"]], "to_index": bus_map[r["To Bus"]],
                "capacity_mw": 100.0, "capacity_origin": "explicit_model_assumption_not_source_capacity",
                "treatment": "bidirectional_lossless_controllable_transfer"}
               for r in read_csv(root / "SourceData/dc_branch.csv")]
    vre = [i for i, g in enumerate(generators) if g["Unit Type"] in {"WIND", "PV", "RTPV", "CSP"}]
    net_load = demand.sum(axis=1) - capacity[:, vre].sum(axis=1)
    reps, assignments = representatives(net_load)
    write_csv(out / "buses.csv", bus_rows)
    write_csv(out / "branches.csv", branch_rows)
    write_csv(out / "generators.csv", gen_rows)
    write_csv(out / "dc_links.csv", dc_rows)
    write_csv(out / "availability_clipping.csv", clipping)
    write_csv(out / "hours.csv", [{"hour_index": h, "week": h // 168 + 1,
              "hour_in_week": h % 168 + 1, "timestamp_start": times[h].isoformat()}
             for h in range(8736)])
    write_csv(out / "representative_hours.csv", reps)
    write_csv(out / "hour_assignment.csv", assignments)
    write_npz(out / "hourly_arrays.npz", demand_mw=demand, capacity_mw=capacity, net_load_mw=net_load)
    notice = (Path(raw_dir) / "README.md").read_text()
    (out / "UPSTREAM_README_AND_DATA_NOTICE.md").write_text(notice)
    manifest = {"schema_version": 1, "source_revision": lock["revision"],
                "source_repository": lock["repository"], "buses": len(buses), "ac_branches": len(branches),
                "generators_including_disabled": len(generators), "dc_links": len(dc_rows),
                "source_hours": len(times), "modeled_hours": 8736, "weeks": 52,
                "excluded_hours": 48, "excluded_start": times[8736].isoformat(),
                "excluded_end_inclusive": times[-1].isoformat(),
                "calendar": "52 ordinal seven-day weeks from 2020-01-01; source-local naive timestamps, no timezone/DST conversion",
                "representative_hours": len(reps), "base_mva": 100, "angle_unit": "radians",
                "voll_usd_per_mwh": 10000, "storage_enabled": False, "csp_storage_enabled": False,
                "rtpv_curtailable": True, "unit_commitment": False, "n_minus_one": False,
                "thermal_cost_method": "full_load_secant_through_origin_plus_VOM",
                "files": {p.name: digest(p) for p in sorted(out.iterdir()) if p.is_file() and p.name != "manifest.json"}}
    write_json(out / "manifest.json", manifest)
    return {k: manifest[k] for k in ["buses", "ac_branches", "generators_including_disabled", "modeled_hours", "representative_hours"]}
