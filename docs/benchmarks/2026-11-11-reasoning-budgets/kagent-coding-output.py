import heapq


def plan(jobs):
    nodes = list(jobs.keys())
    node_set = set(nodes)

    indegree = {name: 0 for name in nodes}
    dependents = {name: [] for name in nodes}

    for task in nodes:
        seen = set()
        for prereq in jobs[task]:
            if prereq not in node_set:
                raise ValueError(
                    f"missing prerequisite {prereq!r} for task {task!r}"
                )
            if prereq in seen:
                continue
            seen.add(prereq)
            indegree[task] += 1
            dependents[prereq].append(task)

    ready = [name for name in nodes if indegree[name] == 0]
    heapq.heapify(ready)

    order = []
    while ready:
        name = heapq.heappop(ready)
        order.append(name)
        for dependent in dependents[name]:
            indegree[dependent] -= 1
            if indegree[dependent] == 0:
                heapq.heappush(ready, dependent)

    if len(order) != len(nodes):
        remaining = sorted(node_set.difference(order))
        raise ValueError(f"cycle detected among tasks: {remaining!r}")

    return order
