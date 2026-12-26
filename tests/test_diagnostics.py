"""A condition that holds is never listed as unsatisfied, and one that fails says why."""

import json

import pytest

from pyval.validator import PDDLValidator

DOMAIN = """(define (domain d) (:requirements :strips :typing :numeric-fluents :equality :negative-preconditions)
(:types t) (:predicates (p) (g)) (:functions (c) (m))
(:action a :parameters (?x ?y - t) :precondition (and (p) {}) :effect (g)))"""
PROBLEM = """(define (problem q) (:domain d) (:objects x y - t) (:init (= (c) 2) (= (m) 5)) (:goal (g)))"""


def unsatisfied(tmp_path, condition, plan="(a x x)"):
    for name, text in (("d", DOMAIN.format(condition)), ("p", PROBLEM), ("s", plan)):
        (tmp_path / name).write_text(text)
    result = PDDLValidator().validate(*(str(tmp_path / n) for n in "dps"))
    assert not result.is_valid
    return [f for f in result.steps[-1].unsatisfied if f.expression != "p"]


@pytest.mark.parametrize("condition", [
    "(= (c) 2)", "(>= (c) 1)", "(<= (+ (c) 1) (m))", "(= (* 2 (c)) (- (m) 1))", "(= ?x ?y)"])
def test_a_condition_that_holds_is_not_listed(tmp_path, condition):
    assert unsatisfied(tmp_path, condition) == []


def test_a_failed_constant_or_arithmetic_comparison_gives_values_and_deficit(tmp_path):
    (f,) = unsatisfied(tmp_path, "(>= (c) 4)")
    assert f.current_values == {"c": 2} and f.deficit == 2
    (f,) = unsatisfied(tmp_path, "(<= (+ (c) (m)) 6)")
    assert f.current_values == {"c": 2, "m": 5} and f.deficit == 1


def test_values_can_be_written_as_json(tmp_path):
    (f,) = unsatisfied(tmp_path, "(>= (* 0.25 (c)) 4)")
    assert json.loads(json.dumps([f.current_values, f.deficit])) == [{"c": 2}, 3.5]


def test_a_failed_negated_equality_gives_a_reason(tmp_path):
    assert len(unsatisfied(tmp_path, "(not (= ?x ?y))")) == 1


def test_a_failed_equality_of_objects_is_listed(tmp_path):
    (f,) = unsatisfied(tmp_path, "(= ?x ?y)", "(a x y)")
    assert "Required" in f.explanation and f.deficit is None
