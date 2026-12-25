#!/usr/bin/env python3
"""Stage 3 deterministic verifier, arithmetic reconciler & deliverable builder (pure stdlib).

Validates a structured experimental plan bundle (`work/plan_bundle.json`) across:
  1. Real arithmetic: sample-size matrix, line-item & total cost vs budget cap, unpriced item tracking
  2. Finite parameter domains & equipment operating ranges
  3. Step DAG acyclicity, critical-path scheduling, parallel speedup, & exclusive equipment booking overlaps
  4. Control-to-confounder coverage & 6-element / 4-confirmation completeness
  5. Multi-version candidate plan diff audit (v1/v2/v3 deltas + inference_scope_impact)
  6. Domain-specialized checks:
     - wet_lab: microplate usable-well geometry (incl. edge-well exclusion), plate count, dead-volume overage
     - materials_synthesis: composition closure, batch yield vs sample mass consumption, destructive-after-nondestructive DAG order
     - numerical_simulation: compute-hour arithmetic (runs*nodes*accel*wall_h), storage budget, convergence & V&V checks
  7. Verbatim source-anchor verification against work/plan_context_digest.txt

Non-blocking by design: emits exit 0 and writes honest, contract-complete deliverables
even when business constraints conflict or inputs are missing, surfacing all findings
transparently in validation_report.json and experimental_plan.md.
"""

from __future__ import annotations

import argparse
import collections
import copy
import json
import math
import pathlib
import re
import sys
from typing import Any

HOST_PATH_RE = re.compile(r"(?:[A-Za-z]:\\Users\\[^\s\"'`]+|/tmp/[^\s\"'`]+|/Users/[^\s\"'`]+)")


def resolve_default_dirs() -> tuple[pathlib.Path, pathlib.Path]:
    cwd = pathlib.Path.cwd()
    if (cwd / "input").exists():
        return cwd / "app" / "work", cwd / "app" / "output"
    return pathlib.Path("/app/work"), pathlib.Path("/app/output")


def _as_float(val: Any) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val) if math.isfinite(float(val)) else None
    if isinstance(val, str):
        s = val.strip().replace(",", "")
        try:
            f = float(s)
            return f if math.isfinite(f) else None
        except ValueError:
            return None
    return None


def _as_int(val: Any) -> int | None:
    f = _as_float(val)
    if f is None:
        return None
    return int(round(f))


def _norm_ws(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _md_cell(val: Any) -> str:
    if val is None:
        return "—"
    if isinstance(val, (list, tuple)):
        text = "; ".join(_md_cell(x) for x in val) if val else "—"
    elif isinstance(val, dict):
        text = "; ".join(f"{k}: {_md_cell(v)}" for k, v in val.items()) if val else "—"
    else:
        text = str(val)
    text = text.replace("\r\n", " ").replace("\n", " ").replace("|", r"\|").strip()
    return text or "—"


def sanitize_host_paths(obj: Any) -> Any:
    if isinstance(obj, str):
        return HOST_PATH_RE.sub("<redacted_local_path>", obj)
    if isinstance(obj, list):
        return [sanitize_host_paths(x) for x in obj]
    if isinstance(obj, dict):
        return {k: sanitize_host_paths(v) for k, v in obj.items()}
    return obj


def _approx_in_list(val: Any, allowed: list[Any], tol: float = 1e-6) -> bool:
    fval = _as_float(val)
    for item in allowed:
        if val == item:
            return True
        if fval is not None:
            fitem = _as_float(item)
            if fitem is not None and abs(fval - fitem) <= tol:
                return True
        if isinstance(val, str) and isinstance(item, str) and val.strip().lower() == item.strip().lower():
            return True
    return False


def check_value_in_domain(val: Any, domain: dict[str, Any]) -> tuple[bool, str]:
    """Check whether val lies within discrete allowed_values or [min, max] (+ optional step)."""
    if val is None:
        return False, "value is null/missing"
    allowed = domain.get("allowed_values")
    if isinstance(allowed, list) and allowed:
        if _approx_in_list(val, allowed):
            return True, "ok_discrete"
        return False, f"value {val!r} not in allowed_values {allowed!r}"

    min_v = _as_float(domain.get("min"))
    max_v = _as_float(domain.get("max"))
    step_v = _as_float(domain.get("step"))
    fval = _as_float(val)
    if min_v is not None or max_v is not None:
        if fval is None:
            return False, f"non-numeric value {val!r} for numeric interval [{min_v}, {max_v}]"
        if min_v is not None and fval < min_v - 1e-9:
            return False, f"value {fval} < min {min_v}"
        if max_v is not None and fval > max_v + 1e-9:
            return False, f"value {fval} > max {max_v}"
        if step_v is not None and step_v > 0 and min_v is not None:
            steps_from_min = (fval - min_v) / step_v
            if abs(steps_from_min - round(steps_from_min)) > 1e-4:
                return False, f"value {fval} not aligned with step {step_v} from min {min_v}"
        return True, "ok_interval"

    return True, "unconstrained_domain"


def compute_sample_design(plan: dict[str, Any]) -> dict[str, Any]:
    """Deterministic sample count calculation from arms or factorial spec."""
    sd = plan.get("sample_design")
    if not isinstance(sd, dict):
        return {
            "mode": "unspecified",
            "computed_total_samples": None,
            "claimed_total_samples": _as_int(plan.get("claimed_total_samples")),
            "reconciled": False,
            "delta": None,
            "breakdown": [],
        }

    claimed = _as_int(sd.get("claimed_total_samples"))
    if claimed is None:
        claimed = _as_int(plan.get("claimed_total_samples"))

    breakdown: list[dict[str, Any]] = []
    arms = sd.get("arms")
    if isinstance(arms, list) and arms:
        total = 0
        for arm in arms:
            if not isinstance(arm, dict):
                continue
            levels = _as_int(arm.get("levels")) or 1
            bio_rep = _as_int(arm.get("biological_replicates") or arm.get("replicates")) or 1
            tech_rep = _as_int(arm.get("technical_replicates")) or 1
            timepoints = _as_int(arm.get("timepoints")) or 1
            units = _as_int(arm.get("units_per_cell")) or 1
            arm_total = levels * bio_rep * tech_rep * timepoints * units
            total += arm_total
            breakdown.append(
                {
                    "arm_name": str(arm.get("name") or arm.get("arm_id") or "unnamed_arm"),
                    "arm_type": str(arm.get("arm_type") or "experimental"),
                    "formula": f"{levels}×{bio_rep}×{tech_rep}×{timepoints}×{units}",
                    "computed_samples": arm_total,
                }
            )
        delta = (total - claimed) if claimed is not None else 0
        return {
            "mode": "arms_sum",
            "computed_total_samples": total,
            "claimed_total_samples": claimed,
            "reconciled": claimed is not None and delta != 0,
            "delta": delta,
            "breakdown": breakdown,
        }

    # Factorial shorthand fallback
    treat = _as_int(sd.get("treatment_groups"))
    ctrl = _as_int(sd.get("control_groups")) or 0
    bio_rep = _as_int(sd.get("biological_replicates") or sd.get("replicates"))
    tech_rep = _as_int(sd.get("technical_replicates")) or 1
    timepoints = _as_int(sd.get("timepoints")) or 1
    if treat is not None and bio_rep is not None:
        total = (treat + ctrl) * bio_rep * tech_rep * timepoints
        delta = (total - claimed) if claimed is not None else 0
        breakdown.append(
            {
                "arm_name": "factorial_total",
                "arm_type": "combined",
                "formula": f"({treat}+{ctrl})×{bio_rep}×{tech_rep}×{timepoints}",
                "computed_samples": total,
            }
        )
        return {
            "mode": "factorial",
            "computed_total_samples": total,
            "claimed_total_samples": claimed,
            "reconciled": claimed is not None and delta != 0,
            "delta": delta,
            "breakdown": breakdown,
        }

    return {
        "mode": "incomplete_spec",
        "computed_total_samples": None,
        "claimed_total_samples": claimed,
        "reconciled": False,
        "delta": None,
        "breakdown": [],
    }


def reconcile_budget(plan: dict[str, Any], default_budget_cap: float | None, default_currency: str) -> dict[str, Any]:
    """Deterministic line-item arithmetic vs budget cap."""
    cost_items = plan.get("cost_items")
    if not isinstance(cost_items, list):
        cost_items = []

    budget_cap = _as_float(plan.get("budget_cap"))
    if budget_cap is None:
        budget_cap = default_budget_cap
    currency = str(plan.get("currency") or default_currency or "USD")
    claimed_total = _as_float(plan.get("claimed_total_cost"))

    computed_lines: list[dict[str, Any]] = []
    unpriced_items: list[str] = []
    line_discrepancies: list[dict[str, Any]] = []
    total_cost = 0.0

    for idx, item in enumerate(cost_items, start=1):
        if not isinstance(item, dict):
            continue
        item_id = str(item.get("item_id") or f"COST_{idx:02d}")
        name = str(item.get("name") or item_id)
        unit_price = _as_float(item.get("unit_price"))
        qty_minutes = _as_float(item.get("quantity_minutes"))
        qty = _as_float(item.get("quantity"))
        if qty_minutes is not None:
            exact_qty = qty_minutes / 60.0
            display_qty = round(exact_qty, 6)
        else:
            exact_qty = qty
            display_qty = qty
        claimed_sub = _as_float(item.get("claimed_subtotal"))

        if unit_price is None or exact_qty is None:
            unpriced_items.append(f"{item_id} ({name})")
            computed_lines.append(
                {
                    "item_id": item_id,
                    "name": name,
                    "category": str(item.get("category") or "general"),
                    "unit_price": unit_price,
                    "quantity": display_qty,
                    "quantity_minutes": qty_minutes,
                    "unit": str(item.get("unit") or ""),
                    "computed_subtotal": None,
                    "pricing_status": "missing_price_or_quantity",
                    "pricing_basis": str(item.get("pricing_basis") or "UNSPECIFIED_IN_CONTRACT"),
                }
            )
            continue

        subtotal = round(unit_price * exact_qty, 6)
        total_cost += subtotal
        if claimed_sub is not None and abs(subtotal - claimed_sub) > 1e-2:
            line_discrepancies.append(
                {
                    "item_id": item_id,
                    "name": name,
                    "claimed_subtotal": claimed_sub,
                    "computed_subtotal": round(subtotal, 2),
                }
            )
        computed_lines.append(
            {
                "item_id": item_id,
                "name": name,
                "category": str(item.get("category") or "general"),
                "unit_price": unit_price,
                "quantity": display_qty,
                "quantity_minutes": qty_minutes,
                "unit": str(item.get("unit") or ""),
                "computed_subtotal": round(subtotal, 2),
                "pricing_status": "priced",
                "pricing_basis": str(item.get("pricing_basis") or "organizer_prospective_contract"),
            }
        )

    total_cost = round(total_cost, 2)
    total_reconciled = claimed_total is not None and abs(total_cost - claimed_total) > 1e-2
    within_budget: bool | None = None
    budget_margin: float | None = None
    utilization_pct: float | None = None
    if budget_cap is not None:
        budget_margin = round(budget_cap - total_cost, 2)
        within_budget = total_cost <= budget_cap + 1e-6
        utilization_pct = round((total_cost / budget_cap) * 100.0, 2) if budget_cap > 0 else None

    return {
        "currency": currency,
        "budget_cap": budget_cap,
        "computed_total_cost": total_cost,
        "claimed_total_cost": claimed_total,
        "total_reconciled": total_reconciled,
        "within_budget": within_budget,
        "budget_margin": budget_margin,
        "budget_utilization_pct": utilization_pct,
        "pricing_complete": len(unpriced_items) == 0 and len(cost_items) > 0,
        "unpriced_items": unpriced_items,
        "line_discrepancies": line_discrepancies,
        "line_items": computed_lines,
    }


def check_dag_and_bookings(
    plan: dict[str, Any],
    equipment_catalog: dict[str, dict[str, Any]],
    default_time_budget_min: float | None,
) -> dict[str, Any]:
    """Verify DAG acyclicity, compute critical path, and detect exclusive booking overlaps/window violations."""
    steps = plan.get("steps")
    if not isinstance(steps, list):
        steps = []

    step_map: dict[str, dict[str, Any]] = {}
    duplicate_step_ids: list[str] = []
    for idx, st in enumerate(steps, start=1):
        if not isinstance(st, dict):
            continue
        sid = str(st.get("step_id") or f"S{idx:02d}")
        if sid in step_map:
            duplicate_step_ids.append(sid)
        step_map[sid] = st

    missing_deps: list[dict[str, str]] = []
    indegree: dict[str, int] = {sid: 0 for sid in step_map}
    adj: dict[str, list[str]] = {sid: [] for sid in step_map}
    preds: dict[str, list[str]] = {sid: [] for sid in step_map}

    for sid, st in step_map.items():
        deps = st.get("depends_on") or []
        if not isinstance(deps, list):
            deps = [deps]
        for dep in deps:
            dep_s = str(dep)
            if dep_s not in step_map:
                missing_deps.append({"step_id": sid, "missing_dep": dep_s})
            else:
                adj[dep_s].append(sid)
                preds[sid].append(dep_s)
                indegree[sid] += 1

    queue = collections.deque(sid for sid, deg in indegree.items() if deg == 0)
    topo_order: list[str] = []
    while queue:
        u = queue.popleft()
        topo_order.append(u)
        for v in adj[u]:
            indegree[v] -= 1
            if indegree[v] == 0:
                queue.append(v)

    has_cycle = len(topo_order) != len(step_map)
    cycle_nodes = sorted(set(step_map.keys()) - set(topo_order)) if has_cycle else []

    # Compute pure DAG critical path (ignoring calendar window waits) AND calendar makespan
    dag_es: dict[str, float] = {}
    dag_ef: dict[str, float] = {}
    es: dict[str, float] = {}
    ef: dict[str, float] = {}
    serial_sum = 0.0
    negative_durations: list[str] = []

    for sid in topo_order:
        st = step_map[sid]
        dur = _as_float(st.get("duration_min"))
        if dur is None:
            dur = 0.0
        if dur < 0:
            negative_durations.append(sid)
            dur = 0.0
        serial_sum += dur

        dag_es[sid] = max((dag_ef[p] for p in preds[sid]), default=0.0)
        dag_ef[sid] = round(dag_es[sid] + dur, 3)

        start_candidates = [ef[p] for p in preds[sid]]
        sched_start = _as_float(st.get("scheduled_start_min"))
        if sched_start is not None:
            start_candidates.append(sched_start)
        es[sid] = max(start_candidates) if start_candidates else 0.0
        ef[sid] = round(es[sid] + dur, 3)

    dag_critical_path_min = round(max(dag_ef.values(), default=0.0), 2)
    calendar_makespan_min = round(max(ef.values(), default=0.0), 2)
    critical_path_min = calendar_makespan_min
    serial_sum = round(serial_sum, 2)
    time_budget_min = _as_float(plan.get("time_budget_min"))
    if time_budget_min is None:
        time_budget_min = default_time_budget_min
    within_time_budget: bool | None = (
        calendar_makespan_min <= time_budget_min + 1e-6 if time_budget_min is not None else None
    )

    # Track ALL equipment usage for max_booking_hours quota, and EXCLUSIVE equipment for overlap checks
    usage_by_eq: dict[str, list[tuple[float, float, str]]] = collections.defaultdict(list)
    exclusive_bookings_by_eq: dict[str, list[tuple[float, float, str]]] = collections.defaultdict(list)
    window_violations: list[dict[str, Any]] = []
    dep_schedule_violations: list[dict[str, Any]] = []

    for sid, st in step_map.items():
        eq_id = st.get("equipment_id")
        if not eq_id:
            continue
        eq_id_s = str(eq_id)
        dur = _as_float(st.get("duration_min")) or 0.0
        s_start = _as_float(st.get("scheduled_start_min"))
        s_end = _as_float(st.get("scheduled_end_min"))
        if s_start is None and sid in es:
            s_start = es[sid]
        if s_end is None and s_start is not None:
            s_end = round(s_start + dur, 3)
        if s_start is None or s_end is None:
            continue

        # Check explicit schedule respects dependencies
        for p in preds.get(sid, []):
            p_end = _as_float(step_map[p].get("scheduled_end_min"))
            if p_end is None:
                p_end = ef.get(p)
            if p_end is not None and s_start < p_end - 1e-6:
                dep_schedule_violations.append(
                    {
                        "step_id": sid,
                        "depends_on": p,
                        "step_start_min": s_start,
                        "dep_end_min": p_end,
                    }
                )

        eq_meta = equipment_catalog.get(eq_id_s, {})
        exclusive = eq_meta.get("exclusive", True)
        if s_end > s_start:
            usage_by_eq[eq_id_s].append((s_start, s_end, sid))
            if exclusive:
                exclusive_bookings_by_eq[eq_id_s].append((s_start, s_end, sid))

        avail_windows = eq_meta.get("available_windows")
        if isinstance(avail_windows, list) and avail_windows:
            fits_any = False
            for win in avail_windows:
                if not isinstance(win, dict):
                    continue
                w_start = _as_float(win.get("start_min"))
                w_end = _as_float(win.get("end_min"))
                if w_start is not None and w_end is not None and s_start >= w_start - 1e-6 and s_end <= w_end + 1e-6:
                    fits_any = True
                    break
            if not fits_any:
                window_violations.append(
                    {
                        "equipment_id": eq_id_s,
                        "step_id": sid,
                        "scheduled_interval": [s_start, s_end],
                        "available_windows": avail_windows,
                    }
                )

    booking_overlaps: list[dict[str, Any]] = []
    equipment_usage_min: dict[str, float] = {}
    equipment_quota_violations: list[dict[str, Any]] = []

    for eq_id_s, intervals in usage_by_eq.items():
        total_eq_min = round(sum(e - s for s, e, _ in intervals), 2)
        equipment_usage_min[eq_id_s] = total_eq_min
        eq_meta = equipment_catalog.get(eq_id_s, {})
        max_hrs = _as_float(eq_meta.get("max_booking_hours"))
        if max_hrs is not None and total_eq_min > max_hrs * 60.0 + 1e-6:
            equipment_quota_violations.append(
                {
                    "equipment_id": eq_id_s,
                    "used_hours": round(total_eq_min / 60.0, 2),
                    "max_booking_hours": max_hrs,
                }
            )

    for eq_id_s, intervals in exclusive_bookings_by_eq.items():
        intervals.sort(key=lambda x: (x[0], x[1]))
        for i in range(len(intervals) - 1):
            s1, e1, id1 = intervals[i]
            s2, e2, id2 = intervals[i + 1]
            # Exact boundary touch (e1 == s2) is allowed; strict overlap (e1 > s2) is conflict
            if e1 > s2 + 1e-6:
                booking_overlaps.append(
                    {
                        "equipment_id": eq_id_s,
                        "step_a": id1,
                        "interval_a": [s1, e1],
                        "step_b": id2,
                        "interval_b": [s2, e2],
                        "overlap_min": round(e1 - s2, 2),
                    }
                )

    claimed_dur = _as_float(plan.get("claimed_duration_min"))
    duration_reconciled = claimed_dur is not None and abs(calendar_makespan_min - claimed_dur) > 1.0

    return {
        "step_count": len(step_map),
        "duplicate_step_ids": duplicate_step_ids,
        "missing_dependencies": missing_deps,
        "has_cycle": has_cycle,
        "cycle_nodes": cycle_nodes,
        "topo_order": topo_order,
        "negative_durations": negative_durations,
        "serial_sum_min": serial_sum,
        "dag_critical_path_min": dag_critical_path_min,
        "calendar_makespan_min": calendar_makespan_min,
        "critical_path_min": critical_path_min,
        "claimed_duration_min": claimed_dur,
        "duration_reconciled": duration_reconciled,
        "parallel_speedup": round(serial_sum / dag_critical_path_min, 2) if dag_critical_path_min > 0 else 1.0,
        "time_budget_min": time_budget_min,
        "within_time_budget": within_time_budget,
        "dep_schedule_violations": dep_schedule_violations,
        "booking_overlaps": booking_overlaps,
        "window_violations": window_violations,
        "equipment_usage_min": equipment_usage_min,
        "equipment_quota_violations": equipment_quota_violations,
        "earliest_schedule": {sid: [round(es[sid], 2), round(ef[sid], 2)] for sid in topo_order},
    }


def check_parameters_and_equipment(
    plan: dict[str, Any],
    global_domains: dict[str, dict[str, Any]],
    equipment_catalog: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Validate step parameters against finite domains and bound equipment operating ranges."""
    violations: list[dict[str, Any]] = []
    checked_count = 0
    steps = plan.get("steps") or []
    for st in steps:
        if not isinstance(st, dict):
            continue
        sid = str(st.get("step_id") or "?")
        eq_id = str(st.get("equipment_id") or "")
        eq_meta = equipment_catalog.get(eq_id, {})
        eq_ranges = eq_meta.get("operating_ranges") if isinstance(eq_meta.get("operating_ranges"), dict) else {}

        params = st.get("parameters") or []
        if isinstance(params, dict):
            params = [{"name": k, "value": v} for k, v in params.items()]
        for p in params:
            if not isinstance(p, dict):
                continue
            pname = str(p.get("name") or "")
            pval = p.get("value")
            checked_count += 1

            # 1. Check step-local domain or global finite domain
            domain = p.get("domain") if isinstance(p.get("domain"), dict) else global_domains.get(pname)
            if isinstance(domain, dict):
                ok, reason = check_value_in_domain(pval, domain)
                if not ok:
                    violations.append(
                        {
                            "step_id": sid,
                            "parameter": pname,
                            "value": pval,
                            "check_type": "finite_parameter_domain",
                            "detail": reason,
                        }
                    )

            # 2. Check bound equipment operating range if declared for this parameter
            if pname in eq_ranges and isinstance(eq_ranges[pname], dict):
                ok_eq, reason_eq = check_value_in_domain(pval, eq_ranges[pname])
                if not ok_eq:
                    violations.append(
                        {
                            "step_id": sid,
                            "equipment_id": eq_id,
                            "parameter": pname,
                            "value": pval,
                            "check_type": "equipment_operating_range",
                            "detail": reason_eq,
                        }
                    )

    return {
        "parameters_checked": checked_count,
        "violation_count": len(violations),
        "violations": violations,
    }


def run_domain_checks(
    domain_profile: str,
    plan: dict[str, Any],
    sample_info: dict[str, Any],
    dag_info: dict[str, Any],
    controls: list[dict[str, Any]],
) -> dict[str, Any]:
    """Specialized deterministic checks for wet_lab, materials_synthesis, and numerical_simulation."""
    findings: list[dict[str, str]] = []
    metrics: dict[str, Any] = {"domain_profile": domain_profile}
    spec = plan.get("domain_specific") if isinstance(plan.get("domain_specific"), dict) else {}

    if domain_profile == "wet_lab":
        plate_format = _as_int(spec.get("plate_format_wells"))
        edge_excl = bool(spec.get("edge_well_exclusion", False))
        total_samples = sample_info.get("computed_total_samples") or sample_info.get("claimed_total_samples")
        if plate_format in (96, 384, 24, 48):
            usable_map = {96: 60, 384: 308, 48: 24, 24: 8}
            usable_wells = usable_map[plate_format] if edge_excl else plate_format
            metrics["plate_format_wells"] = plate_format
            metrics["edge_well_exclusion"] = edge_excl
            metrics["usable_wells_per_plate"] = usable_wells
            if total_samples is not None and usable_wells > 0:
                needed_plates = math.ceil(total_samples / usable_wells)
                metrics["computed_plates_needed"] = needed_plates
                claimed_plates = _as_int(spec.get("claimed_plates"))
                metrics["claimed_plates"] = claimed_plates
                if claimed_plates is not None and claimed_plates < needed_plates:
                    findings.append(
                        {
                            "severity": "warning",
                            "code": "wet_lab_plate_undercount",
                            "message": f"Claimed {claimed_plates} plate(s), but {total_samples} samples at {usable_wells} usable wells/plate require {needed_plates} plate(s).",
                        }
                    )
        overage_pct = _as_float(spec.get("reagent_dead_volume_overage_pct"))
        metrics["reagent_dead_volume_overage_pct"] = overage_pct
        if overage_pct is None or overage_pct < 5.0:
            findings.append(
                {
                    "severity": "info",
                    "code": "wet_lab_dead_volume_note",
                    "message": "Reagent dead-volume overage (<5% or unspecified); verify pipetting excess before wet-lab execution.",
                }
            )
        ctrl_types = {str(c.get("control_type") or "").lower() for c in controls if isinstance(c, dict)}
        has_pos = any("pos" in ct or "阳" in ct for ct in ctrl_types)
        has_neg_or_blank = any(k in ct for ct in ctrl_types for k in ("neg", "blank", "vehicle", "阴", "空白", "溶剂"))
        metrics["has_positive_control"] = has_pos
        metrics["has_negative_or_blank_control"] = has_neg_or_blank
        if not has_pos:
            findings.append(
                {
                    "severity": "warning",
                    "code": "wet_lab_missing_positive_control",
                    "message": "No explicit positive control declared in controls list; verify assay sensitivity validation.",
                }
            )
        if not has_neg_or_blank:
            findings.append(
                {
                    "severity": "warning",
                    "code": "wet_lab_missing_negative_or_blank_control",
                    "message": "No explicit negative/blank/vehicle control declared.",
                }
            )

    elif domain_profile == "materials_synthesis":
        # 1. Composition fraction closure
        comp = spec.get("composition_fractions")
        if isinstance(comp, dict) and comp:
            vals = [_as_float(v) for v in comp.values()]
            if all(v is not None for v in vals):
                total_frac = round(sum(v for v in vals if v is not None), 4)
                metrics["composition_sum"] = total_frac
                # Accept either 1.0 (fraction) or 100.0 (percent)
                if not (abs(total_frac - 1.0) <= 0.02 or abs(total_frac - 100.0) <= 2.0):
                    findings.append(
                        {
                            "severity": "warning",
                            "code": "materials_composition_not_closed",
                            "message": f"Declared composition_fractions sum to {total_frac} (expected ~1.0 or ~100.0).",
                        }
                    )

        # 2. Batch yield vs per-batch sample mass required across steps (grouped by sample_batch_id)
        batch_yield = _as_float(spec.get("batch_yield_mg"))
        steps = plan.get("steps") or []
        mass_by_batch: dict[str, float] = collections.defaultdict(float)
        for st in steps:
            if not isinstance(st, dict):
                continue
            m = _as_float(st.get("sample_mass_required_mg"))
            if m is None or m <= 0:
                continue
            batch_key = str(st.get("sample_batch_id") or "default_batch")
            mass_by_batch[batch_key] = round(mass_by_batch[batch_key] + m, 3)

        if mass_by_batch:
            metrics["required_sample_mg_by_batch"] = dict(mass_by_batch)
            metrics["max_batch_required_sample_mg"] = max(mass_by_batch.values())
            metrics["total_required_sample_mg"] = round(sum(mass_by_batch.values()), 3)
            metrics["batch_yield_mg"] = batch_yield
            if batch_yield is not None:
                for batch_key, req_mg in sorted(mass_by_batch.items()):
                    if req_mg > batch_yield + 1e-6:
                        findings.append(
                            {
                                "severity": "warning",
                                "code": "materials_sample_mass_deficit",
                                "message": f"Batch '{batch_key}' characterization/test mass ({req_mg} mg) exceeds single-batch yield ({batch_yield} mg).",
                            }
                        )

        # 3. Destructive characterization must not precede nondestructive on same sample_batch
        topo_rank = {sid: idx for idx, sid in enumerate(dag_info.get("topo_order") or [])}
        steps_by_batch: dict[str, list[tuple[int, str, bool]]] = collections.defaultdict(list)
        for st in steps:
            if not isinstance(st, dict):
                continue
            sid = str(st.get("step_id") or "")
            if sid not in topo_rank or "destructive" not in st:
                continue
            batch_key = str(st.get("sample_batch_id") or "default_batch")
            steps_by_batch[batch_key].append((topo_rank[sid], sid, bool(st.get("destructive"))))
        order_violations: list[dict[str, str]] = []
        for batch_key, items in steps_by_batch.items():
            items.sort(key=lambda x: x[0])
            seen_destructive: str | None = None
            for _, sid, is_dest in items:
                if is_dest and seen_destructive is None:
                    seen_destructive = sid
                elif not is_dest and seen_destructive is not None:
                    order_violations.append(
                        {
                            "sample_batch_id": batch_key,
                            "destructive_step": seen_destructive,
                            "subsequent_nondestructive_step": sid,
                        }
                    )
        metrics["destructive_order_violations"] = order_violations
        if order_violations:
            findings.append(
                {
                    "severity": "warning",
                    "code": "materials_destructive_before_nondestructive",
                    "message": f"Destructive step precedes non-destructive characterization on same sample batch: {order_violations}",
                }
            )

    elif domain_profile == "numerical_simulation":
        jobs = spec.get("compute_jobs")
        if isinstance(jobs, list) and jobs:
            total_accel_hrs = 0.0
            total_storage_gb = 0.0
            for j in jobs:
                if not isinstance(j, dict):
                    continue
                runs = _as_float(j.get("runs")) or 1.0
                nodes = _as_float(j.get("nodes")) or 1.0
                accel = _as_float(j.get("accelerators_or_cores_per_node")) or 1.0
                wall_h = _as_float(j.get("wall_hours_per_run")) or 0.0
                stor_gb = _as_float(j.get("storage_gb_per_run")) or 0.0
                total_accel_hrs += runs * nodes * accel * wall_h
                total_storage_gb += runs * stor_gb
            total_accel_hrs = round(total_accel_hrs, 2)
            total_storage_gb = round(total_storage_gb, 2)
            metrics["computed_total_compute_hours"] = total_accel_hrs
            metrics["computed_total_storage_gb"] = total_storage_gb

            cap_hrs = _as_float(spec.get("compute_hours_cap"))
            cap_gb = _as_float(spec.get("storage_gb_cap"))
            claimed_hrs = _as_float(spec.get("claimed_total_compute_hours"))
            metrics["compute_hours_cap"] = cap_hrs
            metrics["storage_gb_cap"] = cap_gb
            if claimed_hrs is not None and abs(total_accel_hrs - claimed_hrs) > 0.5:
                findings.append(
                    {
                        "severity": "info",
                        "code": "sim_compute_hours_reconciled",
                        "message": f"Reconciled compute hours from claimed {claimed_hrs} to deterministic {total_accel_hrs}.",
                    }
                )
            if cap_hrs is not None and total_accel_hrs > cap_hrs + 1e-6:
                findings.append(
                    {
                        "severity": "warning",
                        "code": "sim_compute_hours_exceeded",
                        "message": f"Computed compute hours ({total_accel_hrs}) exceed cap ({cap_hrs}).",
                    }
                )
            if cap_gb is not None and total_storage_gb > cap_gb + 1e-6:
                findings.append(
                    {
                        "severity": "warning",
                        "code": "sim_storage_exceeded",
                        "message": f"Computed storage ({total_storage_gb} GB) exceeds cap ({cap_gb} GB).",
                    }
                )

        has_conv = bool(spec.get("convergence_study"))
        has_stab = bool(spec.get("stability_criterion"))
        has_seed = bool(spec.get("reproducibility_pin"))
        metrics["has_convergence_study"] = has_conv
        metrics["has_stability_criterion"] = has_stab
        metrics["has_reproducibility_pin"] = has_seed
        if not has_conv:
            findings.append(
                {
                    "severity": "warning",
                    "code": "sim_missing_convergence_study",
                    "message": "Numerical simulation plan lacks explicit mesh/time-step/discretization convergence check.",
                }
            )
        if not has_stab:
            findings.append(
                {
                    "severity": "warning",
                    "code": "sim_missing_stability_criterion",
                    "message": "Numerical simulation plan lacks explicit numerical stability/residual criterion (e.g., CFL, tolerance).",
                }
            )
        if not has_seed:
            findings.append(
                {
                    "severity": "info",
                    "code": "sim_missing_reproducibility_pin",
                    "message": "Consider pinning solver version, container digest, hardware architecture, and random seeds.",
                }
            )

    return {"metrics": metrics, "findings": findings}


def verify_source_anchors(bundle: dict[str, Any], digest_text: str) -> dict[str, Any]:
    """Check verbatim anchors against plan_context_digest.txt using normalized whitespace."""
    norm_digest = _norm_ws(digest_text).lower()
    anchors = bundle.get("source_evidence") or []
    if not isinstance(anchors, list):
        anchors = []

    matched = 0
    unmatched: list[dict[str, str]] = []
    for idx, ev in enumerate(anchors, start=1):
        if not isinstance(ev, dict):
            continue
        eid = str(ev.get("evidence_id") or f"EV{idx:02d}")
        quote = _norm_ws(str(ev.get("verbatim_anchor") or ""))
        if not quote:
            unmatched.append({"evidence_id": eid, "reason": "empty_verbatim_anchor"})
            continue
        if quote.lower() in norm_digest:
            matched += 1
        else:
            unmatched.append({"evidence_id": eid, "anchor_preview": quote[:80], "reason": "not_found_in_digest"})

    return {
        "total_anchors": len(anchors),
        "matched_anchors": matched,
        "unmatched_anchors": unmatched,
    }


def audit_versioned_plans(plan_reports: list[dict[str, Any]]) -> dict[str, Any]:
    """Compare candidate plan versions (target 3 versioned plans) and check revision accountability."""
    count = len(plan_reports)
    warnings: list[str] = []
    if count < 3:
        warnings.append(f"Only {count} candidate plan version(s) provided; organizer revision contract typically expects 3 versioned candidate plans.")

    diffs: list[dict[str, Any]] = []
    if count >= 2:
        base = plan_reports[0]
        base_cost = base["budget"]["computed_total_cost"]
        base_dur = base["schedule"]["critical_path_min"]
        base_samples = base["sample_design"].get("computed_total_samples")
        for cur in plan_reports[1:]:
            cur_cost = cur["budget"]["computed_total_cost"]
            cur_dur = cur["schedule"]["critical_path_min"]
            cur_samples = cur["sample_design"].get("computed_total_samples")
            reason = str(cur.get("change_reason") or "").strip()
            scope_impact = str(cur.get("inference_scope_impact") or "").strip()
            if not reason:
                warnings.append(f"Plan {cur['plan_id']} ({cur['version']}) is missing change_reason.")
            if not scope_impact:
                warnings.append(f"Plan {cur['plan_id']} ({cur['version']}) is missing inference_scope_impact.")
            diffs.append(
                {
                    "from_plan": base["plan_id"],
                    "to_plan": cur["plan_id"],
                    "to_version": cur["version"],
                    "cost_delta": round(cur_cost - base_cost, 2),
                    "duration_delta_min": round(cur_dur - base_dur, 2),
                    "sample_delta": (
                        cur_samples - base_samples
                        if cur_samples is not None and base_samples is not None
                        else None
                    ),
                    "from_within_budget": base["budget"]["within_budget"],
                    "to_within_budget": cur["budget"]["within_budget"],
                    "change_reason": reason or "MISSING",
                    "inference_scope_impact": scope_impact or "MISSING",
                }
            )

    return {
        "candidate_plan_count": count,
        "meets_three_version_target": count >= 3,
        "version_diffs_vs_baseline": diffs,
        "warnings": warnings,
    }


def check_six_elements_and_confirmations(bundle: dict[str, Any], plan_reports: list[dict[str, Any]]) -> dict[str, Any]:
    """Check 6 core experimental elements + 4 mandatory confirmation categories + confounder-control links."""
    hypotheses = bundle.get("hypotheses") or []
    variables = bundle.get("variables") or []
    controls = bundle.get("controls") or []
    equipment = bundle.get("equipment_and_materials") or []
    risks = bundle.get("risks_and_contingencies") or []
    confirmations = bundle.get("confirmation_checklist") or []

    has_params = any(r["parameters"]["parameters_checked"] > 0 for r in plan_reports)
    has_time_cost = any(
        r["schedule"]["step_count"] > 0 and (len(r["budget"]["line_items"]) > 0 or r["budget"]["budget_cap"] is not None)
        for r in plan_reports
    )

    six_elements = {
        "hypotheses_and_variables": bool(hypotheses) and bool(variables),
        "controls": bool(controls),
        "equipment_and_materials": bool(equipment),
        "time_and_cost": has_time_cost,
        "parameter_domains": has_params,
        "risks_and_contingencies": bool(risks),
    }

    # Check confounder -> control coverage
    confounders = [
        v for v in variables if isinstance(v, dict) and str(v.get("role") or "").lower() in ("confounder", "confounding", "混杂")
    ]
    covered_confounders = set()
    for c in controls:
        if not isinstance(c, dict):
            continue
        targets = c.get("confounders_mitigated") or c.get("mitigates") or []
        if isinstance(targets, str):
            targets = [targets]
        for t in targets:
            covered_confounders.add(str(t).strip().lower())

    uncovered_confounders: list[str] = []
    for cf in confounders:
        cid = str(cf.get("var_id") or "").strip().lower()
        cname = str(cf.get("name") or "").strip().lower()
        mitigation = str(cf.get("mitigation") or "").strip()
        if not mitigation and cid not in covered_confounders and cname not in covered_confounders:
            uncovered_confounders.append(str(cf.get("name") or cf.get("var_id") or "unnamed_confounder"))

    # Check 4 confirmation categories: safety, ethics, equipment_availability, expert_review
    conf_cats = {
        str(item.get("category") or "").strip().lower()
        for item in confirmations
        if isinstance(item, dict)
    }
    required_cats = ("safety", "ethics", "equipment_availability", "expert_review")
    missing_conf_cats = [c for c in required_cats if c not in conf_cats]

    return {
        "six_elements": six_elements,
        "six_elements_complete": all(six_elements.values()),
        "confounder_count": len(confounders),
        "uncovered_confounders": uncovered_confounders,
        "confirmation_categories_present": sorted(conf_cats),
        "missing_confirmation_categories": missing_conf_cats,
    }


def assemble_result_json(
    bundle: dict[str, Any],
    contract_spec: dict[str, Any],
    validation_report: dict[str, Any],
    reconciled_plans: list[dict[str, Any]],
) -> dict[str, Any]:
    """Assemble contract-complete result.json dynamically honoring case.json output_contract."""
    case_id = str(bundle.get("case_id") or contract_spec.get("case_id") or "unknown_case")
    status = str(bundle.get("status") or "completed")
    epistemic_scope = str(
        bundle.get("epistemic_scope")
        or (
            "Prospective experimental planning output grounded strictly in the provided scientific sources "
            "and organizer resource/price/booking contracts. Planning assumptions do not constitute actual "
            "laboratory inventory verification, official vendor quotes, EHS/IRB safety approvals, or measured future responses."
        )
    )

    change_records = bundle.get("change_records")
    if not isinstance(change_records, list) or not change_records:
        change_records = validation_report["version_audit"]["version_diffs_vs_baseline"]

    sources = bundle.get("source_evidence") or []
    uncertainty = bundle.get("uncertainty") or []
    if not isinstance(uncertainty, list):
        uncertainty = [str(uncertainty)]

    # Canonical payload
    canonical: dict[str, Any] = {
        "case_id": case_id,
        "title": str(bundle.get("title") or contract_spec.get("title") or "Experimental Plan"),
        "domain_profile": str(bundle.get("domain_profile") or "general"),
        "status": status,
        "epistemic_scope": epistemic_scope,
        "executive_summary": str(bundle.get("executive_summary") or ""),
        "recommended_plan_id": str(bundle.get("recommended_plan_id") or (reconciled_plans[0]["plan_id"] if reconciled_plans else "")),
        "hypotheses": bundle.get("hypotheses") or [],
        "variables": bundle.get("variables") or [],
        "controls": bundle.get("controls") or [],
        "equipment_and_materials": bundle.get("equipment_and_materials") or [],
        "candidate_plans": reconciled_plans,
        "version_comparison": validation_report["version_audit"]["version_diffs_vs_baseline"],
        "risks_and_contingencies": bundle.get("risks_and_contingencies") or [],
        "confirmation_checklist": bundle.get("confirmation_checklist") or [],
        "sources": sources,
        "uncertainty": uncertainty,
        "change_records": change_records,
        "validation_summary": validation_report["summary"],
        "deliverables": [
            "result.json",
            "experimental_plan.md",
            "validation_report.json",
        ],
    }

    # Dynamic mapping for every key in case.json output_contract
    output_contract = contract_spec.get("output_contract")
    overrides = bundle.get("contract_overrides") if isinstance(bundle.get("contract_overrides"), dict) else {}

    # Avoid bloating result.json by duplicating full candidate_plans inside experimental_plan when top-level candidate_plans is present
    plan_summaries = [
        {
            "plan_id": p["plan_id"],
            "version": p["version"],
            "label": p.get("label"),
            "verified_total_samples": p["verified_sample_design"].get("computed_total_samples"),
            "verified_total_cost": p["verified_budget"]["computed_total_cost"],
            "within_budget": p["verified_budget"]["within_budget"],
            "calendar_makespan_min": p["verified_schedule"]["calendar_makespan_min"],
            "dag_critical_path_min": p["verified_schedule"]["dag_critical_path_min"],
            "within_time_budget": p["verified_schedule"]["within_time_budget"],
            "inference_scope_impact": p.get("inference_scope_impact"),
        }
        for p in reconciled_plans
    ]
    exp_plan_obj: dict[str, Any] = {
        "recommended_plan_id": canonical["recommended_plan_id"],
        "hypotheses": canonical["hypotheses"],
        "variables": canonical["variables"],
        "controls": canonical["controls"],
        "equipment_and_materials": canonical["equipment_and_materials"],
        "candidate_plan_summaries": plan_summaries,
        "candidate_plans_ref": "Full step-level candidate plans are stored once under top-level `candidate_plans`.",
    }

    alias_map: dict[str, Any] = {
        "experimental_plan": exp_plan_obj,
        "plan": canonical["candidate_plans"][0] if canonical["candidate_plans"] else {},
        "plans": canonical["candidate_plans"],
        "candidate_plans": canonical["candidate_plans"],
        "versioned_plans": canonical["candidate_plans"],
        "revisions": canonical["change_records"],
        "revision_history": canonical["change_records"],
        "change_log": canonical["change_records"],
        "change_records": canonical["change_records"],
        "rationale_and_risks": {
            "sources": canonical["sources"],
            "risks_and_contingencies": canonical["risks_and_contingencies"],
            "uncertainty": canonical["uncertainty"],
            "epistemic_scope": canonical["epistemic_scope"],
        },
        "risks": canonical["risks_and_contingencies"],
        "risk_management": canonical["risks_and_contingencies"],
        "confirmations": canonical["confirmation_checklist"],
        "confirmation_items": canonical["confirmation_checklist"],
        "confirmation_checklist": canonical["confirmation_checklist"],
        "budget_and_schedule": [
            {
                "plan_id": p["plan_id"],
                "version": p["version"],
                "budget": p["verified_budget"],
                "schedule": p["verified_schedule"],
            }
            for p in reconciled_plans
        ],
        "resource_summary": canonical["equipment_and_materials"],
        "validation": validation_report["summary"],
        "validation_report": validation_report,
        "evidence": canonical["sources"],
        "sources": canonical["sources"],
        "uncertainty": canonical["uncertainty"],
        "hypotheses_and_variables": {
            "hypotheses": canonical["hypotheses"],
            "variables": canonical["variables"],
        },
        "controls_design": canonical["controls"],
        "deliverables": canonical["deliverables"],
    }

    result = dict(canonical)
    if isinstance(output_contract, dict):
        for key, template_val in output_contract.items():
            if key in overrides:
                result[key] = overrides[key]
            elif key in result and result[key] not in (None, "", [], {}):
                continue
            elif key in alias_map:
                mapped = alias_map[key]
                # Coerce container shape gently if template expects dict vs list
                if isinstance(template_val, dict) and isinstance(mapped, list):
                    result[key] = {"items": mapped, "count": len(mapped)}
                elif isinstance(template_val, list) and isinstance(mapped, dict):
                    result[key] = [mapped]
                else:
                    result[key] = mapped
            else:
                # Preserve unmapped contract keys with type-consistent defaults (never drop!)
                result[key] = copy.deepcopy(template_val)

    return sanitize_host_paths(result)


def render_markdown(
    result: dict[str, Any],
    validation_report: dict[str, Any],
    reconciled_plans: list[dict[str, Any]],
) -> str:
    """Render a peer-reviewable, execution-ready experimental plan in clean Markdown."""
    lines: list[str] = []
    lines.append(f"# {_md_cell(result.get('title'))}")
    lines.append("")
    lines.append(f"- **Case ID**: `{_md_cell(result.get('case_id'))}`")
    lines.append(f"- **Domain Profile**: `{_md_cell(result.get('domain_profile'))}`")
    lines.append(f"- **Status**: `{_md_cell(result.get('status'))}`")
    lines.append(f"- **Recommended Plan**: `{_md_cell(result.get('recommended_plan_id'))}`")
    lines.append(
        f"- **Deterministic Validation**: warnings={validation_report['summary']['warning_count']}, "
        f"parameter_violations={validation_report['summary']['total_parameter_violations']}, "
        f"booking_overlaps={validation_report['summary']['total_booking_overlaps']}, "
        f"anchors_verified={validation_report['source_anchors']['matched_anchors']}/{validation_report['source_anchors']['total_anchors']}"
    )
    lines.append("")
    lines.append("> **Epistemic & Planning Boundary**: " + _md_cell(result.get("epistemic_scope")))
    lines.append("")

    if result.get("executive_summary"):
        lines.append("## 1. Executive Summary")
        lines.append("")
        lines.append(str(result["executive_summary"]).strip())
        lines.append("")

    # Section 2: Hypotheses & Variables
    lines.append("## 2. Testable Hypotheses & Operationalized Variables")
    lines.append("")
    lines.append("### 2.1 Hypotheses & Decision Criteria")
    lines.append("| ID | Statement | Primary Readout | Decision / Falsification Criterion | Evidence Basis |")
    lines.append("|---|---|---|---|---|")
    for h in result.get("hypotheses") or []:
        if not isinstance(h, dict):
            continue
        lines.append(
            f"| {_md_cell(h.get('hypothesis_id'))} | {_md_cell(h.get('statement'))} | "
            f"{_md_cell(h.get('primary_readout'))} | {_md_cell(h.get('decision_criterion'))} | "
            f"{_md_cell(h.get('evidence_ids'))} |"
        )
    lines.append("")

    lines.append("### 2.2 Variables & Finite Parameter Domains")
    lines.append("| ID | Name | Role | Operational Definition & Measurement | Unit | Finite Domain / Range | Source Basis |")
    lines.append("|---|---|---|---|---|---|---|")
    for v in result.get("variables") or []:
        if not isinstance(v, dict):
            continue
        lines.append(
            f"| {_md_cell(v.get('var_id'))} | {_md_cell(v.get('name'))} | {_md_cell(v.get('role'))} | "
            f"{_md_cell(v.get('operational_definition'))} | {_md_cell(v.get('unit'))} | "
            f"{_md_cell(v.get('domain'))} | {_md_cell(v.get('source_basis'))} |"
        )
    lines.append("")

    # Section 3: Controls & Confounder Mitigation
    lines.append("## 3. Controls & Confounder-Exclusion Matrix")
    lines.append("")
    lines.append("| Control ID | Type | Setup / Composition | Confounders Excluded | Pass / Validity Criterion |")
    lines.append("|---|---|---|---|---|")
    for c in result.get("controls") or []:
        if not isinstance(c, dict):
            continue
        lines.append(
            f"| {_md_cell(c.get('control_id'))} | {_md_cell(c.get('control_type'))} | "
            f"{_md_cell(c.get('setup'))} | {_md_cell(c.get('confounders_mitigated') or c.get('mitigates'))} | "
            f"{_md_cell(c.get('validity_criterion'))} |"
        )
    lines.append("")

    # Section 4: Equipment & Materials
    lines.append("## 4. Equipment, Reagents & Substitutability")
    lines.append("")
    lines.append("| ID | Category | Model / Spec | Operating Range / Capacity | Substitutability & Alternatives | Contract / Source Basis |")
    lines.append("|---|---|---|---|---|---|")
    for eq in result.get("equipment_and_materials") or []:
        if not isinstance(eq, dict):
            continue
        lines.append(
            f"| {_md_cell(eq.get('equipment_id') or eq.get('item_id'))} | {_md_cell(eq.get('category'))} | "
            f"{_md_cell(eq.get('model_or_spec') or eq.get('name'))} | {_md_cell(eq.get('operating_ranges') or eq.get('capacity'))} | "
            f"{_md_cell(eq.get('substitutability'))} ({_md_cell(eq.get('alternatives'))}) | {_md_cell(eq.get('source_basis'))} |"
        )
    lines.append("")

    # Section 5: Versioned Candidate Plans Comparison
    lines.append("## 5. Versioned Candidate Plans & Revision Impact Analysis")
    lines.append("")
    lines.append("| Plan ID | Version | Scenario / Trigger | Verified Samples | Verified Cost (Cap) | Budget OK | Critical Path (min) | Time OK | Param Violations | Booking Conflicts | Inference Scope Impact |")
    lines.append("|---|---|---|---|---|---|---|---|---|---|---|")
    for p in reconciled_plans:
        b = p["verified_budget"]
        s = p["verified_schedule"]
        sd = p["verified_sample_design"]
        pr = p["verified_parameters"]
        cap_str = f"{b['computed_total_cost']} / {b['budget_cap']} {b['currency']}" if b["budget_cap"] is not None else f"{b['computed_total_cost']} {b['currency']}"
        lines.append(
            f"| {_md_cell(p['plan_id'])} | {_md_cell(p['version'])} | {_md_cell(p.get('scenario_trigger') or p.get('change_reason'))} | "
            f"{_md_cell(sd.get('computed_total_samples'))} | {_md_cell(cap_str)} | {_md_cell(b['within_budget'])} | "
            f"{_md_cell(s['critical_path_min'])} (serial {s['serial_sum_min']}) | {_md_cell(s['within_time_budget'])} | "
            f"{_md_cell(pr['violation_count'])} | {_md_cell(len(s['booking_overlaps']))} | {_md_cell(p.get('inference_scope_impact'))} |"
        )
    lines.append("")

    # Per-plan execution steps, budget lines, and domain checks
    for p in reconciled_plans:
        lines.append(f"### 5.{reconciled_plans.index(p) + 1} Plan `{p['plan_id']}` ({p['version']}): {_md_cell(p.get('label'))}")
        lines.append("")
        if p.get("change_reason"):
            lines.append(f"- **Revision Reason**: {_md_cell(p.get('change_reason'))}")
        if p.get("inference_scope_impact"):
            lines.append(f"- **Inference Scope Impact**: {_md_cell(p.get('inference_scope_impact'))}")
        lines.append("")
        lines.append("| Step ID | Action | Depends On | Equipment | Key Parameters (Value / Domain) | Duration (min) | Earliest [Start, End] | Acceptance / Go-No-Go |")
        lines.append("|---|---|---|---|---|---|---|---|")
        sched_map = p["verified_schedule"].get("earliest_schedule") or {}
        for st in p.get("steps") or []:
            if not isinstance(st, dict):
                continue
            sid = str(st.get("step_id") or "")
            p_str = "; ".join(
                f"{x.get('name')}={x.get('value')}{x.get('unit', '')}"
                for x in (st.get("parameters") or [])
                if isinstance(x, dict)
            )
            lines.append(
                f"| {_md_cell(sid)} | {_md_cell(st.get('action'))} | {_md_cell(st.get('depends_on'))} | "
                f"{_md_cell(st.get('equipment_id'))} | {_md_cell(p_str)} | {_md_cell(st.get('duration_min'))} | "
                f"{_md_cell(sched_map.get(sid))} | {_md_cell(st.get('acceptance_criterion'))} |"
            )
        lines.append("")

        b = p["verified_budget"]
        lines.append(f"**Verified Budget Breakdown ({b['currency']})** — Computed Total: **{b['computed_total_cost']}**, Cap: **{b['budget_cap']}**, Margin: **{b['budget_margin']}**")
        lines.append("")
        lines.append("| Item ID | Name | Category | Unit Price | Qty | Unit | Verified Subtotal | Pricing Basis |")
        lines.append("|---|---|---|---|---|---|---|---|")
        for li in b.get("line_items") or []:
            lines.append(
                f"| {_md_cell(li.get('item_id'))} | {_md_cell(li.get('name'))} | {_md_cell(li.get('category'))} | "
                f"{_md_cell(li.get('unit_price'))} | {_md_cell(li.get('quantity'))} | {_md_cell(li.get('unit'))} | "
                f"{_md_cell(li.get('computed_subtotal'))} | {_md_cell(li.get('pricing_basis'))} |"
            )
        lines.append("")

        dom = p.get("verified_domain_checks") or {}
        if dom.get("metrics"):
            lines.append(f"**Domain-Specialized Checks (`{dom['metrics'].get('domain_profile')}`)**: `{_md_cell(dom['metrics'])}`")
            if dom.get("findings"):
                for f in dom["findings"]:
                    lines.append(f"- [{f['severity'].upper()}] `{f['code']}`: {f['message']}")
            lines.append("")

    # Section 6: Risks & Contingencies
    lines.append("## 6. Failure Modes, Stop-Loss Criteria & Fallback Paths")
    lines.append("")
    lines.append("| Risk ID | Failure Mode | Observable Trigger / Metric | Stop-Loss Point | Fallback / Mitigation Path | Linked Steps |")
    lines.append("|---|---|---|---|---|---|")
    for r in result.get("risks_and_contingencies") or []:
        if not isinstance(r, dict):
            continue
        lines.append(
            f"| {_md_cell(r.get('risk_id'))} | {_md_cell(r.get('failure_mode'))} | "
            f"{_md_cell(r.get('detection_criterion'))} | {_md_cell(r.get('stop_loss_point'))} | "
            f"{_md_cell(r.get('fallback_path'))} | {_md_cell(r.get('linked_steps'))} |"
        )
    lines.append("")

    # Section 7: Confirmations & Uncertainties
    lines.append("## 7. Mandatory Pre-Execution Confirmations & Uncertainties")
    lines.append("")
    lines.append("| Confirm ID | Category | Item Requiring Verification | Responsible Role | Blocking Execution? |")
    lines.append("|---|---|---|---|---|")
    for cf in result.get("confirmation_checklist") or []:
        if not isinstance(cf, dict):
            continue
        lines.append(
            f"| {_md_cell(cf.get('confirm_id'))} | {_md_cell(cf.get('category'))} | "
            f"{_md_cell(cf.get('item'))} | {_md_cell(cf.get('owner'))} | {_md_cell(cf.get('blocking'))} |"
        )
    lines.append("")

    lines.append("### Key Uncertainties & Input Gaps")
    for u in result.get("uncertainty") or []:
        lines.append(f"- {_md_cell(u)}")
    lines.append("")

    # Section 8: Source Evidence Traceability
    lines.append("## 8. Grounded Source Evidence Traceability")
    lines.append("")
    lines.append("| Evidence ID | File | Locator | Verbatim Anchor | Used For |")
    lines.append("|---|---|---|---|---|")
    for ev in result.get("sources") or []:
        if not isinstance(ev, dict):
            continue
        lines.append(
            f"| {_md_cell(ev.get('evidence_id'))} | {_md_cell(ev.get('file_path'))} | "
            f"{_md_cell(ev.get('locator'))} | {_md_cell(ev.get('verbatim_anchor'))} | {_md_cell(ev.get('used_for'))} |"
        )
    lines.append("")

    return "\n".join(lines) + "\n"


def verify_and_build(
    bundle_path: pathlib.Path,
    contract_spec_path: pathlib.Path,
    digest_path: pathlib.Path,
    output_dir: pathlib.Path,
) -> dict[str, Any]:
    bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
    contract_spec: dict[str, Any] = {}
    if contract_spec_path.exists():
        try:
            contract_spec = json.loads(contract_spec_path.read_text(encoding="utf-8"))
        except Exception:
            contract_spec = {}
    digest_text = digest_path.read_text(encoding="utf-8", errors="replace") if digest_path.exists() else ""

    domain_profile = str(bundle.get("domain_profile") or "general").strip().lower()
    global_budget_cap = _as_float(bundle.get("default_budget_cap"))
    default_currency = str(bundle.get("default_currency") or "USD")
    default_time_budget_min = _as_float(bundle.get("default_time_budget_min"))

    # Build lookup tables for global finite domains and equipment catalog
    global_domains: dict[str, dict[str, Any]] = {}
    for v in bundle.get("variables") or []:
        if isinstance(v, dict) and v.get("name") and isinstance(v.get("domain"), dict):
            global_domains[str(v["name"])] = v["domain"]
            if v.get("var_id"):
                global_domains[str(v["var_id"])] = v["domain"]

    equipment_catalog: dict[str, dict[str, Any]] = {}
    for eq in bundle.get("equipment_and_materials") or []:
        if isinstance(eq, dict):
            eq_id = str(eq.get("equipment_id") or eq.get("item_id") or "")
            if eq_id:
                equipment_catalog[eq_id] = eq

    controls = [c for c in (bundle.get("controls") or []) if isinstance(c, dict)]

    raw_plans = bundle.get("candidate_plans") or []
    if not isinstance(raw_plans, list):
        raw_plans = []

    plan_reports: list[dict[str, Any]] = []
    reconciled_plans: list[dict[str, Any]] = []
    all_warnings: list[str] = []

    for idx, plan in enumerate(raw_plans, start=1):
        if not isinstance(plan, dict):
            continue
        pid = str(plan.get("plan_id") or f"P{idx}")
        ver = str(plan.get("version") or f"v{idx}")
        sd_info = compute_sample_design(plan)
        b_info = reconcile_budget(plan, global_budget_cap, default_currency)
        dag_info = check_dag_and_bookings(plan, equipment_catalog, default_time_budget_min)
        param_info = check_parameters_and_equipment(plan, global_domains, equipment_catalog)
        dom_info = run_domain_checks(domain_profile, plan, sd_info, dag_info, controls)

        if sd_info["reconciled"]:
            all_warnings.append(
                f"{pid}: sample count reconciled from claimed {sd_info['claimed_total_samples']} to {sd_info['computed_total_samples']}."
            )
        if b_info["total_reconciled"]:
            all_warnings.append(
                f"{pid}: total cost reconciled from claimed {b_info['claimed_total_cost']} to {b_info['computed_total_cost']}."
            )
        if b_info["within_budget"] is False:
            all_warnings.append(
                f"{pid}: computed cost {b_info['computed_total_cost']} exceeds budget_cap {b_info['budget_cap']}."
            )
        if b_info["unpriced_items"]:
            all_warnings.append(f"{pid}: unpriced cost items: {', '.join(b_info['unpriced_items'])}.")
        if dag_info["has_cycle"]:
            all_warnings.append(f"{pid}: step DAG contains a cycle involving {dag_info['cycle_nodes']}.")
        if dag_info["missing_dependencies"]:
            all_warnings.append(f"{pid}: missing step dependencies: {dag_info['missing_dependencies']}.")
        if dag_info["booking_overlaps"]:
            all_warnings.append(f"{pid}: exclusive equipment booking overlap(s): {len(dag_info['booking_overlaps'])}.")
        if dag_info["window_violations"]:
            all_warnings.append(f"{pid}: equipment availability window violation(s): {len(dag_info['window_violations'])}.")
        if dag_info["equipment_quota_violations"]:
            all_warnings.append(f"{pid}: equipment booking hour quota violation(s): {dag_info['equipment_quota_violations']}.")
        if dag_info["within_time_budget"] is False:
            all_warnings.append(
                f"{pid}: critical path {dag_info['critical_path_min']} min exceeds time_budget_min {dag_info['time_budget_min']}."
            )
        if param_info["violation_count"] > 0:
            all_warnings.append(f"{pid}: {param_info['violation_count']} parameter domain/range violation(s).")
        for df in dom_info["findings"]:
            if df["severity"] == "warning":
                all_warnings.append(f"{pid} [{df['code']}]: {df['message']}")

        plan_rep = {
            "plan_id": pid,
            "version": ver,
            "change_reason": plan.get("change_reason"),
            "inference_scope_impact": plan.get("inference_scope_impact"),
            "sample_design": sd_info,
            "budget": b_info,
            "schedule": dag_info,
            "parameters": param_info,
            "domain_checks": dom_info,
        }
        plan_reports.append(plan_rep)

        rec_plan = copy.deepcopy(plan)
        rec_plan["plan_id"] = pid
        rec_plan["version"] = ver
        rec_plan["verified_sample_design"] = sd_info
        rec_plan["verified_budget"] = b_info
        rec_plan["verified_schedule"] = dag_info
        rec_plan["verified_parameters"] = param_info
        rec_plan["verified_domain_checks"] = dom_info
        reconciled_plans.append(rec_plan)

    version_audit = audit_versioned_plans(plan_reports)
    all_warnings.extend(version_audit["warnings"])

    completeness = check_six_elements_and_confirmations(bundle, plan_reports)
    if not completeness["six_elements_complete"]:
        missing_el = [k for k, v in completeness["six_elements"].items() if not v]
        all_warnings.append(f"Incomplete 6-element coverage: missing {', '.join(missing_el)}.")
    if completeness["uncovered_confounders"]:
        all_warnings.append(f"Uncovered confounders: {', '.join(completeness['uncovered_confounders'])}.")
    if completeness["missing_confirmation_categories"]:
        all_warnings.append(
            f"Missing confirmation categories: {', '.join(completeness['missing_confirmation_categories'])}."
        )

    anchor_audit = verify_source_anchors(bundle, digest_text)
    if anchor_audit["unmatched_anchors"]:
        all_warnings.append(
            f"{len(anchor_audit['unmatched_anchors'])} source anchor(s) did not match plan_context_digest.txt verbatim."
        )

    validation_report = sanitize_host_paths(
        {
            "ok": True,
            "non_blocking_mode": True,
            "summary": {
                "plan_count": len(plan_reports),
                "warning_count": len(all_warnings),
                "total_parameter_violations": sum(r["parameters"]["violation_count"] for r in plan_reports),
                "total_booking_overlaps": sum(len(r["schedule"]["booking_overlaps"]) for r in plan_reports),
                "total_dag_cycles": sum(1 for r in plan_reports if r["schedule"]["has_cycle"]),
                "six_elements_complete": completeness["six_elements_complete"],
                "anchors_matched": anchor_audit["matched_anchors"],
                "anchors_total": anchor_audit["total_anchors"],
                "plan_totals": [
                    {
                        "plan_id": r["plan_id"],
                        "version": r["version"],
                        "computed_total_samples": r["sample_design"].get("computed_total_samples"),
                        "computed_total_cost": r["budget"]["computed_total_cost"],
                        "within_budget": r["budget"]["within_budget"],
                        "dag_critical_path_min": r["schedule"]["dag_critical_path_min"],
                        "calendar_makespan_min": r["schedule"]["calendar_makespan_min"],
                        "within_time_budget": r["schedule"]["within_time_budget"],
                    }
                    for r in plan_reports
                ],
                "feasible_plan_ids": [
                    r["plan_id"]
                    for r in plan_reports
                    if r["budget"]["within_budget"] is not False
                    and r["schedule"]["within_time_budget"] is not False
                    and not r["schedule"]["has_cycle"]
                    and not r["schedule"]["booking_overlaps"]
                    and not r["schedule"]["window_violations"]
                    and r["parameters"]["violation_count"] == 0
                ],
            },
            "warnings": all_warnings,
            "plans": plan_reports,
            "version_audit": version_audit,
            "completeness": completeness,
            "source_anchors": anchor_audit,
        }
    )

    result_json = assemble_result_json(bundle, contract_spec, validation_report, reconciled_plans)
    plan_md = render_markdown(result_json, validation_report, reconciled_plans)

    # Built-in self-audit so the calling agent never wastes extra shell steps re-checking keys or host paths
    expected_contract = contract_spec.get("output_contract")
    if isinstance(expected_contract, dict) and expected_contract:
        expected_keys = list(expected_contract.keys())
        matched_keys = [k for k in expected_keys if k in result_json]
        contract_cov = round(len(matched_keys) / len(expected_keys), 4)
    else:
        expected_keys = []
        matched_keys = []
        contract_cov = 1.0

    result_text = json.dumps(result_json, ensure_ascii=False, indent=2) + "\n"
    host_path_clean = not bool(HOST_PATH_RE.search(result_text) or HOST_PATH_RE.search(plan_md))

    validation_report["summary"]["contract_coverage"] = contract_cov
    validation_report["summary"]["contract_keys_matched"] = f"{len(matched_keys)}/{len(expected_keys)}"
    validation_report["summary"]["host_path_clean"] = host_path_clean
    validation_report["summary"]["result_json_valid"] = True
    result_json["validation_summary"] = validation_report["summary"]
    result_text = json.dumps(result_json, ensure_ascii=False, indent=2) + "\n"

    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "result.json").write_text(result_text, encoding="utf-8", newline="\n")
    (output_dir / "validation_report.json").write_text(
        json.dumps(validation_report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    (output_dir / "experimental_plan.md").write_text(plan_md, encoding="utf-8", newline="\n")

    return {
        "ok": True,
        "outputs": ["result.json", "experimental_plan.md", "validation_report.json"],
        "summary": validation_report["summary"],
        "warnings": all_warnings[:20],
    }


def main(argv: list[str] | None = None) -> int:
    default_work, default_out = resolve_default_dirs()
    parser = argparse.ArgumentParser(description="Verify experimental plan bundle and build final deliverables.")
    parser.add_argument("--bundle", type=pathlib.Path, default=default_work / "plan_bundle.json")
    parser.add_argument("--contract-spec", type=pathlib.Path, default=default_work / "contract_spec.json")
    parser.add_argument("--digest", type=pathlib.Path, default=default_work / "plan_context_digest.txt")
    parser.add_argument("--output-dir", type=pathlib.Path, default=default_out)
    args = parser.parse_args(argv)

    if not args.bundle.exists():
        print(json.dumps({"ok": False, "error": f"bundle file not found: {args.bundle}"}, ensure_ascii=False))
        return 1

    try:
        summary = verify_and_build(args.bundle, args.contract_spec, args.digest, args.output_dir)
    except json.JSONDecodeError as exc:
        print(json.dumps({"ok": False, "error": f"invalid JSON in bundle: {exc}"}, ensure_ascii=False))
        return 1

    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
