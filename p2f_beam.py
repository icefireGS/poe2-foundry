"""Select non-dominated measured candidates without trading feasibility for DPS."""

from itertools import zip_longest


def beam(rows, rank, width=4):
    ordered = sorted(rows, key=rank, reverse=True)
    if not ordered:
        return []
    tier = rank(ordered[0])[:-1]
    frontier = []
    high = -1
    for row in sorted((x for x in ordered if rank(x)[:-1] == tier), key=lambda x: (-x["dps"], -x["ehp"])):
        if row["ehp"] > high:
            frontier.append(row)
            high = row["ehp"]
    picks = []
    for item in [ordered[0], frontier[0], frontier[-1], *sorted(frontier, key=rank, reverse=True)]:
        if all(item is not x for x in picks):
            picks.append(item)
        if len(picks) >= width:
            break
    return picks


def interleave(*streams):
    return [item for group in zip_longest(*streams) for item in group if item is not None]
