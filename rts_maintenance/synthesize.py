"""Generate nested, cost-independent maintenance instances with a feasibility witness."""
import heapq
import itertools
import json
import random
from collections import Counter, defaultdict
from pathlib import Path

from .io import digest, read_csv, write_csv, write_json


def connected(branches, excluded=()):
    excluded = set(excluded)
    nodes = {int(b[k]) for b in branches for k in ("from_index", "to_index")}
    edges = defaultdict(list)
    for b in branches:
        if b["branch_id"] not in excluded:
            o, r = int(b["from_index"]), int(b["to_index"])
            edges[o].append(r)
            edges[r].append(o)
    seen = {min(nodes)}
    stack = list(seen)
    while stack:
        for node in edges[stack.pop()]:
            if node not in seen:
                seen.add(node)
                stack.append(node)
    return seen == nodes


def safe_big_m(branches, job_branches):
    """Path bounds through permanently energized lines, valid for every schedule."""
    job_branches = set(job_branches)
    if not connected(branches, job_branches):
        raise ValueError("Core cases require a connected permanently available AC network")
    adjacency = defaultdict(list)
    for b in branches:
        if b["branch_id"] not in job_branches:
            o, r = int(b["from_index"]), int(b["to_index"])
            bound = float(b["rating_mw"]) / float(b["b_mw_per_rad"])
            adjacency[o].append((r, bound))
            adjacency[r].append((o, bound))
    rows = []
    for branch in branches:
        if branch["branch_id"] not in job_branches:
            continue
        origin, target = int(branch["from_index"]), int(branch["to_index"])
        queue, best = [(0.0, origin)], {origin: 0.0}
        while queue:
            distance, node = heapq.heappop(queue)
            if distance > best[node]:
                continue
            if node == target:
                break
            for neighbor, weight in adjacency[node]:
                candidate = distance + weight
                if candidate < best.get(neighbor, float("inf")):
                    best[neighbor] = candidate
                    heapq.heappush(queue, (candidate, neighbor))
        distance = best[target]
        rows.append({"branch_id": branch["branch_id"], "angle_difference_bound_rad": distance,
                     "big_m_mw": float(branch["b_mw_per_rad"]) * distance * (1 + 1e-9),
                     "method": "shortest_path_in_permanently_available_ac_network"})
    return rows


def roster(branches, seed, maximum=30):
    """Always build the same 30-job parent roster, then use prefixes for smaller cases."""
    rng = random.Random(seed)
    by_id = {b["branch_id"]: b for b in branches}
    selected, owners, protected = [], {}, []
    area_counts = Counter({1: 0, 2: 0, 3: 0})

    def add(branch):
        name = branch["branch_id"]
        if name in owners or not connected(branches, selected + [name]):
            return False
        areas = sorted({int(branch["from_area"]), int(branch["to_area"])})
        area = min(areas, key=lambda a: (area_counts[a], a))
        selected.append(name)
        owners[name] = area
        area_counts[area] += 1
        return True

    groups = defaultdict(list)
    for b in branches:
        groups[tuple(sorted((b["from_index"], b["to_index"])))].append(b)
    # Two circuits per area are deliberate topology strata, not selected by operating cost.
    for area in (1, 2, 3):
        pairs = [p for p in groups.values() if len(p) == 2 and
                 all(int(b["from_area"]) == int(b["to_area"]) == area for b in p)]
        rng.shuffle(pairs)
        for pair in pairs:
            names = [b["branch_id"] for b in pair]
            if connected(branches, selected + names):
                for b in pair:
                    add(b)
                protected.append(names)
                break
    # Include transformers and inter-area ties early, if removable while preserving connectivity.
    for predicate, count in ((lambda b: int(b["is_transformer"]) == 1, 2),
                             (lambda b: b["from_area"] != b["to_area"], 2)):
        pool = [b for b in branches if predicate(b) and b["branch_id"] not in owners]
        rng.shuffle(pool)
        added = 0
        for b in pool:
            if add(b):
                added += 1
                if added == count:
                    break
    remaining = [b for b in branches if b["branch_id"] not in owners]
    rng.shuffle(remaining)
    while len(selected) < maximum:
        feasible = [b for b in remaining if connected(branches, selected + [b["branch_id"]])]
        if not feasible:
            raise ValueError("Not enough removable branches for a connected fixed network")
        branch = min(feasible, key=lambda b: min(area_counts[int(b[k])] for k in ("from_area", "to_area")))
        add(branch)
        remaining.remove(branch)
    jobs = []
    for i, name in enumerate(selected):
        b = by_id[name]
        duration = 3 if int(b["is_transformer"]) else rng.choice([1, 2, 2])
        jobs.append({"job_id": f"J{i + 1:03d}", "branch_id": name, "crew_area": owners[name],
                     "duration_weeks": duration, "crew_demand": 1,
                     "duration_origin": "synthetic_transformer_3w_other_lines_uniform_1_2_2w"})
    totals = {a: sum(j["duration_weeks"] for j in jobs if j["crew_area"] == a) for a in (1, 2, 3)}
    anchor = rng.randint(3, min(18, 52 - max(totals.values())))
    next_week = {a: anchor for a in (1, 2, 3)}
    witness, slack = {}, {}
    for j in jobs:
        witness[j["job_id"]] = next_week[j["crew_area"]]
        next_week[j["crew_area"]] += j["duration_weeks"]
        slack[j["job_id"]] = (rng.randint(1, 3), rng.randint(1, 3))
    protected_sets = {frozenset(p) for p in protected}
    pairs = list(itertools.combinations(jobs, 2))
    rng.shuffle(pairs)
    conflicts = []
    for j, k in pairs:
        if frozenset((j["branch_id"], k["branch_id"])) in protected_sets:
            continue
        b, c = by_id[j["branch_id"]], by_id[k["branch_id"]]
        shared = {b["from_bus"], b["to_bus"]} & {c["from_bus"], c["to_bus"]}
        sj, sk = witness[j["job_id"]], witness[k["job_id"]]
        nonoverlap = sj + j["duration_weeks"] <= sk or sk + k["duration_weeks"] <= sj
        if shared and nonoverlap:
            conflicts.append({"job_1": j["job_id"], "job_2": k["job_id"],
                              "reason": "synthetic_shared_substation_work_access_exclusion",
                              "origin": "synthetic_policy_not_inferred_safety_requirement"})
            if len(conflicts) == 3:
                break
    return jobs, witness, slack, conflicts, protected


def check_schedule(jobs, crews, conflicts, starts):
    """Scheduling feasibility only; no claim of zero load shedding or N-1 security."""
    ids = {j["job_id"] for j in jobs}
    if set(starts) != ids:
        raise ValueError("Schedule must contain exactly one start per job")
    active = defaultdict(set)
    for job in jobs:
        name, duration = job["job_id"], int(job["duration_weeks"])
        start = starts[name]
        if not isinstance(start, int) or not int(job["release_week"]) <= start <= int(job["deadline_week"]) - duration + 1:
            raise ValueError(f"Invalid start or completion window for {name}")
        for week in range(start, start + duration):
            active[week].add(name)
    by_id = {j["job_id"]: j for j in jobs}
    for week, names in active.items():
        use = Counter()
        for name in names:
            use[int(by_id[name]["crew_area"])] += int(by_id[name]["crew_demand"])
        for area, demand in use.items():
            if demand > crews[(area, week)]:
                raise ValueError(f"Crew capacity exceeded in area {area}, week {week}")
        for pair in conflicts:
            if pair["job_1"] in names and pair["job_2"] in names:
                raise ValueError(f"Forbidden overlap in week {week}")
    return True


def create_instance(processed, output, seed, n_jobs, crews_per_area, window):
    if n_jobs not in (10, 20, 30) or crews_per_area not in (1, 2) or window not in ("narrow", "wide"):
        raise ValueError("Supported experiment: 10/20/30 jobs, 1/2 crews, narrow/wide windows")
    out = Path(output)
    out.mkdir(parents=True, exist_ok=True)
    branches = read_csv(Path(processed) / "branches.csv")
    all_jobs, starts, slacks, all_conflicts, protected = roster(branches, seed)
    jobs = []
    for original in all_jobs[:n_jobs]:
        j = dict(original)
        left, right = slacks[j["job_id"]]
        if window == "wide":
            left, right = left + 8, right + 8
        start = starts[j["job_id"]]
        j.update(release_week=max(1, start - left),
                 deadline_week=min(52, start + j["duration_weeks"] - 1 + right))
        jobs.append(j)
    names = {j["job_id"] for j in jobs}
    conflicts = [p for p in all_conflicts if p["job_1"] in names and p["job_2"] in names]
    crew_rows = [{"area": a, "week": t, "available_crews": crews_per_area}
                 for a in (1, 2, 3) for t in range(1, 53)]
    crew_map = {(r["area"], r["week"]): r["available_crews"] for r in crew_rows}
    starts = {j["job_id"]: starts[j["job_id"]] for j in jobs}
    check_schedule(jobs, crew_map, conflicts, starts)
    eligible = [{"job_id": j["job_id"], "start_week": t}
                for j in jobs for t in range(j["release_week"], j["deadline_week"] - j["duration_weeks"] + 2)]
    big_m = safe_big_m(branches, {j["branch_id"] for j in jobs})
    by_branch = {j["branch_id"]: j for j in jobs}
    candidates = []
    for pair in protected:
        if all(name in by_branch for name in pair):
            j, k = [by_branch[name] for name in pair]
            # Certify a complete calendar with this pair overlapping, not just intersecting windows.
            overlap_possible = False
            if crews_per_area >= 2:
                for sj in range(j["release_week"], j["deadline_week"] - j["duration_weeks"] + 2):
                    for sk in range(k["release_week"], k["deadline_week"] - k["duration_weeks"] + 2):
                        if sj + j["duration_weeks"] <= sk or sk + k["duration_weeks"] <= sj:
                            continue
                        trial = dict(starts, **{j["job_id"]: sj, k["job_id"]: sk})
                        try:
                            check_schedule(jobs, crew_map, conflicts, trial)
                        except ValueError:
                            continue
                        overlap_possible = True
                        break
                    if overlap_possible:
                        break
            candidates.append({"job_1": j["job_id"], "job_2": k["job_id"],
                               "branch_1": pair[0], "branch_2": pair[1],
                               "can_overlap_under_scheduling_constraints": int(overlap_possible),
                               "cost_interaction_verified": 0,
                               "basis": "parallel_circuits_topological_candidate_only"})
    write_csv(out / "jobs.csv", jobs)
    write_csv(out / "crews.csv", crew_rows)
    write_csv(out / "conflicts.csv", conflicts, ["job_1", "job_2", "reason", "origin"])
    write_csv(out / "feasible_calendar.csv", [{"job_id": j["job_id"], "start_week": starts[j["job_id"]],
              "crew_area": j["crew_area"], "crew_number": 1} for j in jobs])
    write_csv(out / "eligible_starts.csv", eligible)
    write_csv(out / "branch_big_m.csv", big_m)
    write_csv(out / "interaction_candidates.csv", candidates,
              ["job_1", "job_2", "branch_1", "branch_2", "can_overlap_under_scheduling_constraints", "cost_interaction_verified", "basis"])
    info = {"schema_version": 1, "instance_id": out.name, "seed": seed, "n_jobs": n_jobs,
            "crews_per_area": crews_per_area, "window_type": window, "weeks": 52,
            "deadline_convention": "inclusive_completion_week",
            "processed_manifest_sha256": digest(Path(processed) / "manifest.json"),
            "synthetic_fields": ["job_selection", "duration_weeks", "crew_area", "release_week", "deadline_week", "crew_capacities", "work_access_conflicts"],
            "selection": "nested_topology_stratified_connected_fixed_network_no_dispatch_costs",
            "window_generation": "constructive_single_crew_calendar_then_random_slack_no_dispatch_costs",
            "scheduling_feasibility_witness": "feasible_calendar.csv",
            "witness_is_optimal": False, "zero_load_shedding_verified": False,
            "intentionally_excludes_islanding": True,
            "eligible_starts": len(eligible), "conflicts": len(conflicts),
            "parallel_pairs_permitted_to_overlap": sum(r["can_overlap_under_scheduling_constraints"] for r in candidates),
            "crew_weeks_required": sum(j["duration_weeks"] for j in jobs),
            "crew_weeks_available": 52 * 3 * crews_per_area,
            "files": {p.name: digest(p) for p in sorted(out.iterdir()) if p.is_file() and p.name not in {"instance.json", "validation.json"}}}
    write_json(out / "instance.json", info)
    return info


def validate_instance(path, processed="data/processed"):
    path = Path(path)
    info = json.loads((path / "instance.json").read_text())
    if info.get("schema_version") == "daily_geometric_v1":
        raise ValueError("Daily geometric jobs require a daily scheduling model; this validator and solver use weeks")
    if info["processed_manifest_sha256"] != digest(Path(processed) / "manifest.json"):
        raise ValueError("Instance belongs to a different processed dataset")
    for name, expected in info["files"].items():
        if digest(path / name) != expected:
            raise ValueError(f"Instance checksum mismatch: {name}")
    jobs = read_csv(path / "jobs.csv")
    branch_rows = read_csv(Path(processed) / "branches.csv")
    branches = {b["branch_id"]: b for b in branch_rows}
    if len(jobs) != info["n_jobs"] or len({j["job_id"] for j in jobs}) != len(jobs) or len({j["branch_id"] for j in jobs}) != len(jobs):
        raise ValueError("Job count mismatch or duplicate jobs/branches")
    for j in jobs:
        if j["branch_id"] not in branches:
            raise ValueError("Unknown branch")
        if not 1 <= int(j["duration_weeks"]) <= 3 or int(j["crew_demand"]) != 1:
            raise ValueError("Invalid duration or crew demand")
        b = branches[j["branch_id"]]
        if int(j["crew_area"]) not in (int(b["from_area"]), int(b["to_area"])):
            raise ValueError("Crew area does not match branch endpoints")
        if not 1 <= int(j["release_week"]) <= int(j["deadline_week"]) <= 52:
            raise ValueError("Invalid maintenance window")
    crew_rows = read_csv(path / "crews.csv")
    crews = {(int(r["area"]), int(r["week"])): int(r["available_crews"]) for r in crew_rows}
    if len(crew_rows) != 156 or set(crews) != {(a, t) for a in (1, 2, 3) for t in range(1, 53)} or min(crews.values()) < 1:
        raise ValueError("Invalid crew calendar")
    conflicts = read_csv(path / "conflicts.csv")
    ids = {j["job_id"] for j in jobs}
    if any(p["job_1"] not in ids or p["job_2"] not in ids or p["job_1"] == p["job_2"] for p in conflicts):
        raise ValueError("Invalid conflict reference")
    rows = read_csv(path / "feasible_calendar.csv")
    starts = {r["job_id"]: int(r["start_week"]) for r in rows}
    if len(rows) != len(jobs):
        raise ValueError("Witness contains duplicate or missing rows")
    check_schedule(jobs, crews, conflicts, starts)
    actual = [(r["job_id"], int(r["start_week"])) for r in read_csv(path / "eligible_starts.csv")]
    expected = [(j["job_id"], t) for j in jobs for t in range(int(j["release_week"]), int(j["deadline_week"]) - int(j["duration_weeks"]) + 2)]
    if sorted(actual) != sorted(expected):
        raise ValueError("Eligible-start table does not match maintenance windows")
    computed = safe_big_m(branch_rows, {j["branch_id"] for j in jobs})
    saved = read_csv(path / "branch_big_m.csv")
    if len(saved) != len(computed) or any(a["branch_id"] != b["branch_id"] or abs(float(a["big_m_mw"]) - b["big_m_mw"]) > 1e-6 for a, b in zip(saved, computed)):
        raise ValueError("Invalid big-M bounds")
    return {"instance_id": info["instance_id"], "valid": True, "jobs": len(jobs),
            "scheduling_feasibility": "verified", "electrical_feasibility": "not_asserted",
            "connected_fixed_network": True, "start_binaries": len(actual)}


def suite(processed="data/processed", output="data/instances", seeds=(42, 43, 44)):
    records = []
    for seed, n, crews, window in itertools.product(seeds, (10, 20, 30), (1, 2), ("narrow", "wide")):
        name = f"s{seed}_j{n}_k{crews}_{window}"
        info = create_instance(processed, Path(output) / name, seed, n, crews, window)
        result = validate_instance(Path(output) / name, processed)
        write_json(Path(output) / name / "validation.json", result)
        records.append({k: info[k] for k in ("instance_id", "seed", "n_jobs", "crews_per_area", "window_type", "eligible_starts", "conflicts", "parallel_pairs_permitted_to_overlap", "crew_weeks_required", "crew_weeks_available")})
    write_csv(Path(output) / "index.csv", records)
    return {"instances": len(records), "validated": len(records), "seeds": list(seeds)}
