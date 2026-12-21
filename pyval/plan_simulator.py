"""Phase 3: Step-by-step plan execution with diagnostics."""

from __future__ import annotations

import warnings

from unified_planning.engines import UPSequentialSimulator
from unified_planning.model import Problem
from unified_planning.plans import ActionInstance

from pyval.diagnostics import check_goals, decompose_preconditions
from pyval.models import GoalResult, NumericChange, StateSnapshot, StepResult
from pyval.numeric_tracker import NumericTracker


def simulate(
    problem: Problem,
    action_instances: list[ActionInstance],
    original_names: dict[str, str],
    tracked_fluents: list[str] | None = None,
) -> tuple[list[StepResult], list[StateSnapshot], list[GoalResult], dict[str, list], dict | None]:
    """Simulate plan execution step-by-step.

    Returns (steps, trajectory, goal_results, numeric_trajectory, metric).
    """
    # Suppress UPF warnings about unsupported problem kinds
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        sim = UPSequentialSimulator(problem=problem, error_on_failed_checks=False)

    state = sim.get_initial_state()
    tracker = NumericTracker(problem, tracked_fluents)

    # The ground fluents and their names are fixed for the whole plan. They are
    # listed once here: listing them again at every step made the time of a
    # validation grow with (plan length x number of ground fluents x name cost).
    fluents = [(expr, str(expr)) for expr in problem.initial_values]
    values = {expr: state.get_value(expr) for expr, _ in fluents}
    by_symbol: dict[str, list] = {}
    for pair in fluents:
        by_symbol.setdefault(_symbol(pair[0]), []).append(pair)
    tracker.record(0, None, state, values)

    steps: list[StepResult] = []

    for idx, ai in enumerate(action_instances, start=1):
        action_display = _format_action(ai, original_names)

        if sim.is_applicable(state, ai):
            new_state = sim.apply(state, ai)
            if new_state is None:
                # apply() returned None — treat as inapplicable (per upf-gotchas.md)
                failures = decompose_preconditions(
                    ai.action, ai.actual_parameters, state, problem
                )
                steps.append(StepResult(
                    index=idx,
                    action=action_display,
                    status="FAILED",
                    unsatisfied=failures,
                ))
                break

            # Only a fluent whose predicate or function the action's effects
            # name can change; the others keep their value.
            touched = _touched_fluents(ai.action, by_symbol, fluents)
            new_values = dict(values)
            for expr, _ in touched:
                new_values[expr] = new_state.get_value(expr)
            boolean_changes, numeric_changes = _compute_changes(
                touched, values, new_values
            )
            steps.append(StepResult(
                index=idx,
                action=action_display,
                status="OK",
                boolean_changes=boolean_changes,
                numeric_changes=numeric_changes,
            ))
            state = new_state
            values = new_values
            tracker.record(idx, action_display, state, values)
        else:
            failures = decompose_preconditions(
                ai.action, ai.actual_parameters, state, problem
            )
            steps.append(StepResult(
                index=idx,
                action=action_display,
                status="FAILED",
                unsatisfied=failures,
            ))
            # Record snapshot at failure point too
            tracker.record(idx, action_display, state, values)
            break

    goal_results = check_goals(problem, state)
    metric = _evaluate_metric(problem, state)

    return (
        steps,
        tracker._snapshots,
        goal_results,
        tracker.get_numeric_trajectory(),
        metric,
    )


def _evaluate_metric(problem: Problem, final_state) -> dict | None:
    """Evaluate plan quality metric against the final state."""
    from unified_planning.model.metrics import (
        MinimizeExpressionOnFinalState,
        MaximizeExpressionOnFinalState,
    )

    for metric in problem.quality_metrics:
        if isinstance(metric, (MinimizeExpressionOnFinalState, MaximizeExpressionOnFinalState)):
            try:
                value = final_state.get_value(metric.expression)
                kind = "minimize" if isinstance(metric, MinimizeExpressionOnFinalState) else "maximize"
                return {
                    "type": kind,
                    "expression": str(metric.expression),
                    "value": float(value.constant_value()),
                }
            except Exception:
                return None
    return None


def _compute_changes(
    fluents: list, old_values: dict, new_values: dict
) -> tuple[dict[str, bool], dict[str, NumericChange]]:
    """Compute fluent changes between two states.

    `fluents` is the list of (fluent expression, its name); the two dicts give
    each expression's value before and after the step.
    """
    boolean_changes: dict[str, bool] = {}
    numeric_changes: dict[str, NumericChange] = {}

    for fluent_expr, name in fluents:
        old_val = old_values[fluent_expr]
        new_val = new_values[fluent_expr]

        # The same value object means no change; only other pairs are compared.
        if old_val is not new_val and str(old_val) != str(new_val):
            if old_val.is_bool_constant():
                boolean_changes[name] = new_val.is_true()
            else:
                numeric_changes[name] = NumericChange(
                    before=float(old_val.constant_value()),
                    after=float(new_val.constant_value()),
                )

    return boolean_changes, numeric_changes


def _symbol(fluent_expr) -> str | None:
    """The predicate or function name of a ground fluent expression."""
    return fluent_expr.fluent().name if fluent_expr.is_fluent_exp() else None


def _touched_fluents(action, by_symbol: dict, fluents: list) -> list:
    """The (expression, name) pairs that an application of `action` can change,
    in the order of `fluents`: those whose predicate or function appears in one
    of its effects. All of them when the effects cannot be read."""
    try:
        symbols = {_symbol(e.fluent) for e in action.effects}
    except Exception:
        return fluents
    if None in symbols or getattr(action, "simulated_effect", None) is not None:
        return fluents
    if len(symbols) == 1:
        return by_symbol.get(next(iter(symbols)), [])
    return [pair for pair in fluents if _symbol(pair[0]) in symbols]


def _format_action(ai: ActionInstance, original_names: dict[str, str]) -> str:
    """Format an ActionInstance as a PDDL plan line using original names."""
    action_name = original_names.get(ai.action.name, ai.action.name)
    params = " ".join(
        original_names.get(str(p), str(p)) for p in ai.actual_parameters
    )
    return f"({action_name} {params})" if params else f"({action_name})"
