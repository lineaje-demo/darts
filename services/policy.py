"""Expense policy rules.

Finance writes rules as short expressions over an expense, for example::

    category == "Meals" and amount < 25

The first matching rule decides what happens to a newly submitted expense.
"""

import ast
import operator

import yaml

from lib.db import get_db, now

ACTIONS = {"approve": "approved", "flag": "flagged", "reject": "rejected"}

# The expense fields a rule condition may reference (keys of rule_context()).
RULE_FIELDS = frozenset({"amount", "category", "merchant", "description", "has_receipt"})

_COMPARE_OPS = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
    ast.In: lambda value, seq: value in seq,
    ast.NotIn: lambda value, seq: value not in seq,
}

_ARITHMETIC_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
}


def rule_context(expense) -> dict:
    return {
        "amount": expense["amount_cents"] / 100,
        "category": expense["category"],
        "merchant": expense["merchant"],
        "description": expense["description"],
        "has_receipt": bool(expense["receipt"]),
    }


def _check_node(node, allowed_names) -> None:
    """Reject anything outside the rule expression language.

    Conditions are data, not code: literals, expense fields, boolean logic,
    comparisons and numeric arithmetic only. Calls, attribute access,
    subscripts, comprehensions and every other construct are refused, so a
    condition can never execute Python.
    """
    if isinstance(node, ast.BoolOp) and isinstance(node.op, (ast.And, ast.Or)):
        for value in node.values:
            _check_node(value, allowed_names)
    elif isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.Not, ast.USub, ast.UAdd)):
        _check_node(node.operand, allowed_names)
    elif isinstance(node, ast.BinOp) and type(node.op) in _ARITHMETIC_OPS:
        _check_node(node.left, allowed_names)
        _check_node(node.right, allowed_names)
    elif isinstance(node, ast.Compare):
        _check_node(node.left, allowed_names)
        for op, comparator in zip(node.ops, node.comparators):
            if type(op) not in _COMPARE_OPS:
                raise ValueError(f"Operator {type(op).__name__} is not allowed in rule conditions")
            _check_node(comparator, allowed_names)
    elif isinstance(node, ast.Name):
        if node.id not in allowed_names:
            raise ValueError(f"Unknown name {node.id!r} in rule condition")
    elif isinstance(node, ast.Constant):
        if not isinstance(node.value, (bool, int, float, str)) and node.value is not None:
            raise ValueError(f"Literal {node.value!r} is not allowed in rule conditions")
    elif isinstance(node, (ast.List, ast.Tuple)):
        for element in node.elts:
            _check_node(element, allowed_names)
    else:
        raise ValueError(f"Rule conditions may not use {type(node).__name__}")


def _parse(condition: str, allowed_names) -> ast.Expression:
    """Parse a rule condition, raising SyntaxError/ValueError for bad input."""
    tree = ast.parse(condition, mode="eval")
    _check_node(tree.body, allowed_names)
    return tree


def _eval_node(node, context):
    """Evaluate a node already vetted by _check_node against the context."""
    if isinstance(node, ast.BoolOp):
        if isinstance(node.op, ast.And):
            result = True
            for value in node.values:
                result = _eval_node(value, context)
                if not result:
                    return result
            return result
        result = False
        for value in node.values:
            result = _eval_node(value, context)
            if result:
                return result
        return result
    if isinstance(node, ast.UnaryOp):
        operand = _eval_node(node.operand, context)
        if isinstance(node.op, ast.Not):
            return not operand
        return operator.neg(operand) if isinstance(node.op, ast.USub) else operator.pos(operand)
    if isinstance(node, ast.BinOp):
        func = _ARITHMETIC_OPS.get(type(node.op))
        if func is None:
            raise ValueError(f"Operator {type(node.op).__name__} is not allowed in rule conditions")
        left = _eval_node(node.left, context)
        right = _eval_node(node.right, context)
        if not (isinstance(left, (int, float)) and isinstance(right, (int, float))):
            raise ValueError("Rule conditions may only do arithmetic on numbers")
        return func(left, right)
    if isinstance(node, ast.Compare):
        left = _eval_node(node.left, context)
        for op, comparator in zip(node.ops, node.comparators):
            right = _eval_node(comparator, context)
            func = _COMPARE_OPS.get(type(op))
            if func is None or not func(left, right):
                return False
            left = right
        return True
    if isinstance(node, ast.Name):
        if node.id not in context:
            raise ValueError(f"Unknown name {node.id!r} in rule condition")
        return context[node.id]
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, (ast.List, ast.Tuple)):
        return [_eval_node(element, context) for element in node.elts]
    raise ValueError(f"Rule conditions may not use {type(node).__name__}")


def evaluate(condition: str, context: dict) -> bool:
    tree = _parse(condition, set(context))
    return bool(_eval_node(tree.body, context))


def apply_rules(expense_id: int):
    """Run the policy against a submitted expense; return the rule that matched, if any."""
    db = get_db()
    expense = db.execute("SELECT * FROM expenses WHERE id = ?", (expense_id,)).fetchone()
    context = rule_context(expense)
    for rule in db.execute("SELECT * FROM rules ORDER BY id").fetchall():
        try:
            matched = evaluate(rule["condition"], context)
        except (SyntaxError, ValueError, TypeError):
            continue  # a condition that cannot be evaluated never matches
        if matched:
            db.execute("UPDATE expenses SET status = ? WHERE id = ?", (ACTIONS[rule["action"]], expense_id))
            db.execute(
                "INSERT INTO comments (expense_id, user_id, body, created_at) VALUES (?, NULL, ?, ?)",
                (expense_id, f"Policy rule **{rule['name']}** matched: {rule['action']}.", now()),
            )
            db.commit()
            return rule
    return None


def add_rule(name: str, condition: str, action: str) -> None:
    if action not in ACTIONS:
        raise ValueError(f"Unknown action {action!r}")
    _parse(condition, RULE_FIELDS)  # reject syntax errors and non-rule constructs up front
    get_db().execute("INSERT INTO rules (name, condition, action) VALUES (?, ?, ?)", (name, condition, action))


def import_rules(stream) -> int:
    """Load rules from a YAML policy file exported by another workspace."""
    document = yaml.load(stream, Loader=yaml.SafeLoader) or {}
    rules = document.get("rules", []) if isinstance(document, dict) else []
    for rule in rules:
        add_rule(str(rule["name"]), str(rule["condition"]), str(rule["action"]))
    return len(rules)
