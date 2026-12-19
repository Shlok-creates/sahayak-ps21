"""Exam paper blueprint solver (PuLP CBC primary + greedy fallback) and quality card."""

from dataclasses import dataclass
import logging
import time
import uuid

import pulp

from app.config import get_settings
from app.models import Question, QuestionStatus

logger = logging.getLogger(__name__)


class InsufficientCandidatesError(Exception):
    """Raised when approved candidates cannot satisfy blueprint marks or difficulty."""

    def __init__(self, *, missing_marks: int, missing_difficulty: dict[str, int]) -> None:
        self.missing_marks = missing_marks
        self.missing_difficulty = missing_difficulty
        super().__init__("Insufficient approved candidate questions for blueprint.")


@dataclass
class SolvedPaper:
    """Output of the blueprint solver across 1..3 sets."""

    method: str  # "pulp" | "greedy"
    sets: dict[str, list[Question]]
    per_set_totals: dict[str, int]
    quality_card: dict


SET_LABELS = ("A", "B", "C")


def _band_bounds(total_marks: int, target_pct: int) -> tuple[float, float]:
    low = max(0.0, ((target_pct - 5) / 100.0) * total_marks)
    high = min(float(total_marks), ((target_pct + 5) / 100.0) * total_marks)
    return low, high


def _log_insufficient_candidates(
    candidates: list[Question],
    *,
    total_marks: int,
    num_sets: int,
    difficulty_targets: dict[str, int],
    reason: str,
) -> None:
    counts_by_band = {"easy": 0, "medium": 0, "hard": 0}
    marks_by_band = {"easy": 0, "medium": 0, "hard": 0}
    for q in candidates:
        band = q.difficulty.value
        counts_by_band[band] += 1
        marks_by_band[band] += q.marks
    logger.warning(
        "Insufficient candidates for blueprint (%s): total_candidates=%d counts_by_difficulty=%s marks_by_difficulty=%s target_marks=%d sets=%d target_pct=%s",
        reason,
        len(candidates),
        counts_by_band,
        marks_by_band,
        total_marks,
        num_sets,
        difficulty_targets,
    )


def _check_basic_sufficiency(
    candidates: list[Question],
    total_marks: int,
    difficulty_targets: dict[str, int],
) -> None:
    avail_total = sum(q.marks for q in candidates)
    avail_by_band = {"easy": 0, "medium": 0, "hard": 0}
    for q in candidates:
        avail_by_band[q.difficulty.value] += q.marks

    missing_by_band: dict[str, int] = {}
    for band, pct in difficulty_targets.items():
        min_needed, _ = _band_bounds(total_marks, pct)
        if avail_by_band[band] < min_needed:
            missing_by_band[band] = int(round(min_needed - avail_by_band[band]))

    missing_total = max(0, total_marks - avail_total)
    if missing_total > 0 or missing_by_band:
        _log_insufficient_candidates(
            candidates,
            total_marks=total_marks,
            num_sets=1,
            difficulty_targets=difficulty_targets,
            reason="basic_sufficiency",
        )
        raise InsufficientCandidatesError(
            missing_marks=missing_total,
            missing_difficulty=missing_by_band,
        )


def _overlap_ok(set_list: list[list[Question]]) -> bool:
    for i in range(len(set_list)):
        ids_i = {q.id for q in set_list[i]}
        if not ids_i:
            return False
        for j in range(i + 1, len(set_list)):
            ids_j = {q.id for q in set_list[j]}
            if not ids_j:
                return False
            shared = len(ids_i & ids_j)
            if shared > 0.30 * len(ids_i) or shared > 0.30 * len(ids_j):
                return False
    return True


def _solve_with_pulp(
    candidates: list[Question],
    *,
    total_marks: int,
    num_sets: int,
    difficulty_targets: dict[str, int],
    unit_ids_filter: set[uuid.UUID],
    timeout_seconds: int,
) -> list[list[Question]] | None:
    prob = pulp.LpProblem("ps21_paper_blueprint", pulp.LpMinimize)
    n = len(candidates)

    x = {
        (s, i): pulp.LpVariable(f"x_{s}_{i}", cat="Binary")
        for s in range(num_sets)
        for i in range(n)
    }

    dev_vars = []
    for s in range(num_sets):
        # Total marks exact
        prob += (
            pulp.lpSum(candidates[i].marks * x[(s, i)] for i in range(n)) == total_marks,
            f"total_marks_s{s}",
        )

        # Difficulty band within +/- 5 percentage points
        for band, pct in difficulty_targets.items():
            band_indices = [i for i, q in enumerate(candidates) if q.difficulty.value == band]
            band_marks = pulp.lpSum(candidates[i].marks * x[(s, i)] for i in band_indices)
            low, high = _band_bounds(total_marks, pct)
            prob += band_marks >= low, f"diff_min_{band}_s{s}"
            prob += band_marks <= high, f"diff_max_{band}_s{s}"

            target_m = (pct / 100.0) * total_marks
            d_pos = pulp.LpVariable(f"dev_pos_{band}_s{s}", lowBound=0)
            d_neg = pulp.LpVariable(f"dev_neg_{band}_s{s}", lowBound=0)
            prob += band_marks - target_m == d_pos - d_neg, f"diff_dev_{band}_s{s}"
            dev_vars.extend([d_pos, d_neg])

    # Pairwise overlap <= 30% of questions in each set
    for s1 in range(num_sets):
        count_s1 = pulp.lpSum(x[(s1, i)] for i in range(n))
        for s2 in range(s1 + 1, num_sets):
            count_s2 = pulp.lpSum(x[(s2, i)] for i in range(n))
            overlaps = []
            for i in range(n):
                y = pulp.LpVariable(f"ov_{s1}_{s2}_{i}", cat="Binary")
                prob += y >= x[(s1, i)] + x[(s2, i)] - 1, f"ov_lb_{s1}_{s2}_{i}"
                prob += y <= x[(s1, i)], f"ov_ub1_{s1}_{s2}_{i}"
                prob += y <= x[(s2, i)], f"ov_ub2_{s1}_{s2}_{i}"
                overlaps.append(y)
            overlap_sum = pulp.lpSum(overlaps)
            prob += overlap_sum <= 0.30 * count_s1, f"ov_cap1_{s1}_{s2}"
            prob += overlap_sum <= 0.30 * count_s2, f"ov_cap2_{s1}_{s2}"

    # Unit coverage variables (encourage hitting all selected units)
    unit_cov_penalties = []
    for u_idx, uid in enumerate(sorted(unit_ids_filter, key=str)):
        u_indices = [i for i, q in enumerate(candidates) if q.unit_id == uid]
        if u_indices:
            cov = pulp.LpVariable(f"ucov_{u_idx}", cat="Binary")
            prob += cov <= pulp.lpSum(x[(s, i)] for s in range(num_sets) for i in u_indices)
            unit_cov_penalties.append(1 - cov)

    repeat_penalty = pulp.lpSum(
        (0.5 if candidates[i].needs_review else 0.0) * x[(s, i)]
        for s in range(num_sets)
        for i in range(n)
    )
    prob += pulp.lpSum(dev_vars) + 5.0 * pulp.lpSum(unit_cov_penalties) + repeat_penalty

    solver = pulp.PULP_CBC_CMD(msg=False, timeLimit=timeout_seconds)
    status_code = prob.solve(solver)
    if status_code != pulp.LpStatusOptimal:
        return None

    selected_sets: list[list[Question]] = []
    for s in range(num_sets):
        chosen = [candidates[i] for i in range(n) if (pulp.value(x[(s, i)]) or 0.0) > 0.5]
        selected_sets.append(chosen)
    return selected_sets


def _greedy_pick_one_set(
    candidates: list[Question],
    *,
    total_marks: int,
    difficulty_targets: dict[str, int],
    prior_sets: list[list[Question]],
) -> list[Question] | None:
    """Greedy subset selection by difficulty bucket preferring unused questions."""
    prior_ids = {q.id for s in prior_sets for q in s}

    # Try excluding prior questions first; if insufficient, allow at most 30% overlap
    for allow_overlap in (False, True):
        pool = list(candidates) if allow_overlap else [q for q in candidates if q.id not in prior_ids]
        # Prefer unused questions first, then non-needs_review, larger marks for packing
        pool.sort(key=lambda q: (q.id in prior_ids, q.needs_review, -q.marks, str(q.id)))

        chosen: list[Question] = []
        used_ids: set[uuid.UUID] = set()
        marks_by_band = {"easy": 0, "medium": 0, "hard": 0}
        remaining = total_marks

        # Phase 1: fill minimum required marks per difficulty band
        for band in ("hard", "medium", "easy"):
            min_needed, max_allowed = _band_bounds(total_marks, difficulty_targets[band])
            band_pool = [q for q in pool if q.difficulty.value == band and q.id not in used_ids]
            for q in band_pool:
                if marks_by_band[band] >= min_needed:
                    break
                if q.marks <= remaining and marks_by_band[band] + q.marks <= max_allowed:
                    chosen.append(q)
                    used_ids.add(q.id)
                    marks_by_band[band] += q.marks
                    remaining -= q.marks

        # Phase 2: fill remaining marks within difficulty caps
        if remaining > 0:
            rem_pool = [q for q in pool if q.id not in used_ids]
            # Sort by smallest diff first or largest marks fitting remaining
            rem_pool.sort(key=lambda q: (q.id in prior_ids, -q.marks))
            for q in rem_pool:
                if remaining == 0:
                    break
                band = q.difficulty.value
                _, max_allowed = _band_bounds(total_marks, difficulty_targets[band])
                if q.marks <= remaining and marks_by_band[band] + q.marks <= max_allowed:
                    chosen.append(q)
                    used_ids.add(q.id)
                    marks_by_band[band] += q.marks
                    remaining -= q.marks

        if remaining != 0:
            continue

        valid_bands = True
        for band, pct in difficulty_targets.items():
            low, high = _band_bounds(total_marks, pct)
            if not (low <= marks_by_band[band] <= high):
                valid_bands = False
                break

        if valid_bands and _overlap_ok([*prior_sets, chosen]):
            return chosen

    return None


def _solve_greedy(
    candidates: list[Question],
    *,
    total_marks: int,
    num_sets: int,
    difficulty_targets: dict[str, int],
) -> list[list[Question]] | None:
    sets_out: list[list[Question]] = []
    for _ in range(num_sets):
        picked = _greedy_pick_one_set(
            candidates,
            total_marks=total_marks,
            difficulty_targets=difficulty_targets,
            prior_sets=sets_out,
        )
        if picked is None:
            return None
        sets_out.append(picked)
    return sets_out


def compute_quality_card(
    *,
    sets_dict: dict[str, list[Question]],
    target_total_marks: int,
    difficulty_targets: dict[str, int],
    target_unit_ids: set[uuid.UUID],
) -> dict:
    """Compute structured JSON Quality Card metrics for the generated paper."""
    all_selected = [q for qs in sets_dict.values() for q in qs]
    covered_units = {q.unit_id for q in all_selected}
    if target_unit_ids:
        coverage_pct = round(
            (len(covered_units & target_unit_ids) / len(target_unit_ids)) * 100.0, 2
        )
    else:
        coverage_pct = 100.0 if all_selected else 0.0

    total_marks_all_sets = sum(q.marks for q in all_selected)
    actual_band_marks = {"easy": 0, "medium": 0, "hard": 0}
    for q in all_selected:
        actual_band_marks[q.difficulty.value] += q.marks

    difficulty_match = {}
    for band, target_pct in difficulty_targets.items():
        actual_pct = (
            (actual_band_marks[band] / total_marks_all_sets) * 100.0
            if total_marks_all_sets > 0
            else 0.0
        )
        difficulty_match[band] = round(abs(target_pct - actual_pct), 2)

    flagged = sum(1 for q in all_selected if q.needs_review)
    repeat_rate = round((flagged / len(all_selected)), 4) if all_selected else 0.0

    per_set = {label: sum(q.marks for q in qs) for label, qs in sets_dict.items()}
    marks_total = {
        "per_set": per_set,
        "target": target_total_marks,
        "matches_target": all(val == target_total_marks for val in per_set.values()),
    }

    bank_count = sum(1 for q in all_selected if q.status == QuestionStatus.APPROVED)
    draft_count = len(all_selected) - bank_count
    total_q = len(all_selected)
    source_mix = {
        "bank_pct": round((bank_count / total_q) * 100.0, 2) if total_q else 0.0,
        "draft_pct": round((draft_count / total_q) * 100.0, 2) if total_q else 0.0,
    }

    return {
        "coverage_pct": coverage_pct,
        "difficulty_match": difficulty_match,
        "repeat_rate": repeat_rate,
        "marks_total": marks_total,
        "source_mix": source_mix,
    }


def solve_paper_blueprint(
    candidates: list[Question],
    *,
    total_marks: int,
    num_sets: int,
    difficulty_targets: dict[str, int],
    target_unit_ids: set[uuid.UUID],
) -> SolvedPaper:
    """Solve paper blueprint with PuLP CBC primary and greedy fallback on missing PuLP/timeout."""
    _check_basic_sufficiency(candidates, total_marks, difficulty_targets)
    settings = get_settings()
    timeout_s = max(1, settings.solver_timeout_seconds)

    method = "pulp"
    solved_lists: list[list[Question]] | None = None

    started = time.perf_counter()
    try:
        solved_lists = _solve_with_pulp(
            candidates,
            total_marks=total_marks,
            num_sets=num_sets,
            difficulty_targets=difficulty_targets,
            unit_ids_filter=target_unit_ids,
            timeout_seconds=timeout_s,
        )
    except Exception:
        # Fallback to greedy on PuLP failure or timeout
        solved_lists = None

    if solved_lists is None:
        elapsed = time.perf_counter() - started
        greedy_lists = _solve_greedy(
            candidates,
            total_marks=total_marks,
            num_sets=num_sets,
            difficulty_targets=difficulty_targets,
        )
        if greedy_lists is None:
            avail_by_band = {"easy": 0, "medium": 0, "hard": 0}
            for q in candidates:
                avail_by_band[q.difficulty.value] += q.marks
            missing_diff = {
                band: max(0, int(round((pct / 100.0) * total_marks - avail_by_band[band])))
                for band, pct in difficulty_targets.items()
                if avail_by_band[band] < ((pct - 5) / 100.0) * total_marks
            }
            missing_m = max(0, total_marks * num_sets - sum(q.marks for q in candidates))
            _log_insufficient_candidates(
                candidates,
                total_marks=total_marks,
                num_sets=num_sets,
                difficulty_targets=difficulty_targets,
                reason="solver_no_feasible_set",
            )
            raise InsufficientCandidatesError(
                missing_marks=missing_m,
                missing_difficulty=missing_diff,
            )
        solved_lists = greedy_lists
        method = "greedy" if elapsed >= 0 else "greedy"

    sets_dict = {SET_LABELS[idx]: qs for idx, qs in enumerate(solved_lists)}
    per_set_totals = {label: sum(q.marks for q in qs) for label, qs in sets_dict.items()}
    quality_card = compute_quality_card(
        sets_dict=sets_dict,
        target_total_marks=total_marks,
        difficulty_targets=difficulty_targets,
        target_unit_ids=target_unit_ids,
    )
    return SolvedPaper(
        method=method,
        sets=sets_dict,
        per_set_totals=per_set_totals,
        quality_card=quality_card,
    )
