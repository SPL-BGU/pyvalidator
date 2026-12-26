"""Diagnostic message generation — precondition decomposition and goal checking."""

from __future__ import annotations

from fractions import Fraction

from unified_planning.model import FNode, OperatorKind
from unified_planning.model.walkers import StateEvaluator

from pyval.models import GoalResult, PreconditionFailure


def decompose_preconditions(
    action, parameters: tuple, state, problem
) -> list[PreconditionFailure]:
    """Walk action preconditions, evaluate each against state, return failures.

    Parameters are the grounded objects substituted into the action schema.
    """
    failures: list[PreconditionFailure] = []
    param_map = dict(zip(action.parameters, parameters))
    evaluator = StateEvaluator(problem)

    for prec in action.preconditions:
        _evaluate_expr(prec, state, param_map, failures, evaluator)

    return failures


def check_goals(problem, state) -> list[GoalResult]:
    """Evaluate all goals against a state, return results for each."""
    results: list[GoalResult] = []
    evaluator = StateEvaluator(problem)
    for goal in problem.goals:
        _evaluate_goal(goal, state, results, evaluator)
    return results


def _evaluate_expr(
    expr: FNode,
    state,
    param_map: dict,
    failures: list[PreconditionFailure],
    evaluator: StateEvaluator,
) -> None:
    """Recursively evaluate a precondition expression, collecting failures."""
    node_type = expr.node_type

    if node_type == OperatorKind.AND:
        for arg in expr.args:
            _evaluate_expr(arg, state, param_map, failures, evaluator)
        return

    if node_type == OperatorKind.OR:
        # Check if any disjunct is satisfied
        sub_failures: list[PreconditionFailure] = []
        for arg in expr.args:
            _evaluate_expr(arg, state, param_map, sub_failures, evaluator)
        if len(sub_failures) == len(expr.args):
            # None satisfied — report the OR as failed
            failures.append(PreconditionFailure(
                expression=_expr_to_pddl(expr, param_map),
                type="boolean",
                current_values={},
                explanation="None of the disjuncts are satisfied",
            ))
        return

    if node_type == OperatorKind.NOT:
        inner = expr.args[0]
        grounded = _substitute(inner, param_map)
        try:
            val = evaluator.evaluate(grounded, state)
            if val.is_true():
                failures.append(PreconditionFailure(
                    expression=_expr_to_pddl(expr, param_map),
                    type="boolean",
                    current_values={_expr_to_pddl(inner, param_map): True},
                    explanation=f"{_expr_to_pddl(inner, param_map)} is true but should be false",
                ))
        except Exception:
            pass
        return

    # Comparison operators: LE, LT, EQUALS (UPF normalizes >= to <= with swapped args)
    if node_type in (OperatorKind.LE, OperatorKind.LT, OperatorKind.EQUALS):
        _evaluate_comparison(expr, state, param_map, failures, evaluator)
        return

    # Fluent expression (boolean)
    if expr.is_fluent_exp():
        grounded = _substitute(expr, param_map)
        try:
            val = state.get_value(grounded)
            if val.is_false():
                failures.append(PreconditionFailure(
                    expression=_expr_to_pddl(expr, param_map),
                    type="boolean",
                    current_values={_expr_to_pddl(expr, param_map): False},
                    explanation=f"{_expr_to_pddl(expr, param_map)} is not true in the current state",
                ))
        except Exception:
            failures.append(PreconditionFailure(
                expression=_expr_to_pddl(expr, param_map),
                type="boolean",
                current_values={},
                explanation=f"Could not evaluate {_expr_to_pddl(expr, param_map)}",
            ))
        return


def _evaluate_comparison(
    expr: FNode,
    state,
    param_map: dict,
    failures: list[PreconditionFailure],
    evaluator: StateEvaluator,
) -> None:
    """Evaluate a comparison, report failure with deficit.

    The simulator's own evaluator decides whether it holds: `state.get_value`
    reads fluents only, not a constant or an arithmetic expression, and a
    comparison that holds must never be listed as unsatisfied.
    """
    left_expr, right_expr = expr.args[0], expr.args[1]

    try:
        satisfied = evaluator.evaluate(_substitute(expr, param_map), state).is_true()
        left_val, right_val = (
            _plain(evaluator.evaluate(_substitute(side, param_map), state).constant_value())
            for side in (left_expr, right_expr)
        )
    except Exception:
        failures.append(PreconditionFailure(
            expression=_expr_to_pddl(expr, param_map),
            type="numeric",
            current_values={},
            explanation="Could not evaluate numeric comparison",
        ))
        return

    if satisfied:
        return

    op = expr.node_type
    try:
        deficit = _compute_deficit(op, left_val, right_val)
    except TypeError:  # an equality between objects has no distance
        deficit = None
    extractor = expr.environment.free_vars_extractor
    current_values = {
        _expr_to_pddl(fluent, param_map): _plain(evaluator.evaluate(
            _substitute(fluent, param_map), state
        ).constant_value())
        for side in (left_expr, right_expr)
        for fluent in sorted(extractor.get(side), key=str)
    }
    failures.append(PreconditionFailure(
        expression=_expr_to_pddl(expr, param_map),
        type="numeric" if deficit is not None else "boolean",
        current_values=current_values,
        explanation=(
            f"Required: {_expr_to_pddl(left_expr, param_map)} "
            f"{_op_symbol(op)} {_expr_to_pddl(right_expr, param_map)}"
        ),
        deficit=deficit,
    ))


def _plain(value):
    """A number as int or float: arithmetic gives fractions, which JSON cannot hold."""
    if isinstance(value, Fraction):
        return int(value) if value.denominator == 1 else float(value)
    return value


def _check_comparison(op: OperatorKind, left: float, right: float) -> bool:
    eps = 1e-6
    if op == OperatorKind.LE:
        return left <= right + eps
    if op == OperatorKind.LT:
        return left < right
    if op == OperatorKind.EQUALS:
        return abs(left - right) < eps
    return False


def _compute_deficit(op: OperatorKind, left: float, right: float) -> float:
    if op == OperatorKind.LE:
        return left - right
    if op == OperatorKind.LT:
        return left - right
    if op == OperatorKind.EQUALS:
        return abs(left - right)
    return 0.0


def _op_symbol(op: OperatorKind) -> str:
    return {
        OperatorKind.LE: "<=",
        OperatorKind.LT: "<",
        OperatorKind.EQUALS: "=",
    }.get(op, "?")


def _evaluate_goal(expr: FNode, state, results: list[GoalResult], evaluator) -> None:
    """Evaluate a single goal expression, decomposing ANDs.

    Uses UPF's StateEvaluator — unlike `state.get_value`, it handles constants,
    arithmetic sub-expressions, NOT, and comparisons uniformly.
    """
    if expr.node_type == OperatorKind.AND:
        for arg in expr.args:
            _evaluate_goal(arg, state, results, evaluator)
        return

    if expr.node_type in (OperatorKind.LE, OperatorKind.LT, OperatorKind.EQUALS):
        satisfied, current_values = _evaluate_comparison_goal(expr, state, evaluator)
    else:
        satisfied = False
        try:
            val = evaluator.evaluate(expr, state)
            if val.is_bool_constant():
                satisfied = val.is_true()
        except Exception:
            pass
        current_values = {str(expr): satisfied}

    results.append(GoalResult(
        expression=str(expr),
        satisfied=satisfied,
        current_values=current_values,
    ))


def _evaluate_comparison_goal(expr: FNode, state, evaluator) -> tuple[bool, dict]:
    try:
        left_val = float(evaluator.evaluate(expr.args[0], state).constant_value())
        right_val = float(evaluator.evaluate(expr.args[1], state).constant_value())
    except Exception:
        return (False, {})
    satisfied = _check_comparison(expr.node_type, left_val, right_val)
    current_values: dict = {}
    if expr.args[0].is_fluent_exp():
        current_values[str(expr.args[0])] = left_val
    if expr.args[1].is_fluent_exp():
        current_values[str(expr.args[1])] = right_val
    return (satisfied, current_values)


def _substitute(expr: FNode, param_map: dict) -> FNode:
    """Substitute action parameters with grounded objects in an expression."""
    if not param_map:
        return expr
    return expr.substitute(param_map)


def _expr_to_pddl(expr: FNode, param_map: dict | None = None) -> str:
    """Convert an FNode expression to a PDDL-like string."""
    if param_map:
        expr = _substitute(expr, param_map)
    return str(expr)
