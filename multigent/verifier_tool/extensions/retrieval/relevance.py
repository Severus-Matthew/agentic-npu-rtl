"""Search-only vocabulary: boilerplate is not behavioral similarity evidence.

These filters must never participate in deterministic component compatibility,
capability ownership, contract interpretation or checker qualification.
"""
REFERENCE_BOILERPLATE = frozenset('''
a an and are as at be been before by can could do does each every for from has
have if in into is it its may must no not of on only or other our same should
so than that the their them then there these they this those through to use
used using was were when where which while will with without would
architecture behavior behaviour boundary builtin built catalog check checker
checks component contract current defined design domain evidence exactly
explicit externally feature field frozen implement implementation implemented
includes independent input inputs interface internal kind model observe observed
observations operation output outputs parameter parameters pinned preserve
preserved protocol public reference related request required requirement
requirements reusable rtl scenario selected shape signal signals source
specified supported target tool trace transaction upstream value values visible
'''.split())


def informative_terms(terms):
    return set(terms) - REFERENCE_BOILERPLATE


def positive_search_semantics(value):
    """Structured prohibitions are constraints, not requested search topics.

    Search-only: do not alter the request or infer arbitrary natural-language
    negation. Other/legacy semantic fields remain searchable.
    """
    if not isinstance(value, dict):
        return value
    return {key: item for key, item in value.items()
            if key not in {'forbidden_behavior', 'forbidden_behaviors'}}
