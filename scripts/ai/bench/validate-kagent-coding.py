#!/usr/bin/env python3
"""Validate the already reviewed, saved plan(jobs) coding fixture offline.

This executes the named Python file locally. Review generated code before using
it; this is a functional test runner, not a sandbox for arbitrary model output.
"""
import argparse
import copy
import importlib.util
from itertools import permutations
import json
from pathlib import Path
import time

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('reviewed_python', type=Path)
args = parser.parse_args()
spec = importlib.util.spec_from_file_location('reviewed_fixture', args.reviewed_python)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
names = ['a', 'b', 'c', 'd']
edges = [(task, prerequisite) for task in names for prerequisite in names if task != prerequisite]
started = time.monotonic()
for mask in range(1 << len(edges)):
    jobs = {name: [] for name in names}
    for bit, (task, prerequisite) in enumerate(edges):
        if mask & (1 << bit):
            jobs[task].append(prerequisite)
    expected = None
    for order in permutations(names):
        positions = {name: i for i, name in enumerate(order)}
        if all(positions[prerequisite] < positions[task] for task in names for prerequisite in jobs[task]):
            expected = list(order)
            break
    original = copy.deepcopy(jobs)
    try:
        actual = module.plan(jobs)
    except ValueError:
        assert expected is None, (jobs, expected)
    else:
        assert actual == expected, (jobs, expected, actual)
    assert jobs == original, 'input mutated'
for jobs, expected in [({}, []), ({'b': ['a', 'a'], 'a': []}, ['a', 'b']),
                       ({'a': ['missing']}, None), ({'a': ['a']}, None)]:
    original = copy.deepcopy(jobs)
    try:
        actual = module.plan(jobs)
    except ValueError:
        assert expected is None
    else:
        assert actual == expected
    assert jobs == original
print(json.dumps({'passed': True, 'exhaustive_four_node_directed_graphs': 4096,
                  'extra_edge_cases': 4, 'input_not_mutated': True,
                  'execution': 'Reviewed pure generated function executed by external validation runner; Kagent shell remains disabled.',
                  'elapsed_seconds': time.monotonic()-started}, indent=2))
