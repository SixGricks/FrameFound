"""Taking a mixed group apart.

Grouping compares a face to a group's running mean. Once a second person
has slipped in, the mean sits between the two and a third joins more
easily; a group of twenty faces can hold six people, each of them close
enough to the blend (operator, 2026-12-19). The mean cannot see that. The
faces can: inside such a group there are faces that would never have been
put together on their own.

`split` finds them. It starts from the face most like the whole group,
then takes as another start any face that is unlike every start so far,
gives each face to its nearest start, and puts back together any two parts
whose means are as alike as a face and its group must be. What is left is
one part per person the vectors can tell apart, and the faces that belong
with none of them.

It cannot tell apart what the vectors cannot: two small children who look
alike stay together here. Dates and birthdays (ai/people.py) help with
those once they are named.
"""

from typing import Any

from framefound.ai import people as people_lib

# A face less like every start than this would not join their group on its
# own, so it starts a part: the bar grouping itself uses.
APART = people_lib.DEFAULT_THRESHOLD
# Two parts whose means are this alike are one person.
SAME = people_lib.DEFAULT_THRESHOLD
# A part is at least this many faces; fewer is a face on its own.
MIN_PART = people_lib.MIN_CLUSTER_SIZE
MAX_PARTS = 12


def _unit(vector: Any) -> Any:
    import numpy as np

    norm = float(np.linalg.norm(vector))
    return vector / norm if norm > 0 else vector


def base_index(matrix: Any) -> int:
    """The face most like the whole group: what the rest are compared to."""
    return int((matrix @ _unit(matrix.mean(axis=0))).argmax())


def split(matrix: Any) -> tuple[list[list[int]], list[int]]:
    """The rows of `matrix` (unit face vectors of one group) by person:
    parts, largest first, and the rows that belong with none. One part and
    nothing else when the group is one person."""
    import numpy as np

    count = int(matrix.shape[0])
    everyone = [list(range(count))]
    if count < 2:
        return everyone, []

    seeds = [base_index(matrix)]
    nearest = matrix @ matrix[seeds[0]]
    while len(seeds) < MAX_PARTS:
        far = int(nearest.argmin())
        if float(nearest[far]) >= APART:
            break
        seeds.append(far)
        nearest = np.maximum(nearest, matrix @ matrix[far])
    if len(seeds) < 2:
        return everyone, []

    centres = matrix[seeds].copy()
    assigned = (matrix @ centres.T).argmax(axis=1)
    for _ in range(4):
        kept = [k for k in range(len(centres)) if bool((assigned == k).any())]
        centres = np.stack([_unit(matrix[assigned == k].mean(axis=0)) for k in kept])
        assigned = (matrix @ centres.T).argmax(axis=1)

    parts = [[int(i) for i in np.flatnonzero(assigned == k)] for k in range(len(centres))]
    parts = [part for part in parts if part]
    # Two looks of one person were started apart: put them back together.
    while len(parts) > 1:
        means = np.stack([_unit(matrix[part].mean(axis=0)) for part in parts])
        alike = means @ means.T
        np.fill_diagonal(alike, -1.0)
        a, b = (int(v) for v in np.unravel_index(int(alike.argmax()), alike.shape))
        if float(alike[a, b]) < SAME:
            break
        parts[min(a, b)] = sorted(parts[a] + parts[b])
        del parts[max(a, b)]

    alone = sorted(i for part in parts if len(part) < MIN_PART for i in part)
    parts = [part for part in parts if len(part) >= MIN_PART]
    parts.sort(key=lambda part: (-len(part), part[0]))
    if not parts:
        return [], alone
    return parts, alone
