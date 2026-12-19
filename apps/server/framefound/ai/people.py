"""Grouping faces into people, and learning from corrections.

Same shape as `ai/tagging.py`, for the same reasons: nearest-centroid needs no
training, runs on a CPU, and gets better every time the operator corrects it.

The differences from tagging are what matter here:

- **There is no zero-shot start.** A tag can bootstrap from its own words
  because CLIP puts text and images in one space. A face cannot: "Brian" tells
  an embedding model nothing. So a person begins as a cluster of faces that
  look alike, unnamed, and the operator supplies the name afterwards.
- **The threshold is tighter.** A wrong tag is a filing error. A wrong face
  puts one person's photograph in another person's album, which is the kind of
  mistake that makes the whole feature untrustworthy.
- **Rejections are per person, not global.** Two siblings genuinely look
  alike; saying "this is not Brian" must not also mean "this is nobody".
"""

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta

# Cosine similarity between ArcFace embeddings of the same person typically
# lands above 0.5; different people below 0.3. 0.42 sits in the gap, chosen
# toward the strict end because a false merge is worse than a missed one.
DEFAULT_THRESHOLD = 0.42
# Never widen past this, whatever the examples suggest. Below it, the model is
# not distinguishing people any more.
MIN_THRESHOLD = 0.30
MAX_THRESHOLD = 0.75
# A cluster this small is usually one bad detection. Kept, but not offered for
# naming until it has corroboration.
MIN_CLUSTER_SIZE = 2
# Searching the catalogue for more of a known person casts slightly wider than
# the bar for believing an unreviewed guess. The two answer different
# questions: the threshold decides what may be shown as probably-them, while a
# search only decides what is worth an operator's glance, and every result is
# ranked and reviewed before it counts. Too tight and the feature finds nothing
# new — the near-misses are exactly the faces clustering already failed on.
DISCOVERY_MARGIN = 0.05
# However weak a person's own threshold is, never trawl below this. A person
# with two confirmed faces has a threshold near the default, and widening that
# turns a search into a random sample of the catalogue.
DISCOVERY_FLOOR = 0.34


def discovery_threshold(threshold: float | None) -> float:
    """The bar for *offering* a face, as opposed to believing it."""
    return max(DISCOVERY_FLOOR, (threshold or DEFAULT_THRESHOLD) - DISCOVERY_MARGIN)


@dataclass
class FaceVector:
    face_id: str
    embedding: list[float]
    asset_id: str


@dataclass
class Cluster:
    centroid: list[float]
    members: list[FaceVector] = field(default_factory=list)

    def add(self, face: FaceVector) -> None:
        count = len(self.members)
        self.centroid = [
            (c * count + v) / (count + 1)
            for c, v in zip(self.centroid, face.embedding, strict=False)
        ]
        self.members.append(face)


def similarity(a: list[float] | None, b: list[float] | None) -> float:
    """Cosine similarity. Both sides are L2-normalised, so this is a dot."""
    if not a or not b:
        return 0.0
    return float(sum(x * y for x, y in zip(a, b, strict=False)))


def cluster_faces(faces: list[FaceVector], threshold: float = DEFAULT_THRESHOLD) -> list[Cluster]:
    """Greedy single-pass grouping, largest clusters first.

    Faces are compared against running centroids rather than every member, so
    this stays linear in the number of clusters. On a library where one person
    appears in hundreds of shots that matters: the alternative is quadratic in
    faces, and there are more faces than assets.
    """
    clusters: list[Cluster] = []
    for face in faces:
        best: Cluster | None = None
        best_score = threshold
        for cluster in clusters:
            score = similarity(cluster.centroid, face.embedding)
            if score >= best_score:
                best, best_score = cluster, score
        if best is None:
            clusters.append(Cluster(centroid=list(face.embedding), members=[face]))
        else:
            best.add(face)
    clusters.sort(key=lambda c: -len(c.members))
    return clusters


def prototype_for(embeddings: list[list[float]]) -> list[float] | None:
    """Mean of a person's confirmed faces, renormalised.

    Renormalising matters: the mean of unit vectors is not itself a unit
    vector, and comparing against a shorter vector would quietly depress every
    similarity score and make the person harder to match over time.
    """
    usable = [e for e in embeddings if e]
    if not usable:
        return None
    dims = len(usable[0])
    total = [0.0] * dims
    for vector in usable:
        for i, value in enumerate(vector):
            total[i] += value
    mean = [v / len(usable) for v in total]
    norm = sum(v * v for v in mean) ** 0.5
    return [v / norm for v in mean] if norm > 0 else mean


def threshold_for(
    prototype: list[float] | None,
    confirmed: list[list[float]],
    rejected: list[list[float]],
) -> float:
    """Derive the match bar for one person from their own corrections.

    Low enough to admit the least similar face the operator confirmed, high
    enough to exclude the most similar one they rejected. When those two
    conflict — which happens with siblings — the rejection wins, because
    offering a wrong person is the failure that loses trust.
    """
    if prototype is None:
        return DEFAULT_THRESHOLD

    floor = min((similarity(prototype, e) for e in confirmed if e), default=None)
    ceiling = max((similarity(prototype, e) for e in rejected if e), default=None)

    if floor is None and ceiling is None:
        return DEFAULT_THRESHOLD
    if ceiling is None:
        # Sit just under the weakest accepted face so it still matches.
        return _clamp((floor or DEFAULT_THRESHOLD) - 0.02)
    if floor is None:
        return _clamp(ceiling + 0.02)
    if floor > ceiling:
        # A clean gap: sit in the middle of it.
        return _clamp((floor + ceiling) / 2)
    # Overlapping. Exclude the rejection and accept that the weakest confirmed
    # face may need confirming again.
    return _clamp(ceiling + 0.02)


def _clamp(value: float) -> float:
    return max(MIN_THRESHOLD, min(MAX_THRESHOLD, round(value, 4)))


# ---------------------------------------------------------------- looks
#
# One reference per person is the mean of every confirmed face. Merge "Brian
# in 2012" into "Brian in 2026" and the mean moves to a point between the
# two that looks like neither, so a merge can make matching worse (roadmap,
# 2026-12-14, item 3). A person can instead keep a few references, one per
# look (an age, a beard, glasses, a profile), and a new face is compared to
# the nearest. Used only when the setting is on (FaceConfig.looks_per_person).

# A person never keeps more looks than this.
MAX_LOOKS = 4
# A confirmed face this unlike every look found so far starts another. Under
# the default match bar's neighbourhood on purpose: two faces of one person
# in one look sit above 0.5.
LOOK_APART = 0.45
# A look needs this many faces. Fewer is one odd photograph, or one wrong
# confirmation, and would become a reference of its own.
MIN_LOOK_FACES = 3
# And a person needs this many confirmed faces before looks are tried.
MIN_FACES_FOR_LOOKS = 2 * MIN_LOOK_FACES


def _unit_mean(vectors: list[list[float]]) -> list[float]:
    return prototype_for(vectors) or []


def looks_for(
    confirmed: list[list[float]], rejected: list[list[float]]
) -> list[dict[str, object]] | None:
    """A person's confirmed faces grouped by look, largest first, each with
    its own reference and match bar. None when they have one look (the mean
    says the same thing) or too few faces to tell.

    The same faces in the same order give the same looks: the first look
    starts from the face nearest the mean, and each further one from the
    face least like every look so far.

    A rejection counts against every look: "not Brian" is not "not Brian
    with a beard".
    """
    faces = [e for e in confirmed if e]
    if len(faces) < MIN_FACES_FOR_LOOKS:
        return None
    mean = _unit_mean(faces)
    first = max(range(len(faces)), key=lambda i: similarity(mean, faces[i]))
    seeds = [faces[first]]
    nearest = [similarity(seeds[0], face) for face in faces]
    while len(seeds) < MAX_LOOKS:
        far = min(range(len(faces)), key=lambda i: nearest[i])
        if nearest[far] >= LOOK_APART:
            break
        seeds.append(faces[far])
        nearest = [
            max(old, similarity(seeds[-1], face)) for old, face in zip(nearest, faces, strict=True)
        ]
    if len(seeds) < 2:
        return None

    centres = seeds

    def assign() -> list[list[list[float]]]:
        groups: list[list[list[float]]] = [[] for _ in centres]
        for face in faces:
            groups[max(range(len(centres)), key=lambda k: similarity(centres[k], face))].append(
                face
            )
        return groups

    for _ in range(3):
        centres = [_unit_mean(group) for group in assign() if group]
    # A look too small to trust gives its faces to the nearest that is not.
    while len(centres) > 1:
        groups = assign()
        smallest = min(range(len(groups)), key=lambda k: len(groups[k]))
        if len(groups[smallest]) >= MIN_LOOK_FACES:
            break
        centres = [centre for k, centre in enumerate(centres) if k != smallest]
        centres = [_unit_mean(group) for group in assign() if group]
    if len(centres) < 2:
        return None
    looks = [
        {
            "reference": centre,
            "threshold": threshold_for(centre, group, rejected),
            "faces": len(group),
        }
        for centre, group in zip(centres, assign(), strict=True)
    ]
    looks.sort(key=lambda look: -int(look["faces"]))  # type: ignore[call-overload]
    return looks


def references(
    prototype: list[float] | None,
    threshold: float | None,
    looks: list[dict[str, object]] | None,
    use_looks: bool,
) -> list[tuple[list[float], float]]:
    """What a face is compared to for one person: each look with its own
    bar when looks are on and the person has them, else the one mean."""
    if use_looks and looks:
        found = [
            (list(look["reference"]), float(look["threshold"]))  # type: ignore[call-overload,arg-type]
            for look in looks
            if look.get("reference")
        ]
        if found:
            return found
    if not prototype:
        return []
    return [(list(prototype), float(threshold or DEFAULT_THRESHOLD))]


def nearest_look(
    refs: list[tuple[list[float], float]], vector: list[float] | None
) -> tuple[float, float]:
    """How like a person a face is: its similarity to their nearest look,
    and that look's bar. (0, the default bar) when there is nothing to
    compare."""
    if not refs or not vector:
        return 0.0, DEFAULT_THRESHOLD
    return max((similarity(ref, vector), bar) for ref, bar in refs)


# ---------------------------------------------------------------- ages
#
# A face vector does not know how old anybody is. Two cousins photographed at
# the same age can sit closer together than one child at two and at eight,
# so with one reference per person a nephew at seven is given to a son who
# was one that year (operator, 2026-12-19). The picture's date and the
# person's birthday say what the vector cannot:
#
# - A picture taken before somebody was born is not them.
# - A child is compared to their own confirmed faces from about that age
#   (an "era"), not to every age at once.
# - A child at an age nobody has confirmed them at yet is only offered,
#   never joined: there is nothing of that age to go by.
#
# Only for people the operator has given a birthday, and only for pictures
# that have a date.

# Under this age a face changes fast enough to need its own reference.
CHILD_UNTIL = 14
# An era needs this many confirmed faces, the rule a look has.
MIN_ERA_FACES = MIN_LOOK_FACES
# A clock set a few hours wrong, or a zone, must not rule out the day itself.
BIRTH_GRACE = timedelta(days=1)
YEAR = timedelta(days=365.25)


def _born_moment(born: date) -> datetime:
    return datetime(born.year, born.month, born.day, tzinfo=UTC)


def age_at(born: date | None, taken: datetime | None) -> float | None:
    """How old somebody was when a picture was taken, in years. Under zero:
    not born yet. None when either date is not known."""
    if born is None or taken is None:
        return None
    moment = taken if taken.tzinfo is not None else taken.replace(tzinfo=UTC)
    return (moment - _born_moment(born)) / YEAR


def not_born(age: float | None) -> bool:
    return age is not None and age < -(BIRTH_GRACE / YEAR)


def era_span(age: int) -> float:
    """How many years either side of an age still look like it."""
    return 1.0 if age < 6 else 2.0


def eras_for(
    born: date | None, dated: list[tuple[list[float], datetime | None]]
) -> list[dict[str, object]] | None:
    """A reference for each year of childhood the person has enough
    confirmed, dated faces around. None without a birthday or without any."""
    if born is None:
        return None
    aged = [
        (embedding, age)
        for embedding, taken in dated
        if embedding and (age := age_at(born, taken)) is not None and not not_born(age)
    ]
    eras: list[dict[str, object]] = []
    for year in range(CHILD_UNTIL):
        near = [e for e, age in aged if abs(age - (year + 0.5)) <= era_span(year) + 0.5]
        if len(near) >= MIN_ERA_FACES:
            eras.append({"age": year, "reference": _unit_mean(near), "faces": len(near)})
    return eras or None


def era_reference(eras: list[dict[str, object]] | None, age: float) -> list[float] | None:
    for era in eras or []:
        if int(era["age"]) == int(age):  # type: ignore[call-overload]
            reference: list[float] = list(era["reference"])  # type: ignore[call-overload]
            return reference
    return None


# A birthday worked out from pictures can be a couple of years off, so a
# picture is only ruled out as "before they were born" beyond this.
ESTIMATE_GRACE = 2.0
# An estimate needs this many confirmed faces with an age and a date.
MIN_FACES_FOR_BORN = 5
# How far the age a face looks may be from the age the person was, in
# years, before the match is doubted: the larger of the two. The age model
# is rough, and rougher the older the face.
LOOKS_ROOM = 5.0
LOOKS_SHARE = 0.4
# Beyond this many times that room it is not them at all.
LOOKS_NEVER = 2.0


def born_from(aged: list[tuple[float | None, datetime | None]]) -> date | None:
    """About when somebody was born: for each confirmed face, the picture's
    date less the age the face looks; the middle one. None with too few."""
    births = sorted(
        (taken if taken.tzinfo is not None else taken.replace(tzinfo=UTC)) - looks * YEAR
        for looks, taken in aged
        if looks is not None and looks >= 0 and taken is not None
    )
    if len(births) < MIN_FACES_FOR_BORN:
        return None
    return births[len(births) // 2].date()


def looks_verdict(looks: float | None, age: float) -> str:
    """Does the age a face looks fit the age the person was? "fits",
    "doubt" (offer, do not join) or "never". Only asked when one of the two
    is a child's age: between adults the model's reading says too little."""
    if looks is None or looks < 0 or (age >= CHILD_UNTIL and looks >= CHILD_UNTIL):
        return "fits"
    room = max(LOOKS_ROOM, LOOKS_SHARE * age)
    gap = abs(looks - age)
    if gap > LOOKS_NEVER * room:
        return "never"
    return "doubt" if gap > room else "fits"


def compare(
    refs: list[tuple[list[float], float]],
    vector: list[float] | None,
    born: date | None = None,
    eras: list[dict[str, object]] | None = None,
    taken: datetime | None = None,
    looks: float | None = None,
    exact: bool = True,
) -> tuple[float, float, bool]:
    """How like a person a face is, the bar it must reach, and whether a
    match may be believed without review.

    `born` is their birthday, given (`exact`) or worked out from their
    pictures. (-1, bar, False) for a picture from before it, and for a face
    that looks far from the age they were (`looks`: a boy who looks eight
    is not somebody who was one). A child with an era for that age is
    scored against it alone. A child without one, and a face whose age is
    in doubt, is scored as anybody is but may only be offered.
    """
    score, bar = nearest_look(refs, vector)
    age = age_at(born, taken)
    if age is None or not refs or not vector:
        return score, bar, True
    if age < -(BIRTH_GRACE / YEAR if exact else ESTIMATE_GRACE):
        return -1.0, bar, False
    age = max(age, 0.0)
    fits = looks_verdict(looks, age)
    if fits == "never":
        return -1.0, bar, False
    if age >= CHILD_UNTIL:
        return score, bar, fits == "fits"
    reference = era_reference(eras, age)
    if reference is None:
        return score, bar, False
    return similarity(reference, vector), min(b for _, b in refs), fits == "fits"
